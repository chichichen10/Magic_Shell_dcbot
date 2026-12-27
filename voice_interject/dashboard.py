import asyncio
import hmac
import logging
import time
from dataclasses import asdict
from pathlib import Path

from quart import jsonify, render_template, request

from api_usage import ApiUsage
from fish import FishBalance
from .activity import activity
from .command import humans
from .scheduler import available_channels, permitted


class LocalStore:
    """Local test settings stay separate from the production Replit database."""
    def __init__(self, root):
        self.root = Path(root)

    def get(self, key):
        path = self.root / key
        return path.read_text(encoding="utf-8") if path.exists() else None

    def __setitem__(self, key, value):
        self.root.mkdir(exist_ok=True)
        temp = self.root / (key + ".tmp")
        temp.write_text(value, encoding="utf-8")
        temp.replace(self.root / key)


def mount(app, scheduler, *, token=None, local=False):
    logging.getLogger().addHandler(activity)
    if scheduler.command.usage is None:
        scheduler.command.usage = ApiUsage(scheduler.store)
    fish_balance = FishBalance()

    @app.get("/voice")
    async def voice_page():
        return await render_template("voice.html", local=local)

    @app.get("/api/voice/logs")
    @app.get("/api/voice/balance")
    @app.route("/api/voice", methods=["GET", "PUT"])
    async def voice_api():
        if local:
            if (request.remote_addr != "127.0.0.1" or request.host.split(":")[0] != "127.0.0.1"
                    or request.headers.get("X-Voice-Dashboard") != "1"):
                return jsonify(error="僅限本機操作。"), 403
        else:
            if not token:
                return jsonify(error="主機尚未設定 DASHBOARD_ADMIN_TOKEN。"), 503
            supplied = request.headers.get("Authorization", "")
            if not hmac.compare_digest(supplied.encode(), f"Bearer {token}".encode()):
                return jsonify(error="管理密碼不正確。"), 401
        if request.path == "/api/voice/balance":
            response = jsonify(await fish_balance.get(scheduler.command.fish_key))
            response.headers["Cache-Control"] = "no-store"
            return response
        if not scheduler.client.is_ready():
            return jsonify(error="機器人正在連線，請稍後重新整理。"), 503
        guilds = {str(g.id): g for g in scheduler.client.guilds if not g.unavailable}
        if not guilds:
            return jsonify(error="目前沒有可管理的伺服器。"), 404
        gid = request.args.get("guild")
        if gid is None and request.method == "GET":
            gid = next(iter(guilds))
        guild = guilds.get(gid)
        if not guild:
            return jsonify(error="找不到指定的伺服器。"), 404
        if request.path == "/api/voice/logs":
            scope = request.args.get("scope", "guild")
            if scope not in ("guild", "all"):
                return jsonify(error="日誌範圍錯誤。"), 400
            allowed = {g.id for g in guilds.values()} if scope == "all" else None
            data = activity.read(guild.id, request.args.get("after"), all_guilds=allowed)
            try:
                data["cost"] = await asyncio.to_thread(scheduler.command.usage.summary)
            except Exception:
                data["cost"] = None
            response = jsonify(data)
            response.headers["Cache-Control"] = "no-store"
            return response
        if request.method == "PUT":
            try:
                await scheduler.save(guild, await request.get_json(silent=True))
            except ValueError as exc:
                return jsonify(error=str(exc)), 400
        cfg = await scheduler.load(guild)
        session = scheduler.command.sessions.get(guild.id)
        running = bool(session and session.automatic)
        resident = scheduler.residents.get(guild.id)
        deadline = None if running else scheduler.deadlines.get(guild.id)
        remaining = max(0, deadline - time.monotonic()) if deadline is not None else None
        response = jsonify(
            guilds=[{"id": i, "name": g.name} for i, g in guilds.items()],
            guild=gid, settings=asdict(cfg), last=scheduler.results.get(guild.id),
            resident=resident.status(cfg, session) if resident else None,
            running=running, next_in=round(remaining) if remaining is not None else None,
            next_at=None if running else scheduler.next_at.get(guild.id),
            channels=[{"id": str(c.id), "name": c.name, "category": getattr(c.category, "name", ""),
                       "people": len(humans(c)), "permitted": permitted(c)}
                      for c in available_channels(guild)])
        response.headers["Cache-Control"] = "no-store"
        return response
