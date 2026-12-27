import asyncio
import logging
from dataclasses import dataclass, field

import discord

from .activity import activity
from .connection import resident_client

log = logging.getLogger(__name__)


@dataclass
class Session:
    channel: discord.VoiceChannel
    text_id: int
    speakers: set[int]
    stt: bool = False
    reply: bool = False
    automatic: bool = False
    using_resident: bool = False
    listen_seconds: int = 8
    agreed: set[int] = field(default_factory=set)
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    stopped: asyncio.Event = field(default_factory=asyncio.Event)
    released: asyncio.Event = field(default_factory=asyncio.Event)
    active: bool = False
    processing: asyncio.Task | None = None

    def stop(self):
        self.stopped.set()
        self.ready.set()
        if self.processing:
            self.processing.cancel()


def humans(channel):
    return {m.id for m in channel.members if not m.bot}


class ListenCommand:
    def __init__(self, save_sample=None, *, api_key=None, model=None,
                 fish_key=None, reference=None, chat_model=None, usage=None):
        self.sessions = {}
        self.save_sample = save_sample
        self.api_key = api_key
        self.model = model
        self.fish_key = fish_key
        self.reference = reference
        self.chat_model = chat_model
        self.usage = usage

    def busy(self, guild):
        session = guild and self.sessions.get(guild.id)
        return bool(session and session.active)

    def stop_all(self):
        for session in self.sessions.values():
            session.stop()

    async def automatic_reply(self, channel, minimum, listen_seconds=8):
        """Use the same guild reservation and cancellation path as manual tests."""
        guild = channel.guild
        speakers = humans(channel)
        if (guild.id in self.sessions or (guild.voice_client and not resident_client(channel))
                or len(speakers) < minimum
                or not self.api_key or not self.fish_key):
            return "略過本輪"
        session = Session(channel, channel.id, speakers, reply=True, automatic=True,
                          listen_seconds=listen_seconds)
        self.sessions[guild.id] = session
        try:
            return await self.record(session)
        finally:
            self.sessions.pop(guild.id, None)
            session.released.set()

    async def voice_changed(self, member, before, after):
        session = self.sessions.get(member.guild.id)
        if not session or before.channel == after.channel:
            return
        if member == member.guild.me:
            # Normal disconnect also emits this event before capture returns.
            if after.channel != session.channel and (after.channel is not None or session.using_resident):
                session.stop()
            return
        if not member.bot and session.channel in (before.channel, after.channel):
            session.stop()
        if session.active:
            # Existing arrival/departure sounds need the same guild connection.
            await session.released.wait()

    async def handle(self, message, *, prefix=""):
        cmd = message.content.removeprefix(prefix).strip().lower()
        if cmd not in ("!listen", "!listen stt", "!listen reply", "!listen yes", "!listen stop"):
            return False
        guild, author, text = message.guild, message.author, message.channel
        if not guild or author.bot:
            return True
        session = self.sessions.get(guild.id)
        channel = author.voice and author.voice.channel
        if cmd == "!listen stop":
            if session and (author.id in session.speakers or author.guild_permissions.manage_guild):
                session.stop()
            return True
        if cmd == "!listen yes":
            if (session and channel == session.channel and text.id == session.text_id
                    and author.id in session.speakers):
                session.agreed.add(author.id)
                if session.agreed == session.speakers:
                    session.ready.set()
            return True
        reply = cmd == "!listen reply"
        if (cmd == "!listen stt" or reply) and not self.api_key:
            await text.send("此機器人尚未設定語音轉文字。")
        elif reply and not self.fish_key:
            await text.send("請先在主機設定 FISH_AUDIO_API_KEY。")
        elif not isinstance(channel, discord.VoiceChannel) or channel == guild.afk_channel:
            await text.send("請先加入一般語音頻道。")
        elif session or (guild.voice_client and not resident_client(channel)):
            await text.send("目前有語音任務，請稍後再試。")
        elif not channel.permissions_for(guild.me).connect:
            await text.send("我沒有加入該頻道的權限。")
        elif reply and not channel.permissions_for(guild.me).speak:
            await text.send("我沒有在該頻道說話的權限。")
        else:
            session = Session(channel, text.id, humans(channel), stt=cmd == "!listen stt", reply=reply)
            self.sessions[guild.id] = session
            try:
                result = await self.run(session, text, "@我 " if prefix else "")
            except Exception:
                log.exception("Voice reception test failed")
                result = "接收測試失敗，請檢查語音權限、Opus 和 DAVE 套件及主機日誌。"
            finally:
                self.sessions.pop(guild.id)
                session.released.set()
            await text.send(result, allowed_mentions=discord.AllowedMentions.none())
        return True

    async def run(self, session, text, prefix):
        channel = session.channel
        storage = ("本機暫存 WAV 10 分鐘後刪除，不上傳" if self.save_sample
                   else "僅在記憶體處理，不保存、不上傳")
        if session.reply:
            storage = ("人聲片段會送到 OpenAI 轉錄，逐字稿與暱稱用於生成回覆，"
                       "回覆文字會送到 Fish Audio 合成後在語音頻道播放。沒聽到人聲也會開口，仍會計費。"
                       "本機不存檔，不貼逐字稿，取消無法撤回已送出的請求")
        elif session.stt:
            storage = ("本機不存檔，偵測到的人聲片段會送到 OpenAI 付費轉錄，"
                       "逐字稿會貼在此文字頻道，取消無法撤回已送出的片段")
        if session.reply or session.stt:
            storage += "。管理員可在儀表板查看最近 15 分鐘的辨識及回覆內容"
        await text.send(
            f"{channel.mention} 語音接收測試會分人錄製 8 秒，{storage}。"
            "請全員（含發起人）在 60 秒內於此輸入 "
            f"`{prefix}!listen yes` 同意，隨時可用 `{prefix}!listen stop` 取消。"
        )
        try:
            await asyncio.wait_for(session.ready.wait(), timeout=60)
        except asyncio.TimeoutError:
            return "未取得全員同意，測試已取消。"
        if (session.stopped.is_set() or not session.speakers
                or humans(channel) != session.speakers):
            return "測試已取消。"
        return await self.record(session, text)

    async def record(self, session, text=None):
        channel = session.channel
        # Keep playback and chat usable even if the optional receiver fails to load.
        from .listener import JoinUnavailable, capture
        resident = resident_client(channel)
        if channel.guild.voice_client and (not resident or resident.audio_lock.locked()):
            return "目前有語音任務，測試已取消。"
        session.active = True
        async def ready():
            await text.send("語音連線已就緒，現在請連續講話 8 秒。")

        result = None

        async def on_captured(vc, tracks):
            nonlocal result
            result = await self.transcript(session, tracks, vc)

        options = {"on_captured": on_captured} if session.reply else {}
        if resident:
            session.using_resident = True
            options["resident"] = resident
            await resident.audio_lock.acquire()
        if session.automatic:
            options["seconds"] = session.listen_seconds
        extra = max(0, session.listen_seconds - 8)
        try:
            tracks = await asyncio.wait_for(
                capture(channel, session.speakers, session.stopped, ready=ready if text else None, **options),
                150 + 2 * extra if session.reply else 65)
        except JoinUnavailable as exc:
            return str(exc)
        finally:
            if resident:
                resident.audio_lock.release()
            session.active = False
            session.released.set()
        if session.stopped.is_set():
            return "測試已中止，音訊已捨棄。"
        if result is not None:
            return result
        if not tracks:
            return "未收到非靜音音訊，請確認有人說話、機器人未被拒聽且 DAVE 解密正常。"
        if session.stt:
            return await self.transcript(session, tracks)
        lines = [f"<@{uid}>　{duration:.2f} 秒" for uid, (_, duration) in tracks.items()]
        result = "WAV 已捨棄"
        if self.save_sample and len(session.speakers) == 1:
            self.save_sample(next(iter(tracks.values()))[0])
            result = "WAV 已在本機暫存 10 分鐘"
        return f"8 秒測試完成，非靜音音框合計（{result}）\n" + "\n".join(lines)[:1850]

    async def transcript(self, session, tracks, vc=None):
        from .responder import ReplyError
        from .transcriber import TranscriptionError
        session.processing = asyncio.create_task(self.process_audio(session, tracks, vc))
        try:
            return await asyncio.wait_for(session.processing, 90 + max(0, session.listen_seconds - 8)
                                          if session.reply else 30)
        except asyncio.CancelledError:
            if not session.stopped.is_set():
                raise
            return "轉錄已取消。"
        except asyncio.TimeoutError:
            activity.voice(session.channel, "處理", "語音處理逾時，已中止。", "WARNING")
            return "語音處理逾時，已中止。"
        except (TranscriptionError, ReplyError) as exc:
            stage = exc.stage if isinstance(exc, ReplyError) else "辨識"
            activity.voice(session.channel, stage, str(exc), "ERROR")
            return str(exc)
        finally:
            tracks.clear()
            session.processing = None

    async def process_audio(self, session, tracks, vc):
        from fish import DEFAULT_REFERENCE_ID
        from .responder import DEFAULT_CHAT, respond
        from .transcriber import DEFAULT_MODEL, TranscriptionError, transcribe
        if session.stopped.is_set() or humans(session.channel) != session.speakers:
            return "成員已變動，已取消轉錄。"
        lines, failed = [], 0
        if tracks:
            task = transcribe(tracks, self.api_key, session.stopped, self.model or DEFAULT_MODEL, usage=self.usage)
            if session.reply:
                try:
                    lines, failed = await asyncio.wait_for(task, 20 + max(0, session.listen_seconds - 8))
                except (TranscriptionError, asyncio.TimeoutError) as exc:
                    activity.voice(session.channel, "辨識", str(exc) or "轉錄逾時，改用冷場接話。", "WARNING")
            else:
                lines, failed = await task
        tracks.clear()
        if session.stopped.is_set():
            return "轉錄已取消。"
        names = {m.id: getattr(m, "display_name", "玩家") for m in session.channel.members if not m.bot}
        for line in lines:
            activity.voice(session.channel, "辨識", f"{line.start_ms / 1000:.2f}s · {names.get(line.user_id, '玩家')}　{line.text}")
        if failed:
            activity.voice(session.channel, "辨識", f"{failed} 個片段轉錄失敗", "WARNING")
        if not lines:
            activity.voice(session.channel, "辨識", "沒有辨識出清楚的人聲。")
            if not session.reply:
                return "沒有辨識出清楚的人聲。"
        if session.reply:
            if humans(session.channel) != session.speakers:
                return "成員已變動，已取消回覆。"
            return await respond(vc, session.channel, lines, key=self.api_key,
                                 model=self.chat_model or DEFAULT_CHAT, fish_key=self.fish_key,
                                 reference=self.reference or DEFAULT_REFERENCE_ID, usage=self.usage)
        output = ["**8 秒語音逐字稿**（時間為估計開口秒數）"]
        if failed:
            output.append(f"有 {failed} 個片段轉錄失敗。")
        for line in lines:
            safe = discord.utils.escape_markdown(discord.utils.escape_mentions(line.text))
            output.append(f"`{line.start_ms / 1000:.2f}s` <@{line.user_id}>　{safe}")
        body = "\n".join(output)
        return body if len(body) <= 1950 else body[:1950] + "…（已截斷）"
