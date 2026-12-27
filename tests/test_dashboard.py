import tempfile
import time
import unittest
import logging
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock, patch

from quart import Quart

from voice_interject.activity import Activity, activity
from voice_interject.command import ListenCommand, Session
from voice_interject.dashboard import LocalStore, mount
from voice_interject.scheduler import Scheduler


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = LocalStore(tmp.name)
        self.guild = Obj(id=101, name="測試", voice_client=None, unavailable=False,
                         afk_channel=None, me=Mock())
        self.other = Obj(id=102, name="另一個", voice_client=None, unavailable=False,
                         afk_channel=None, me=Mock(), voice_channels=[])
        self.client = Obj(guilds=[self.guild, self.other], is_ready=lambda: True)
        people = [Obj(id=1, bot=False), Obj(id=2, bot=True)]
        self.channel = Obj(id=987654321012345678, name="測試區", members=people, category=None,
                           guild=self.guild, permissions_for=Mock(return_value=Obj(
                               connect=True, view_channel=True, speak=True)))
        self.guild.voice_channels = [self.channel, Obj(id=88, name="垃圾車")]
        self.command = ListenCommand(api_key="test", fish_key="test")
        self.scheduler = Scheduler(self.client, self.command, self.store)
        self.config = dict(enabled=True, minimum=1, channels=[str(self.channel.id)],
                           min_seconds=180, max_seconds=420, listen_seconds=30)
        app = Quart("test_voice")
        mount(app, self.scheduler, token="test")
        self.web = app.test_client()
        self.auth = {"Authorization": "Bearer test"}

    async def test_password_and_default_off(self):
        self.assertEqual((await self.web.get("/voice")).status_code, 200)
        self.assertEqual((await self.web.get("/api/voice")).status_code, 401)
        self.assertEqual((await self.web.put("/api/voice?guild=101", json=self.config)).status_code, 401)
        data = await (await self.web.get("/api/voice", headers=self.auth)).get_json()
        self.assertEqual(data["settings"], dict(enabled=False, channels=[], resident_channels=[], minimum=2,
                                                min_seconds=180, max_seconds=420, listen_seconds=15))
        self.assertIsNone(data["next_at"])
        self.assertEqual(data["channels"][0]["people"], 1)
        self.assertEqual(len(data["channels"]), 1)
        self.assertEqual(data["channels"][0]["id"], "987654321012345678")

    async def test_private_live_feed_and_cursor(self):
        path = "/api/voice/logs?guild=101"
        activity.add(101, "辨識", "測試語音甲")
        activity.add(102, "辨識", "測試語音乙")
        self.assertEqual((await self.web.get(path)).status_code, 401)
        res = await self.web.get(path, headers=self.auth)
        self.assertEqual(res.headers["Cache-Control"], "no-store")
        first = await res.get_json()
        self.assertEqual(first["rows"][-1]["text"], "測試語音甲")
        self.assertNotIn("測試語音乙", str(first))
        activity.add(101, "TTS", "播放完成")
        url = path + "&after=" + first["ids"][-1]
        delta = await (await self.web.get(url, headers=self.auth)).get_json()
        self.assertFalse(delta["reset"])
        self.assertEqual([r["text"] for r in delta["rows"]], ["播放完成"])
        activity.expire(first["ids"][-1])
        fresh = await (await self.web.get(url, headers=self.auth)).get_json()
        self.assertTrue(fresh["reset"])
        self.assertNotIn("測試語音甲", str(fresh))

    async def test_all_guilds_and_source(self):
        path = "/api/voice/logs?guild=101&scope=all"
        self.assertEqual((await self.web.get(path)).status_code, 401)
        activity.voice(self.channel, "辨識", "第一台")
        activity.voice(Obj(guild=self.other, name="聊天"), "TTS", "第二台")
        activity.add(123456, "辨識", "已離開")
        rows = (await (await self.web.get(path, headers=self.auth)).get_json())["rows"]
        self.assertEqual([r["source"] for r in rows[-2:]], ["測試 / 測試區", "另一個 / 聊天"])
        self.assertNotIn("已離開", str(rows))

    async def test_api_cost_summary_and_log(self):
        usage = self.command.usage
        api_log = logging.getLogger("api_usage")
        with patch.object(api_log, "level", logging.INFO), patch.object(api_log, "handlers", []), \
                patch.object(logging.getLogger(), "handlers", [activity]):
            usage.chat("gpt-6-luna", {"prompt_tokens": 1000, "completion_tokens": 100}, "文字聊天")
            usage.tts("你好", "語音插嘴")
        data = await (await self.web.get("/api/voice/logs?guild=101", headers=self.auth)).get_json()
        rows = {row["api"]: row for row in data["cost"]["rows"]}
        self.assertEqual(rows["chat"]["calls"], 1)
        self.assertEqual(rows["tts"]["metrics"]["utf8_bytes"], 6)
        self.assertEqual(rows["stt"]["calls"], 0)
        self.assertAlmostEqual(data["cost"]["total"], 0.00024)
        self.assertEqual([r["api"] for r in data["rows"][-2:]], ["chat", "tts"])
        self.assertIn("USD $0.00009000", data["rows"][-1]["text"])

    async def test_fish_balance_requires_dashboard_auth(self):
        result = {"balance": "12.50", "checked_at": 1234567890, "error": None}
        with patch("voice_interject.dashboard.FishBalance.get", AsyncMock(return_value=result)) as balance:
            self.assertEqual((await self.web.get("/api/voice/balance")).status_code, 401)
            balance.assert_not_awaited()
            response = await self.web.get("/api/voice/balance", headers=self.auth)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(await response.get_json(), result)
            balance.assert_awaited_once_with(self.command.fish_key)

    def test_activity_cap(self):
        feed = Activity()
        for i in range(501):
            feed.add(None, "bot", str(i))
        rows = feed.read(101, None)["rows"]
        self.assertEqual(len(rows), 500)
        self.assertEqual((rows[0]["text"], rows[-1]["text"]), ("1", "500"))

    async def test_save_persists_and_isolated(self):
        res = await self.web.put("/api/voice?guild=101", headers=self.auth, json=self.config)
        self.assertEqual(res.status_code, 200)
        data = await res.get_json()
        self.assertEqual(data["settings"], self.config | dict(resident_channels=[]))
        self.assertTrue(179 <= data["next_in"] <= 420)
        restarted = Scheduler(self.client, self.command, self.store)
        self.assertEqual((await restarted.load(self.guild)).minimum, 1)
        self.assertEqual((await restarted.load(self.guild)).listen_seconds, 30)
        self.assertFalse((await restarted.load(self.other)).enabled)

    async def test_resident_allowlist_and_restart(self):
        path = "/api/voice?guild=101"
        for ids in [["999"], [self.channel.id], "987654321012345678", None]:
            res = await self.web.put(path, headers=self.auth, json=self.config | dict(resident_channels=ids))
            self.assertEqual(res.status_code, 400)
        cfg = self.config | dict(resident_channels=self.config["channels"])
        res = await self.web.put(path, headers=self.auth, json=cfg)
        self.assertEqual((await res.get_json())["settings"], cfg)
        restarted = Scheduler(self.client, self.command, self.store)
        self.assertEqual((await restarted.load(self.guild)).resident_channels, (str(self.channel.id),))

    async def join_resident(self):
        vc = Obj(channel=self.channel, is_connected=Mock(return_value=True),
                 is_listening=Mock(return_value=False), is_playing=Mock(return_value=False),
                 disconnect=AsyncMock(side_effect=lambda **kw: setattr(self.guild, "voice_client", None)))

        async def connect(**kw):
            self.guild.voice_client = vc
            return vc

        self.channel.connect = AsyncMock(side_effect=connect)
        self.config["resident_channels"] = self.config["channels"].copy()
        await self.scheduler.save(self.guild, self.config)
        await self.scheduler.tick(self.guild)
        self.assertIs(self.scheduler.residents[101].vc, vc)
        return vc

    async def test_resident_waits_and_reuses_connection(self):
        from voice_interject.connection import playback_connection
        with patch("voice_interject.listener.capture", return_value={}) as capture:
            vc = await self.join_resident()
            capture.assert_not_called()
            data = await (await self.web.get("/api/voice", headers=self.auth)).get_json()
            self.assertIn("待機", data["resident"])
            async with playback_connection(self.channel) as borrowed:
                self.assertIs(borrowed, vc)
                self.assertFalse(self.scheduler.eligible(self.guild, await self.scheduler.load(self.guild)))
            for _ in range(2):
                self.scheduler.deadlines[101] = 0
                await self.scheduler.tick(self.guild)
                self.assertIs(capture.await_args.kwargs["resident"], vc)
                self.assertEqual(capture.await_args.kwargs["seconds"], 30)
                self.assertFalse(vc.audio_lock.locked())
            self.assertEqual(capture.await_count, 2)
            self.channel.connect.assert_awaited_once()
            vc.disconnect.assert_not_awaited()
            await self.scheduler.save(self.guild, self.config | dict(resident_channels=[]))
            await self.scheduler.tick(self.guild)
            vc.disconnect.assert_awaited_once()

    async def test_resident_stays_until_empty_grace_expires(self):
        vc = await self.join_resident()
        room = Obj(**(vars(self.channel) | dict(id=55, members=[Obj(id=3, bot=False)])))
        self.guild.voice_channels.append(room)
        await self.scheduler.save(self.guild, self.config | dict(channels=[str(self.channel.id), "55"],
                                                                resident_channels=[str(self.channel.id), "55"]))
        self.channel.members.clear()
        self.scheduler.deadlines[101] = 0
        self.command.automatic_reply = AsyncMock()
        await self.scheduler.tick(self.guild)
        self.command.automatic_reply.assert_not_called()
        vc.disconnect.assert_not_awaited()
        self.scheduler.residents[101].empty_since -= 61
        await self.scheduler.tick(self.guild)
        vc.disconnect.assert_awaited_once()

    async def test_resident_reconnect_and_permission_loss(self):
        vc = await self.join_resident()
        self.guild.voice_client = None
        await self.scheduler.tick(self.guild)
        self.assertIsNone(self.scheduler.residents[101].vc)
        self.scheduler.residents[101].retry_at = 0
        await self.scheduler.tick(self.guild)
        self.assertEqual(self.channel.connect.await_count, 2)
        self.channel.permissions_for.return_value.speak = False
        await self.scheduler.tick(self.guild)
        vc.disconnect.assert_awaited_once()

    async def test_invalid_config(self):
        for invalid in [dict(minimum=0), dict(minimum=True), dict(minimum=1.5),
                        dict(min_seconds=0), dict(min_seconds=421), dict(max_seconds=86401),
                        dict(min_seconds=True), dict(min_seconds=1.5),
                        dict(listen_seconds=0), dict(listen_seconds=61),
                        dict(listen_seconds=True), dict(listen_seconds=1.5),
                        dict(channels=[]), dict(channels=["88"]), dict(channels=["123"])]:
            result = await self.web.put("/api/voice?guild=101", headers=self.auth,
                                        json=self.config | invalid)
            self.assertEqual(result.status_code, 400)
        result = await self.web.put("/api/voice?guild=102", headers=self.auth, json=self.config)
        self.assertEqual(result.status_code, 400)

    async def test_fixed_interval_and_live_status(self):
        cfg = self.config | dict(min_seconds=45, max_seconds=45)
        start = time.time()
        res = await self.web.put("/api/voice?guild=101", headers=self.auth, json=cfg)
        data = await res.get_json()
        self.assertAlmostEqual(data["next_at"] / 1000, start + 45, delta=1)
        again = await (await self.web.get("/api/voice", headers=self.auth)).get_json()
        self.assertAlmostEqual(data["next_at"], again["next_at"], delta=2)
        self.command.sessions[101] = Session(self.channel, 1, {1}, automatic=True)
        active = await (await self.web.get("/api/voice", headers=self.auth)).get_json()
        self.assertTrue(active["running"])
        self.assertIsNone(active["next_at"])
        restarted = Scheduler(self.client, self.command, self.store)
        self.assertEqual((await restarted.load(self.guild)).max_seconds, 45)

    async def test_existing_config_and_random_interval(self):
        self.store["voice_auto_101"] = '{"enabled":true,"minimum":1,"channels":["42"]}'
        cfg = await self.scheduler.load(self.guild)
        self.assertEqual((cfg.min_seconds, cfg.max_seconds, cfg.channels), (180, 420, ("42",)))
        self.assertEqual(cfg.listen_seconds, 8)
        with patch("voice_interject.scheduler.random.randint", return_value=70) as choose:
            await self.scheduler.save(self.guild, self.config | dict(min_seconds=40, max_seconds=90))
            choose.assert_called_once_with(40, 90)
        self.assertAlmostEqual(self.scheduler.deadlines[101] - time.monotonic(), 70, delta=1)

    async def test_scheduler_skips_until_due_and_eligible(self):
        auto = self.command.automatic_reply = AsyncMock(return_value="完成")
        await self.scheduler.save(self.guild, self.config | dict(minimum=2))
        self.scheduler.deadlines[101] = 0
        await self.scheduler.tick(self.guild)
        auto.assert_not_called()
        await self.scheduler.save(self.guild, self.config)
        await self.scheduler.tick(self.guild)
        auto.assert_not_called()
        self.scheduler.deadlines[101] = 0
        await self.scheduler.tick(self.guild)
        auto.assert_awaited_once_with(self.channel, 1, 30)
        self.assertGreater(self.scheduler.deadlines[101], 0)

    async def test_eligibility_is_live(self):
        await self.scheduler.save(self.guild, self.config)
        cfg = await self.scheduler.load(self.guild)
        self.assertEqual(self.scheduler.eligible(self.guild, cfg), [self.channel])
        self.guild.voice_client = Mock()
        self.assertFalse(self.scheduler.eligible(self.guild, cfg))
        self.guild.voice_client = None
        self.channel.permissions_for.return_value.speak = False
        self.assertFalse(self.scheduler.eligible(self.guild, cfg))
        self.channel.permissions_for.return_value.speak = True
        self.channel.id = 555
        self.assertFalse(self.scheduler.eligible(self.guild, cfg))

    async def test_disable_stops_only_automatic(self):
        for automatic in [True, False]:
            session = Session(self.channel, 10, {1}, automatic=automatic)
            self.command.sessions[101] = session
            await self.scheduler.save(self.guild, self.config | dict(enabled=False))
            self.assertEqual(session.stopped.is_set(), automatic)
            self.assertNotIn(101, self.scheduler.deadlines)

    async def test_automatic_uses_reply_flow_without_manual_prompt(self):
        async def capture(channel, speakers, stopped, *, ready, on_captured, seconds):
            self.assertEqual(seconds, 30)
            self.assertIsNone(ready)
            self.assertEqual(speakers, {1})
            self.assertTrue(self.command.busy(self.guild))
            self.assertTrue(self.command.sessions[101].automatic)
            tracks = {1: (b"wav", 1.0)}
            await on_captured(Mock(), tracks)
            return tracks

        with patch("voice_interject.listener.capture", capture), \
                patch.object(self.command, "transcript", return_value="播放完成") as transcript:
            await self.scheduler.save(self.guild, self.config)
            self.scheduler.deadlines[101] = 0
            await self.scheduler.tick(self.guild)
        transcript.assert_awaited_once()
        self.assertFalse(self.command.sessions)
        self.assertEqual(self.scheduler.results[101], "播放完成")
