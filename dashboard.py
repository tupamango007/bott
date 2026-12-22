"""Административный интерфейс. Обращения к мосту выполняются в его цикле asyncio."""
import asyncio
import hmac
from concurrent.futures import TimeoutError
from datetime import datetime, timedelta, timezone

import discord
import appearance
from flask import abort, jsonify, render_template, request

from admin import OPTIONS, trusted


def snapshot(b):
    today = datetime.now(timezone.utc).date()
    days = [(today - timedelta(days=i)).isoformat() for i in reversed(range(7))]
    return dict(appearance=appearance.current(b), health=b.health(), stats=b.state.stats.copy(),
                daily=[dict(day=d, **b.state.daily.get(d, {})) for d in days],
                settings={k: getattr(b.cfg, k) for k in OPTIONS},
                routes=[[str(k), str(v)] for k, v in b.cfg.routes.items()],
                topics=[[f"{c}/{t}", str(thread)] for (c, t), thread in b.cfg.topics.items()
                        if b.state.route_changes.get(str(c), True) is not None],
                default=str(b.cfg.discord_channel_id or ""),
                mutes=[[k, v] for k, v in b.state.mutes.items() if b.controls.muted(k)],
                banned=sorted(b.state.banned), words=b.state.ignore_words.copy())


def integer(data, key):
    value = data.get(key)
    if not isinstance(value, str) or len(value) > 21:
        raise ValueError
    return int(value)


async def execute(b, data):
    if data is None:
        return snapshot(b)
    if not isinstance(data, dict):
        raise ValueError
    action = data.get("action")
    value = data.get("value")
    if action in ("preview", "appearance"):
        style = appearance.validate(value)
        if action == "preview":
            return {"text": appearance.sample(b, style)}
        return appearance.save(b, style, "web")
    if action == "pause" and type(value) is bool:
        if b.state.paused != value:
            (b.cmd_pause if value else b.cmd_resume)("Web")
    elif action == "setting" and type(value) is bool and isinstance(data.get("key"), str) and data["key"] in OPTIONS:
        key = data["key"]
        if getattr(b.cfg, key) != value:
            b.controls.toggle(key, "web")
    elif action in ("mute", "unmute"):
        minutes = integer(data, "minutes") if action == "mute" else None
        return b.controls.mute(integer(data, "user"), minutes, "web")
    elif action in ("route", "unroute"):
        channel = None
        if action == "route":
            channel = b.discord.get_channel(integer(data, "channel"))
            if not isinstance(channel, discord.TextChannel) or not trusted(b, channel.guild):
                raise ValueError
            permissions = channel.permissions_for(channel.guild.me)
            if not (permissions.view_channel and permissions.send_messages and permissions.attach_files):
                raise ValueError
        return b.controls.route(integer(data, "chat"), channel.id if channel else None, "web")
    elif action in ("ban", "unban"):
        user = integer(data, "user")
        if not 0 < user < 2**52:
            raise ValueError
        return (b.cmd_ban if action == "ban" else b.cmd_unban)(user, "Web")
    elif action in ("addword", "removeword") and isinstance(value, str) and 0 < len(value.strip()) <= 100:
        return (b.cmd_addword if action == "addword" else b.cmd_removeword)(value, "Web")
    else:
        raise ValueError
    return "Изменено в памяти, ожидается запись на диск" if b.state.dirty else "Сохранено"


def register(app, bridge, loop):
    token = bridge.cfg.panel_token
    if not token:
        return

    @app.after_request
    def headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/admin")
    def admin_page():
        return render_template("admin.html")

    @app.route("/admin/api", methods=["GET", "POST"])
    def api():
        auth = request.headers.get("Authorization", "").encode()
        if not hmac.compare_digest(auth, ("Bearer " + token).encode()):
            abort(401)
        data = None
        if request.method == "POST":
            if not request.content_length or request.content_length > 4096:
                abort(413)
            data = request.get_json()
            if not isinstance(data, dict):
                abort(400)
        future = asyncio.run_coroutine_threadsafe(execute(bridge, data), loop)
        try:
            return jsonify(future.result(timeout=5))
        except ValueError:
            abort(400)
        except TimeoutError:
            future.cancel()
            abort(503)
