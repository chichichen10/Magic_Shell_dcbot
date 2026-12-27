import asyncio
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock, patch

import discord

from services.audio import AudioPlayer, GREETING_OPTIONS
from voice_interject.connection import PlaybackClient


class GreetingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.channel = Obj(id=1, connect=AsyncMock())
        self.state = Obj(dave_protocol_version=1, can_encrypt=False)
        self.vc = Obj(channel=self.channel, _connection=self.state, is_connected=Mock(return_value=True),
                      play=Mock(), disconnect=AsyncMock())
        self.vc.wait_for_playback = lambda channel: PlaybackClient.wait_for_playback(self.vc, channel)
        self.channel.connect.return_value = self.vc
        self.player = AudioPlayer()

    async def test_wait_for_keys_and_finish_each_clip_in_order(self):
        started = asyncio.Event()
        callbacks = []

        async def connect(**kwargs):
            started.set()
            await asyncio.sleep(0)
            return self.vc

        self.channel.connect.side_effect = connect
        self.vc.play.side_effect = lambda source, after: callbacks.append(after)
        self.player.add("welcome.mp3", self.channel)
        with patch("services.audio.discord.FFmpegPCMAudio") as source:
            task = asyncio.create_task(self.player.play())
            await asyncio.wait_for(started.wait(), 1)
            self.player.add("bye.mp3", self.channel)
            await self.player.play()
            await asyncio.sleep(0.06)
            self.channel.connect.assert_awaited_once()
            source.assert_not_called()
            self.state.can_encrypt = True
            for i, name in enumerate(["welcome.mp3", "bye.mp3"]):
                for _ in range(100):
                    if len(callbacks) > i:
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(len(callbacks), i + 1)
                source.assert_called_with(name, options=GREETING_OPTIONS)
                self.vc.disconnect.assert_not_awaited()
                callbacks[i](None)
            await asyncio.wait_for(task, 2)
        self.vc.disconnect.assert_awaited_once()
        self.assertFalse(self.player.busy())

    async def test_no_dave_negotiated_does_not_wait_for_keys(self):
        self.state.dave_protocol_version = 0
        await asyncio.wait_for(self.vc.wait_for_playback(self.channel), 0.5)

    async def test_disconnect_before_keys_never_starts_audio(self):
        self.vc.is_connected.return_value = False
        with self.assertRaises(discord.ClientException):
            await self.vc.wait_for_playback(self.channel)
        self.vc.play.assert_not_called()

    async def test_failed_handshake_releases_queue_and_connection(self):
        self.vc.wait_for_playback = AsyncMock(side_effect=asyncio.TimeoutError)
        self.player.add("welcome.mp3", self.channel)
        self.player.add("followup.mp3", self.channel)
        with self.assertLogs("bot.audio", level="ERROR"):
            await self.player.play()
        self.vc.play.assert_not_called()
        self.vc.disconnect.assert_awaited_once()
        self.assertFalse(self.player.busy())
