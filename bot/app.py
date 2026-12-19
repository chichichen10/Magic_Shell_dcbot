import asyncio
import traceback

import discord
from discord import app_commands

from bot.commands import register_general_commands, register_team_commands
from bot.events import (
    VoiceEventHandler,
    register_lifecycle_events,
    register_message_events,
    register_voice_events,
)
from config import Settings
from repositories import BotRepository
from services import (
    AIMessageService,
    AssetPaths,
    AudioPlayer,
    TeamService,
    TTSService,
)
from state import BotState
from voice_interject.command import ListenCommand
from voice_interject.dashboard import mount
from voice_interject.scheduler import Scheduler
from web import Dashboard


class BotApplication:
    def __init__(self, settings: Settings, db):
        self.settings = settings
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        self.client = discord.Client(intents=intents)
        self.tree = app_commands.CommandTree(self.client)

        self.repository = BotRepository(db)
        self.state = BotState()
        self.assets = AssetPaths(settings.asset_root)
        self.player = AudioPlayer()
        self.listen = ListenCommand(
            api_key=settings.openai_api_key,
            model=settings.stt_model,
            fish_key=settings.fish_audio_api_key,
            reference=settings.fish_reference_id,
            chat_model=settings.openai_model,
            usage=self.repository.api_usage,
        )
        self.scheduler = Scheduler(self.client, self.listen, db, busy=self.player.busy)
        self.team_service = TeamService()
        self.tts_service = TTSService(
            settings.fish_audio_api_key, settings.fish_reference_id, usage=self.repository.api_usage
        )
        self.ai_service = AIMessageService(
            settings.openai_api_key,
            settings.openai_model,
            self.repository,
        )
        self.voice_handler = VoiceEventHandler(
            self.client,
            self.player,
            self.tts_service,
            self.assets,
            self.repository,
            settings,
        )
        self.dashboard = Dashboard(self.repository)
        mount(self.dashboard.app, self.scheduler, token=settings.dashboard_admin_token)
        self.running_lock = settings.asset_root / "running.lock"
        self._register_handlers()

    def _register_handlers(self) -> None:
        register_general_commands(self.tree, self.state)
        register_team_commands(self.tree, self.team_service)
        register_lifecycle_events(
            self.client,
            self.repository,
            self.assets,
            self.voice_handler,
            self.running_lock,
            self.listen,
        )
        register_voice_events(self.client, self.voice_handler, self.listen)
        register_message_events(
            self.client,
            self.tree,
            self.settings,
            self.ai_service,
            self.team_service,
            self.listen,
        )

    async def start(self) -> None:
        async with self.client:
            dashboard_task = asyncio.create_task(
                self.dashboard.app.run_task(
                    host=self.settings.dashboard_host,
                    port=self.settings.dashboard_port,
                )
            )
            tasks = [dashboard_task]
            if self.settings.dashboard_admin_token:
                tasks.append(asyncio.create_task(self.scheduler.run()))
            try:
                await self.client.start(self.settings.bot_token)
            finally:
                self.listen.stop_all()
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)


def run() -> None:
    # Importing Replit with a configured database starts its background refresh timer.
    from replit import db

    settings = Settings.from_env()
    running_lock = settings.asset_root / "running.lock"
    running_lock.unlink(missing_ok=True)
    try:
        asyncio.run(BotApplication(settings, db).start())
    except Exception:
        traceback.print_exc()
        raise
    finally:
        running_lock.unlink(missing_ok=True)
