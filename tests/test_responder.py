import asyncio
import json
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock, patch

from voice_interject import responder, listener
from voice_interject.activity import activity
from voice_interject.command import ListenCommand, Session
from voice_interject.transcriber import TranscriptionError, Utterance


class ReplyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.lines = [Utterance(42, 100, "我剛剛又輸了")]
        self.channel = Obj(guild=Obj(id=42, voice_client=None), members=[Obj(id=42, display_name="測試", bot=False)])
        self.vc = Mock(channel=self.channel, disconnect=AsyncMock(), _reader=None)
        self.channel.connect = AsyncMock(return_value=self.vc)
        self.vc.is_listening.return_value = False
        self.session = Session(self.channel, 3, {42}, reply=True)
        self.cmd = ListenCommand(api_key="openai", fish_key="fish")

    async def test_admin_log_matches_chat_body_and_tts(self):
        response = Mock()
        response.json.return_value = {"choices": [{"message": {"content": json.dumps(
            {"reply": "下次再來"})}}]}
        with patch("voice_interject.transcriber.transcribe", return_value=(self.lines, 0)), \
                patch.object(responder, "post", return_value=response) as post, \
                patch.object(responder, "synthesize", return_value=b"mp3"), \
                patch.object(responder, "decode", return_value=b"x" * 192000), \
                patch.object(responder, "play"):
            await self.cmd.transcript(self.session, {42: (b"wav", 1)}, self.vc)
        rows = [r for r in activity.read(42, None)["rows"] if r["voice"]][-5:]
        self.assertEqual([r["stage"] for r in rows], ["辨識", "Chat 輸入", "Chat 回覆", "TTS", "TTS"])
        self.assertIn(self.lines[0].text, rows[0]["text"])
        self.assertEqual(rows[1]["text"].split("\n", 1)[1], post.await_args.args[-1]["messages"][1]["content"])
        self.assertIn("下次再來", rows[-1]["text"])
        self.assertIn("1.00 秒", rows[-1]["text"])
        self.assertEqual(post.await_args.args[-1]["model"], "gpt-6-luna")

    async def test_interleaved_fragments_keep_distinct_speakers_with_same_name(self):
        lines = [Utterance(42, 900, "我沒大"), Utterance(43, 500, "直接開"),
                 Utterance(42, 100, "等我"), Utterance(44, 900, "外送")]
        response = Mock()
        response.json.return_value = {"choices": [{"message": {"content": json.dumps({"reply": "哈" * 95})}}]}
        with patch.object(responder, "post", return_value=response) as post:
            reply = await responder.generate(Mock(), "key", "model", lines, {42: "小明", 43: "小明"})
        messages = post.await_args.args[-1]["messages"]
        self.assertEqual(json.loads(messages[1]["content"]), [
            {"name": "小明", "fragments": [{"start_ms": 100, "text": "等我"}, {"start_ms": 900, "text": "我沒大"}]},
            {"name": "小明", "fragments": [{"start_ms": 500, "text": "直接開"}]},
            {"name": "玩家", "fragments": [{"start_ms": 900, "text": "外送"}]},
        ])
        self.assertEqual(len(reply), responder.MAX_CHARS)

    async def test_empty_capture_speaks_before_disconnect(self):
        self.channel.id = 123
        self.vc.is_listening.side_effect = [True, False]
        with patch.object(listener.voice_recv_dave, "listen"), \
                patch.object(listener.voice_recv_dave, "release_reader"), \
                patch("voice_interject.transcriber.transcribe") as stt, \
                patch.object(responder, "generate", return_value="欸，有人嗎？") as chat, \
                patch.object(responder, "synthesize", return_value=b"mp3") as synth, \
                patch.object(responder, "decode", return_value=b"pcm"), \
                patch.object(responder, "play") as play:
            result = await self.cmd.automatic_reply(self.channel, 1, listen_seconds=0.05)
        stt.assert_not_awaited()
        self.assertEqual(chat.await_args.args[3], [])
        self.assertEqual(synth.await_args.args[-1], "欸，有人嗎？")
        play.assert_awaited_once_with(self.vc, b"pcm")
        self.vc.disconnect.assert_awaited_once_with(force=True)
        self.assertIn("已回話", result)

    async def test_no_transcript_still_uses_icebreaker(self):
        for stt, chat, pool in [
            (([], 0), None, responder.ICEBREAKERS),
            (TranscriptionError("轉錄失敗"), asyncio.TimeoutError(), responder.ICEBREAKERS),
        ]:
            with self.subTest(stt=stt), \
                    patch("voice_interject.transcriber.transcribe", side_effect=[stt]), \
                    patch.object(responder, "generate", side_effect=[chat]), \
                    patch.object(responder, "synthesize", return_value=b"mp3") as synth, \
                    patch.object(responder, "decode", return_value=b"pcm"), \
                    patch.object(responder, "play") as play:
                await self.cmd.transcript(self.session, {42: (b"wav", 1)}, self.vc)
                self.assertIn(synth.await_args.args[-1], pool)
                play.assert_awaited_once()

    async def test_fragments_without_a_reply_skip_tts(self):
        lines = [Utterance(42, 100, "欸那個")]
        response = Mock()
        response.json.return_value = {"choices": [{"message": {"content": '{"reply":""}'}}]}
        for result in [response, responder.ReplyError("Chat 失敗")]:
            with self.subTest(result=result), \
                    patch("voice_interject.transcriber.transcribe", return_value=(lines, 1)), \
                    patch.object(responder, "post", side_effect=[result]), \
                    patch.object(responder, "synthesize") as synth:
                status = await self.cmd.transcript(self.session, {42: (b"wav", 1)}, self.vc)
                self.assertIn("略過插話", status)
                synth.assert_not_awaited()
                self.vc.play.assert_not_called()

    async def test_cancelled_capture_never_falls_back(self):
        self.session.stop()
        with patch.object(responder, "respond") as respond:
            await self.cmd.transcript(self.session, {}, self.vc)
        respond.assert_not_awaited()

    async def test_reply_limit_and_invalid_output(self):
        client = Mock(post=AsyncMock())
        response = Mock()
        client.post.return_value = response
        data = {"reply": "嘿" * 80}
        response.json.return_value = {"choices": [{"message": {"content": json.dumps(data)}}]}
        reply = await responder.generate(client, "key", "model", self.lines, {42: "小明"})
        self.assertEqual(len(reply), 70)
        response.json.return_value = {}
        with self.assertRaises(responder.ReplyError):
            await responder.generate(client, "key", "model", self.lines, {})

    async def test_reader_released_before_playback_then_disconnect(self):
        events = []

        async def listen(vc, sink):
            vc.is_listening.return_value = True
            sink.write(self.channel.members[0], Obj(pcm=b"x" * listener.FRAME_SIZE))

        async def release(vc):
            vc.is_listening.return_value = False
            events.append("release")

        def play(source, *, after):
            self.assertEqual(len(source.read()), 3840)
            events.append("play")
            after(None)

        async def callback(vc, tracks):
            self.assertIs(vc, self.vc)
            result = await self.cmd.transcript(self.session, tracks, vc)
            self.assertIn("已回話", result)
            vc.disconnect.assert_not_called()
            events.append("done")

        self.vc.play.side_effect = play
        with patch.object(listener, "SECONDS", 0.05), \
                patch.object(listener.voice_recv_dave, "listen", listen), \
                patch.object(listener.voice_recv_dave, "release_reader", release), \
                patch("voice_interject.transcriber.transcribe", return_value=(self.lines, 0)), \
                patch.object(responder, "generate", return_value="再練練吧"), \
                patch.object(responder, "synthesize", return_value=b"mp3") as synth, \
                patch.object(responder, "decode", return_value=b"x" * 3840):
            await listener.capture(self.channel, {42}, asyncio.Event(), on_captured=callback)
        self.assertEqual(events, ["release", "play", "done"])
        self.assertEqual(synth.await_args.args[-1], "再練練吧")
        self.vc.disconnect.assert_awaited_once_with(force=True)

    async def test_stop_during_playback(self):
        started = asyncio.Event()
        self.vc.play.side_effect = lambda *a, **kw: started.set()
        task = asyncio.create_task(responder.play(self.vc, b"x" * 3840))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.vc.stop_playing.assert_called_once()

    async def test_tts_failure_is_safe(self):
        with patch("voice_interject.transcriber.transcribe", return_value=(self.lines, 0)), \
                patch.object(responder, "generate", return_value="試試"), \
                patch.object(responder, "synthesize", side_effect=responder.ReplyError("Fish Audio 失敗")):
            result = await self.cmd.transcript(self.session, {42: (b"wav", 1)}, self.vc)
        self.assertEqual(result, "Fish Audio 失敗")
        error = activity.read(42, None)["rows"][-1]
        self.assertEqual((error["stage"], error["level"]), ("TTS", "ERROR"))
        self.vc.play.assert_not_called()
