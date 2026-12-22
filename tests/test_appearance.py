import asyncio
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import pytest
from telegram import Message

import appearance
from admin import StyleEditor, StyleModal
from bot import AdminCog, Bridge
from config import Config
from dashboard import execute


def bridge(path):
    return Bridge(Config("", "", 10, state_file=str(path / "state.json")))


def message(text):
    return Message.de_json(dict(message_id=7, date=1700000000, text=text,
                                chat={"id": 42, "type": "private"},
                                **{"from": dict(id=42, is_bot=False, first_name="Alex", username="alex")}), None)


@pytest.mark.parametrize("template", ["{}", "{text}{text}", "{text.__class__}", "{text}{other}", "x"*500+"{text}"])
def test_invalid_template(template):
    with pytest.raises(ValueError):
        appearance.validate(dict(appearance.DEFAULT, template=template))


def test_styles(tmp_path):
    b = bridge(tmp_path)
    for mode in appearance.MODES:
        style = appearance.preset(mode)
        assert ("Ху Тао" if mode == "news" else "Всем привет!") in appearance.sample(b, style)
    style = dict(appearance.preset("custom"), template="{id}/{time}/{text}", id=True, time=True)
    assert b.build_content(message("{name}"), with_header=True, with_quote=False,
                           style=style).endswith("UTC/{name}")
    assert b.webhook_username(message("hey"), dict(style, name=False, username=False)) == "Telegram"
    assert b.build_content(message("hello"), with_header=True, with_quote=False) == "📢 **Alex** (@alex)\nhello"


def test_editor(tmp_path):
    async def scenario():
        b = bridge(tmp_path)
        await b.discord.add_cog(AdminCog(b))
        assert b.discord.tree.get_command("style")
        view = StyleEditor(b, 5)
        view.preview()
        assert StyleModal(view).template.default == appearance.DEFAULT["template"]
        interaction = Obj(user=Obj(id=5, guild_permissions=Obj(administrator=True)),
                          guild=Obj(get_channel_or_thread=lambda _: True),
                          response=Obj(edit_message=AsyncMock(), send_message=AsyncMock()))
        assert await view.interaction_check(interaction)
        view.draft = appearance.preset("embed")
        button = next(c for c in view.children if c.custom_id == "id")
        await button.callback(interaction)
        assert "123456789" in view.preview()["embed"].description
        assert appearance.current(b) == appearance.DEFAULT
        await view.commit.callback(interaction)
        assert appearance.current(bridge(tmp_path)) == view.draft
        view.stop()
        assert not await view.interaction_check(interaction)
        await b.discord.close()
    asyncio.run(scenario())


def test_embed_delivery_and_edit(tmp_path):
    async def scenario():
        b = bridge(tmp_path)
        style = dict(appearance.preset("embed"), color="#563412")
        await execute(b, dict(action="preview", value=style))
        assert appearance.current(b) == appearance.DEFAULT
        await execute(b, dict(action="appearance", value=style))
        edit = AsyncMock()
        channel = Obj(id=10, send=AsyncMock(return_value=Obj(id=99)),
                      get_partial_message=lambda mid: Obj(edit=edit))
        b.get_channel = AsyncMock(return_value=channel)
        b.collect_files = AsyncMock(return_value=([], []))
        await b.forward([message("hello")])
        embed = channel.send.await_args.kwargs["embed"]
        assert embed.color.value == 0x563412 and "hello" in embed.description
        appearance.save(b, appearance.DEFAULT, "test")
        await b.apply_edit(message("updated"))
        changed = edit.await_args.kwargs["embed"]
        assert changed.color == embed.color and "updated" in changed.description
    asyncio.run(scenario())


def test_webhook_embed_without_sender(tmp_path):
    async def scenario():
        b = bridge(tmp_path)
        b.cfg.use_webhook = True
        appearance.save(b, dict(appearance.preset("embed"), name=False, time=False), "test")
        hook = Obj(send=AsyncMock(return_value=Obj(id=44)))
        b.get_webhook = AsyncMock(return_value=hook)
        b.get_channel = AsyncMock(return_value=Obj(id=10))
        b.collect_files = AsyncMock(return_value=([], []))
        await b.forward([message("hello")])
        args = hook.send.await_args.kwargs
        assert args["username"] == "Telegram"
        assert args["embed"].description == "hello"
        assert "avatar_url" not in args
    asyncio.run(scenario())
