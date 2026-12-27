from dataclasses import dataclass
import asyncio
import logging
import os

import discord
import youtube_dl

from voice_interject.connection import PlaybackClient, playback_connection

log = logging.getLogger("bot.audio")
# Start sending packets before the first syllable while Discord announces
# the new speaker and the other clients start receiving the audio stream.
GREETING_OPTIONS = "-af adelay=700:all=1"

FFMPEG_OPTIONS = {
    "before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    "options": "-vn",
}
YDL_OPTIONS = {"format": "bestaudio"}


@dataclass
class QueuedAudio:
    filename: str
    voice_channel: discord.VoiceChannel


class AudioPlayer:
    def __init__(self):
        self._queue: list[QueuedAudio] = []
        self.is_playing = False
        self.is_paused = False

    def busy(self) -> bool:
        return self.is_playing or bool(self._queue)

    def add(self, filename, voice_channel) -> None:
        vc = getattr(getattr(voice_channel, "guild", None), "voice_client", None)
        if getattr(vc, "resident_id", None) and vc.channel != voice_channel:
            return
        self._queue.append(QueuedAudio(str(filename), voice_channel))

    def clear(self) -> None:
        self._queue.clear()

    async def play(self) -> None:
        if self.is_playing or not self._queue:
            return

        opus_path = os.getenv("OPUS_PATH")
        if opus_path and not discord.opus.is_loaded():
            discord.opus.load_opus(os.path.join(opus_path, "libopus.so"))

        # Reserve the queue across both connect and disconnect awaits.
        self.is_playing = True
        try:
            while self._queue:
                channel = self._queue[0].voice_channel
                try:
                    await self._play_channel(channel)
                except Exception:
                    log.exception("Greeting failed in channel %s", channel.id)
                    while self._queue and self._queue[0].voice_channel == channel:
                        self._queue.pop(0)
        finally:
            self.is_playing = False

    async def _play_channel(self, channel):
        async with playback_connection(channel) as voice_client:
            while self._queue and self._queue[0].voice_channel == channel:
                await voice_client.wait_for_playback(channel)
                if not self._queue or self._queue[0].voice_channel != channel:
                    break
                audio = self._queue.pop(0)
                try:
                    await self._play_clip(voice_client, audio.filename)
                except Exception:
                    log.exception("Greeting clip failed in channel %s", channel.id)
                # Allow the final packets to drain before leaving or speaking again.
                await asyncio.sleep(0.4)

    @staticmethod
    async def _play_clip(voice_client, filename):
        loop = asyncio.get_running_loop()
        finished = loop.create_future()

        def complete(error):
            if not finished.done():
                finished.set_result(error)

        source = discord.FFmpegPCMAudio(filename, options=GREETING_OPTIONS)
        try:
            voice_client.play(source, after=lambda error: loop.call_soon_threadsafe(complete, error))
        except Exception:
            source.cleanup()
            raise
        error = await finished
        if error:
            raise error

    async def play_music(self, url, voice_channel) -> None:
        try:
            voice_client = await voice_channel.connect(cls=PlaybackClient)
        except discord.ClientException:
            return

        try:
            with youtube_dl.YoutubeDL(YDL_OPTIONS) as downloader:
                info = await asyncio.to_thread(
                    downloader.extract_info, url, download=False
                )
                source_url = info["formats"][0]["url"]
                source = await discord.FFmpegOpusAudio.from_probe(
                    source_url, **FFMPEG_OPTIONS
                )
                voice_client.play(source)
                await asyncio.sleep(1)
                while voice_client.is_playing() or self.is_paused:
                    await asyncio.sleep(0.1)
                await asyncio.sleep(1)
        except Exception as error:
            print(error)
        finally:
            await voice_client.disconnect()
            if self._queue:
                await self.play()

    @staticmethod
    def _find_voice_client(client, voice_channel):
        return next(
            (item for item in client.voice_clients if item.channel == voice_channel),
            None,
        )

    async def pause(self, client, voice_channel) -> None:
        voice_client = self._find_voice_client(client, voice_channel)
        if voice_client is None:
            return
        self.is_paused = True
        voice_client.pause()

    async def resume(self, client, voice_channel) -> None:
        voice_client = self._find_voice_client(client, voice_channel)
        if voice_client is None:
            return
        self.is_paused = False
        voice_client.resume()

    async def stop(self, client, voice_channel) -> None:
        voice_client = self._find_voice_client(client, voice_channel)
        if voice_client is not None:
            voice_client.stop()


DC_player = AudioPlayer
