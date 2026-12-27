"""Per-guild automatic voice replies. No scheduling until explicitly enabled."""
import asyncio
import json
import logging
import random
import time
from dataclasses import asdict, dataclass

from .command import humans
from .connection import resident_client
from .resident import Resident

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    minimum: int = 2
    channels: tuple[str, ...] = ()
    min_seconds: int = 180
    max_seconds: int = 420
    listen_seconds: int = 15
    resident_channels: tuple[str, ...] = ()

    @classmethod
    def parse(cls, data):
        if not isinstance(data, dict) or type(data.get("enabled")) is not bool:
            raise ValueError("請確認排程開關。")
        minimum, ids = data.get("minimum"), data.get("channels")
        if type(minimum) is not int or minimum < 1:
            raise ValueError("最低真人數須為至少 1 的整數。")
        if not isinstance(ids, list) or any(not isinstance(i, str) or not i.isdecimal() for i in ids):
            raise ValueError("頻道清單格式錯誤。")
        if data["enabled"] and not ids:
            raise ValueError("請至少選擇一個同意啟用的語音頻道。")
        low, high = data.get("min_seconds", 180), data.get("max_seconds", 420)
        if type(low) is not int or type(high) is not int or not 1 <= low <= high <= 86400:
            raise ValueError("間隔須介於 1 秒至 24 小時，最短不得大於最長。")
        # Previously saved schedules were authorised for eight seconds.
        duration = data.get("listen_seconds", 8)
        if type(duration) is not int or not 1 <= duration <= 60:
            raise ValueError("收音時間須為 1 至 60 秒的整數。")
        residents = data.get("resident_channels", [])
        if not isinstance(residents, list) or any(i not in ids for i in residents):
            raise ValueError("常駐頻道必須先允許自動插嘴。")
        return cls(data["enabled"], minimum, tuple(dict.fromkeys(ids)), low, high, duration,
                   tuple(dict.fromkeys(residents)))


def available_channels(guild):
    return [c for c in guild.voice_channels if c != guild.afk_channel and c.name != "垃圾車"]


def permitted(channel):
    p = channel.permissions_for(channel.guild.me)
    return p.view_channel and p.connect and p.speak


class Scheduler:
    def __init__(self, client, command, store, busy=lambda: False):
        self.client, self.command, self.store, self.busy = client, command, store, busy
        self.settings = {}
        self.deadlines = {}
        self.next_at = {}
        self.results = {}
        self.residents = {}
        self.lock = asyncio.Lock()

    def schedule(self, guild_id, settings):
        self.settings[guild_id] = settings
        if settings.enabled:
            delay = random.randint(settings.min_seconds, settings.max_seconds)
            self.deadlines[guild_id] = time.monotonic() + delay
            self.next_at[guild_id] = round((time.time() + delay) * 1000)
        else:
            self.deadlines.pop(guild_id, None)
            self.next_at.pop(guild_id, None)

    async def load(self, guild):
        async with self.lock:
            if guild.id not in self.settings:
                raw = await asyncio.to_thread(self.store.get, f"voice_auto_{guild.id}")
                settings = Settings.parse(json.loads(raw)) if raw else Settings()
                self.schedule(guild.id, settings)
            return self.settings[guild.id]

    async def save(self, guild, data):
        config = Settings.parse(data)
        if set(config.channels) - {str(c.id) for c in available_channels(guild)}:
            raise ValueError("頻道已失效或不屬於此伺服器，請重新整理。")
        if config.enabled and not (self.command.api_key and self.command.fish_key):
            raise ValueError("請先在主機設定 OpenAI 與 Fish Audio 金鑰。")
        async with self.lock:
            await asyncio.to_thread(self.store.__setitem__, f"voice_auto_{guild.id}",
                                    json.dumps(asdict(config)))
            current = self.command.sessions.get(guild.id)
            if current and current.automatic:
                current.stop()
            self.schedule(guild.id, config)
            self.results.pop(guild.id, None)

    def eligible(self, guild, settings):
        if (not settings.enabled or self.busy() or guild.unavailable
                or guild.id in self.command.sessions or not self.client.is_ready()):
            return []
        resident = self.residents.get(guild.id)
        if resident and resident.vc:
            c = resident.channel
            if (str(c.id) in settings.resident_channels and resident_client(c) is resident.vc
                    and not resident.vc.audio_lock.locked() and permitted(c)
                    and len(humans(c)) >= settings.minimum):
                return [c]
            return []
        if guild.voice_client:
            return []
        return [c for c in available_channels(guild)
                if str(c.id) in settings.channels and str(c.id) not in settings.resident_channels and permitted(c)
                and len(humans(c)) >= settings.minimum]

    async def tick(self, guild):
        settings = await self.load(guild)
        if guild.unavailable or not self.client.is_ready():
            return
        if settings.resident_channels or guild.id in self.residents:
            resident = self.residents.setdefault(guild.id, Resident())
            channels = [c for c in available_channels(guild)
                        if settings.enabled and str(c.id) in settings.resident_channels and permitted(c)]
            previous = resident.vc
            can_join = (not guild.voice_client and not self.busy() and guild.id not in self.command.sessions
                        and self.command.api_key and self.command.fish_key)
            await resident.reconcile(channels, settings.minimum, can_join)
            if self.settings.get(guild.id) is not settings:
                current = self.settings[guild.id]
                if resident.vc and (not current.enabled or str(resident.channel.id) not in current.resident_channels):
                    await resident.leave()
                return
            if resident.vc and previous is None:
                self.schedule(guild.id, settings)
                return
        if not settings.enabled or time.monotonic() < self.deadlines[guild.id]:
            return
        try:
            candidates = self.eligible(guild, settings)
            if candidates:
                channel = random.choice(candidates)
                result = await self.command.automatic_reply(channel, settings.minimum, settings.listen_seconds)
            else:
                result = "本輪沒有符合條件的頻道，或語音使用中。"
        except Exception:
            log.exception("Automatic voice reply failed")
            result = "本輪失敗，請查看主機日誌。"
            # A failed DAVE session or reader may appear connected but never recover.
            resident = self.residents.get(guild.id)
            if resident and resident.vc:
                await resident.leave()
        if self.settings.get(guild.id) is settings:
            self.results[guild.id] = result
            self.schedule(guild.id, settings)

    async def _check(self, guild):
        try:
            await self.tick(guild)
        except Exception:
            log.exception("Automatic voice check failed for %s", guild.id)

    async def run(self):
        # A long recording in one guild must not delay another guild's disconnect.
        tasks = {}
        try:
            while True:
                await self.client.wait_until_ready()
                for guild in self.client.guilds:
                    if guild.id not in tasks or tasks[guild.id].done():
                        tasks[guild.id] = asyncio.create_task(self._check(guild))
                await asyncio.sleep(1)
        finally:
            for task in tasks.values():
                task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
            await asyncio.gather(*(r.leave() for r in self.residents.values()), return_exceptions=True)
