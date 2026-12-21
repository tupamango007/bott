import asyncio
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import pytest

from admin import Panel, card
from bot import AdminCog, Bridge
from config import Config


def make_bridge(path, backend="json"):
    return Bridge(Config("", "", 10, state_file=str(path / "state.json"),
                         storage_backend=backend, routes={-5: 11}, allowed_chats=[-5]))


@pytest.mark.parametrize("backend", ["json", "sqlite"])
def test_settings_routes_restart(tmp_path, backend):
    b = make_bridge(tmp_path, backend)
    b.controls.toggle("two_way", 7)
    b.controls.toggle("strip_links", 7)
    b.controls.toggle("use_webhook", 7)
    b.controls.route(-8, 15, 7)
    b.controls.route(-5, None, 7)
    b = make_bridge(tmp_path, backend)
    assert b.cfg.two_way and not b.cfg.strip_links and b.cfg.use_webhook
    assert b.cfg.discord_channels == {10, 15}
    assert not b.chat_allowed(Obj(id=-5, type="group"))
    assert b.chat_allowed(Obj(id=-8, type="group"))
    b.controls.route(-5, 16, 7)
    assert b.target_channel_id(-5) == 16
    assert "отрицательный" in b.controls.route(123, 10, 7)


def test_route_busy(tmp_path):
    b = make_bridge(tmp_path)
    b.state.link(-5, 1, 11, 42)
    for job in [{"kind": "forward", "keys": [("tg", -5, 1)]},
                {"kind": "edit", "keys": [], "messages": [{"chat": {"id": -5}}]},
                {"kind": "reply", "keys": [["dc", 43]], "reference": 42}]:
        b.state.outbox = [job]
        assert "Дождитесь" in b.controls.route(-5, 20, 7)
        assert b.target_channel_id(-5) == 11


def test_moderation(tmp_path, monkeypatch):
    monkeypatch.setattr("admin.time.time", lambda: 1000)
    b = make_bridge(tmp_path)
    msg = Obj(sender_chat=None, chat=Obj(type="group", id=-5),
              from_user=Obj(id=12, full_name="a", username=None, is_bot=False))
    assert b.accepts(msg)
    b.controls.mute(12, 0, 7)
    assert b.accepts(msg)
    b.controls.mute(12, 1, 7)
    b = make_bridge(tmp_path)
    assert not b.accepts(msg)
    monkeypatch.setattr("admin.time.time", lambda: 1061)
    assert b.accepts(msg)
    b.controls.mute(12, 20, 7)
    b.state.ban(12)
    b.controls.mute(12, None, 7)
    assert not b.controls.muted(12)
    assert not b.accepts(msg)


def test_discord_panel_and_commands(tmp_path):
    async def scenario():
        b = make_bridge(tmp_path)
        cog = AdminCog(b)
        await b.discord.add_cog(cog)
        names = {cmd.name for cmd in b.discord.tree.get_commands()}
        assert {"panel", "settings", "route", "unroute", "routes", "mute", "unmute", "mutelist"} <= names
        guild = Obj(get_channel_or_thread=lambda n: n == 10)
        user = Obj(id=7, guild_permissions=Obj(administrator=True))
        response = Obj(send_message=AsyncMock(), edit_message=AsyncMock())
        view = Panel(b, 7)
        i = Obj(user=user, guild=guild, response=response)
        assert await view.interaction_check(i)
        await view.two_way.callback(i)
        response.edit_message.assert_awaited_once()
        assert b.cfg.two_way
        user.guild_permissions.administrator = False
        assert not await view.interaction_check(i)
        user.guild_permissions.administrator = True
        user.id = 8
        assert not await view.interaction_check(i)
        user.id = 7
        guild.get_channel_or_thread = lambda n: None
        assert not await view.interaction_check(i)
        assert not await cog.cog_check(Obj(command=Obj(name="route"), guild=guild))
        for page in ("Статистика", "Маршруты", "Настройки", "Панель управления"):
            assert 0 < len(card(b, page)) < 6000
        view.stop()
        await b.discord.close()

    asyncio.run(scenario())
