import asyncio
import io
import unittest
import wave
from unittest.mock import AsyncMock, Mock, patch

import httpx

from voice_interject import transcriber as stt


def track(*ranges):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setparams((2, 2, 48000, 0, "NONE", ""))
        for i in range(400):
            sample = b"\x10\x01" if any(a <= i < b for a, b in ranges) else b"\0\0"
            f.writeframesraw(sample * 1920)
    return buf.getvalue(), 8


class TranscriptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_silence_makes_no_request(self):
        with patch.object(stt, "request_text") as request:
            result = await stt.transcribe({1: track()}, "test", asyncio.Event())
        self.assertEqual(result, ([], 0))
        request.assert_not_awaited()

    def test_clipping_multiple_turns(self):
        with patch.object(stt.webrtcvad.Vad, "is_speech", return_value=True):
            clips = stt.speech_clips(2, track((5, 10), (50, 100), (180, 200))[0])
        self.assertEqual([c.start_ms for c in clips], [1000, 3600])
        with wave.open(io.BytesIO(clips[0].wav)) as w:
            self.assertEqual(w.getparams()[:4], (1, 2, 48000, 68 * 960))

    async def test_parallel_speakers_sorted_by_start_not_completion(self):
        active = 0
        peak = 0

        async def request(client, clip, model, *, usage=None):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01 if clip.user_id == 2 else 0)
            active -= 1
            return "hello"

        tracks = {1: track((60, 100), (180, 200)), 2: track((25, 80), (240, 270))}
        with patch.object(stt.webrtcvad.Vad, "is_speech", return_value=True), \
                patch.object(stt, "request_text", request):
            lines, failed = await stt.transcribe(tracks, "test", asyncio.Event())
        self.assertEqual(peak, 3)
        self.assertEqual(failed, 0)
        self.assertEqual([(r.user_id, r.start_ms) for r in lines],
                         [(2, 500), (1, 1200), (1, 3600), (2, 4800)])

    async def test_traditional_chinese_and_english(self):
        client = Mock(post=AsyncMock())
        client.post.return_value = httpx.Response(
            200, request=httpx.Request("POST", "https://example.org"),
            json={"text": "队友在打 Baron。"})
        result = await stt.request_text(client, stt.Clip(3, 0, b"wav"), "test")
        self.assertEqual(result, "隊友在打 Baron。")

    async def test_api_error_does_not_leak_body(self):
        client = Mock(post=AsyncMock())
        client.post.return_value = httpx.Response(
            401, request=httpx.Request("POST", "https://example.org"), text="SECRET")
        with self.assertRaises(stt.TranscriptionError) as caught:
            await stt.request_text(client, stt.Clip(1, 0, b"wav"), "test")
        self.assertNotIn("SECRET", str(caught.exception))

    async def test_cancel_before_upload(self):
        stop = asyncio.Event()
        stop.set()
        with patch.object(stt, "request_text") as request:
            await stt.transcribe({1: track((0, 400))}, "test", stop)
        request.assert_not_awaited()
