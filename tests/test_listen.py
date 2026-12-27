import asyncio
import io
import unittest
import wave
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock, patch

import discord

from voice_interject import listener
from voice_interject.command import ListenCommand
from voice_interject.connection import DaveState, DaveWebSocket


class TransitionTests(unittest.IsolatedAsyncioTestCase):
    async def test_immediate_and_deferred_keys(self):
        state = Obj(dave_session=Mock(), dave_protocol_version=1, dave_pending_transitions={})
        ws = object.__new__(DaveWebSocket)
        ws._connection = state
        ws.send_transition_ready = AsyncMock()
        await ws.received_binary_message(b"\x00\x01\x1e\x00\x00welcome")
        state.dave_session.process_welcome.assert_called_once_with(b"welcome")
        state.dave_session.prepare_transition.assert_called_once_with(0, 1)
        ws.send_transition_ready.assert_not_called()
        await ws.received_binary_message(b"\x00\x02\x1d\x00\x07commit")
        state.dave_session.process_commit.assert_called_once_with(b"commit")
        state.dave_session.prepare_transition.assert_called_with(7, 1)
        ws.send_transition_ready.assert_awaited_once_with(7)
        state.dave_session.execute_transition.assert_not_called()
        conn = object.__new__(DaveState)
        conn.__dict__.update(vars(state), dave_downgraded=False)
        await conn._execute_transition(7)
        state.dave_session.execute_transition.assert_called_once_with(7)


class AudioTests(unittest.TestCase):
    def test_long_capture_keeps_late_speech_and_stops_at_limit(self):
        with patch.object(listener.time, "monotonic", return_value=100) as now:
            sink = listener.SpeakerSink({1}, seconds=60)
            data = Obj(pcm=b"x" * listener.FRAME_SIZE)
            now.return_value = 159
            sink.write(Obj(id=1, bot=False), data)
            now.return_value = 160
            sink.write(Obj(id=1, bot=False), data)
            audio, duration = sink.finish()[1]
        self.assertEqual(duration, 0.02)
        with wave.open(io.BytesIO(audio)) as wav:
            self.assertEqual(wav.getnframes(), 60 * 48000)
            wav.setpos(59 * 48000)
            self.assertEqual(wav.readframes(960), data.pcm)

    def test_simultaneous_speakers_and_gap(self):
        a, b = Obj(id=1, bot=False), Obj(id=2, bot=False)
        pcm = b"\x10\x00" * (listener.FRAME_SIZE // 2)
        with patch.object(listener.time, "monotonic", return_value=100) as now:
            sink = listener.SpeakerSink({1, 2})
            sink.write(a, Obj(pcm=pcm))
            sink.write(b, Obj(pcm=pcm[::-1]))
            now.return_value = 101
            sink.write(a, Obj(pcm=pcm))
            now.return_value = 108
            sink.write(b, Obj(pcm=pcm))
            tracks = sink.finish()
        self.assertEqual(tracks[1][1], 0.04)
        self.assertEqual(tracks[2][1], 0.02)
        for uid, expected in [(1, pcm), (2, pcm[::-1])]:
            with wave.open(io.BytesIO(tracks[uid][0])) as wav:
                self.assertEqual(wav.getparams()[:4], (2, 2, 48000, 384000))
                self.assertEqual(wav.readframes(960), expected)
                self.assertEqual(wav.readframes(960), listener.SILENCE)
                wav.setpos(48000)
                self.assertEqual(wav.readframes(960), pcm if uid == 1 else listener.SILENCE)

    def test_excluded_sources_and_late_packets(self):
        sink = listener.SpeakerSink({1})
        data = Obj(pcm=b"x" * listener.FRAME_SIZE)
        for user in [None, Obj(id=1, bot=True), Obj(id=2, bot=False)]:
            sink.write(user, data)
        speaker = Obj(id=1, bot=False)
        sink.write(speaker, Obj(pcm=listener.SILENCE))
        sink.cleanup()
        sink.write(speaker, data)
        self.assertEqual(sink.finish(), {})


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def test_speaker_leaves_between_windows(self):
        vc = Obj(_reader=None, _id_to_ssrc={7: 33}, _ssrc_to_id={33: 7})
        listener.ReceiveClient._remove_ssrc(vc, user_id=7)
        self.assertEqual((vc._id_to_ssrc, vc._ssrc_to_id), ({}, {}))

    async def test_resident_releases_reader_without_disconnecting(self):
        vc = Mock(channel=self.channel, _reader=None, disconnect=AsyncMock())
        with patch.object(listener.voice_recv_dave, "listen") as start, \
                patch.object(listener.voice_recv_dave, "release_reader") as release:
            for _ in range(2):
                await listener.capture(self.channel, {1}, asyncio.Event(), seconds=0, resident=vc)
            self.assertEqual(start.await_count, 2)
            self.assertEqual(release.await_count, 2)
            vc.disconnect.assert_not_awaited()

    async def test_waits_for_dave_before_recording(self):
        state = Obj(can_encrypt=False)
        waiting = asyncio.create_task(listener.wait_for_dave(Obj(_connection=state), asyncio.Event()))
        await asyncio.sleep(0)
        self.assertFalse(waiting.done())
        state.can_encrypt = True
        await asyncio.wait_for(waiting, 1)

    def setUp(self):
        self.command = ListenCommand()
        self.guild = Obj(id=42, voice_client=None, me=Obj(bot=True), afk_channel=None)
        self.guild.me.guild = self.guild
        self.channel = Mock(spec=discord.VoiceChannel, guild=self.guild)
        self.channel.permissions_for.return_value.connect = True
        self.people = [Obj(id=i, bot=False, guild=self.guild, voice=Obj(channel=self.channel))
                       for i in (1, 2)]
        self.channel.members = self.people + [self.guild.me]
        self.text = Obj(id=10, send=AsyncMock())

    async def send(self, cmd, index=0):
        await self.command.handle(Obj(content=cmd, author=self.people[index],
                                      guild=self.guild, channel=self.text))

    async def start(self):
        task = asyncio.create_task(self.send("!listen"))
        await asyncio.sleep(0)
        await self.send("!listen yes")
        self.assertFalse(self.command.sessions[42].ready.is_set())
        return task

    async def test_timeout_then_reconnect(self):
        vc = Mock()
        self.channel.connect = AsyncMock(side_effect=[asyncio.TimeoutError, vc])
        with patch.object(listener, "RETRY_DELAY", 0):
            self.assertIs(await listener.join_voice(self.channel, asyncio.Event()), vc)
        self.assertEqual(self.channel.connect.await_count, 2)

    async def test_join_timeout_releases_automatic_session(self):
        command = ListenCommand(api_key="test", fish_key="test")
        self.channel.connect = AsyncMock(side_effect=asyncio.TimeoutError)
        with patch.object(listener, "RETRY_DELAY", 0), patch.object(command, "transcript") as transcript:
            result = await command.automatic_reply(self.channel, 1)
        self.assertIn("兩次逾時", result)
        self.assertEqual(self.channel.connect.await_count, 2)
        self.assertFalse(command.sessions)
        transcript.assert_not_called()

    async def test_stop_during_retry_delay(self):
        stopped = asyncio.Event()
        self.channel.connect = AsyncMock(side_effect=asyncio.TimeoutError)
        asyncio.get_running_loop().call_soon(stopped.set)
        self.assertIsNone(await listener.join_voice(self.channel, stopped))
        self.channel.connect.assert_awaited_once()

    async def test_skip_duplicate_disconnect_after_cleanup(self):
        old = Obj(guild=self.guild)
        with patch.object(discord.VoiceClient, "disconnect") as disconnect:
            await listener.ReceiveClient.disconnect(old, force=True)
            disconnect.assert_not_called()

    async def test_stop_before_consent(self):
        task = await self.start()
        await self.send("!listen stop", 1)
        await asyncio.wait_for(task, 1)
        self.channel.connect.assert_not_called()
        self.assertFalse(self.command.sessions)

    async def test_stt_requires_consent_and_does_not_save(self):
        from voice_interject.transcriber import Utterance
        save = Mock()
        self.command = ListenCommand(save, api_key="test")
        tracks = {1: (b"wav", 1.0)}
        with patch.object(listener, "capture", return_value=tracks) as capture, \
                patch("voice_interject.transcriber.transcribe",
                      return_value=([Utterance(1, 240, "打 Baron")], 0)) as transcribe:
            task = asyncio.create_task(self.send("!listen stt"))
            await asyncio.sleep(0)
            self.assertIn("OpenAI", self.text.send.await_args.args[0])
            await self.send("!listen yes")
            capture.assert_not_awaited()
            transcribe.assert_not_awaited()
            await self.send("!listen yes", 1)
            await asyncio.wait_for(task, 1)
        transcribe.assert_awaited_once()
        save.assert_not_called()
        self.assertFalse(tracks)
        self.assertIn("0.24s` <@1>　打 Baron", self.text.send.await_args.args[0])

    async def test_stop_during_transcription(self):
        self.command = ListenCommand(api_key="test")
        started = asyncio.Event()

        async def delayed(*args, **kwargs):
            started.set()
            await asyncio.sleep(60)

        with patch.object(listener, "capture", return_value={1: (b"wav", 1.0)}), \
                patch("voice_interject.transcriber.transcribe", delayed):
            task = asyncio.create_task(self.send("!listen stt"))
            await asyncio.sleep(0)
            await self.send("!listen yes")
            await self.send("!listen yes", 1)
            await asyncio.wait_for(started.wait(), 1)
            self.assertFalse(self.command.busy(self.guild))
            await self.send("!listen stop")
            await asyncio.wait_for(task, 1)
        self.assertIn("轉錄已取消", self.text.send.await_args.args[0])

    async def test_busy_does_not_disconnect_player(self):
        self.guild.voice_client = Mock()
        await self.send("!listen")
        self.channel.connect.assert_not_called()
        self.guild.voice_client.disconnect.assert_not_called()

    async def test_normal_disconnect_reports_result(self):
        async def capture(channel, speakers, stopped, *, ready):
            await ready()
            self.assertEqual(speakers, {1, 2})
            await self.command.voice_changed(self.guild.me, Obj(channel=channel), Obj(channel=None))
            return {1: (b"wav", 0.16)}

        with patch.object(listener, "capture", capture):
            task = await self.start()
            await self.send("!listen yes", 1)
            await asyncio.wait_for(task, 1)
        self.assertIn("0.16", self.text.send.await_args.args[0])

    async def test_membership_change_releases_connection(self):
        started = asyncio.Event()
        vc = Mock(channel=self.channel, disconnect=AsyncMock())
        self.channel.connect = AsyncMock(return_value=vc)

        async def listen(client, sink):
            started.set()

        with patch.object(listener.voice_recv_dave, "listen", listen), \
                patch.object(listener.voice_recv_dave, "release_reader") as release:
            task = await self.start()
            await self.send("!listen yes", 1)
            await asyncio.wait_for(started.wait(), 1)
            await asyncio.wait_for(self.command.voice_changed(
                self.people[1], Obj(channel=self.channel), Obj(channel=None)), 1)
            await task
            release.assert_awaited_once_with(vc)
        vc.disconnect.assert_awaited_once_with(force=True)
        self.assertFalse(self.command.sessions)

    async def test_reader_error_disconnects(self):
        vc = Mock(channel=self.channel, disconnect=AsyncMock(), _reader=None)
        self.channel.connect = AsyncMock(return_value=vc)
        with patch.object(listener.voice_recv_dave, "listen", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                await listener.capture(self.channel, {1}, asyncio.Event())
        vc.disconnect.assert_awaited_once_with(force=True)

    async def test_timed_capture_with_opus_round_trip(self):
        vc = Mock(channel=self.channel, disconnect=AsyncMock(), _reader=None)
        self.channel.connect = AsyncMock(return_value=vc)

        async def listen(client, sink):
            pcm = b"\x00\x10" * (listener.FRAME_SIZE // 2)
            packet = discord.opus.Encoder().encode(pcm, 960)
            sink.write(self.people[0], Obj(pcm=discord.opus.Decoder().decode(packet)))

        with patch.object(listener.voice_recv_dave, "listen", listen), \
                patch.object(listener, "SECONDS", 0.1):
            tracks = await listener.capture(self.channel, {1, 2}, asyncio.Event())
        self.assertEqual(tracks[1][1], 0.02)
        vc.disconnect.assert_awaited_once_with(force=True)
