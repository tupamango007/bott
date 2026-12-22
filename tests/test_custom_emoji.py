import asyncio
import gzip
import io
import json
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import discord
from PIL import Image
from telegram import MessageEntity

from bot import message_body
from custom_emoji import EmojiCache, convert
from formatting import entities_to_markdown, split_message
from news import clean


def entity(offset, key):
    return MessageEntity("custom_emoji", offset, 2, custom_emoji_id=key)


def webp():
    stream = io.BytesIO()
    Image.new("RGBA", (256, 256), "red").save(stream, "WEBP")
    return stream.getvalue()


def test_utf16_and_markup():
    text = "😀 C1🍋 C0🍋"
    entities = [MessageEntity("bold", 3, 9), entity(5, "1"), entity(10, "2")]
    msg = Obj(text=None, caption=text, caption_entities=entities)
    assert message_body(msg, True, {"1": "<:tg_1:11>", "2": "<a:tg_2:22>"}) == (
        "😀 **C1<:tg_1:11> C0<a:tg_2:22>**")
    assert message_body(msg, True) == "😀 **C1🍋 C0🍋**"
    assert split_message("abcde<a:tg_2:22>", 12) == ["abcde", "<a:tg_2:22>"]


def test_footer():
    text = "Источник: Helios, HYB\n\n\n❤ GI News"
    offset = text.index(" GI")
    result = entities_to_markdown(text, [MessageEntity("bold", offset, 1),
                                         MessageEntity("bold", offset+1, 7)])
    assert "** **" not in result
    assert clean(result) == "Источник: Helios, HYB"
    assert clean("Новости\n<:tg_1:101>**GI News**<a:tg_2:102>") == "Новости"
    assert entities_to_markdown("⚪\ufffc Источник", []) == "⚪ Источник"


def test_application_cache():
    async def scenario():
        msg = Obj(text="🍋🍋", entities=[entity(0, "123"), entity(2, "123")])
        sticker = Obj(file_id="file", file_size=200, custom_emoji_id="123", thumbnail=None)
        bot = Obj(get_custom_emoji_stickers=AsyncMock(return_value=[sticker]),
                  get_file=AsyncMock(return_value=Obj(download_as_bytearray=AsyncMock(return_value=webp()))))
        client = Obj(fetch_application_emojis=AsyncMock(return_value=[]),
                     create_application_emoji=AsyncMock(return_value="<:tg_123:333>"))
        bridge = Obj(tg_app=Obj(bot=bot), discord=client)
        cache = EmojiCache()
        assert await cache.resolve(msg, bridge, {"emoji": False}) == {}
        for _ in range(2):
            assert await cache.resolve(msg, bridge, {}) == {"123": "<:tg_123:333>"}
        bot.get_custom_emoji_stickers.assert_awaited_once_with(custom_emoji_ids=["123"])
        image = client.create_application_emoji.await_args.kwargs["image"]
        assert Image.open(io.BytesIO(image)).size == (128, 128)
        emoji = discord.Emoji(guild=discord.Object(id=0), state=None, data=dict(id=333, name="tg_123"))
        client.fetch_application_emojis.return_value = [emoji]
        assert await EmojiCache().resolve(msg, bridge, {}) == {"123": "<:tg_123:333>"}
        assert client.create_application_emoji.await_count == 1
        client.fetch_application_emojis.side_effect = TimeoutError()
        assert await EmojiCache().resolve(msg, bridge, {}) == {}
    asyncio.run(scenario())


def test_tgs():
    doc = dict(v="5.7.4", fr=30, ip=0, op=30, w=100, h=100, assets=[], layers=[
        dict(ty=1, ind=1, sw=50, sh=50, sc="#ff0000", ip=0, op=15, st=0,
             ks=dict(o=dict(k=100), r=dict(k=0), p=dict(k=[25,25]), a=dict(k=[0,0]), s=dict(k=[100,100])))])
    data = convert(gzip.compress(json.dumps(doc).encode()))
    assert data and data.startswith(b"GIF") and len(data) <= 256 * 1024


def test_forward_and_edit(tmp_path):
    from bot import Bridge
    from config import Config
    from telegram import Message

    def msg(text):
        return Message.de_json({"message_id": 1, "date": 1700000000, "text": text,
                                "entities": [{"type": "custom_emoji", "offset": 0, "length": 2,
                                              "custom_emoji_id": "123"}],
                                "chat": {"id": 5, "type": "private"}}, None)

    async def scenario():
        b = Bridge(Config("", "", 10, state_file=str(tmp_path / "state.json")))
        edit = AsyncMock()
        channel = Obj(id=10, send=AsyncMock(return_value=Obj(id=12)),
                      get_partial_message=lambda n: Obj(edit=edit))
        b.get_channel = AsyncMock(return_value=channel)
        b.collect_files = AsyncMock(return_value=([], []))
        b.emoji_cache.resolve = AsyncMock(return_value={"123": "<:tg_123:333>"})
        await b.forward([msg("🍋 тест")])
        assert "<:tg_123:333> тест" in channel.send.await_args.kwargs["content"]
        await b.apply_edit(msg("🍋 правка"))
        assert "<:tg_123:333> правка" in edit.await_args.kwargs["content"]
    asyncio.run(scenario())


def test_diagnostics():
    async def scenario():
        cache = EmojiCache()
        msg = Obj(text="🍋", entities=[])
        await cache.resolve(msg, None, {})
        assert "не передал ID" in cache.last
        msg.entities = [entity(0, "123")]
        await cache.resolve(msg, None, {}, webhook=True)
        assert "вебхук" in cache.last
        client = Obj(fetch_application_emojis=AsyncMock(side_effect=TimeoutError()))
        await cache.resolve(msg, Obj(discord=client), {})
        assert "списка Discord" in cache.last and "0 из 1" in cache.last
        assert msg.text not in cache.last
    asyncio.run(scenario())


def test_host_without_child_processes(monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError()

    monkeypatch.setattr("custom_emoji.subprocess.run", denied)
    source = webp()
    assert convert(source, small=True) == source
    assert convert(source).startswith(b"\x89PNG")

    async def scenario():
        ids = [str(i) for i in range(15)]
        entities = [entity(i*2, key) for i, key in enumerate(ids)]
        msg = Obj(text="🍋"*15, entities=entities)
        thumb = Obj(file_id="thumb", file_size=150, width=100, height=100)
        stickers = [Obj(file_id="main", file_size=100, custom_emoji_id=k, thumbnail=thumb) for k in ids]

        async def download(key):
            data = source if key == "thumb" else b"\x1f\x8b"
            return Obj(download_as_bytearray=AsyncMock(return_value=data))

        bot = Obj(get_custom_emoji_stickers=AsyncMock(return_value=stickers), get_file=download)
        client = Obj(fetch_application_emojis=AsyncMock(return_value=[]),
                     create_application_emoji=AsyncMock(return_value="<:tg_1:111>"))
        bridge = Obj(tg_app=Obj(bot=bot), discord=client)
        cache = EmojiCache()
        assert len(await cache.resolve(msg, bridge, {})) == 15
        assert client.create_application_emoji.await_count == 15
        for sticker in stickers:
            sticker.thumbnail = None
        cache = EmojiCache()
        assert await cache.resolve(msg, bridge, {}) == {}
        assert "конвертация TGS: PermissionError ×15" in cache.last
        bot.get_file = AsyncMock(side_effect=TimeoutError())
        await cache.resolve(msg, bridge, {})
        assert "Telegram getFile: TimeoutError ×15" in cache.last

    asyncio.run(scenario())
