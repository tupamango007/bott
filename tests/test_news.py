import asyncio
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

from telegram import Message

import appearance
import news
from admin import StyleEditor
from bot import Bridge, original_link
from config import Config


def post(mid=1, source="example", caption="", video=False):
    data = {"message_id": mid, "date": 1700000000, "chat": {"id": 42, "type": "private"},
            "from": {"id": 42, "first_name": "Автор", "is_bot": False},
            "forward_origin": {"type": "channel", "date": 1700000000, "message_id": mid,
                               "chat": {"id": -10012, "type": "channel", "username": source,
                                        "title": "Скрытый канал"}}}
    if video:
        data["video"] = {"file_id": "video", "file_unique_id": str(mid), "file_size": 50000000,
                         "width": 640, "height": 360, "duration": 30,
                         "thumbnail": {"file_id": "thumb", "file_unique_id": "t",
                                       "width": 100, "height": 100, "file_size": 123}}
        data["caption"] = caption
    else:
        data["text"] = caption
    return Message.de_json(data, None)


def setup_bridge(path):
    b = Bridge(Config("", "", 10, state_file=str(path / "state.json")))
    appearance.save(b, appearance.preset("news"), "test")
    b.tg_app = Obj(bot=Obj(get_file=AsyncMock(return_value=Obj(
        file_size=123, download_as_bytearray=AsyncMock(return_value=b"preview")))))
    sent = Obj(id=99, add_reaction=AsyncMock())
    channel = Obj(id=10, send=AsyncMock(return_value=sent))
    b.get_channel = AsyncMock(return_value=channel)
    return b, channel, sent


def test_news_album(tmp_path):
    async def scenario():
        b, channel, sent = setup_bridge(tmp_path)
        caption = "Утечка: отряды Ху Тао\nИсточник: shinokoleaks\n📢 Подпишись на канал"
        msgs = [post(i, caption=caption if i == 1 else "", video=True) for i in range(1, 5)]
        await b.forward(msgs)
        await asyncio.gather(*b.tasks)
        channel.send.assert_awaited_once()
        data = channel.send.await_args.kwargs
        assert "Источник: shinokoleaks" in data["content"]
        assert "Утечки" in data["content"]
        for unwanted in ("Автор", "Скрытый канал", "Подпишись", "лимита"):
            assert unwanted not in data["content"]
        assert [x.url for x in data["view"].children] == [original_link(msgs[0])] + [
            f"https://t.me/example/{i}" for i in range(1, 5)]
        assert len(data["files"]) == 4 and all(f.spoiler for f in data["files"])
        assert all(call.args == ("thumb",) for call in b.tg_app.bot.get_file.await_args_list)
        assert sent.add_reaction.await_count == 3
        assert b.state.stats["files_skipped"] == 4
        editor = StyleEditor(b, 5)
        assert "Ху Тао" in editor.preview()["content"]
        assert all(not c.disabled for c in editor.children if c.custom_id in news.OPTIONS)
        editor.stop()

    asyncio.run(scenario())


def test_filters_and_duplicates(tmp_path):
    async def scenario():
        b, channel, _ = setup_bridge(tmp_path)
        b.cfg.news_sources = ["allowed"]
        await b.forward([post(1, "other", "Новость")])
        channel.send.assert_not_awaited()
        await b.forward([post(2, "allowed", "Событие в игре")])
        await asyncio.gather(*b.tasks)
        assert "События" in channel.send.await_args.kwargs["content"]
        b.state.save()
        restored, channel, _ = setup_bridge(tmp_path)
        await restored.forward([post(3, "other", "Событие в игре")])
        channel.send.assert_not_awaited()
        assert restored.state.stats["duplicates"] == 1
        assert news.source_allowed(post(), ["-10012"])
        assert news.category("Новые отряды") == "Персонажи"
        assert news.category("Обновление") == "Новости"
        assert news.compress(b"broken", 5000, 1000) is None
    asyncio.run(scenario())


def test_legacy_style_and_no_ffmpeg(monkeypatch):
    legacy = {key: value for key, value in appearance.DEFAULT.items() if key not in appearance.EXTRA}
    assert appearance.validate(legacy) == appearance.DEFAULT
    monkeypatch.setattr(news.shutil, "which", lambda name: None)
    assert news.compress(b"video", 20, 10_000_000) is None
    assert news.clean("Источник: @author\nПодписаться на канал") == "Источник: @author"
    assert news.fingerprint([post(caption="Текст")], 1, True) != news.fingerprint(
        [post(caption="Текст")], 2, True)
