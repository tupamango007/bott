"""Последовательная обработка пересылок в одном цикле asyncio."""
import asyncio
import logging

log = logging.getLogger("bridge.delivery")


class DeliveryQueue:
    def __init__(self, state, capacity=100):
        self.state = state
        self.jobs = asyncio.Queue(maxsize=capacity)
        self.pending = set()
        self.closed = False
        self.space = asyncio.Condition()

    def duplicate(self, key):
        if key in self.pending:
            return True
        if key[0] == "tg":
            return self.state.get_dc(*key[1:]) is not None
        return self.state.get_tg(key[1]) is not None

    async def submit(self, keys, handler, payload):
        if any(self.duplicate(key) for key in keys):
            self.state.inc("duplicates")
            return
        self.pending.update(keys)
        queued = False
        try:
            async with self.space:
                await self.space.wait_for(lambda: self.closed or not self.jobs.full())
                if self.closed:
                    log.warning("Остановка очереди, задание не принято")
                    return
                self.jobs.put_nowait((keys, handler, payload))
                queued = True
        finally:
            if not queued:
                self.pending.difference_update(keys)

    async def run(self):
        try:
            while True:
                keys, handler, payload = await self.jobs.get()
                try:
                    async with self.space:
                        self.space.notify_all()
                    await handler(payload)
                except Exception:
                    self.state.inc("errors")
                    log.exception("Ошибка пересылки (%s)", handler.__name__)
                finally:
                    self.pending.difference_update(keys)
                    self.jobs.task_done()
        finally:
            async with self.space:
                self.closed = True
                self.space.notify_all()
            if self.jobs.qsize():
                log.warning("При остановке в очереди осталось заданий: %d", self.jobs.qsize())
