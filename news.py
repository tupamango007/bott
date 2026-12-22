"""Обработка новостей. Вложения и заголовки остаются в одном задании."""
import asyncio
import hashlib
import logging
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import discord

log = logging.getLogger("bridge.news")
OPTIONS = {"clean": "Без рекламы", "spoilers": "Спойлеры", "categories": "Рубрики",
           "dedup": "Без повторов", "votes": "Реакции", "compress": "Сжатие",
           "previews": "Превью", "original": "Оригинал"}
AD = re.compile(r"^(?:подпишись|подпишитесь|подписаться|подписывайтесь|реклама[ :]|"
                r"по вопросам рекламы|наш(?:и|а)? (?:канал|чат|соцсети)\b|join our|subscribe\b)", re.I)
CATEGORIES = [
    ("Утечки", r"\b(?:утечк|слив|инсайд|спойлер|leak|datamin|бета|ранни[ей] кадры)"),
    ("События", r"\b(?:событи|ивент|фестивал|акци[яи]|конкурс|event)"),
    ("Персонажи", r"\b(?:персонаж|геро[йяи]|отряд|талант|скилл|созвезди|геймпле|баннер)"),
]


def category(text):
    for title, pattern in CATEGORIES:
        if re.search(pattern, text, re.I):
            return title
    return "Новости"


def clean(text):
    lines = []
    fenced = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            fenced = not fenced
        test = re.sub(r"<a?:tg_\d+:\d+>", "", line)
        test = re.sub(r"^[^\w]+", "", test.replace("\\", ""))
        if not fenced and lines and re.fullmatch(r"GI\s+News[^\w]*", test, re.I):
            continue
        if fenced or not AD.match(test):
            lines.append(line)
    return re.sub(r"\n(?:[ \t]*\n){2,}", "\n\n", "\n".join(lines)).strip()


def source_allowed(msg, sources):
    if not sources:
        return True
    origin = getattr(msg, "forward_origin", None)
    chat = getattr(origin, "chat", None) if origin else msg.chat
    return bool(chat and chat.type == "channel" and
                (str(chat.id) in sources or (chat.username or "").lower() in sources))


def fingerprint(messages, channel, strip_ads):
    parts = []
    for msg in messages:
        text = msg.text or msg.caption or ""
        if strip_ads:
            text = clean(text)
        parts.append(" ".join(text.casefold().split()))
        # Одинаковые базовые символы могут обозначать разных персонажей.
        entities = msg.entities if msg.text else msg.caption_entities
        parts.extend(e.custom_emoji_id for e in entities if e.custom_emoji_id)
        attachment = msg.effective_attachment
        if isinstance(attachment, (tuple, list)):
            attachment = attachment[-1] if attachment else None
        parts.append(getattr(attachment, "file_unique_id", ""))
    if not any(parts):
        return None
    return hashlib.sha256(repr((channel, parts)).encode()).hexdigest()


def remember(state, key):
    now = time.time()
    state.news_seen[key] = now
    state.news_seen = {k: v for k, v in list(state.news_seen.items())[-1000:] if now-v < 86400}
    state.dirty = True


def links(urls, original):
    view = discord.ui.View(timeout=None)
    if original:
        view.add_item(discord.ui.Button(label="Оригинал", url=original))
    for index, url in urls:
        if url:
            view.add_item(discord.ui.Button(label=f"▶ Видео {index}", url=url))
    return view if view.children else None


async def vote(message):
    for emoji in ("👍", "🔥", "❤️"):
        try:
            await message.add_reaction(emoji)
        except (discord.DiscordException, OSError, asyncio.TimeoutError) as error:
            log.warning("Не удалось добавить реакцию: %s", type(error).__name__)
            break


def compress(data, seconds, limit):
    """MP4 на локальном диске. Отклоняем неполный или слишком большой результат."""
    if hasattr(seconds, "total_seconds"):
        seconds = seconds.total_seconds()
    if not seconds or seconds > 600 or not shutil.which("ffmpeg"):
        return None
    rate = min(3000, int(limit * 0.85 * 8 / seconds / 1000) - 64)
    if rate < 100:
        return None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp)/"source.mp4", Path(tmp)/"out.mp4"
            src.write_bytes(data)
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file",
                "-threads", "1", "-f", "mov", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
                "-map_metadata", "-1", "-vf", "scale=w='min(960,iw)':h='min(720,ih)':"
                "force_original_aspect_ratio=decrease:force_divisible_by=2",
                "-c:v", "libx264", "-threads", "1", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                "-b:v", f"{rate}k", "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart",
                "-fs", str(limit + 65536), str(dst)
            ], timeout=75, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if 0 < dst.stat().st_size <= limit:
                return dst.read_bytes()
    except (OSError, subprocess.SubprocessError):
        log.warning("Сжатие недоступно, оставляем ссылку на видео")
    return None
