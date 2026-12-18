import asyncio
import json
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock, patch

from voice_interject import responder, listener
from voice_interject.command import ListenCommand, Session
from voice_interject.transcriber import Utterance


class ReplyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.lines = [Utterance(42, 100, "我剛剛又輸了")]
        self.channel = Obj(guild=Obj(voice_client=None), members=[Obj(id=42, display_name="測試", bot=False)])
        self.vc = Mock(channel=self.channel, disconnect=AsyncMock(), _reader=None)
        self.channel.connect = AsyncMock(return_value=self.vc)
        self.vc.is_listening.return_value = False
        self.session = Session(self.channel, 3, {42}, reply=True)
        self.cmd = ListenCommand(api_key="openai", fish_key="fish")

    async def test_silence_skips_tts(self):
        with patch("voice_interject.transcriber.transcribe", return_value=(self.lines, 0)), \
                patch.object(responder, "generate", return_value=None), \
                patch.object(responder, "synthesize") as synth:
            result = await self.cmd.transcript(self.session, {42: (b"wav", 1)}, self.vc)
        self.assertIn("沉默", result)
        synth.assert_not_called()
        self.vc.play.assert_not_called()

    async def test_reply_limit_and_invalid_output(self):
        client = Mock(post=AsyncMock())
        response = Mock()
        client.post.return_value = response
        data = {"should_reply": True, "reply": "嘿" * 40}
        response.json.return_value = {"choices": [{"message": {"content": json.dumps(data)}}]}
        reply = await responder.generate(client, "key", "model", self.lines, {42: "小明"})
        self.assertEqual(len(reply), 25)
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
        self.vc.play.assert_not_called()
