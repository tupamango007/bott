"""Постоянное хранилище состояния бота в JSON или SQLite.

Хранит чёрный список, стоп-слова, паузу, статистику и связи между
сообщениями Telegram и Discord (для правок, ответов и двусторонней пересылки).
"""
from datetime import datetime, timezone
import json
import logging
import os
import tempfile
from contextlib import closing
from pathlib import Path

try:
    import sqlite3
except ImportError:
    sqlite3 = None

log = logging.getLogger("bridge.storage")

MAX_LINKS = 5000

DEFAULT_STATS = {
    "messages_processed": 0,
    "files_processed": 0,
    "files_skipped": 0,
    "blocked": 0,
    "rate_limited": 0,
    "edits_synced": 0,
    "discord_to_telegram": 0,
    "errors": 0,
}


class State:
    def __init__(self, path, banned=(), ignore_words=()):
        self.path = path
        self.banned = set(banned)
        self.ignore_words = list(ignore_words)
        self.paused = False
        self.news_seen = {}
        self.daily = {}
        self.stats = dict(DEFAULT_STATS)
        self.tg_to_dc = {}
        self.dc_to_tg = {}
        self.mutes = {}
        self.settings = {}
        self.route_changes = {}
        self.outbox = []
        self.dirty = False
        self.load()

    # ---------- загрузка / сохранение ----------
    def load(self):
        if not self.path or not os.path.exists(self.path):
            return
        with open(self.path, encoding="utf-8") as f:
            self._restore(json.load(f))

    def _restore(self, data):
        if not isinstance(data, dict) or not isinstance(data.get("paused", False), bool):
            raise ValueError("Некорректное состояние бота")
        for field in ("banned", "ignore_words"):
            if not isinstance(data.get(field, []), list):
                raise ValueError(f"Некорректное поле {field}")
        for field in ("stats", "tg_to_dc", "dc_to_tg"):
            if not isinstance(data.get(field, {}), dict):
                raise ValueError(f"Некорректное поле {field}")
        self.mutes = dict(data.get("mutes", {}))
        self.settings = dict(data.get("settings", {}))
        self.route_changes = dict(data.get("route_changes", {}))
        self.outbox = data.get("outbox", [])
        if not isinstance(self.outbox, list):
            raise ValueError("Повреждена очередь")
        self.banned |= {int(x) for x in data.get("banned", [])}
        if "ignore_words" in data:
            self.ignore_words = list(data["ignore_words"])
        self.paused = bool(data.get("paused", False))
        self.news_seen = dict(data.get("news_seen", {}))
        self.daily = dict(data.get("daily", {}))
        self.stats.update({k: int(v) for k, v in data.get("stats", {}).items()})
        self.tg_to_dc = dict(data.get("tg_to_dc", {}))
        self.dc_to_tg = dict(data.get("dc_to_tg", {}))

    def _snapshot(self):
        return {
            "mutes": self.mutes,
            "settings": self.settings,
            "route_changes": self.route_changes,
            "outbox": self.outbox,
            "banned": sorted(self.banned),
            "ignore_words": self.ignore_words,
            "paused": self.paused,
            "stats": self.stats,
            "daily": self.daily,
            "news_seen": self.news_seen,
            "tg_to_dc": self.tg_to_dc,
            "dc_to_tg": self.dc_to_tg,
        }

    def save(self):
        if not self.path:
            return
        self.dirty = True
        try:
            self._write(self._snapshot())
        except OSError as e:
            log.error("Не удалось сохранить состояние: %s", e)
        else:
            self.dirty = False

    def _write(self, data):
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".state-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def save_if_dirty(self):
        if self.dirty:
            self.save()

    # ---------- статистика ----------
    def inc(self, key, amount=1):
        day = datetime.now(timezone.utc).date().isoformat()
        counts = self.daily.setdefault(day, {})
        counts[key] = counts.get(key, 0) + amount
        if len(self.daily) > 30:
            del self.daily[min(self.daily)]
        self.stats[key] = self.stats.get(key, 0) + amount
        self.dirty = True

    # ---------- чёрный список ----------
    def ban(self, user_id):
        if user_id in self.banned:
            return False
        self.banned.add(user_id)
        self.save()
        return True

    def unban(self, user_id):
        if user_id not in self.banned:
            return False
        self.banned.discard(user_id)
        self.save()
        return True

    # ---------- стоп-слова ----------
    def add_word(self, word):
        word = word.strip().lower()
        if not word or word in self.ignore_words:
            return False
        self.ignore_words.append(word)
        self.save()
        return True

    def remove_word(self, word):
        word = word.strip().lower()
        if word not in self.ignore_words:
            return False
        self.ignore_words.remove(word)
        self.save()
        return True

    # ---------- пауза ----------
    def set_paused(self, value):
        self.paused = value
        self.save()

    # ---------- связи сообщений ----------
    @staticmethod
    def _tg_key(chat_id, message_id):
        return f"{chat_id}:{message_id}"

    @staticmethod
    def _trim(mapping):
        while len(mapping) > MAX_LINKS:
            mapping.pop(next(iter(mapping)))

    def link(self, chat_id, tg_message_id, channel_id, dc_message_id, **extra):
        """Связывает сообщение Telegram с сообщением Discord (в обе стороны)."""
        self.tg_to_dc[self._tg_key(chat_id, tg_message_id)] = {
            "ch": channel_id, "m": dc_message_id, **extra,
        }
        self.dc_to_tg.setdefault(str(dc_message_id), {"c": chat_id, "m": tg_message_id})
        self._trim(self.tg_to_dc)
        self._trim(self.dc_to_tg)
        self.dirty = True

    def get_dc(self, chat_id, tg_message_id):
        return self.tg_to_dc.get(self._tg_key(chat_id, tg_message_id))

    def get_tg(self, dc_message_id):
        return self.dc_to_tg.get(str(dc_message_id))

    def unlink(self, chat_id, tg_message_id):
        entry = self.tg_to_dc.pop(self._tg_key(chat_id, tg_message_id), None)
        if entry:
            self.dc_to_tg.pop(str(entry["m"]), None)
            self.dirty = True
        return entry


class SQLiteState(State):
    """Один согласованный снимок, включая обе стороны связей сообщений."""

    def __init__(self, path, source, **defaults):
        self.source = source
        super().__init__(path, **defaults)

    def load(self):
        if self.path.exists():
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
                row = db.execute("SELECT payload FROM bot_state WHERE id = 1").fetchone()
            if row is None:
                raise ValueError("В базе отсутствует состояние бота")
            self._restore(json.loads(row[0]))
            return

        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.source.exists():
            raw = self.source.read_bytes()
            self._restore(json.loads(raw))
            with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=".state-",
                                             suffix=".json.bak", delete=False) as backup:
                backup.write(raw)
            log.info("Копия состояния перед переносом: %s", backup.name)

        # Публикуем только полностью записанную БД, не заменяя существующую.
        with tempfile.TemporaryDirectory(dir=self.path.parent) as tmp:
            candidate = Path(tmp) / "state.db"
            with closing(sqlite3.connect(candidate)) as db, db:
                db.execute("CREATE TABLE bot_state (id INTEGER PRIMARY KEY CHECK(id=1), "
                           "payload TEXT NOT NULL)")
                db.execute("INSERT INTO bot_state VALUES (1, ?)",
                           (json.dumps(self._snapshot(), ensure_ascii=False),))
            os.link(candidate, self.path)

    def _write(self, data):
        try:
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True,
                                         timeout=0.1)) as db, db:
                result = db.execute("UPDATE bot_state SET payload=? WHERE id=1",
                                    (json.dumps(data, ensure_ascii=False),))
                if result.rowcount != 1:
                    raise OSError("В базе отсутствует состояние бота")
        except sqlite3.Error as exc:
            raise OSError(str(exc)) from exc


def open_state(path, backend="auto", **defaults):
    source = Path(path).absolute()
    database = source.with_name("bot.db") if source.name == "bot_state.json" else source.with_suffix(".db")
    if backend not in ("auto", "json", "sqlite"):
        raise ValueError("STORAGE_BACKEND должен быть auto, json или sqlite")
    if backend == "json":
        return State(source, **defaults)
    if database == source:
        raise ValueError("STATE_FILE должен указывать на исходный JSON")
    if sqlite3 is None:
        if backend == "sqlite" or database.exists():
            raise RuntimeError("Требуется sqlite3. Загрузка устаревшего JSON запрещена")
        log.warning("sqlite3 недоступен, используется JSON")
        return State(source, **defaults)
    return SQLiteState(database, source, **defaults)
