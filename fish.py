import asyncio
import logging
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from time import monotonic, time

import httpx

from config import Settings

DEFAULT_REFERENCE_ID = Settings.fish_reference_id
TTS_URL = "https://api.fish.audio/v1/tts"
CREDIT_URL = "https://api.fish.audio/wallet/self/api-credit"
log = logging.getLogger("bot")


class FishBalance:
    """Share one wallet lookup per minute across authenticated dashboard viewers."""

    REFRESH_SECONDS = 60

    def __init__(self):
        self.lock = asyncio.Lock()
        self.key = None
        self.balance = None
        self.checked_at = None
        self.error = None
        self.next_check = 0
        self.failures = 0

    @staticmethod
    def _retry_after(header):
        if not header:
            return 0
        try:
            return max(0, int(header))
        except ValueError:
            try:
                return max(0, parsedate_to_datetime(header).timestamp() - time())
            except (ValueError, TypeError, OverflowError, OSError, AttributeError):
                return 0

    async def get(self, api_key):
        async with self.lock:
            if api_key != self.key:
                self.key = api_key
                self.balance = self.checked_at = self.error = None
                self.next_check = self.failures = 0
            if not api_key:
                self.error = "not_configured"
            elif monotonic() >= self.next_check:
                # Reserve the interval before awaiting the network, including cancelled requests.
                self.next_check = monotonic() + self.REFRESH_SECONDS
                await self._refresh(api_key)
            return dict(balance=self.balance, checked_at=self.checked_at, error=self.error)

    async def _refresh(self, api_key):
        retry_after = 0
        try:
            async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
                response = await client.get(CREDIT_URL, headers={"Authorization": f"Bearer {api_key}"})
                response.raise_for_status()
                data = response.json()
                # Prefer the available balance, with a fallback for older wallet responses.
                raw = data.get("available_credit")
                credit = Decimal(str(raw if raw is not None else data["credit"]))
                if not credit.is_finite():
                    raise ValueError("Invalid credit balance")
            self.balance = str(credit)
            self.checked_at = int(time() * 1000)
            self.error = None
            self.failures = 0
            return
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            self.error = {401: "unauthorized", 403: "unauthorized", 429: "rate_limited"}.get(status, "unavailable")
            retry_after = self._retry_after(exc.response.headers.get("Retry-After"))
        except (httpx.RequestError, ValueError, KeyError, AttributeError, TypeError, InvalidOperation):
            self.error = "unavailable"
        self.failures += 1
        backoff = min(900, self.REFRESH_SECONDS * 2 ** min(self.failures - 1, 4))
        self.next_check = monotonic() + max(backoff, retry_after)


def tts_payload(text, reference_id, format="mp3", mp3_bitrate=128, latency="normal"):
    return {
        "text": text,
        "reference_id": reference_id,
        "chunk_length": 200,
        "normalize": True,
        "format": format,
        "mp3_bitrate": mp3_bitrate,
        "latency": latency,
    }


def tts(
    text: str,
    filename: str,
    api_key: str,
    reference_id: str = None,
    format: str = "mp3",
    mp3_bitrate: int = 128,
    latency: str = "normal",
    *,
    usage=None,
):
    """
    調用 Fish Audio TTS API，將文本轉換為語音並儲存為音檔。

    參數:
    - text (str): 要轉換的文本
    - filename (str): 儲存的音檔名稱（包含副檔名，如 "output.mp3"）
    - api_key (str): Fish Audio API 金鑰
    - reference_id (str, 選填): 參考 ID，例如 "7f92f8afb8ec43bf81429cc1c9199cb1"
    - format (str, 選填): 音訊格式，預設 "mp3"，可選 "wav", "pcm", "mp3", "opus"
    - mp3_bitrate (int, 選填): MP3 比特率，預設 128，可選 64, 128, 192
    - latency (str, 選填): 延遲模式，預設 "normal"，可選 "normal" 或 "balanced"
    """
    request_data = tts_payload(text, reference_id, format, mp3_bitrate, latency)

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    with httpx.Client() as client, open(filename, "wb") as f:
        response = client.post(
            TTS_URL,
            headers=headers,
            json=request_data,
            timeout=None,
        )

        if response.status_code == 200:
            if usage is not None:
                usage.tts(text, "暱稱語音合成")
            f.write(response.content)
            log.info(f"TTS 生成完成，已儲存至 {filename}")
        else:
            log.warning("Fish Audio 請求失敗 HTTP %s", response.status_code)
