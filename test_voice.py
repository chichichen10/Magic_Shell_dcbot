"""Local, single-speaker smoke test. Does not start the production bot."""
import argparse
import asyncio
import atexit
import logging
import os
import tempfile
from pathlib import Path

import discord

from voice_interject.command import ListenCommand, humans


def setting(name, default=None):
    path = Path(__file__).with_name(".env")
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == name and value.strip():
                return value.strip().strip("\"'")
    return os.getenv(name, default)


def token():
    value = setting("BOT_TOKEN")
    if not value:
        raise SystemExit("請先設定 BOT_TOKEN。")
    return value


def save_sample(data):
    with tempfile.NamedTemporaryFile(dir=Path(__file__).parent / ".venv",
                                     prefix="listen-", suffix=".wav", delete=False) as f:
        path = Path(f.name)
        atexit.register(path.unlink, missing_ok=True)
        f.write(data)
    asyncio.get_running_loop().call_later(600, path.unlink, True)
    print(f"Temporary sample: {path.name}", flush=True)


def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--diagnose-user", type=int)
    modes.add_argument("--stt-user", type=int)
    modes.add_argument("--reply-user", type=int)
    parser.add_argument("--dashboard", action="store_true")
    args = parser.parse_args()
    user_id = args.diagnose_user or args.stt_user or args.reply_user
    logging.basicConfig(level=logging.INFO)
    intents = discord.Intents.none()
    intents.guilds = intents.voice_states = True
    intents.guild_messages = True
    client = discord.Client(intents=intents)
    command = ListenCommand(save_sample if args.diagnose_user else None,
                            api_key=setting("OPEN_AI_API_KEY") if args.stt_user or args.reply_user else None,
                            reference=setting("FISH_REFERENCE_ID"),
                            chat_model=setting("VOICE_CHAT_MODEL"),
                            model=setting("STT_MODEL"))

    @client.event
    async def on_ready():
        print(f"Ready: {client.user} ({len(client.guilds)} guilds). Solo !listen only.", flush=True)

    @client.event
    async def on_message(message):
        if not message.guild or message.author.bot or (user_id and message.author.id != user_id):
            return
        prefix = next((p for p in (f"<@{client.user.id}>", f"<@!{client.user.id}>")
                       if message.content.startswith(p)), None)
        if not prefix:
            return
        cmd = message.content.removeprefix(prefix).strip().lower()
        if cmd in ("!listen", "!listen stt", "!listen reply"):
            state = message.author.voice
            if not state or not state.channel or humans(state.channel) != {message.author.id}:
                await message.channel.send("本機測試限單人，請先加入只有你一位真人的語音頻道。")
                return
            if args.reply_user and cmd == "!listen reply" and message.guild.id not in command.sessions:
                command.fish_key = setting("FISH_AUDIO_API_KEY")
        if await command.handle(message, prefix=prefix):
            print("Processed a voice test command.", flush=True)

    @client.event
    async def on_voice_state_update(member, before, after):
        await command.voice_changed(member, before, after)

    @client.event
    async def on_disconnect():
        command.stop_all()

    if not args.dashboard:
        client.run(token(), log_handler=None)
        return
    if not args.reply_user:
        parser.error("--dashboard requires --reply-user")

    from quart import Quart
    from voice_interject.dashboard import LocalStore, mount
    from voice_interject.scheduler import Scheduler

    command.fish_key = setting("FISH_AUDIO_API_KEY")
    root = Path(__file__).resolve().parent
    app = Quart(__name__)
    scheduler = Scheduler(client, command, LocalStore(root / ".voice-settings"))
    mount(app, scheduler, local=True)

    async def serve():
        async with client:
            await asyncio.gather(client.start(token()), scheduler.run(),
                                 app.run_task(host="127.0.0.1", port=8765))
    asyncio.run(serve())


if __name__ == "__main__":
    main()
