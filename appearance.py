"""Общий формат пересылки и предпросмотра в Discord и браузере."""
import re
from datetime import datetime, timezone

import discord

import news

from formatting import plain_text

MODES = {"news": "Новостной канал", "classic": "Исходный", "compact": "Компактный", "detail": "Подробный",
         "minimal": "Минималистичный", "embed": "Embed", "custom": "Свой шаблон"}
FIELDS = {"source": "Канал", "name": "Имя", "username": "Username", "time": "Время UTC", "id": "ID"}
EXTRA = {"emoji": True, "source": True, **dict.fromkeys(news.OPTIONS, True)}
DEFAULT = dict(**EXTRA, mode="classic", name=True, username=True, time=False, id=False,
               color="#238A83", template="{name} {username}\n{text}")
TOKEN = re.compile(r"\{(name|username|time|id|text)\}")


def preset(mode):
    return {**DEFAULT, "mode": mode, "name": mode != "news", "source": mode != "news",
            "username": mode in ("classic", "detail", "custom"),
            "time": mode in ("detail", "embed")}


def validate(style):
    if isinstance(style, dict):
        style = {**EXTRA, **style}
    if not isinstance(style, dict) or style.keys() != DEFAULT.keys():
        raise ValueError("Неполные настройки оформления")
    if not isinstance(style["mode"], str) or style["mode"] not in MODES:
        raise ValueError("Неизвестный стиль")
    if any(type(style[k]) is not bool for k in (*FIELDS, *EXTRA)):
        raise ValueError("Неверные переключатели")
    if not isinstance(style["color"], str) or not re.fullmatch("#[0-9a-fA-F]{6}", style["color"]):
        raise ValueError("Укажите цвет в формате #238A83")
    template = style["template"]
    if (not isinstance(template, str) or len(template) > 500 or template.count("{text}") != 1
            or re.search("[{}]", TOKEN.sub("", template))):
        raise ValueError("До 500 символов, ровно один {text}. Разрешены {name}, {username}, {time}, {id}")
    return style.copy()


def current(bridge):
    return validate(bridge.state.settings.get("appearance", DEFAULT))


def save(bridge, style, actor):
    bridge.state.settings["appearance"] = validate(style)
    return bridge.controls.save(actor, "appearance=" + style["mode"])


def render(style, sender, date, body, prefix, webhook=False):
    uid, name, username = sender
    name = plain_text(name) or "Без имени"
    name = name if style["name"] else ""
    handle = "@" + plain_text(username, False) if username and style["username"] else ""
    identity = str(uid) if uid is not None and style["id"] else ""
    clock = date.astimezone(timezone.utc).strftime("%H:%M UTC") if style["time"] else ""
    mode = style["mode"]
    if mode == "custom":
        values = dict(name=name, username=handle, id=identity, time=clock, text=body)
        return TOKEN.sub(lambda match: values[match[1]], style["template"]).strip()
    header = ""
    if not webhook:
        if name:
            header = f"**{name}**"
        if handle:
            header += f" ({handle})" if header else handle
        if header and mode == "classic":
            header = prefix + header
        if header and mode == "detail":
            header = "👤 " + header
    if identity:
        header = (header + " · " if header else "") + "ID " + identity
    if mode == "minimal" and header and body:
        header, body = header + ": " + body, ""
    footer = clock + " · Telegram" if clock else ""
    return "\n".join(part for part in (header, body, footer) if part)


def sample(bridge, style):
    body = "Всем привет!"
    if style["mode"] == "news":
        body = "**Новые демонстрации отрядов Ху Тао 🍋**\n\n*Источник: shinokoleaks*"
        if style["categories"]:
            body = "**Персонажи**\n" + body
        if style["source"]:
            body = "↪ *Переслано от Игровые новости*\n" + body
        body += "\n🎬 Видео: №1 · №2 · №3 · №4"
    return render(style, (123456789, "Александр", "alex"),
                  datetime(2026, 1, 1, 18, 42, tzinfo=timezone.utc),
                  body, bridge.cfg.prefix, bridge.cfg.use_webhook)


def message_args(text, style):
    if style["mode"] == "embed":
        return {"embed": discord.Embed(description=text, color=int(style["color"][1:], 16))}
    return {"content": text}
