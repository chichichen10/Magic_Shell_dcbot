"""One long-lived voice connection per guild, independent of capture windows."""
import asyncio
import time

from .activity import activity
from .command import humans
from .connection import resident_client

EMPTY_GRACE = 60
RETRY_DELAY = 15


class Resident:
    def __init__(self):
        self.channel = None
        self.vc = None
        self.empty_since = None
        self.retry_at = 0
        self.joining = None

    def status(self, settings, session):
        if not settings.enabled or not settings.resident_channels:
            return None
        if self.joining:
            return f"{self.joining.name} · 連線中"
        if not self.vc:
            return "常駐 · 等待重連" if self.retry_at > time.monotonic() else "常駐 · 等待符合條件的頻道"
        if resident_client(self.channel) is not self.vc:
            state = "連線中斷"
        elif self.vc.is_listening():
            state = "收音中"
        elif self.vc.is_playing():
            state = "播放中"
        elif session and session.active:
            state = "處理語音中"
        elif self.empty_since is not None:
            state = f"空房，約 {max(0, int(EMPTY_GRACE - time.monotonic() + self.empty_since))} 秒後離開"
        elif len(humans(self.channel)) < settings.minimum:
            state = "人數不足，暫停收音"
        else:
            state = "待機中，未收音"
        return f"常駐 {self.channel.name} · {state}"

    async def leave(self):
        vc = self.vc
        if vc is None:
            return
        vc.resident_id = None
        if self.channel.guild.voice_client is vc:
            await vc.disconnect(force=True)
        activity.voice(self.channel, "常駐", "已離開")
        self.channel = self.vc = self.empty_since = None

    async def reconcile(self, channels, minimum, can_join):
        """Keep the current room until disabled, disconnected or empty for a minute."""
        now = time.monotonic()
        if self.vc:
            if self.channel in channels and resident_client(self.channel) is self.vc:
                if humans(self.channel):
                    self.empty_since = None
                    return
                if self.empty_since is None:
                    self.empty_since = now
                if now - self.empty_since < EMPTY_GRACE:
                    return
            elif self.channel in channels:
                self.retry_at = now + RETRY_DELAY
            await self.leave()
            return
        if not can_join or now < self.retry_at:
            return
        channel = next((c for c in channels if len(humans(c)) >= minimum), None)
        if not channel:
            return
        self.joining = channel
        try:
            from .listener import join_voice, prepare_receiver
            prepare_receiver()
            vc = await join_voice(channel, asyncio.Event())
            if vc is None:
                return
            vc.audio_lock = asyncio.Lock()
            vc.resident_id = channel.id
            self.vc, self.channel = vc, channel
            activity.voice(channel, "常駐", "已加入，等待排程收音")
        except Exception:
            self.retry_at = time.monotonic() + RETRY_DELAY
            raise
        finally:
            self.joining = None
