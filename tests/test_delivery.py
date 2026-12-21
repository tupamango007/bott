import asyncio
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

from bot import Bridge
from config import Config
from delivery import DeliveryQueue
from storage import State


async def drain(queue):
    worker = asyncio.create_task(queue.run())
    try:
        await asyncio.wait_for(queue.jobs.join(), 2)
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


def test_fifo_pending_and_failure():
    async def scenario():
        state = State(None)
        queue = DeliveryQueue(state, capacity=1)
        results = []

        async def send(value):
            results.append(value)
            if value == 1:
                await queue.submit([("dc", 1)], send, 99)
                raise ValueError("failed")

        await queue.submit([("dc", 1)], send, 1)
        await queue.submit([("dc", 1)], send, 99)
        waiting = asyncio.create_task(queue.submit([("dc", 2)], send, 2))
        await asyncio.sleep(0)
        assert not waiting.done()
        worker = asyncio.create_task(queue.run())
        await asyncio.wait_for(waiting, 2)
        await asyncio.wait_for(queue.jobs.join(), 2)
        await queue.submit([("dc", 1)], send, 3)
        await asyncio.wait_for(queue.jobs.join(), 2)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        assert results == [1, 2, 3]
        assert state.stats["duplicates"] == 2
        assert state.stats["errors"] == 1
        assert not queue.pending

    asyncio.run(scenario())


def bridge(tmp_path):
    cfg = Config("", "", 10, state_file=str(tmp_path / "state.json"),
                 two_way=True, album_timeout=0)
    return Bridge(cfg)


def test_album_and_edits(tmp_path):
    async def scenario():
        b = bridge(tmp_path)
        b.accepts = lambda msg: True
        b.check_rate = AsyncMock(return_value=True)
        b.blocked_reason = lambda msg: None
        calls = []

        async def forward(msgs):
            calls.append([(m.chat.id, m.message_id) for m in msgs])

        async def edit(msg):
            calls.append("edit")

        b.forward = forward
        b.apply_edit = edit
        for chat, mid in [(1, 2), (1, 2), (1, 1), (2, 1)]:
            msg = Obj(chat=Obj(id=chat), message_id=mid, media_group_id="album")
            await b.on_tg_message(Obj(effective_message=msg), None)
        await asyncio.gather(*(entry["task"] for entry in b.albums.values()))
        await b.on_tg_edit(Obj(effective_message=msg), None)
        await drain(b.delivery)
        assert calls == [[(1, 1), (1, 2)], [(2, 1)], "edit"]
        assert b.state.stats["duplicates"] == 1

    asyncio.run(scenario())


def test_discord_reply_and_restart(tmp_path):
    async def scenario():
        b = bridge(tmp_path)
        b.state.link(1, 2, 10, 11)
        b.telegram_ready = True
        send = AsyncMock(return_value=Obj(message_id=3))
        b.tg_app = Obj(bot=Obj(send_message=send))
        msg = Obj(id=12, channel=Obj(id=10), reference=Obj(message_id=11),
                  author=Obj(display_name="user"), clean_content="hello",
                  attachments=[], add_reaction=AsyncMock())
        await b.relay_to_telegram(msg)
        await b.relay_to_telegram(msg)
        await drain(b.delivery)
        send.assert_awaited_once()
        b.state.save()
        restored = bridge(tmp_path)
        assert restored.delivery.duplicate(("dc", 12))
        assert restored.delivery.duplicate(("tg", 1, 2))
        assert not restored.delivery.duplicate(("tg", 2, 2))

    asyncio.run(scenario())


def test_partial_delivery_keeps_first_link(tmp_path):
    async def scenario():
        b = bridge(tmp_path)
        b.accepts = lambda msg: True
        b.check_rate = AsyncMock(return_value=True)
        b.blocked_reason = lambda msg: None
        b.collect_files = AsyncMock(return_value=([], []))
        b.reference_for = b.webhook_username = lambda msg: None
        b.build_content = lambda *args, **kwargs: "hello " * 500
        send = AsyncMock(side_effect=[Obj(id=20), RuntimeError("second chunk")])
        b.get_channel = AsyncMock(return_value=Obj(id=10, send=send))
        msg = Obj(chat=Obj(id=1), message_id=3, media_group_id=None, text="hello")
        update = Obj(effective_message=msg)
        await b.on_tg_message(update, None)
        await b.on_tg_message(update, None)
        await drain(b.delivery)
        assert send.await_count == 2
        assert b.state.get_dc(1, 3)["m"] == 20
        assert b.state.stats["errors"] == 1
        await b.on_tg_message(update, None)
        assert b.state.stats["duplicates"] == 2
        b.check_rate.assert_awaited_once()

    asyncio.run(scenario())
