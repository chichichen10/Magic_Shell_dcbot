import asyncio
import io
import logging
import os
import threading
import time
import wave

import discord
import voice_recv_dave
from discord.ext import voice_recv
from discord.ext.voice_recv.gateway import hook

from .activity import activity
from .connection import DaveState, PlaybackClient

RETRY_DELAY = 2


class ReceiveClient(voice_recv.VoiceRecvClient):
    wait_for_playback = PlaybackClient.wait_for_playback

    def _remove_ssrc(self, *, user_id):
        # voice_recv assumes a reader exists even when a speaker leaves during idle.
        if self._reader:
            return super()._remove_ssrc(user_id=user_id)
        ssrc = self._id_to_ssrc.pop(user_id, None)
        if ssrc is not None:
            self._ssrc_to_id.pop(ssrc, None)

    def create_connection_state(self):
        return DaveState(self, hook=hook)

    async def disconnect(self, *, force=False):
        # discord.py 2.7 removes the client on handshake timeout, then
        # VoiceChannel.connect calls disconnect again and waits for a second ACK.
        if self.guild.voice_client is self:
            await super().disconnect(force=force)


class JoinUnavailable(Exception):
    pass


async def join_voice(channel, stopped):
    for attempt in (1, 2):
        if stopped.is_set():
            return None
        if channel.guild.voice_client is not None:
            raise JoinUnavailable("目前有其他語音任務，已取消連線。")
        try:
            return await channel.connect(cls=ReceiveClient, self_deaf=False,
                                         timeout=15, reconnect=False)
        except asyncio.TimeoutError as exc:
            logging.getLogger(__name__).warning(
                "Voice handshake timed out (attempt %d/2, guild %s)", attempt, channel.guild.id)
            if attempt == 2:
                raise JoinUnavailable("Discord 語音連線兩次逾時，已跳過本輪。") from exc
            try:
                await asyncio.wait_for(stopped.wait(), timeout=RETRY_DELAY)
            except asyncio.TimeoutError:
                continue
            return None


SECONDS = 8
FRAME_SIZE = discord.opus.Decoder.FRAME_SIZE  # 20 ms, 48 kHz stereo s16
SILENCE = bytes(FRAME_SIZE)


class SpeakerSink(voice_recv.AudioSink):
    """Bounded per-user tracks on a shared clock. write runs on a reader thread."""

    def __init__(self, speakers, seconds=SECONDS):
        super().__init__()
        self.seconds = seconds
        self.slots = round(seconds * 50)
        self.speakers = frozenset(speakers)
        self.lock = threading.Lock()
        self.closed = False
        self.frames = {}
        self.started = time.monotonic()

    def wants_opus(self):
        return False

    def write(self, user, data):
        if user is None or user.id not in self.speakers or user.bot:
            return
        if not data.pcm or len(data.pcm) != FRAME_SIZE or data.pcm == SILENCE:
            return
        with self.lock:
            elapsed = time.monotonic() - self.started
            if self.closed or elapsed >= self.seconds:
                return
            track = self.frames.setdefault(user.id, {})
            slot = int(elapsed * 50)
            # A jitter buffer can deliver several consecutive packets at once.
            if track:
                slot = max(slot, next(reversed(track)) + 1)
            if slot < self.slots:
                track[slot] = data.pcm

    def cleanup(self):
        with self.lock:
            self.closed = True

    def discard(self):
        self.cleanup()
        self.frames.clear()

    def finish(self):
        self.cleanup()
        tracks = {}
        for uid, frames in self.frames.items():
            if not frames:
                continue
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wav:
                wav.setparams((2, 2, 48000, 0, "NONE", ""))
                wav.writeframes(b"".join(frames.get(i, SILENCE) for i in range(self.slots)))
            tracks[uid] = (buf.getvalue(), len(frames) / 50)
        self.frames.clear()
        return tracks


async def wait_for_dave(vc, stopped):
    # Voice handshake completion can precede the MLS welcome by several seconds.
    start = time.monotonic()
    while not vc._connection.can_encrypt:
        if stopped.is_set():
            return
        if time.monotonic() - start >= 12:
            raise TimeoutError("DAVE session not ready after 12 seconds")
        await asyncio.sleep(0.05)
    logging.getLogger(__name__).info("DAVE ready after %.2fs", time.monotonic() - start)


def prepare_receiver():
    if not discord.opus.is_loaded() and os.getenv("OPUS_PATH"):
        discord.opus.load_opus(os.path.join(os.environ["OPUS_PATH"], "libopus.so"))
    discord.opus.Decoder()  # Fail before connecting if libopus is unavailable.
    if not voice_recv_dave.install():
        raise RuntimeError("DAVE receive support unavailable")


async def capture(channel, speakers, stopped, *, ready=None, on_captured=None, seconds=None, resident=None):
    if seconds is None:
        seconds = SECONDS
    prepare_receiver()
    vc = resident if resident is not None else await join_voice(channel, stopped)
    if vc is None:
        return {}
    try:
        await wait_for_dave(vc, stopped)
        if ready and not stopped.is_set() and vc.channel == channel:
            await ready()
        if stopped.is_set() or vc.channel != channel:
            return {}
        sink = SpeakerSink(speakers, seconds)
        errors = voice_recv_dave.summary()["undecodable"]
        try:
            await voice_recv_dave.listen(vc, sink)
            activity.voice(channel, "收音", f"開始收音，預計 {seconds} 秒")
            try:
                await asyncio.wait_for(stopped.wait(), timeout=seconds)
            except asyncio.TimeoutError:
                if not vc.is_connected() or not vc.is_listening() or vc.channel != channel:
                    raise RuntimeError("Voice reader disconnected")
                tracks = sink.finish()
                activity.voice(channel, "收音", f"收音結束，收到 {len(tracks)} 人的非靜音音訊")
            else:
                return {}
        finally:
            sink.discard()
            reader = getattr(vc, "_reader", None)
            if reader:
                # The public summary combines live readers, so isolate this call.
                from voice_recv_dave import _patch
                state = getattr(_patch, "_readers", {}).get(reader, {})
                counts = {k: state.get(k, 0) for k in
                          ("ok", "fail", "bypass", "nouser", "passthru", "padded", "xerr")}
                logging.getLogger(__name__).info(
                    "DAVE %s, process Opus errors during capture=%d", counts,
                    voice_recv_dave.summary()["undecodable"] - errors)
            await voice_recv_dave.release_reader(vc)
        if on_captured and not stopped.is_set():
            await on_captured(vc, tracks)
        return tracks
    finally:
        if resident is None:
            await vc.disconnect(force=True)
