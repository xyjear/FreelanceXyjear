from __future__ import annotations

import argparse
import asyncio
import hashlib
import html
import logging
import os
import re
import signal
from datetime import datetime, timezone

from aiohttp import web
from telethon import TelegramClient, events
from telethon.errors import RPCError

from .config import RuntimeConfig
from .filters import match_text, default_keywords, default_stop_words
from .formatting import format_lead
from .sources import Source, default_sources
from .storage import LeadRecord, SourceRecord, Storage
from .rss_source import RSSItem, fetch_rss

LOGGER = logging.getLogger("src")


class LeadBot:
    def __init__(self, config: RuntimeConfig) -> None:
        self.config = config
        config.user_session_path.parent.mkdir(parents=True, exist_ok=True)
        config.bot_session_path.parent.mkdir(parents=True, exist_ok=True)
        self.storage = Storage(config.database_path)
        self.keywords: dict[str, int] = {}
        self.stop_words: list[str] = []
        self.min_score = 3
        self.poll_interval = 5
        self.sources: list[SourceRecord] = []
        self._reload_config()
        self._migrate_defaults()
        self.user_client = TelegramClient(
            str(config.user_session_path),
            config.api_id,
            config.api_hash,
        )
        self.bot_client = TelegramClient(
            str(config.bot_session_path),
            config.api_id,
            config.api_hash,
        )

    def _reload_config(self) -> None:
        self.keywords = self.storage.get_keywords() or default_keywords()
        self.stop_words = self.storage.get_stop_words() or default_stop_words()
        raw_min = self.storage.get_config("min_score")
        self.min_score = int(raw_min) if raw_min else 3
        raw_poll = self.storage.get_config("poll_interval")
        self.poll_interval = int(raw_poll) if raw_poll else 5
        self.sources = self.storage.get_sources()

    def _migrate_defaults(self) -> None:
        if not self.storage.get_keywords():
            for word, weight in default_keywords().items():
                self.storage.set_keyword(word, weight)
        if not self.storage.get_stop_words():
            for word in default_stop_words():
                self.storage.set_stop_word(word)
        if not self.storage.get_sources():
            for src in default_sources():
                self.storage.add_source(
                    src.source_type or "tg",
                    src.handle,
                    src.url,
                    src.title,
                )

    async def run(self) -> None:
        self._register_bot_commands()

        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except NotImplementedError:
                pass

        await self.bot_client.start(bot_token=self.config.bot_token)

        polling_task = asyncio.create_task(self._polling_loop(stop_event))

        try:
            await stop_event.wait()
        finally:
            polling_task.cancel()
            try:
                await polling_task
            except asyncio.CancelledError:
                pass
            await self.user_client.disconnect()
            await self.bot_client.disconnect()

    async def _polling_loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await self.user_client.start()
                self._reload_config()

                leads: list[LeadRecord] = []
                for src in self.sources:
                    if not src.enabled:
                        continue
                    if src.source_type == "tg":
                        leads.extend(await self._fetch_from_telegram(src))
                    elif src.source_type == "rss":
                        leads.extend(await self._fetch_from_rss(src))

                if leads:
                    await self._deliver_leads(leads)

                await self.user_client.disconnect()

                LOGGER.info("Sleeping for %s minutes...", self.poll_interval)
                await asyncio.sleep(self.poll_interval * 60)
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("Error in polling loop")
                await asyncio.sleep(60)

    async def shutdown(self) -> None:
        self.storage.close()

    async def _fetch_from_telegram(self, src: SourceRecord) -> list[LeadRecord]:
        try:
            entity = await self.user_client.get_entity(src.handle)
        except (ValueError, RPCError) as exc:
            LOGGER.warning("Could not resolve tg source %s: %s", src.handle, exc)
            return []

        try:
            leads: list[LeadRecord] = []
            async for msg in self.user_client.iter_messages(entity, limit=self.config.catch_up_limit):
                text = msg.message or ""
                if not text.strip():
                    continue
                match = match_text(text, self.keywords, self.stop_words, self.min_score)
                if not match.accepted:
                    continue
                link = f"https://t.me/{src.handle.removeprefix('@')}/{msg.id}"
                msg_date = (msg.date or datetime.now(timezone.utc)).isoformat()
                lead = LeadRecord(
                    source=src.handle or src.title,
                    message_id=int(msg.id),
                    link=link,
                    text=text,
                    score=match.score,
                    keywords=match.matched_keywords,
                    message_date=msg_date,
                )
                if self.storage.record_or_should_retry(lead):
                    leads.append(lead)
            return leads
        except RPCError as exc:
            LOGGER.warning("TG source %s error: %s", src.handle, exc)
            return []

    async def _fetch_from_rss(self, src: SourceRecord) -> list[LeadRecord]:
        try:
            items = await fetch_rss(src.url, limit=self.config.catch_up_limit)
            leads: list[LeadRecord] = []
            for item in items:
                text = f"{item.title} {item.description}"
                if not text.strip():
                    continue
                match = match_text(text, self.keywords, self.stop_words, self.min_score)
                if not match.accepted:
                    continue
                msg_id = int(hashlib.md5(item.guid.encode()).hexdigest()[:8], 16)
                lead = LeadRecord(
                    source=src.title,
                    message_id=msg_id,
                    link=item.link,
                    text=text[:2000],
                    score=match.score,
                    keywords=match.matched_keywords,
                    message_date=item.published,
                )
                if self.storage.record_or_should_retry(lead):
                    leads.append(lead)
            return leads
        except Exception as exc:
            LOGGER.warning("RSS source %s error: %s", src.title, exc)
            return []

    async def _deliver_leads(self, leads: list[LeadRecord]) -> None:
        src_map: dict[str, Source] = {}
        for s in self.sources:
            key = s.handle or s.title
            src_map[key] = Source(
                source_id=s.source_id,
                source_type=s.source_type,
                handle=s.handle,
                url=s.url,
                title=s.title,
                enabled=s.enabled,
            )

        for lead in leads:
            src = src_map.get(lead.source)
            body = format_lead(src or Source(title=lead.source), lead)
            try:
                await self.bot_client.send_message(
                    self.config.admin_chat_id, body, parse_mode="html", link_preview=False
                )
                self.storage.mark_notified(lead.source, lead.message_id)
                LOGGER.info("Delivered lead from %s msg %s", lead.source, lead.message_id)
            except RPCError as exc:
                LOGGER.warning("Could not deliver lead %s: %s", lead.source, exc)

    def _register_bot_commands(self) -> None:
        @self.bot_client.on(events.NewMessage)
        async def router(event: events.NewMessage.Event) -> None:
            if event.chat_id != self.config.admin_chat_id:
                return

            text = (event.message.text or "").strip()

            try:
                if not text:
                    return

                if text == "/start":
                    await send_help(event)
                elif text == "/status":
                    await send_status(event)
                elif text == "/config":
                    await send_config(event)
                elif text == "/reload":
                    self._reload_config()
                    await event.respond("🔄 Конфигурация перезагружена")
                elif text == "/listkw":
                    await send_listkw(event)
                elif text == "/liststop":
                    await send_liststop(event)
                elif text == "/listsrc":
                    await send_listsrc(event)
                elif (m := re.match(r"^/addkw\s+(.+?)\s+(\d+)$", text)):
                    word = m.group(1).strip()
                    weight = int(m.group(2))
                    if weight < 1:
                        await event.respond("❌ Вес должен быть >= 1")
                        return
                    self.storage.set_keyword(word, weight)
                    self.keywords = self.storage.get_keywords()
                    await event.respond(f"✅ Ключевое слово «{html.escape(word)}» добавлено с весом {weight}")
                elif (m := re.match(r"^/rmkw\s+(.+)$", text)):
                    word = m.group(1).strip()
                    if word not in self.keywords:
                        await event.respond(f"❌ Ключевое слово «{html.escape(word)}» не найдено")
                        return
                    self.storage.delete_keyword(word)
                    self.keywords = self.storage.get_keywords()
                    await event.respond(f"✅ Ключевое слово «{html.escape(word)}» удалено")
                elif (m := re.match(r"^/addstop\s+(.+)$", text)):
                    word = m.group(1).strip()
                    self.storage.set_stop_word(word)
                    self.stop_words = self.storage.get_stop_words()
                    await event.respond(f"✅ Стоп-слово «{html.escape(word)}» добавлено")
                elif (m := re.match(r"^/rmstop\s+(.+)$", text)):
                    word = m.group(1).strip()
                    if word not in self.stop_words:
                        await event.respond(f"❌ Стоп-слово «{html.escape(word)}» не найдено")
                        return
                    self.storage.delete_stop_word(word)
                    self.stop_words = self.storage.get_stop_words()
                    await event.respond(f"✅ Стоп-слово «{html.escape(word)}» удалено")
                elif (m := re.match(r"^/setscore\s+(\d+)$", text)):
                    score = int(m.group(1))
                    if score < 1:
                        await event.respond("❌ Минимальный score должен быть >= 1")
                        return
                    self.storage.set_config("min_score", str(score))
                    self._reload_config()
                    await event.respond(f"⭐ Минимальный score установлен на {score}")
                elif (m := re.match(r"^/setpoll\s+(\d+)$", text)):
                    interval = int(m.group(1))
                    if interval < 1:
                        await event.respond("❌ Интервал должен быть >= 1 минуты")
                        return
                    self.storage.set_config("poll_interval", str(interval))
                    self._reload_config()
                    await event.respond(f"⏱ Интервал опроса установлен на {interval} мин")
                elif (m := re.match(r"^/addsrc_tg\s+(.+)$", text)):
                    arg = m.group(1).strip()
                    parts = arg.split(maxsplit=1)
                    handle = parts[0]
                    title = parts[1] if len(parts) > 1 else handle
                    if not handle.startswith("@"):
                        await event.respond("❌ Handle должен начинаться с @")
                        return
                    src_id = self.storage.add_source("tg", handle, None, title)
                    self.sources = self.storage.get_sources()
                    await event.respond(f"✅ TG источник добавлен (id={src_id}): {html.escape(handle)} — {html.escape(title)}")
                elif (m := re.match(r"^/addsrc_rss\s+(.+)$", text)):
                    arg = m.group(1).strip()
                    parts = arg.split(maxsplit=1)
                    url = parts[0]
                    title = parts[1] if len(parts) > 1 else url
                    if not url.startswith(("http://", "https://")):
                        await event.respond("❌ URL должен начинаться с http:// или https://")
                        return
                    src_id = self.storage.add_source("rss", None, url, title)
                    self.sources = self.storage.get_sources()
                    await event.respond(f"✅ RSS источник добавлен (id={src_id}): {html.escape(title)}")
                elif (m := re.match(r"^/rmsrc\s+(\d+)$", text)):
                    src_id = int(m.group(1))
                    if not any(s.source_id == src_id for s in self.sources):
                        await event.respond(f"❌ Источник id={src_id} не найден")
                        return
                    self.storage.delete_source(src_id)
                    self.sources = self.storage.get_sources()
                    await event.respond(f"✅ Источник id={src_id} удалён")
                elif (m := re.match(r"^/togglesrc\s+(\d+)$", text)):
                    src_id = int(m.group(1))
                    if not any(s.source_id == src_id for s in self.sources):
                        await event.respond(f"❌ Источник id={src_id} не найден")
                        return
                    new_state = self.storage.toggle_source(src_id)
                    self.sources = self.storage.get_sources()
                    state_str = "включён" if new_state else "выключен"
                    await event.respond(f"✅ Источник id={src_id} {state_str}")
                else:
                    cmd = text.split(maxsplit=1)[0]
                    hint = {
                        "/addkw": "/addkw слово вес\nНапример: <code>/addkw python 5</code>",
                        "/rmkw": "/rmkw слово\nНапример: <code>/rmkw python</code>",
                        "/addstop": "/addstop слово\nНапример: <code>/addstop react</code>",
                        "/rmstop": "/rmstop слово\nНапример: <code>/rmstop react</code>",
                        "/setscore": "/setscore N — минимальный score (>= 1)\nНапример: <code>/setscore 5</code>",
                        "/setpoll": "/setpoll N — интервал опроса в минутах\nНапример: <code>/setpoll 10</code>",
                        "/addsrc_tg": "/addsrc_tg @handle [название]\nНапример: <code>/addsrc_tg @freelance_python</code>",
                        "/addsrc_rss": "/addsrc_rss url [название]\nНапример: <code>/addsrc_rss https://example.com/rss</code>",
                        "/rmsrc": "/rmsrc N — удалить источник\nНапример: <code>/rmsrc 3</code>",
                        "/togglesrc": "/togglesrc N — вкл/выкл источник\nНапример: <code>/togglesrc 3</code>",
                    }.get(cmd)
                    if hint:
                        await event.respond(f"❌ <b>Неверный синтаксис</b>\n\n{hint}", parse_mode="html")
                    else:
                        await send_help(event)
            except Exception:
                LOGGER.exception("Error handling command: %s", text)
                await event.respond("❌ Внутренняя ошибка")

        # --- Formatted response helpers ---

        async def send_help(event: events.NewMessage.Event) -> None:
            await event.respond(
                "🤖 <b>FreelanceXyjear</b>\n\n"
                "<b>📋 Основное</b>\n"
                "/start — показать это сообщение\n"
                "/status — статистика\n\n"
                "<b>🔑 Ключевые слова</b>\n"
                "/addkw слово вес — добавить\n"
                "/rmkw слово — удалить\n"
                "/listkw — список\n"
                "/setscore N — минимальный score\n\n"
                "<b>🛑 Стоп-слова</b>\n"
                "/addstop слово — добавить\n"
                "/rmstop слово — удалить\n"
                "/liststop — список\n\n"
                "<b>📡 Источники</b>\n"
                "/addsrc_tg @handle [title] — добавить TG\n"
                "/addsrc_rss url [title] — добавить RSS\n"
                "/rmsrc N — удалить\n"
                "/togglesrc N — вкл/выкл\n"
                "/listsrc — список\n\n"
                "<b>⚙️ Система</b>\n"
                "/setpoll N — интервал опроса\n"
                "/reload — перезагрузить\n"
                "/config — настройки",
                parse_mode="html",
            )

        async def send_status(event: events.NewMessage.Event) -> None:
            stats = self.storage.stats()
            enabled = sum(1 for s in self.sources if s.enabled)
            disabled = len(self.sources) - enabled
            await event.respond(
                "📊 <b>Статус</b>\n\n"
                f"📦 Лидов в БД: {stats['leads']}\n"
                f"📨 Ожидают отправки: {stats['pending']}\n"
                f"🔑 Ключевых слов: {len(self.keywords)}\n"
                f"🛑 Стоп-слов: {len(self.stop_words)}\n"
                f"📡 Источников: {len(self.sources)} ({enabled} вкл, {disabled} выкл)",
                parse_mode="html",
            )

        async def send_config(event: events.NewMessage.Event) -> None:
            stats = self.storage.stats()
            enabled = sum(1 for s in self.sources if s.enabled)
            disabled = len(self.sources) - enabled
            await event.respond(
                "⚙️ <b>Настройки</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"⭐ Минимальный score: {self.min_score}\n"
                f"⏱ Интервал опроса: {self.poll_interval} мин\n"
                f"📥 catch_up_limit: {self.config.catch_up_limit}\n"
                f"🔑 Ключевых слов: {len(self.keywords)}\n"
                f"🛑 Стоп-слов: {len(self.stop_words)}\n"
                f"📡 Источников: {len(self.sources)} ({enabled} вкл, {disabled} выкл)\n"
                f"📦 Лидов всего: {stats['leads']}",
                parse_mode="html",
            )

        async def send_listkw(event: events.NewMessage.Event) -> None:
            kws = self.storage.get_keywords()
            if not kws:
                await event.respond("🔑 Ключевые слова не заданы")
                return
            lines = [f"{html.escape(w)} — {wgt}" for w, wgt in kws.items()]
            await event.respond(
                "🔑 <b>Ключевые слова</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                + "\n".join(lines)
                + "\n━━━━━━━━━━━━━━━━━━\n"
                f"Всего: {len(kws)}",
                parse_mode="html",
            )

        async def send_liststop(event: events.NewMessage.Event) -> None:
            words = self.storage.get_stop_words()
            if not words:
                await event.respond("🛑 Стоп-слова не заданы")
                return
            escaped = [f"• {html.escape(w)}" for w in words]
            await event.respond(
                "🛑 <b>Стоп-слова</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                + "\n".join(escaped)
                + "\n━━━━━━━━━━━━━━━━━━\n"
                f"Всего: {len(words)}",
                parse_mode="html",
            )

        async def send_listsrc(event: events.NewMessage.Event) -> None:
            srcs = self.storage.get_sources()
            if not srcs:
                await event.respond("📡 Источники не настроены")
                return
            lines: list[str] = []
            enabled = 0
            for s in srcs:
                icon = "✅" if s.enabled else "❌"
                if s.enabled:
                    enabled += 1
                ident = s.handle or s.url or ""
                lines.append(
                    f"{icon} id={s.source_id} [{s.source_type}] {html.escape(ident)} — {html.escape(s.title)}"
                )
            disabled = len(srcs) - enabled
            await event.respond(
                "📡 <b>Источники</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                + "\n".join(lines)
                + "\n━━━━━━━━━━━━━━━━━━\n"
                f"Всего: {len(srcs)}, вкл: {enabled}, выкл: {disabled}",
                parse_mode="html",
            )


async def run_app() -> None:
    config = RuntimeConfig.from_env()
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    port = int(os.environ.get("PORT", 10000))
    web_app = web.Application()

    async def health(request: web.Request) -> web.Response:
        return web.Response(text="ok")

    web_app.router.add_get("/", health)
    web_app.router.add_get("/health", health)
    web_app.router.add_get("/healthz", health)

    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

    LOGGER.info("Health server listening on 0.0.0.0:%s", port)

    app = LeadBot(config)
    try:
        await app.run()
    finally:
        await runner.cleanup()
        await app.shutdown()


def cli() -> None:
    parser = argparse.ArgumentParser(description="Telegram freelance lead monitor bot.")
    parser.add_argument(
        "--check-filter",
        help="Test a text against the current keyword filter (offline).",
    )
    args = parser.parse_args()
    if args.check_filter:
        result = match_text(args.check_filter, default_keywords(), default_stop_words())
        print(result)
        return
    asyncio.run(run_app())
