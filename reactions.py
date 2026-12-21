"""Одна последняя реакция от имени бота в каждом направлении."""
import asyncio
import logging

import discord
from telegram.constants import ReactionEmoji
from telegram.error import TelegramError

log = logging.getLogger("bridge.reactions")
SUPPORTED = {e.value for e in ReactionEmoji}


class Reactions:
    def __init__(self, bridge):
        self.b = bridge
        self.lock = asyncio.Lock()

    def linked(self, chat, mid):
        b = self.b
        entry = b.state.get_dc(chat, mid)
        if entry and b.target_channel_id(chat, entry.get("topic")) == entry["ch"]:
            return entry
        return None

    async def telegram(self, update, context):
        b = self.b
        event = update.message_reaction
        if not b.cfg.reactions or b.state.paused or not event or not b.discord.is_ready():
            return
        user = event.user
        if not user or user.is_bot or user.id in b.state.banned or b.controls.muted(user.id):
            return
        if b.cfg.allowed_users and user.id not in b.cfg.allowed_users:
            return
        async with self.lock:
            entry = self.linked(event.chat.id, event.message_id)
            if not entry:
                return
            reverse = b.state.get_tg(entry["m"])
            if not reverse:
                return
            previous = reverse.get("reaction")
            emoji = next((r.emoji for r in reversed(event.new_reaction)
                          if getattr(r, "emoji", None)), None)
            if not emoji and (not previous or previous[0] != user.id):
                return
            try:
                channel = await b.get_channel(entry["ch"])
                if not channel:
                    return
                message = channel.get_partial_message(entry["m"])
                if previous and previous[1] != emoji:
                    await message.remove_reaction(previous[1], b.discord.user)
                    reverse.pop("reaction", None)
                    b.state.dirty = True
                if emoji:
                    if not previous or previous[1] != emoji:
                        await message.add_reaction(emoji)
                    reverse["reaction"] = [user.id, emoji]
                b.state.inc("reactions")
            except discord.HTTPException as exc:
                b.state.inc("errors")
                log.warning("Discord reaction: %s", type(exc).__name__)

    async def discord(self, event, added):
        b = self.b
        if (not b.cfg.reactions or b.state.paused or not b.telegram_ready
                or not b.discord.user or event.user_id == b.discord.user.id
                or getattr(getattr(event, "member", None), "bot", False)
                or event.emoji.id is not None):
            return
        emoji = event.emoji.name.replace("\ufe0f", "")
        if emoji not in SUPPORTED:
            return
        async with self.lock:
            target = b.state.get_tg(event.message_id)
            if not target:
                return
            entry = self.linked(target["c"], target["m"])
            if not entry or entry["ch"] != event.channel_id or entry["m"] != event.message_id:
                return
            reaction = [event.user_id, emoji]
            if not added and entry.get("reaction") != reaction:
                return
            try:
                await b.tg_app.bot.set_message_reaction(
                    chat_id=target["c"], message_id=target["m"], reaction=[emoji] if added else [])
                entry["reaction"] = reaction if added else None
                b.state.inc("reactions")
            except TelegramError as exc:
                b.state.inc("errors")
                log.warning("Telegram reaction: %s", type(exc).__name__)
