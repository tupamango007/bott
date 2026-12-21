"""Локальные снимки состояния и журнал с ограничением размера."""
import asyncio
import logging
import os
import re
import tempfile
import time
from contextlib import closing
from logging.handlers import RotatingFileHandler
from pathlib import Path

import storage

log = logging.getLogger("bridge.maintenance")


class SafeFormatter(logging.Formatter):
    def __init__(self, tokens):
        super().__init__("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        self.tokens = tokens

    def format(self, record):
        line = super().format(record)
        for token in self.tokens:
            if token:
                line = line.replace(token, "[hidden]")
        return re.sub(r"(/webhooks/\d+/)[^?\s/]+", r"\1[hidden]", line)


def configure_logging(cfg):
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if cfg.log_file:
        try:
            root.addHandler(RotatingFileHandler(cfg.log_file, maxBytes=2_000_000,
                                               backupCount=3, encoding="utf-8"))
        except OSError:
            log.warning("Файл журнала недоступен, используется консоль")
    formatter = SafeFormatter((cfg.telegram_token, cfg.discord_token, cfg.panel_token))
    for handler in root.handlers:
        handler.setFormatter(formatter)


def backup_due(path, is_sqlite, hours, keep):
    source = Path(path)
    if not source.exists():
        return False
    directory = source.parent / ".bot-backups" / source.name
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    suffix = ".db" if is_sqlite else ".json"
    copies = sorted(f for f in directory.iterdir() if f.suffix == suffix and f.stem.isdigit())
    if copies and time.time() - copies[-1].stat().st_mtime < hours * 3600:
        return False
    destination = directory / f"{time.time_ns()}{suffix}"
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        candidate = Path(tmp) / "snapshot"
        if is_sqlite:
            connect = storage.sqlite3.connect
            with closing(connect(source.absolute().as_uri() + "?mode=ro", uri=True)) as src:
                with closing(connect(candidate)) as dest:
                    src.backup(dest)
                    if dest.execute("PRAGMA quick_check").fetchone() != ("ok",):
                        raise ValueError("Повреждённая копия SQLite")
        else:
            candidate.write_bytes(source.read_bytes())
            storage.State(candidate)
        candidate.chmod(0o600)
        os.replace(candidate, destination)
    for old in (copies + [destination])[:-keep]:
        old.unlink()
    log.info("Создана резервная копия %s", destination)
    return True


async def backups(state, cfg):
    while True:
        try:
            state.save_if_dirty()
            if state.dirty:
                raise OSError("Не удалось сохранить состояние")
            await asyncio.to_thread(backup_due, state.path, isinstance(state, storage.SQLiteState),
                                    cfg.backup_hours, cfg.backup_keep)
        except Exception as exc:
            state.inc("errors")
            log.error("Ошибка резервного копирования: %s", type(exc).__name__)
        await asyncio.sleep(300)
