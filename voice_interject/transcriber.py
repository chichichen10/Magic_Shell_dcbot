"""Split 48 kHz Discord tracks locally, then transcribe only speech."""
import asyncio
import io
import logging
import wave
from dataclasses import dataclass
from functools import lru_cache

import httpx
import webrtcvad
from opencc import OpenCC

log = logging.getLogger(__name__)
RATE = 48000
FRAME = RATE // 50 * 2  # 20 ms mono, signed 16-bit
DEFAULT_MODEL = "gpt-transcribe"
PROMPT = "請用台灣繁體中文逐字轉錄遊戲語音，保留英文和遊戲術語。"


@dataclass(frozen=True)
class Clip:
    user_id: int
    start_ms: int
    wav: bytes


@dataclass(frozen=True)
class Utterance:
    user_id: int
    start_ms: int
    text: str


class TranscriptionError(Exception):
    """Safe to display in Discord. Never expose the API response or credentials."""


def speech_clips(uid, wav):
    with wave.open(io.BytesIO(wav)) as src:
        if src.getparams()[:3] != (2, 2, RATE):
            raise ValueError("Expected Discord stereo PCM")
        # Discord voice is normally duplicated on both channels.
        mono = memoryview(src.readframes(src.getnframes())).cast("h")[::2].tobytes()
    vad = webrtcvad.Vad(2)
    groups = []
    for i in range(len(mono) // FRAME):
        frame = mono[i * FRAME:(i + 1) * FRAME]
        if not vad.is_speech(frame, RATE) or frame == bytes(FRAME):
            continue
        # Keep short pauses within a phrase and preserve longer turn boundaries.
        if not groups or i - groups[-1][-1] > 30:
            groups.append([])
        groups[-1].append(i)

    clips = []
    for group in groups:
        if len(group) < 12:
            continue
        left = max(0, group[0] - 8)
        right = group[-1] + 1 + 10
        buf = io.BytesIO()
        with wave.open(buf, "wb") as dst:
            dst.setparams((1, 2, RATE, 0, "NONE", ""))
            dst.writeframes(mono[left * FRAME:right * FRAME])
        clips.append(Clip(uid, group[0] * 20, buf.getvalue()))
    return clips


@lru_cache(maxsize=1)
def converter():
    return OpenCC("s2tw")


async def request_text(client, clip, model, *, usage=None):
    try:
        response = await client.post(
            "https://api.openai.com/v1/audio/transcriptions",
            data={"model": model, "prompt": PROMPT},
            files={"file": ("speech.wav", clip.wav, "audio/wav")},
        )
        response.raise_for_status()
        if usage is not None:
            await asyncio.to_thread(usage.stt, model, clip.wav)
        text = response.json()["text"].strip()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        reason = {401: "請檢查 API 金鑰", 403: "請檢查專案權限", 404: "請檢查模型名稱",
                  429: "請檢查額度或稍後再試"}.get(status, "請檢查模型與服務狀態")
        raise TranscriptionError(f"OpenAI 轉錄失敗（HTTP {status}），{reason}。") from None
    except (httpx.RequestError, ValueError, KeyError, TypeError, AttributeError):
        raise TranscriptionError("無法取得 OpenAI 轉錄結果，請稍後再試。") from None
    if not any(c.isalnum() for c in text) or text == PROMPT:
        return ""
    return converter().convert(" ".join(text.split()))


async def transcribe(tracks, api_key, stopped, model=DEFAULT_MODEL, *, usage=None):
    clips = []
    for uid, (wav, _) in tracks.items():
        if stopped.is_set():
            return [], 0
        clips.extend(await asyncio.to_thread(speech_clips, uid, wav))
    clips.sort(key=lambda c: c.start_ms)
    if not clips:
        return [], 0
    limit = asyncio.Semaphore(3)
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {api_key}"},
                                 timeout=15, trust_env=False) as client:
        async def one(clip):
            async with limit:
                if stopped.is_set():
                    return None
                text = await request_text(client, clip, model, usage=usage)
                return Utterance(clip.user_id, clip.start_ms, text) if text else None

        results = await asyncio.gather(*(one(c) for c in clips), return_exceptions=True)
    if stopped.is_set():
        return [], 0
    errors = [r for r in results if isinstance(r, Exception)]
    lines = [r for r in results if isinstance(r, Utterance)]
    log.info("STT model=%s clips=%d lines=%d errors=%d", model, len(clips), len(lines), len(errors))
    if errors and not lines:
        raise errors[0]
    return lines, len(errors)
