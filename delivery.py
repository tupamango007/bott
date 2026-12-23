"""Последовательная обработка пересылок в одном цикле asyncio."""
import asyncio
import logging
import uuid

import aiohttp
import discord
from telegram.error import BadRequest, NetworkError, RetryAfter

log = logging.getLogger("bridge.delivery")


def retry_delay(error, attempt):
    if isinstance(error, RetryAfter):
        delay = error.retry_after
        return delay.total_seconds() if hasattr(delay, "total_seconds") else float(delay)
    if isinstance(error, discord.RateLimited):
        return error.retry_after
    if isinstance(error, discord.HTTPException):
        if error.status == 429:
            try:
                return float(error.response.headers["Retry-After"])
            except (KeyError, ValueError, TypeError):
                return 2 ** attempt
        if error.status < 500:
            return None
    elif isinstance(error, BadRequest) or not isinstance(
        error, (NetworkError, ConnectionError, asyncio.TimeoutError,
                aiohttp.ClientConnectionError, aiohttp.ClientPayloadError)
    ):
        return None
    return 2 ** attempt


class DeliveryQueue:
    def __init__(self, state, capacity=100, on_failure=None, ready=None):
        self.ready = ready
        self.waiting = []
        self.on_failure = on_failure
        self.state = state
        self.jobs = asyncio.Queue(maxsize=capacity)
        self.pending = set()
        self.closed = False
        self.active = None
        self.space = asyncio.Condition()

    def duplicate(self, key):
        if key in self.pending:
            return True
        if key[0] == "tg":
            return self.state.get_dc(*key[1:]) is not None
        return self.state.get_tg(key[1]) is not None

    def restore(self, handler):
        for record in self.state.outbox:
            keys = [tuple(k) for k in record["keys"]]
            self.pending.update(keys)
            self.jobs.put_nowait((keys, handler, record, record))
        if self.state.outbox:
            log.info("Восстановлено заданий: %d", len(self.state.outbox))

    @property
    def progress(self):
        return self.active["progress"] if self.active else 0

    async def ensure_saved(self):
        # Не начинаем следующую отправку при отказе диска.
        while self.state.path and self.state.dirty:
            self.state.save()
            if self.state.dirty:
                await asyncio.sleep(2)

    async def checkpoint(self, progress):
        if self.active:
            self.active["progress"] = progress
            self.state.dirty = True
            await self.ensure_saved()

    async def submit(self, keys, handler, payload, *, record=None):
        if any(self.duplicate(key) for key in keys):
            self.state.inc("duplicates")
            return
        self.pending.update(keys)
        queued = False
        try:
            async with self.space:
                await self.space.wait_for(lambda: self.closed or (
                    not self.jobs.full() and len(self.state.outbox) < self.jobs.maxsize
                ))
                if self.closed:
                    log.warning("Остановка очереди, задание не принято")
                    return
                if record is not None:
                    record.update(keys=keys, progress=0, id=uuid.uuid4().hex)
                    self.state.outbox.append(record)
                    self.state.save()
                    log.info("queued id=%s kind=%s depth=%d", record["id"],
                             record["kind"], len(self.state.outbox))
                self.jobs.put_nowait((keys, handler, payload, record))
                queued = True
        finally:
            if not queued:
                self.pending.difference_update(keys)

    async def execute(self, handler, payload):
        job_id = self.active["id"] if self.active else "-"
        for attempt in range(4):
            while self.state.paused:
                await asyncio.sleep(0.5)
            try:
                await handler(payload)
            except Exception as exc:
                delay = retry_delay(exc, attempt)
                if delay is None or attempt == 3:
                    self.state.inc("errors")
                    log.error("failed id=%s attempt=%d error=%s progress=%d",
                              job_id, attempt + 1, type(exc).__name__, self.progress)
                    if self.on_failure:
                        try:
                            await self.on_failure(self.active, payload, type(exc).__name__)
                        except Exception as notification_error:
                            log.warning("notification failed id=%s error=%s", job_id,
                                        type(notification_error).__name__)
                    return
                self.state.inc("retries")
                log.warning("retry id=%s attempt=%d error=%s delay=%.2f",
                            job_id, attempt + 1, type(exc).__name__, delay)
                await asyncio.sleep(delay)
            else:
                log.info("completed id=%s attempts=%d", job_id, attempt + 1)
                return

    @property
    def depth(self):
        return len(self.waiting) + self.jobs.qsize()

    async def next_job(self):
        # Отложенные задания остаются в outbox и учитываются в jobs.join().
        while True:
            if not self.waiting:
                self.waiting.append(await self.jobs.get())
            while self.state.paused:
                await asyncio.sleep(0.5)
            for i, job in enumerate(self.waiting):
                record = job[3]
                if record and record["kind"] == "edit":
                    msg = record["messages"][0]
                    key = ("tg", msg.get("chat", {}).get("id"), msg.get("message_id"))
                    if key in self.pending:
                        continue
                if not self.ready or self.ready(record):
                    return self.waiting.pop(i)
            try:
                self.waiting.append(await asyncio.wait_for(self.jobs.get(), 0.25))
            except asyncio.TimeoutError:
                pass

    async def run(self):
        try:
            while True:
                keys, handler, payload, self.active = await self.next_job()
                try:
                    async with self.space:
                        self.space.notify_all()
                    if self.active:
                        await self.ensure_saved()
                    await self.execute(handler, payload)
                    if self.active:
                        self.state.outbox.remove(self.active)
                        self.state.dirty = True
                        await self.ensure_saved()
                finally:
                    self.active = None
                    self.pending.difference_update(keys)
                    self.jobs.task_done()
                    async with self.space:
                        self.space.notify_all()
        finally:
            async with self.space:
                self.closed = True
                self.space.notify_all()
            if self.depth:
                log.warning("При остановке в очереди осталось заданий: %d", self.depth)
