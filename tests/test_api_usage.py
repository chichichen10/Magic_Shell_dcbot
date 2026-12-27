import io
import json
import tempfile
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx

from api_usage import ApiUsage, correct_legacy_cost_logs
from voice_interject import responder, transcriber


class ApiUsageTests(unittest.TestCase):
    def test_monthly_estimates_and_legacy_migration(self):
        db = {"token": [12, 1000]}
        with patch("api_usage.month_key", return_value="2026-12"):
            usage = ApiUsage(db)
            usage.chat("gpt-6-luna-2026-09-22", {
                "prompt_tokens": 1000, "completion_tokens": 100,
                "prompt_tokens_details": {"cached_tokens": 500},
            }, "文字聊天")
            audio = io.BytesIO()
            with wave.open(audio, "wb") as wav:
                wav.setparams((1, 2, 48000, 0, "NONE", ""))
                wav.writeframes(b"\0" * 96000)
            usage.stt("gpt-transcribe", audio.getvalue())
            usage.tts("你好a", "語音插嘴")
            rows = {row["api"]: row for row in usage.summary()["rows"]}
            self.assertAlmostEqual(rows["chat"]["cost"], 0.000105)
            self.assertAlmostEqual(rows["stt"]["cost"], 0.000075)
            self.assertAlmostEqual(rows["tts"]["cost"], 0.000105)
            self.assertIsNone(rows["legacy"]["cost"])
            self.assertEqual(rows["legacy"]["metrics"]["tokens"], 1000)
            self.assertAlmostEqual(usage.summary()["total"], 0.000285)
            self.assertEqual(usage.summary(), ApiUsage(db).summary())
        with patch("api_usage.month_key", return_value="2027-01"):
            self.assertEqual(usage.summary()["total"], 0)
            self.assertEqual(ApiUsage(db).summary()["total"], 0)
        with patch("api_usage.month_key", return_value="2027-12"):
            self.assertEqual(ApiUsage(db).summary()["total"], 0)

    def test_correct_already_migrated_legacy_cost(self):
        db = {"api_usage": json.dumps({"month": "2026-12", "rows": {
            "legacy": {"calls": None, "metrics": {"tokens": 1000}, "cost": 0.002, "unpriced": 0},
            "chat": {"calls": 1, "metrics": {"input_tokens": 1000, "output_tokens": 100},
                     "cost": 0.00015, "unpriced": 0},
        }})}
        with patch("api_usage.month_key", return_value="2026-12"):
            summary = ApiUsage(db).summary()
        self.assertAlmostEqual(summary["total"], 0.00015)
        self.assertIsNone(json.loads(db["api_usage"])["rows"]["legacy"]["cost"])

    def test_correct_old_log_costs_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            token = root / "token.log"
            token.write_bytes(b"Tokens used: 1000 = $0.02000\r\nFish Audio TTS USD $0.00009000\r\n")
            daily = root / "2026" / "12" / "2026-12-01.log"
            daily.parent.mkdir(parents=True)
            daily.write_bytes(b"2026-12-01 00:00:00   INFO   OPEN_AI_TOKEN: Tokens used: 1000 = $0.02000\n"
                              b"2026-12-01 00:00:01   INFO   bot: Tokens used: 1000 = $0.02000\n")
            correct_legacy_cost_logs(root)
            result = token.read_bytes(), daily.read_bytes()
            self.assertEqual(result[0], b"Tokens used: 1000 | USD cost unavailable (legacy total tokens only)\r\n"
                                        b"Fish Audio TTS USD $0.00009000\r\n")
            self.assertIn(b"OPEN_AI_TOKEN: Tokens used: 1000 | USD cost unavailable", result[1])
            self.assertIn(b"bot: Tokens used: 1000 = $0.02000", result[1])
            correct_legacy_cost_logs(root)
            self.assertEqual((token.read_bytes(), daily.read_bytes()), result)

    def test_concurrent_updates_and_unknown_model(self):
        db = {}
        usage = ApiUsage(db)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: usage.tts("你好", "暱稱語音合成"), range(20)))
        usage.chat("unknown", {"prompt_tokens": 50, "completion_tokens": 10}, "語音插嘴")
        summary = ApiUsage(db).summary()
        self.assertAlmostEqual(summary["total"], 0.0018)
        self.assertEqual(summary["unpriced"], 1)
        rows = {row["api"]: row for row in summary["rows"]}
        self.assertEqual(rows["tts"]["calls"], 20)
        self.assertEqual(rows["tts"]["metrics"]["utf8_bytes"], 120)


class ApiUsageIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_successful_voice_api_requests_record_cost(self):
        usage = ApiUsage({})
        client = Mock(post=AsyncMock())
        request = httpx.Request("POST", "https://example.org")
        audio = io.BytesIO()
        with wave.open(audio, "wb") as wav:
            wav.setparams((1, 2, 48000, 0, "NONE", ""))
            wav.writeframes(b"\0" * 96000)
        client.post.side_effect = [
            httpx.Response(200, request=request, json={"text": "你好"}),
            httpx.Response(200, request=request, json={
                "model": "gpt-6-luna", "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
                "choices": [{"message": {"content": json.dumps({"reply": "你好"})}}],
            }),
            httpx.Response(200, request=request, content=b"mp3"),
            httpx.Response(401, request=request),
        ]
        with self.assertLogs("api_usage", level="INFO"):
            text = await transcriber.request_text(client, transcriber.Clip(1, 0, audio.getvalue()),
                                                  "gpt-transcribe", usage=usage)
            self.assertEqual(text, "你好")
            reply = await responder.generate(client, "key", "gpt-6-luna", [], {}, usage=usage)
            self.assertEqual(await responder.synthesize(client, "key", "reference", reply, usage=usage), b"mp3")
            with self.assertRaises(responder.ReplyError):
                await responder.synthesize(client, "key", "reference", reply, usage=usage)
        summary = usage.summary()
        self.assertEqual([row["calls"] for row in summary["rows"]], [1, 1, 1])
        self.assertAlmostEqual(summary["total"], 0.000315)
