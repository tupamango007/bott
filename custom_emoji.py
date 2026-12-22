"""Кэш эмодзи приложения Discord по стабильным идентификаторам Telegram."""
import asyncio
from collections import Counter
import logging
from pathlib import Path
import re
import subprocess
import sys
import time

log = logging.getLogger("bridge.emoji")
LIMIT = 256 * 1024


def convert(data, small=False):
    """Статические изображения не требуют запуска дочернего Python."""
    webp = data.startswith(b"RIFF") and data[8:12] == b"WEBP"
    direct = webp or data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a"))
    if direct and len(data) <= LIMIT and small:
        return data
    if data.startswith(b"\x1aE\xdf\xa3"):
        cmd = ["ffmpeg", "-v", "error", "-protocol_whitelist", "pipe", "-threads", "1",
               "-f", "matroska", "-i", "pipe:0", "-t", "3", "-vf", "fps=12,scale=80:80",
               "-f", "gif", "pipe:1"]
    elif data.startswith(b"\x1f\x8b"):
        cmd = [sys.executable, str(Path(__file__).with_name("emoji_image.py"))]
    else:
        try:
            from emoji_image import convert as resize
            return resize(data)
        except (ImportError, OSError):
            if direct and len(data) <= LIMIT:
                return data
            raise
    result = subprocess.run(cmd, input=data, capture_output=True, timeout=5, check=True).stdout
    if not result.startswith((b"GIF8", b"\x89PNG")) or len(result) > LIMIT:
        raise ValueError("invalid output")
    return result


class EmojiCache:
    def __init__(self):
        self.items = {}
        self.refresh = 0
        self.retry = 0
        self.last = "нет данных после запуска"
        self.stage = ""

    def report(self, reason):
        self.last = reason
        log.info("Эмодзи TG — %s", reason)

    async def image(self, bot, sticker, failures):
        for file in (sticker, sticker.thumbnail):
            if not file:
                continue
            if (file.file_size or 0) > 1024 * 1024:
                failures["файл > 1 МБ"] += 1
                continue
            self.stage = "Telegram getFile"
            try:
                remote = await bot.get_file(file.file_id)
                self.stage = "скачивание Telegram"
                data = bytes(await remote.download_as_bytearray())
                if not data or len(data) > 1024 * 1024:
                    failures["пустой файл" if not data else "файл > 1 МБ"] += 1
                    continue
                kind = "TGS" if data.startswith(b"\x1f\x8b") else (
                    "WebM" if data.startswith(b"\x1aE\xdf\xa3") else "изображение")
                self.stage = "конвертация " + kind
                small = all(0 < (getattr(file, k, 0) or 0) <= 128 for k in ("width", "height"))
                return await asyncio.to_thread(convert, data, small)
            except Exception as exc:
                reason = f"{self.stage}: {type(exc).__name__}"
                if isinstance(exc, subprocess.CalledProcessError):
                    reason += f" (код {exc.returncode})"
                    for module in (b"PIL", b"rlottie_python"):
                        if b"No module named '" + module + b"'" in (exc.stderr or b""):
                            reason += f" — нет {module.decode()}"
                failures[reason] += 1
        return None

    async def resolve(self, msg, bridge, style, *, webhook=False):
        entities = getattr(msg, "entities" if msg.text else "caption_entities", ()) or ()
        ids = list(dict.fromkeys(e.custom_emoji_id for e in entities
                                 if re.fullmatch(r"[0-9]{1,20}", getattr(e, "custom_emoji_id", "") or "")))
        if not ids:
            self.report("Telegram не передал ID кастомных эмодзи")
            return {}
        if webhook or not style.get("emoji", True):
            reason = "отправка через вебхук" if webhook else "отключено в /style"
            self.report(f"Получено ID: {len(ids)}, пропуск — {reason}")
            return {}
        now = time.monotonic()
        reason = ""
        if now >= self.retry:
            try:
                await asyncio.wait_for(self.populate(bridge, ids, now), timeout=15)
            except Exception as exc:
                self.retry = now + 300
                self.refresh = 0
                reason = f"{self.stage}: {type(exc).__name__}"
                if getattr(exc, "status", None):
                    reason += f" HTTP {exc.status}, код {getattr(exc, 'code', 0)}"
                log.warning("Используем обычные эмодзи: %s", reason)
        elif any(key not in self.items for key in ids):
            reason = f"пауза после ошибки, осталось {int(self.retry-now)} с"
        result = {key: self.items[key] for key in ids if key in self.items}
        if len(result) != len(ids) and not reason:
            reason = self.stage
        self.report(f"Подготовлено {len(result)} из {len(ids)} уникальных" +
                    (f" · {reason}" if reason else ""))
        return result

    async def populate(self, bridge, ids, now):
        if now >= self.refresh:
            self.stage = "получение списка Discord"
            emojis = await bridge.discord.fetch_application_emojis()
            self.items = {e.name[3:]: str(e) for e in emojis if e.name.startswith("tg_") and e.available}
            self.refresh = now + 3600
        missing = [key for key in ids if key not in self.items][:20]
        if not missing:
            return
        bot = bridge.tg_app.bot
        self.stage = "получение стикеров Telegram"
        stickers = await bot.get_custom_emoji_stickers(custom_emoji_ids=missing)
        failures = Counter()
        for sticker in stickers:
            key = sticker.custom_emoji_id
            if key not in missing or key in self.items:
                continue
            image = await self.image(bot, sticker, failures)
            if image:
                self.stage = "загрузка в Discord"
                emoji = await bridge.discord.create_application_emoji(name="tg_" + key, image=image)
                self.items[key] = str(emoji)
        if failures:
            self.stage = ", ".join(f"{cause} ×{count}" for cause, count in failures.most_common(3))
            log.warning("Ошибки при обработке эмодзи: %s", self.stage)
        elif len(stickers) < len(missing):
            self.stage = "Telegram вернул не все стикеры"
        else:
            self.stage = "лимит 20 новых эмодзи за публикацию"
