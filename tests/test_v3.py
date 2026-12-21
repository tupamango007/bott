import asyncio
import secrets
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import pytest
from flask import Flask

from bot import Bridge
from config import Config, ConfigError, topic_routes
from dashboard import register, snapshot


def build(path):
    cfg = Config("", "", 10, state_file=str(path / "state.json"), two_way=True,
                 topics=topic_routes("-1001:15:501,-1001:16:502"), reactions=True)
    b = Bridge(cfg)
    b.telegram_ready = True
    b.discord = Obj(is_ready=lambda: True, user=Obj(id=77))
    b.tg_app = Obj(bot=Obj(send_message=AsyncMock(return_value=Obj(message_id=55)),
                           send_photo=AsyncMock(), set_message_reaction=AsyncMock()))
    return b


def test_topics(tmp_path):
    for value in ("bad", "-2:0:1", "-2:3:4,-2:3:5", "-2:3:4,-2:4:4"):
        with pytest.raises(ConfigError):
            topic_routes(value)
    b = build(tmp_path)
    msg = Obj(chat=Obj(id=-1001, type="supergroup"), is_topic_message=True,
              message_thread_id=15, sender_chat=None, from_user=None)
    assert b.accepts(msg) and b.destination(msg) == 501
    msg.message_thread_id = 17
    assert not b.accepts(msg)
    b.state.link(-1001, 21, 501, 42, topic=15)
    b.state.save()
    b = build(tmp_path)
    photo = Obj(content_type="image/jpeg", size=10, read=AsyncMock(return_value=b"x"))
    reply = Obj(channel=Obj(id=502), id=43, reference=Obj(message_id=42),
                author=Obj(display_name="author"), clean_content="test",
                attachments=[photo], add_reaction=AsyncMock())
    asyncio.run(b.send_reply(reply))
    b.tg_app.bot.send_message.assert_not_awaited()
    reply.channel.id = 501
    asyncio.run(b.send_reply(reply))
    for send in (b.tg_app.bot.send_message, b.tg_app.bot.send_photo):
        assert send.await_args.kwargs["message_thread_id"] == 15
    assert b.state.get_dc(-1001, 55)["topic"] == 15


def test_reactions(tmp_path):
    async def scenario():
        b = build(tmp_path)
        b.state.link(-1001, 21, 501, 42, topic=15)
        remote = Obj(add_reaction=AsyncMock(), remove_reaction=AsyncMock())
        b.get_channel = AsyncMock(return_value=Obj(get_partial_message=lambda n: remote))
        event = Obj(chat=Obj(id=-1001), message_id=21, user=Obj(id=5, is_bot=False),
                    new_reaction=[Obj(emoji="👍")])
        update = Obj(message_reaction=event)
        await b.reactions.telegram(update, None)
        remote.add_reaction.assert_awaited_once_with("👍")
        event.new_reaction = []
        await b.reactions.telegram(update, None)
        remote.remove_reaction.assert_awaited_once_with("👍", b.discord.user)
        dc = Obj(channel_id=501, message_id=42, user_id=77, emoji=Obj(name="❤️", id=None))
        send = b.tg_app.bot.set_message_reaction
        await b.reactions.discord(dc, True)
        send.assert_not_awaited()
        dc.user_id = 4
        await b.reactions.discord(dc, True)
        send.assert_awaited_once_with(chat_id=-1001, message_id=21, reaction=["❤"])
        dc.user_id = 3
        await b.reactions.discord(dc, False)
        assert send.await_count == 1
        dc.user_id = 4
        await b.reactions.discord(dc, False)
        assert send.await_args.kwargs["reaction"] == []
        b.state.paused = True
        await b.reactions.discord(dc, True)
        assert send.await_count == 2
        b.state.save()
        assert snapshot(build(tmp_path))["daily"][-1]["reactions"] == 4

    asyncio.run(scenario())


def test_dashboard(tmp_path):
    async def scenario():
        b = build(tmp_path)
        app = Flask("dashboard")
        loop = asyncio.get_running_loop()
        register(app, b, loop)
        assert app.test_client().get("/admin").status_code == 404
        app = Flask("dashboard")
        b.cfg.panel_token = secrets.token_hex(24)
        register(app, b, loop)
        client = app.test_client()
        assert client.get("/admin").status_code == 200
        assert client.get("/admin/api").status_code == 401
        assert client.post("/admin/api", json={"action": "pause", "value": True}).status_code == 401
        headers = {"Authorization": "Bearer " + b.cfg.panel_token}
        result = await asyncio.to_thread(client.get, "/admin/api", headers=headers)
        assert len(result.json["daily"]) == 7
        assert b.cfg.panel_token not in result.text
        for key, status in [("telegram_token", 400), ("reactions", 200)]:
            data = {"action": "setting", "key": key, "value": False}
            response = await asyncio.to_thread(client.post, "/admin/api", headers=headers, json=data)
            assert response.status_code == status
        assert not build(tmp_path).cfg.reactions

    asyncio.run(scenario())
