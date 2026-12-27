"""Check the real entrypoint wiring without Discord, Replit DB or paid APIs."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bot.app import BotApplication
from config import Settings


class ApplicationTests(unittest.IsolatedAsyncioTestCase):
    async def test_voice_hooks_and_dashboard(self):
        settings = Settings("test", "test", "test", dashboard_admin_token="secret")
        app = BotApplication(settings, db={})
        async with app.client:
            self.assertEqual(app.ai_service._model, "gpt-6-luna")
            self.assertEqual(app.listen.chat_model, app.ai_service._model)
            self.assertIs(app.scheduler.command, app.listen)
            web = app.dashboard.app.test_client()
            self.assertEqual((await web.get("/voice")).status_code, 200)
            self.assertEqual((await web.get("/api/voice")).status_code, 401)
            message = SimpleNamespace(author=SimpleNamespace(display_name="tester"),
                                      content="!listen", guild=None)
            with patch.object(app.listen, "handle", AsyncMock(return_value=True)) as handle:
                await app.client.on_message(message)
                handle.assert_awaited_once_with(message)
            with patch.object(app.listen, "voice_changed", AsyncMock()) as changed, \
                    patch.object(app.voice_handler, "handle", AsyncMock()) as greeting:
                await app.client.on_voice_state_update("member", "before", "after")
                changed.assert_awaited_once_with("member", "before", "after")
                greeting.assert_awaited_once_with("member", "before", "after")
            with patch.object(app.listen, "stop_all") as stop:
                await app.client.on_disconnect()
                stop.assert_called_once()
