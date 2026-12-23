"""Настройки моста и панель Discord."""
import logging
import time

import discord

import appearance
import news

log = logging.getLogger("bridge.admin")
OPTIONS = {"two_way": "Ответы в Telegram", "strip_links": "Удаление ссылок",
           "use_webhook": "Вебхуки", "reactions": "Реакции"}


class Controls:
    def __init__(self, cfg, state):
        self.cfg = cfg
        self.state = state
        self.anchor = cfg.discord_channel_id or next(iter(cfg.routes.values()))
        self.defaults = cfg.routes.copy()
        for key in OPTIONS:
            if key in state.settings:
                setattr(cfg, key, state.settings[key])
        self.apply_routes()

    def apply_routes(self):
        self.cfg.routes = self.defaults.copy()
        for chat, channel in self.state.route_changes.items():
            if channel:
                self.cfg.routes[int(chat)] = channel
            else:
                self.cfg.routes.pop(int(chat), None)

    def save(self, actor, action):
        self.state.save()
        log.info("actor=%s action=%s saved=%s", actor, action, not self.state.dirty)
        if self.state.dirty:
            return "⚠ Применено в памяти. Запись на диск не удалась, бот повторит её позже."
        return "✓ Сохранено"

    def toggle(self, key, actor):
        if key not in OPTIONS:
            raise ValueError(key)
        value = not getattr(self.cfg, key)
        setattr(self.cfg, key, value)
        self.state.settings[key] = value
        return self.save(actor, f"{key}={value}")

    def busy(self, chat):
        for job in self.state.outbox:
            if any(key[0] == "tg" and key[1] == chat for key in job["keys"]):
                return True
            if job["kind"] == "edit" and job["messages"][0]["chat"]["id"] == chat:
                return True
            if job["kind"] == "reply":
                target = self.state.get_tg(job["reference"])
                if target and target["c"] == chat:
                    return True
        return False

    def route(self, chat, channel, actor):
        if not -(2**52) < chat < 0:
            return "Укажите отрицательный ID группы или канала Telegram."
        if self.busy(chat):
            return "Дождитесь отправки сообщений этого чата."
        if channel is None and chat not in self.cfg.routes:
            return "Маршрут не найден."
        self.state.route_changes[str(chat)] = channel
        self.apply_routes()
        result = self.save(actor, f"route={chat}->{channel}")
        return f"{result} · {chat} → " + (f"<#{channel}>" if channel else "отключён")

    def muted(self, user_id):
        return self.state.mutes.get(str(user_id), 0) > time.time()

    def mute(self, user_id, minutes, actor):
        if not 0 < user_id < 2**52:
            return "Укажите положительный ID пользователя Telegram."
        if minutes is not None and not 1 <= minutes <= 43200:
            return "Срок ограничения — от 1 до 43 200 минут."
        self.state.mutes = {k: v for k, v in self.state.mutes.items() if v > time.time()}
        if minutes is None:
            self.state.mutes.pop(str(user_id), None)
            label = "временное ограничение снято"
        else:
            self.state.mutes[str(user_id)] = int(time.time()) + minutes * 60
            label = f"пересылка отключена на {minutes} мин."
        return f"{self.save(actor, f'mute={user_id}/{minutes}')} · {user_id} — {label}"

    def mute_list(self):
        return "\n".join(f"{uid} до <t:{end}:f>" for uid, end in self.state.mutes.items()
                         if self.muted(uid)) or "Активных ограничений нет."


def trusted(bridge, guild):
    return bool(guild and guild.get_channel_or_thread(bridge.controls.anchor))


def card(bridge, page):
    paused = bridge.state.paused
    embed = discord.Embed(title=page, colour=0xE6A23C if paused else 0x238A83)
    if page == "Статистика":
        for name, value in bridge.stats_lines():
            embed.add_field(name=name, value=str(value))
    elif page == "Маршруты":
        lines = [f"`{chat}` → <#{channel}>" for chat, channel in sorted(bridge.cfg.routes.items())]
        lines.extend(f"`{chat}/{topic}` → <#{thread}>" for (chat, topic), thread in bridge.cfg.topics.items()
                     if bridge.state.route_changes.get(str(chat), True) is not None)
        lines.extend(f"`{chat}` → отключён" for chat, channel in bridge.state.route_changes.items()
                     if channel is None)
        embed.description = "\n".join(lines[:50]) or "Отдельных маршрутов нет."
        if len(lines) > 50:
            embed.description += f"\nЕщё маршрутов: {len(lines)-50}"
        if bridge.cfg.discord_channel_id:
            embed.add_field(name="Основной канал", value=f"<#{bridge.cfg.discord_channel_id}>")
    elif page == "Настройки":
        for key, name in OPTIONS.items():
            embed.add_field(name=name, value="Вкл" if getattr(bridge.cfg, key) else "Выкл")
    else:
        embed.description = bridge.cmd_status().split("\n", 1)[1]
        embed.add_field(name="Заданий", value=str(len(bridge.state.outbox)))
        embed.add_field(name="Ошибок", value=str(bridge.state.stats["errors"]))
        embed.add_field(name="Повторов", value=str(bridge.state.stats.get("retries", 0)))
    embed.set_footer(text="Telegram ↔ Discord  •  3.0")
    return embed


class Panel(discord.ui.View):
    def __init__(self, bridge, owner):
        super().__init__(timeout=300)
        self.bridge = bridge
        self.owner = owner
        self.sync_labels()

    def sync_labels(self):
        self.pause.label = "Возобновить" if self.bridge.state.paused else "Пауза"
        for key, label in OPTIONS.items():
            button = getattr(self, key)
            enabled = getattr(self.bridge.cfg, key)
            button.label = f"{label} · {'вкл' if enabled else 'выкл'}"
            button.style = discord.ButtonStyle.success if enabled else discord.ButtonStyle.secondary

    async def interaction_check(self, interaction):
        if (interaction.user.id == self.owner and trusted(self.bridge, interaction.guild)
                and interaction.user.guild_permissions.administrator):
            return True
        await interaction.response.send_message("Нет доступа к этой панели.", ephemeral=True)
        return False

    async def show(self, interaction, page, notice=None):
        self.sync_labels()
        await interaction.response.edit_message(content=notice, embed=card(self.bridge, page), view=self)

    @discord.ui.button(label="Антифлуд", row=2)
    async def flood(self, interaction, button):
        await interaction.response.send_modal(FloodModal(self))

    @discord.ui.button(label="Обзор", style=discord.ButtonStyle.primary)
    async def overview(self, interaction, button):
        await self.show(interaction, "Панель управления")

    @discord.ui.button(label="Статистика")
    async def stats(self, interaction, button):
        await self.show(interaction, "Статистика")

    @discord.ui.button(label="Маршруты")
    async def routes(self, interaction, button):
        await self.show(interaction, "Маршруты")

    @discord.ui.button(label="Оформление", row=2)
    async def appearance_editor(self, interaction, button):
        view = StyleEditor(self.bridge, self.owner)
        await interaction.response.send_message(**view.preview(), ephemeral=True)

    @discord.ui.button(label="Пауза", style=discord.ButtonStyle.danger)
    async def pause(self, interaction, button):
        action = self.bridge.cmd_resume if self.bridge.state.paused else self.bridge.cmd_pause
        await self.show(interaction, "Панель управления", action(f"Discord {self.owner}"))

    @discord.ui.button(row=1)
    async def two_way(self, interaction, button):
        await self.show(interaction, "Настройки", self.bridge.controls.toggle("two_way", self.owner))

    @discord.ui.button(row=1)
    async def strip_links(self, interaction, button):
        await self.show(interaction, "Настройки", self.bridge.controls.toggle("strip_links", self.owner))

    @discord.ui.button(row=1)
    async def use_webhook(self, interaction, button):
        await self.show(interaction, "Настройки", self.bridge.controls.toggle("use_webhook", self.owner))

    @discord.ui.button(row=1)
    async def reactions(self, interaction, button):
        await self.show(interaction, "Настройки", self.bridge.controls.toggle("reactions", self.owner))


class FloodModal(discord.ui.Modal, title="Антифлуд Telegram"):
    limit = discord.ui.TextInput(label="Сообщений (0 — отключить)", max_length=6)

    def __init__(self, panel):
        super().__init__(timeout=300)
        self.panel = panel
        rate = panel.bridge.rate
        self.title = f"Антифлуд Telegram за {rate.window:g} с"
        self.limit.default = str(rate.count)

    async def on_submit(self, interaction):
        if not await self.panel.interaction_check(interaction):
            return
        if not self.limit.value.isdecimal():
            await interaction.response.send_message("Введите целое число от 0 до 999999.", ephemeral=True)
            return
        bridge = self.panel.bridge
        count = int(self.limit.value)
        bridge.rate.count = count
        bridge.state.settings["rate_limit_count"] = count
        result = bridge.controls.save(interaction.user.id, f"rate_limit_count={count}")
        value = f"{count} за {bridge.rate.window:g} с" if count else "выключен"
        await interaction.response.send_message(f"Антифлуд {value}. {result}", ephemeral=True)


class StyleModal(discord.ui.Modal, title="Шаблон и цвет Embed"):
    template = discord.ui.TextInput(label="Шаблон · {text} обязателен", max_length=500,
                                    style=discord.TextStyle.paragraph)
    color = discord.ui.TextInput(label="Цвет Embed · #RRGGBB", max_length=7)

    def __init__(self, editor):
        super().__init__(timeout=300)
        self.editor = editor
        self.template.placeholder = "{name} {username} {time} {id} — {text}"
        self.template.default = editor.draft["template"]
        self.color.default = editor.draft["color"]

    async def on_submit(self, interaction):
        if not await self.editor.interaction_check(interaction):
            return
        draft = dict(self.editor.draft, template=self.template.value, color=self.color.value)
        if draft["template"] != self.editor.draft["template"]:
            draft["mode"] = "custom"
        try:
            self.editor.draft = appearance.validate(draft)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await self.editor.refresh(interaction)


class StyleEditor(discord.ui.View):
    def __init__(self, bridge, owner):
        super().__init__(timeout=300)
        self.bridge = bridge
        self.owner = owner
        self.draft = appearance.current(bridge)
        for index, key in enumerate((*appearance.FIELDS, *news.OPTIONS)):
            row = 1 if index < 5 else 3 + (index - 5) // 4
            button = discord.ui.Button(custom_id=key, row=row)

            async def toggle(interaction, field=key):
                self.draft[field] = not self.draft[field]
                await self.refresh(interaction)

            button.callback = toggle
            self.add_item(button)

    async def interaction_check(self, interaction):
        if (not self.is_finished() and interaction.user.id == self.owner
                and trusted(self.bridge, interaction.guild) and interaction.user.guild_permissions.administrator):
            return True
        await interaction.response.send_message("Откройте /style с правами администратора.", ephemeral=True)
        return False

    def preview(self):
        labels = {**appearance.FIELDS, **news.OPTIONS, "emoji": "Эмодзи TG"}
        for child in self.children:
            if child.custom_id in labels:
                child.disabled = child.custom_id in news.OPTIONS and self.draft["mode"] != "news"
                enabled = self.draft[child.custom_id]
                child.label = labels[child.custom_id] + (" ✓" if enabled else " —")
                child.style = discord.ButtonStyle.success if enabled else discord.ButtonStyle.secondary
        mode = self.draft["mode"]
        self.choose.placeholder = appearance.MODES[mode]
        text = appearance.sample(self.bridge, self.draft)
        args = appearance.message_args(text, self.draft)
        return dict(content=args.get("content"), embed=args.get("embed"), view=self,
                    allowed_mentions=discord.AllowedMentions.none())

    async def refresh(self, interaction):
        await interaction.response.edit_message(**self.preview())

    @discord.ui.select(row=0, options=[discord.SelectOption(label=v, value=k)
                                      for k, v in appearance.MODES.items()])
    async def choose(self, interaction, select):
        self.draft.update(appearance.preset(select.values[0]), color=self.draft["color"],
                          template=self.draft["template"])
        await self.refresh(interaction)

    @discord.ui.button(label="Эмодзи TG", custom_id="emoji", row=2)
    async def toggle_emoji(self, interaction, button):
        self.draft["emoji"] = not self.draft["emoji"]
        await self.refresh(interaction)

    @discord.ui.button(label="Шаблон и цвет", row=2)
    async def customize(self, interaction, button):
        await interaction.response.send_modal(StyleModal(self))

    @discord.ui.button(label="Сохранить", style=discord.ButtonStyle.primary, row=2)
    async def commit(self, interaction, button):
        result = appearance.save(self.bridge, self.draft, self.owner)
        await interaction.response.send_message(result, ephemeral=True)
