import asyncio
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import pytest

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


def bridge(tmp_path, backend="auto"):
    cfg = Config("", "", 10, state_file=str(tmp_path / "state.json"),
                 two_way=True, album_timeout=0, storage_backend=backend)
    return Bridge(cfg)


def test_album_and_edits(tmp_path):
    async def scenario():
        b = bridge(tmp_path)
        b.accepts = lambda msg: True
        b.blocked_reason = lambda msg: None
        calls = []

        async def forward(msgs):
            calls.append([(m.chat.id, m.message_id) for m in msgs])

        async def edit(msg):
            calls.append("edit")

        b.forward = forward
        b.apply_edit = edit
        for chat, mid in [(1, 2), (1, 2), (1, 1), (2, 1)]:
            msg = Obj(chat=Obj(id=chat), message_id=mid, media_group_id="album", to_dict=lambda: {})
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
        b.blocked_reason = lambda msg: None
        b.collect_files = AsyncMock(return_value=([], []))
        b.reference_for = b.webhook_username = lambda msg: None
        b.build_content = lambda *args, **kwargs: "hello " * 500
        send = AsyncMock(side_effect=[Obj(id=20), RuntimeError("second chunk")])
        b.get_channel = AsyncMock(return_value=Obj(id=10, send=send))
        msg = Obj(chat=Obj(id=1), message_id=3, media_group_id=None, text="hello", to_dict=lambda: {})
        update = Obj(effective_message=msg)
        await b.on_tg_message(update, None)
        await b.on_tg_message(update, None)
        await drain(b.delivery)
        assert send.await_count == 2
        assert b.state.get_dc(1, 3)["m"] == 20
        assert b.state.stats["errors"] == 1
        await b.on_tg_message(update, None)
        assert b.state.stats["duplicates"] == 2

    asyncio.run(scenario())


@pytest.mark.parametrize("backend", ["json", "sqlite"])
def test_replay_telegram_after_restart(tmp_path, backend):
    from telegram import Message

    async def scenario():
        b = bridge(tmp_path, backend)
        msg = Message.de_json({"message_id": 7, "date": 1700000000, "text": "test",
                               "chat": {"id": 5, "type": "private"}}, None)
        await b.enqueue_forward([("tg", 5, 7)], [msg])
        await b.on_tg_edit(Obj(effective_message=msg), None)
        restored = bridge(tmp_path, backend)
        restored.tg_app = Obj(bot=None)
        restored.forward = AsyncMock()
        restored.apply_edit = AsyncMock()
        assert restored.delivery.duplicate(("tg", 5, 7))
        await drain(restored.delivery)
        assert restored.forward.await_args.args[0][0].text == "test"
        assert restored.apply_edit.await_args.args[0].message_id == 7
        assert not bridge(tmp_path, backend).state.outbox

    asyncio.run(scenario())


def test_resume_reply_after_interruption(tmp_path):
    async def scenario():
        b = bridge(tmp_path)
        b.state.link(1, 2, 10, 11)
        b.telegram_ready = True
        started = asyncio.Event()

        async def stalled():
            started.set()
            await asyncio.Event().wait()

        att = Obj(size=1, content_type="image/png", read=stalled)
        msg = Obj(id=12, channel=Obj(id=10), reference=Obj(message_id=11),
                  author=Obj(display_name="user"), clean_content="hello",
                  attachments=[att], add_reaction=AsyncMock())
        bot = Obj(send_message=AsyncMock(return_value=Obj(message_id=3)), send_photo=AsyncMock())
        b.tg_app = Obj(bot=bot)
        await b.relay_to_telegram(msg)
        worker = asyncio.create_task(b.delivery.run())
        await asyncio.wait_for(started.wait(), 2)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        restored = bridge(tmp_path)
        restored.telegram_ready = True
        restored.tg_app = b.tg_app
        restored.get_channel = AsyncMock(return_value=Obj(fetch_message=AsyncMock(return_value=msg)))
        att.read = AsyncMock(return_value=b"content")
        await drain(restored.delivery)
        bot.send_message.assert_awaited_once()
        bot.send_photo.assert_awaited_once()
        assert not bridge(tmp_path).state.outbox

    asyncio.run(scenario())


def test_backoff_and_permanent_failure(monkeypatch):
    from telegram.error import BadRequest, NetworkError, RetryAfter
    from unittest.mock import call

    async def scenario():
        sleep = AsyncMock()
        monkeypatch.setattr(asyncio, "sleep", sleep)
        q = DeliveryQueue(State(None))
        handler = AsyncMock(side_effect=[NetworkError("offline"), RetryAfter(12), None])
        await q.execute(handler, None)
        assert sleep.await_args_list == [call(1), call(12)]
        assert q.state.stats["retries"] == 2
        bad = AsyncMock(side_effect=BadRequest("invalid"))
        await q.execute(bad, None)
        bad.assert_awaited_once()
        timeout = AsyncMock(side_effect=TimeoutError())
        await q.execute(timeout, None)
        assert timeout.await_count == 4
        assert q.state.stats["errors"] == 2

    asyncio.run(scenario())


def test_discord_status_codes_and_partial_retry(tmp_path, monkeypatch):
    import discord
    from delivery import retry_delay

    def error(status):
        return discord.HTTPException(Obj(status=status, reason="test", headers={"Retry-After": "9"}), "")

    assert retry_delay(error(403), 0) is None
    assert retry_delay(error(429), 0) == 9
    assert retry_delay(error(503), 2) == 4

    async def scenario():
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        b = bridge(tmp_path)
        send = AsyncMock(side_effect=[Obj(id=31), error(503), Obj(id=32)])
        channel = Obj(id=10, send=send)
        record_first = []

        async def deliver(text):
            await b.deliver(channel, text, [], on_first=lambda msg, wh: record_first.append(msg.id))

        await b.delivery.submit([("tg", 1, 2)], deliver, "word " * 500, record={"kind": "forward"})
        await drain(b.delivery)
        assert record_first == [31]
        assert send.await_count == 3
        assert send.await_args_list[1] == send.await_args_list[2]
        assert b.state.stats["retries"] == 1
        assert not bridge(tmp_path).state.outbox

    asyncio.run(scenario())


def test_flood_queue_and_admin_bypass(tmp_path):
    async def scenario():
        b = bridge(tmp_path)
        assert b.rate.count == 60
        b.rate.count = 1
        b.cfg.admin_ids = [7]
        sent = []

        async def send(mid):
            sent.append(mid)
            if mid == 5:
                assert b.state.stats["rate_limited"] == 1
                b.rate.window = 0.001

        for mid, sender in enumerate([1, 1, 7, 7, 2], 1):
            record = {"kind": "forward", "messages": [{"from": {"id": sender}}]}
            await b.delivery.submit([("tg", 1, mid)], send, mid, record=record)
        await drain(b.delivery)
        assert sent == [1, 3, 4, 5, 2]
        assert not b.state.outbox

    asyncio.run(scenario())


def test_flood_panel_persistence(tmp_path):
    from admin import Panel, FloodModal

    async def scenario():
        b = bridge(tmp_path)
        panel = Panel(b, 1)
        panel.interaction_check = AsyncMock(return_value=True)
        modal = FloodModal(panel)
        modal.limit._value = "0"
        await modal.on_submit(Obj(user=Obj(id=1), response=AsyncMock()))
        assert b.rate.count == bridge(tmp_path).rate.count == 0

    asyncio.run(scenario())
