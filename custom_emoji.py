"""Кэш эмодзи приложения Discord по стабильным идентификаторам Telegram."""
import asyncio
import logging
from pathlib import Path
import re
import subprocess
import sys
import time

log = logging.getLogger("bridge.emoji")
LIMIT = 256 * 1024


def convert(data):
    if data.startswith(b"\x1aE\xdf\xa3"):
        cmd = ["ffmpeg", "-v", "error", "-protocol_whitelist", "pipe", "-threads", "1",
               "-f", "matroska", "-i", "pipe:0", "-t", "3", "-vf", "fps=12,scale=80:80",
               "-f", "gif", "pipe:1"]
    else:
        cmd = [sys.executable, str(Path(__file__).with_name("emoji_image.py"))]
    try:
        result = subprocess.run(cmd, input=data, capture_output=True, timeout=5, check=True).stdout
        if result.startswith((b"GIF8", b"\x89PNG")) and len(result) <= LIMIT:
            return result
    except (OSError, subprocess.SubprocessError):
        pass
    return None


class EmojiCache:
    def __init__(self):
        self.items = {}
        self.refresh = 0
        self.retry = 0

    async def image(self, bot, sticker):
        for file in (sticker, sticker.thumbnail):
            if not file or (file.file_size or 0) > 1024 * 1024:
                continue
            try:
                remote = await bot.get_file(file.file_id)
                data = await remote.download_as_bytearray()
                if len(data) <= 1024 * 1024:
                    result = await asyncio.to_thread(convert, bytes(data))
                    if result:
                        return result
            except Exception as exc:
                log.warning("Эмодзи Telegram недоступен: %s", type(exc).__name__)
        return None

    async def resolve(self, msg, bridge, style):
        if not style.get("emoji", True):
            return {}
        entities = getattr(msg, "entities" if msg.text else "caption_entities", ()) or ()
        ids = list(dict.fromkeys(e.custom_emoji_id for e in entities
                                 if re.fullmatch(r"[0-9]{1,20}", getattr(e, "custom_emoji_id", "") or "")))
        if not ids:
            return {}
        now = time.monotonic()
        if now >= self.retry:
            try:
                await asyncio.wait_for(self.populate(bridge, ids, now), timeout=15)
            except Exception as exc:
                self.retry = now + 300
                self.refresh = 0
                log.warning("Используем обычные эмодзи: %s", type(exc).__name__)
        return {key: self.items[key] for key in ids if key in self.items}

    async def populate(self, bridge, ids, now):
        if now >= self.refresh:
            emojis = await bridge.discord.fetch_application_emojis()
            self.items = {e.name[3:]: str(e) for e in emojis if e.name.startswith("tg_") and e.available}
            self.refresh = now + 3600
        missing = [key for key in ids if key not in self.items][:20]
        if not missing:
            return
        bot = bridge.tg_app.bot
        stickers = await bot.get_custom_emoji_stickers(custom_emoji_ids=missing)
        for sticker in stickers:
            key = sticker.custom_emoji_id
            if key not in missing or key in self.items:
                continue
            image = await self.image(bot, sticker)
            if image:
                emoji = await bridge.discord.create_application_emoji(name="tg_" + key, image=image)
                self.items[key] = str(emoji)
