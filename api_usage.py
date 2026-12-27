"""Monthly bot-wide API usage and estimated USD charges."""
import datetime
import io
import json
import logging
import re
import threading
import wave
from pathlib import Path


log = logging.getLogger("api_usage")
TAIPEI = datetime.timezone(datetime.timedelta(hours=8))
LABELS = {
    "chat": "OpenAI Chat",
    "stt": "OpenAI STT",
    "tts": "Fish Audio TTS",
    "legacy": "OpenAI Chat（舊紀錄）",
}
# Standard API pricing, USD. https://developers.openai.com/api/docs/models/gpt-6-luna
CHAT_RATES = {"gpt-6-luna": (0.10, 0.01, 0.50)}  # per million input, cached input, output tokens
# https://developers.openai.com/api/docs/pricing?tab=suite (USD per audio minute)
STT_RATES = {"gpt-transcribe": 0.0045, "whisper-1": 0.006,
             "gpt-4o-transcribe": 0.006, "gpt-4o-mini-transcribe": 0.003}
# https://fish.audio/app/developers/ (default model s3-pro)
FISH_RATE = 15  # per million UTF-8 bytes
LEGACY_LOG_COST = re.compile(
    rb"(?m)^((?:\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}[ \t]+INFO[ \t]+OPEN_AI_TOKEN:[ \t]+)?"
    rb"Tokens used: \d+) = \$\d+(?:\.\d+)?(?=\r?$)"
)


def correct_legacy_cost_logs(root: Path):
    """Remove invalid flat-rate amounts, preserving usage and other log entries."""
    for path in [root / "token.log", *root.glob("[0-9][0-9][0-9][0-9]/[0-9][0-9]/*.log")]:
        if not path.is_file():
            continue
        try:
            content = path.read_bytes()
            corrected = LEGACY_LOG_COST.sub(
                rb"\1 | USD cost unavailable (legacy total tokens only)", content
            )
            if corrected != content:
                temp = path.with_suffix(".log.cost-fix.tmp")
                temp.write_bytes(corrected)
                temp.replace(path)
        except OSError:
            log.warning("無法修正舊費用日誌 %s", path, exc_info=True)


def month_key():
    return datetime.datetime.now(TAIPEI).strftime("%Y-%m")


class ApiUsage:
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self._cached = None

    def _state(self):
        month = month_key()
        if self._cached is not None:
            if self._cached["month"] != month:
                self._cached = {"month": month, "rows": {}}
            return self._cached
        raw = self.store.get("api_usage")
        state = json.loads(raw) if raw else {"month": month, "rows": {}}
        if state["month"] != month:
            state = {"month": month, "rows": {}}
        if not raw:
            legacy = self.store.get("token")
            if legacy and legacy[0] == int(month[-2:]) and legacy[1]:
                tokens = int(legacy[1])
                state["rows"]["legacy"] = dict(calls=None, metrics={"tokens": tokens},
                                                cost=None, unpriced=0)
        # Correct data persisted by the previous flat-rate migration too.
        legacy_row = state["rows"].get("legacy")
        corrected = legacy_row is not None and legacy_row["cost"] is not None
        if corrected:
            legacy_row["cost"] = None
        if not raw or corrected:
            self.store["api_usage"] = json.dumps(state)
        self._cached = state
        return state

    def summary(self):
        with self.lock:
            state = self._state()
            rows = []
            for api, label in LABELS.items():
                row = state["rows"].get(api)
                if api == "legacy" and row is None:
                    continue
                row = row or dict(calls=0, metrics={}, cost=0, unpriced=0)
                rows.append(dict(api=api, label=label, calls=row["calls"], metrics=dict(row["metrics"]),
                                 cost=row["cost"], unpriced=row["unpriced"]))
        return dict(month=state["month"], rows=rows, total=sum(r["cost"] for r in rows if r["cost"] is not None),
                    unpriced=sum(r["unpriced"] for r in rows))

    def _record(self, api, model, source, metrics, cost):
        detail = " · ".join(f"{name}={value}" for name, value in metrics.items())
        log.info("%s · %s · %s · %s · %s", LABELS[api], model, source, detail or "用量未知",
                 f"USD ${cost:.8f}" if cost is not None else "費用未知", extra={"api_category": api})
        try:
            with self.lock:
                state = self._state()
                row = state["rows"].setdefault(api, dict(calls=0, metrics={}, cost=0, unpriced=0))
                row["calls"] += 1
                for name, value in metrics.items():
                    row["metrics"][name] = row["metrics"].get(name, 0) + value
                if cost is None:
                    row["unpriced"] += 1
                else:
                    row["cost"] += cost
                self.store["api_usage"] = json.dumps(state)
        except Exception:
            log.exception("API 費用儲存失敗", extra={"api_category": api})

    def chat(self, model, usage, source):
        usage = usage if isinstance(usage, dict) else {}
        metrics = {}
        cost = None
        if type(usage.get("prompt_tokens")) is int and type(usage.get("completion_tokens")) is int:
            prompt = usage["prompt_tokens"]
            output = usage["completion_tokens"]
            cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
            metrics = {"input_tokens": prompt, "cached_tokens": cached, "output_tokens": output}
            rates = next((rates for name, rates in CHAT_RATES.items()
                          if model == name or model.startswith(name + "-")), None)
            if rates is not None:
                input_rate, cached_rate, output_rate = rates
                if prompt > 272_000:
                    input_rate *= 2
                    cached_rate *= 2
                    output_rate *= 1.5
                cost = ((prompt - cached) * input_rate + cached * cached_rate + output * output_rate) / 1_000_000
        elif type(usage.get("total_tokens")) is int:
            metrics = {"tokens": usage["total_tokens"]}
        self._record("chat", model, source, metrics, cost)

    def stt(self, model, wav):
        with wave.open(io.BytesIO(wav)) as file:
            seconds = file.getnframes() / file.getframerate()
        rate = next((rate for name, rate in STT_RATES.items()
                     if model == name or model.startswith(name + "-")), None)
        self._record("stt", model, "語音轉錄", {"audio_seconds": seconds},
                     seconds / 60 * rate if rate is not None else None)

    def tts(self, text, source):
        size = len(text.encode("utf-8"))
        self._record("tts", "s3-pro", source, {"utf8_bytes": size}, size * FISH_RATE / 1_000_000)
