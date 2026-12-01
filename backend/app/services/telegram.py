"""Telegram notification service — sends booking notifications via Bot API.

Uses `requests` (already in requirements.txt) to call the Telegram Bot API directly —
no heavy bot framework needed for one-way notifications.

Key constraint: Telegram does NOT allow bots to message users who haven't initiated
a chat with /start. If a user signed in via Telegram Login Widget but never messaged
the bot, sendMessage will return 403 "Forbidden: bot can't initiate conversation
with a user". This is expected — we log and return False without raising.
"""
import logging
from datetime import datetime, timedelta
from html import escape
from typing import NamedTuple, Optional, List

import requests

from app.core.config import settings

logger = logging.getLogger(__name__)

# Запасной адрес сайта для ссылок в сообщениях — только если в настройках нет
# SITE_URL (этот файл попал на сервер раньше нового config.py).
_SITE_URL_FALLBACK = "https://unbox.com.ge"

FORMAT_LABELS = {
    "individual": "Индивидуальная сессия",
    "group": "Групповая сессия",
    "intervision": "Интервизия",
}

# Telegram error codes we specifically handle
BOT_BLOCKED_ERRORS = {
    "Forbidden: bot was blocked by the user",
    "Forbidden: user is deactivated",
    "Forbidden: bot can't initiate conversation with a user",
}


class DayReminderItem(NamedTuple):
    """Одна бронь в напоминании накануне (send_booking_day_reminder)."""
    booking_id: str
    date: datetime                 # день брони
    start_time: str                # «11:00»
    end_time: str                  # «12:30»
    resource_name: str
    location_name: Optional[str]
    refund_open: bool              # до начала больше суток — отмена с возвратом ещё возможна


class TelegramService:
    """Sends booking notifications to users via Telegram Bot API.

    Gracefully degrades if TELEGRAM_BOT_TOKEN is unset or user hasn't started the bot.
    """

    API_BASE = "https://api.telegram.org"
    TIMEOUT = 5  # seconds per HTTP call

    def __init__(self) -> None:
        self.token = settings.TELEGRAM_BOT_TOKEN
        self.enabled = bool(self.token)
        if not self.enabled:
            logger.info("TelegramService: disabled (TELEGRAM_BOT_TOKEN unset)")

    # ─── Public API ───────────────────────────────────────────────────────────

    def send_booking_confirmation(
        self,
        *,
        chat_id: str,
        user_name: Optional[str],
        resource_name: str,
        location_name: str,
        location_address: Optional[str],
        date: datetime,
        start_time: str,
        duration_minutes: int,
        format_type: str,
        final_price: float,
        payment_method: str,
        booking_id: str,
        extras: Optional[List[str]] = None,
    ) -> bool:
        """Send confirmation message to user's Telegram.

        Returns True if delivered, False otherwise (user hasn't /started, bot blocked, etc.).
        Never raises — errors are logged.

        Owner 2026-05-29: `extras` is now itemised below the total so the
        user sees what the +N ₾ paid for (e.g. кофе +3 ₾, песочница +5 ₾).
        Previously the total already included extras but they were invisible
        in the message, which made admins suspect a pricing bug.
        """
        if not chat_id:
            return False

        greeting = (
            f"Здравствуйте, <b>{escape(user_name)}</b>!" if user_name
            else "Здравствуйте!"
        )
        end_time = self._compute_end(start_time, duration_minutes)
        date_label = self._fmt_date(date)
        duration_label = self._fmt_duration(duration_minutes)
        format_label = FORMAT_LABELS.get(format_type, format_type)
        price_label = (
            f"{int(final_price)}" if final_price == int(final_price) else f"{final_price:.2f}"
        )
        payment_label = {"subscription": "Абонемент", "bonus": "Бонусные часы"}.get(payment_method, "Баланс")
        address_line = f"\n   <i>{escape(location_address)}</i>" if location_address else ""

        # ── Extras line (only shown when present) ──
        extras_line = ""
        if extras:
            from app.services.pricing import PricingService
            extra_names = {
                "sandbox": "песочница",
                "projector": "проектор",
                "couch": "кушетка",
                "coffee_meama": "кофе Меама",
                "flipchart_free": "флипчарт",
                "table_free": "столик",
            }
            paid_parts = []
            free_parts = []
            for eid in extras:
                price = PricingService.EXTRAS_PRICES.get(eid, 0.0)
                name = extra_names.get(eid, eid)
                if price > 0:
                    paid_parts.append(f"{escape(name)} +{int(price)} ₾")
                else:
                    free_parts.append(escape(name))
            chunks = []
            if paid_parts:
                chunks.append(", ".join(paid_parts))
            if free_parts:
                # 2026-06-02 owner: бесплатные опции (flipchart_free /
                # table_free) тоже видны персоналу, без «+0 ₾».
                chunks.append(", ".join(free_parts))
            if chunks:
                extras_line = f"\n➕ {' · '.join(chunks)}"

        text = (
            f"{greeting}\n"
            f"\n"
            f"✅ <b>Бронь подтверждена</b>\n"
            f"\n"
            f"📅 <b>{escape(date_label)}</b>, {escape(start_time)} — {escape(end_time)} ({escape(duration_label)})\n"
            f"📍 {escape(resource_name)} — {escape(location_name)}{address_line}\n"
            f"👥 {escape(format_label)}"
            f"{extras_line}\n"
            f"💰 {price_label} ₾ — {escape(payment_label)}\n"
            f"\n"
            f"Отменить или перенести: https://unbox.com.ge/bookings\n"
            f"<code>#{booking_id[:8]}</code>"
        )

        return self._send_message(chat_id=chat_id, text=text, parse_mode="HTML")

    def send_booking_pending_approval(
        self,
        *,
        chat_id: str,
        user_name: Optional[str],
        resource_name: str,
        location_name: str,
        date: datetime,
        start_time: str,
        duration_minutes: int,
        final_price: float,
        booking_id: str,
    ) -> bool:
        """Notify the client that their hot booking is awaiting admin approval.

        Triggered when a booking is created within the approval window
        (12h weekday / 24h weekend) and the user isn't an admin. Without
        this message clients see "Заявка отправлена" toast on the website
        and then radio silence — Марина Бусина reported 2026-05-17 not
        knowing whether the booking was actually being processed.
        """
        if not chat_id:
            return False
        greeting = (
            f"Здравствуйте, <b>{escape(user_name)}</b>!" if user_name
            else "Здравствуйте!"
        )
        end_time = self._compute_end(start_time, duration_minutes)
        date_label = self._fmt_date(date)
        duration_label = self._fmt_duration(duration_minutes)
        price_label = (
            f"{int(final_price)}" if final_price == int(final_price) else f"{final_price:.2f}"
        )
        text = (
            f"{greeting}\n\n"
            f"⏳ <b>Заявка на бронь отправлена администратору</b>\n\n"
            f"📅 <b>{escape(date_label)}</b>, {escape(start_time)} — {escape(end_time)} ({escape(duration_label)})\n"
            f"📍 {escape(resource_name)} — {escape(location_name)}\n"
            f"💰 {price_label} ₾\n\n"
            f"Это срочное бронирование (менее 12ч в будни / 24ч в выходные до начала). "
            f"Слот закрепится за вами только после подтверждения админа — обычно в течение часа. "
            f"Если админ откажет, деньги/часы не спишутся.\n\n"
            f"Проверить статус: https://unbox.com.ge/bookings\n"
            f"<code>#{booking_id[:8]}</code>"
        )
        return self._send_message(chat_id=chat_id, text=text, parse_mode="HTML")

    def send_specialist_appointment_new(
        self,
        *,
        chat_id: str,
        specialist_name: str,
        client_name: Optional[str],
        client_phone: Optional[str],
        client_email: Optional[str],
        date: datetime,
        start_time: str,
        duration_minutes: int,
        location_name: Optional[str],
        notes: Optional[str],
        appointment_id: str,
    ) -> bool:
        """Notify a specialist that a client just booked an appointment with them.

        `chat_id` is the specialist's telegram_id (linked to their user account).
        Returns False if specialist hasn't linked Telegram or blocked the bot.
        """
        if not chat_id:
            return False

        end_time = self._compute_end(start_time, duration_minutes)
        date_label = self._fmt_date(date)
        duration_label = self._fmt_duration(duration_minutes)
        client_label = escape(client_name) if client_name else "без имени"

        contact_lines = []
        if client_phone:
            contact_lines.append(f"📞 {escape(client_phone)}")
        if client_email:
            contact_lines.append(f"✉️ {escape(client_email)}")
        contact_block = "\n".join(contact_lines)
        if contact_block:
            contact_block = "\n" + contact_block

        loc_line = f"\n📍 {escape(location_name)}" if location_name else "\n💻 Онлайн"
        notes_line = f"\n📝 {escape(notes)}" if notes else ""

        text = (
            f"🆕 <b>Новая запись от клиента</b>\n\n"
            f"👤 {client_label}{contact_block}\n"
            f"\n"
            f"📅 <b>{escape(date_label)}</b>, {escape(start_time)} — {escape(end_time)} "
            f"({escape(duration_label)}){loc_line}{notes_line}\n"
            f"\n"
            f"Управление: https://unbox.com.ge/crm/sessions\n"
            f"<code>#{appointment_id[:8]}</code>"
        )
        return self._send_message(chat_id=chat_id, text=text, parse_mode="HTML")

    def send_slot_available(
        self,
        *,
        chat_id: str,
        user_name: Optional[str],
        resource_name: str,
        location_name: Optional[str],
        date: datetime,
        start_time: str,
        end_time: str,
    ) -> bool:
        """Notify a user on their waitlist that a slot they requested has freed up.

        `chat_id` is the user's telegram_id. Returns False silently if the user
        hasn't linked Telegram or has blocked the bot — the caller should still
        proceed to mark the waitlist entry as fulfilled so we don't spam.
        """
        if not chat_id:
            return False

        greeting = (
            f"Здравствуйте, <b>{escape(user_name)}</b>!" if user_name
            else "Здравствуйте!"
        )
        date_label = self._fmt_date(date)
        loc_line = f" · {escape(location_name)}" if location_name else ""

        text = (
            f"{greeting}\n"
            f"\n"
            f"🔔 <b>Слот из вашего листа ожидания освободился!</b>\n"
            f"\n"
            f"📅 <b>{escape(date_label)}</b>, {escape(start_time)} — {escape(end_time)}\n"
            f"📍 {escape(resource_name)}{loc_line}\n"
            f"\n"
            f"Успейте забронировать до того, как его займут:\n"
            # 30.11: было …/booking — такого адреса на сайте нет, человек попадал
            # на главную. «Слежу за слотами» показывает сработавшую подписку с
            # кнопкой «Забронировать»; на телефоне адрес сам уходит в /m/waitlist.
            f"{self._site_link('/dashboard/waitlist')}"
        )

        return self._send_message(chat_id=chat_id, text=text, parse_mode="HTML")

    def send_waitlist_subscribed(
        self,
        *,
        chat_id: str,
        user_name: Optional[str],
        resource_name: str,
        location_name: Optional[str],
        date: datetime,
        start_time: str,
        end_time: str,
    ) -> bool:
        """Confirm to the user that their waitlist subscription is active.

        Shipped together with `send_slot_available`: subscribe-confirmation +
        slot-freed-alert form a closed loop so the user never wonders "did
        the bot register me?". Mirrors the `send_slot_available` formatting
        on purpose — same fields, same place, just a different verb at the
        top so it scans identically in the chat history.
        """
        if not chat_id:
            return False

        greeting = (
            f"Здравствуйте, <b>{escape(user_name)}</b>!" if user_name
            else "Здравствуйте!"
        )
        date_label = self._fmt_date(date)
        loc_line = f" · {escape(location_name)}" if location_name else ""

        text = (
            f"{greeting}\n"
            f"\n"
            f"👀 <b>Вы отслеживаете слот</b>\n"
            f"\n"
            f"📅 <b>{escape(date_label)}</b>, {escape(start_time)} — {escape(end_time)}\n"
            f"📍 {escape(resource_name)}{loc_line}\n"
            f"\n"
            f"Как только в этом центре освободится любой кабинет на это время — пришлю уведомление сюда же.\n"
            f"\n"
            f"Отписаться от слота: https://unbox.com.ge/dashboard/waitlist"
        )

        return self._send_message(chat_id=chat_id, text=text, parse_mode="HTML")

    def send_specialist_appointment_cancelled(
        self,
        *,
        chat_id: str,
        audience: str,  # "specialist" | "client"
        specialist_name: str,
        client_name: Optional[str],
        date: datetime,
        start_time: str,
        duration_minutes: int,
        location_name: Optional[str],
    ) -> bool:
        """Notify either the specialist or the client that an appointment was cancelled."""
        if not chat_id:
            return False

        end_time = self._compute_end(start_time, duration_minutes)
        date_label = self._fmt_date(date)
        loc_line = f"\n📍 {escape(location_name)}" if location_name else "\n💻 Онлайн"

        if audience == "specialist":
            header = "❌ <b>Запись отменена</b>"
            body = f"Клиент: <b>{escape(client_name or 'без имени')}</b>"
        else:
            header = "❌ <b>Ваша запись отменена</b>"
            body = f"Специалист: <b>{escape(specialist_name)}</b>"

        text = (
            f"{header}\n\n"
            f"{body}\n"
            f"📅 {escape(date_label)}, {escape(start_time)} — {escape(end_time)}{loc_line}"
        )
        return self._send_message(chat_id=chat_id, text=text, parse_mode="HTML")

    # ─── Transport ────────────────────────────────────────────────────────────

    def send_message(self, chat_id: str, text: str, parse_mode: str = "HTML") -> bool:
        """Generic public sender for ad-hoc Telegram messages — used by
        callers that don't fit one of the booking-specific helpers (e.g.
        series-end reminders). Same retry / blocked-bot handling as the
        private helper."""
        return self._send_message(chat_id=str(chat_id), text=text, parse_mode=parse_mode)

    def _send_message(
        self, *, chat_id: str, text: str, parse_mode: Optional[str] = None,
        disable_web_page_preview: bool = True,
        reply_markup: Optional[dict] = None,
    ) -> bool:
        if not self.enabled:
            logger.info("[tg:disabled] chat_id=%s text_len=%d", chat_id, len(text))
            return False

        url = f"{self.API_BASE}/bot{self.token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": disable_web_page_preview,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup

        try:
            r = requests.post(url, json=payload, timeout=self.TIMEOUT)
            data = r.json() if r.content else {}
            if data.get("ok"):
                logger.info("[tg:sent] chat_id=%s", chat_id)
                return True

            description = data.get("description", "")
            if any(err in description for err in BOT_BLOCKED_ERRORS):
                # Expected — user hasn't /started or blocked the bot. Not an error.
                logger.info("[tg:skip] chat_id=%s reason=%r", chat_id, description)
            else:
                logger.warning("[tg:error] chat_id=%s status=%d resp=%r",
                               chat_id, r.status_code, data)
            return False
        except requests.RequestException as e:
            logger.error("[tg:network-error] chat_id=%s err=%r", chat_id, e)
            return False

    # ─── Admin alerts (TELEGRAM_ADMIN_CHAT_ID group) ─────────────────────────

    def send_admin_alert(
        self, text: str, parse_mode: str = "HTML",
        reply_markup: Optional[dict] = None,
    ) -> bool:
        """Post to the private admin group (TELEGRAM_ADMIN_CHAT_ID).

        Used for: new bookings via bot, /help escalations, bot fallbacks,
        daily summaries. Silently no-ops if the chat id is unset so dev
        environments don't crash — only prod should have it configured.

        `reply_markup` (optional) — inline keyboard, e.g. ✅/❌ на горячей
        броне из бота. Раньше его тут не было: бронь через бот шла на
        подтверждение, а кнопок в алерте не было — админ видел заявку, но
        подтвердить её из чата не мог.
        """
        chat_id = settings.TELEGRAM_ADMIN_CHAT_ID
        if not chat_id:
            logger.debug("[tg:admin-alert] TELEGRAM_ADMIN_CHAT_ID unset, skipping")
            return False
        return self._send_message(
            chat_id=str(chat_id), text=text, parse_mode=parse_mode,
            reply_markup=reply_markup,
        )

    def send_hot_booking_dms(self, text: str, reply_markup: Optional[dict] = None) -> int:
        """Дублирует срочную бронь в личные чаты из TELEGRAM_HOT_BOOKING_DM_IDS.

        Егор просил: в общем чате срочные брони теряются. Шлём копию с теми же
        кнопками ✅/❌ каждому id из списка. Отдельная ошибка (кто-то не начал
        диалог с ботом) не рушит остальных. Возвращает число успешных отправок.
        """
        raw = settings.TELEGRAM_HOT_BOOKING_DM_IDS or ""
        ids = [x.strip() for x in raw.split(",") if x.strip()]
        sent = 0
        for cid in ids:
            try:
                if self._send_message(chat_id=cid, text=text, parse_mode="HTML",
                                      reply_markup=reply_markup):
                    sent += 1
            except Exception as e:  # noqa: BLE001
                logger.warning("[tg:hot-dm] failed for %s: %r", cid, e)
        return sent

    def send_owner_summary(self, text: str, parse_mode: str = "HTML") -> bool:
        """Post to the owner-only chat (TELEGRAM_OWNER_CHAT_ID).

        Used for the daily money/hours rollup that goes to the founder
        instead of every admin. Falls back to the admin group when the
        owner chat isn't configured — that preserves the legacy
        behaviour for environments that haven't set it yet.
        """
        chat_id = settings.TELEGRAM_OWNER_CHAT_ID or settings.TELEGRAM_ADMIN_CHAT_ID
        if not chat_id:
            logger.debug("[tg:owner-summary] no chat id configured, skipping")
            return False
        return self._send_message(chat_id=str(chat_id), text=text, parse_mode=parse_mode)

    # ── Structured per-event admin notifications ─────────────────────────────
    #
    # Single entry point so callers don't have to format markup themselves —
    # they pass the event type and a dict of fields, we compose the message.
    # All times are stamped Tbilisi (UTC+4) so admins see what their phone
    # would naturally show.
    EVENT_TITLES = {
        "booking_created":           ("🆕", "Новая бронь"),
        "booking_series_created":    ("🔁", "Новая серия броней"),
        "booking_pending_approval":  ("⏳", "Срочная бронь — нужно подтвердить"),
        "booking_cancelled":         ("✖",  "Отмена брони"),
        "booking_rescheduled":       ("↻",  "Перенос брони"),
        "booking_re_rent_listed":    ("🔄", "Выставлена на переаренду"),
        "booking_re_rent_taken":     ("✓",  "Переаренда состоялась"),
        "crm_access_request":        ("🔑", "Заявка на доступ к CRM"),
        "specialist_application":    ("👤", "Заявка специалиста в каталог"),
        "booking_charge_waived":     ("🩹", "Штраф за бронь снят"),
        "booking_format_changed":    ("🔄", "Изменён формат брони"),
        "credit_limit_exceeded":     ("🚨", "Превышен кредитный лимит"),
        "future_booking_overload":   ("📊", "Много будущих броней у клиента"),
        "waitlist_user_no_tg":       ("📞", "Слот освободился — клиент без TG"),
        "booking_price_changed":     ("💰", "Изменена цена брони"),
        "booking_with_extras":       ("🧰", "Бронь с допуслугами — нужно подготовить"),
        "hot_booking_money_fallback": ("💸", "Срочная бронь подтверждена деньгами — часов абонемента не хватило"),
    }

    # 04.09 (просьба админов из ленты): день недели рядом с каждой датой.
    _RU_WD = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")

    @classmethod
    def _annotate_weekdays(cls, text: str) -> str:
        """«11.09.2026» → «11.09.2026 (чт)» во всех полях ленты. Дата, за
        которой уже идёт скобка, не трогается (защита от двойной пометки)."""
        import re as _re

        def _repl(m):
            try:
                dt = datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            except ValueError:
                return m.group(0)
            return f"{m.group(0)} ({cls._RU_WD[dt.weekday()]})"

        return _re.sub(r"\b(\d{2})\.(\d{2})\.(\d{4})(?!\s*\()", _repl, text)

    @staticmethod
    def hot_booking_markup(booking_id) -> dict:
        """Кнопки ✅/❌ для срочной брони. ЕДИНОЕ место сборки — раньше этот
        inline_keyboard собирался руками в трёх местах (веб-путь, бот-путь),
        и когда в бот-пути его забыли, кнопки пропали. Теперь один источник,
        покрытый тестом (tests/test_regression_guard.py)."""
        return {
            "inline_keyboard": [[
                {"text": "✅ Подтвердить", "callback_data": f"ba:{booking_id}"},
                {"text": "❌ Отклонить",   "callback_data": f"br:{booking_id}"},
            ]]
        }

    def send_admin_event(self, *, event: str, fields: dict, reply_markup: Optional[dict] = None,
                         dm_copy: bool = False) -> bool:
        """Structured admin alert. `fields` is rendered as `key: value` lines
        in insertion order. Falsy values are skipped so optional keys can be
        passed unconditionally without producing empty rows.

        `reply_markup` (optional) — inline keyboard JSON dict, e.g. for
        approve/reject buttons on hot-bookings. Forwarded as-is to TG API.

        `dm_copy` — продублировать это же сообщение (с кнопками) в личные чаты
        из TELEGRAM_HOT_BOOKING_DM_IDS. Для срочных броней, чтобы не терялись
        в общей ленте (просьба Егора).
        """
        chat_id = settings.TELEGRAM_ADMIN_CHAT_ID
        if not chat_id:
            return False
        emoji, title = self.EVENT_TITLES.get(event, ("🔔", event))
        lines = [f"{emoji} <b>{title}</b>", ""]
        for key, val in fields.items():
            if val is None or val == "":
                continue
            lines.append(f"<b>{escape(str(key))}:</b> {self._annotate_weekdays(str(val))}")
        # Footer: when the event happened, in Tbilisi local — admins always
        # operate in this tz and don't care about UTC.
        from datetime import timezone as _tz, timedelta as _td
        tb_now = datetime.now(_tz.utc) + _td(hours=4)
        lines.append("")
        lines.append(f"<i>{tb_now.strftime('%H:%M · %d.%m.%Y')} (Батуми)</i>")
        text = "\n".join(lines)
        ok = self._send_message(
            chat_id=str(chat_id),
            text=text,
            parse_mode="HTML",
            reply_markup=reply_markup,
        )
        if dm_copy:
            self.send_hot_booking_dms(text, reply_markup)
        return ok

    # ─── Excel #58 — cancel / reschedule / reminder ──────────────────────────

    def send_booking_cancelled(
        self,
        *,
        chat_id: str,
        resource_name: str,
        location_name: Optional[str],
        date: datetime,
        start_time: str,
        refund_percent: float = 1.0,
        reason: Optional[str] = None,
        booking_id: Optional[str] = None,
    ) -> bool:
        """Notify the booking owner that their booking was cancelled.

        refund_percent: 1.0 = full refund, 0.5 = 50% penalty, 0.0 = no refund.
        reason: optional human-readable note (shown verbatim to the user).
        """
        if not chat_id:
            return False

        date_label = self._fmt_date(date)
        refund_label = (
            "полный возврат" if refund_percent >= 0.99
            else f"возврат {int(refund_percent * 100)}%" if refund_percent > 0
            else "без возврата"
        )
        loc_line = f" · {escape(location_name)}" if location_name else ""
        reason_line = f"\n\n<i>Причина: {escape(reason)}</i>" if reason else ""
        id_line = f"\n<code>#{booking_id[:8]}</code>" if booking_id else ""

        text = (
            f"✖ <b>Бронь отменена</b>\n\n"
            f"📅 {escape(date_label)}, {escape(start_time)}\n"
            f"📍 {escape(resource_name)}{loc_line}\n"
            f"💰 {refund_label}{reason_line}{id_line}"
        )
        return self._send_message(chat_id=chat_id, text=text, parse_mode="HTML")

    def send_rerent_taken(
        self,
        *,
        chat_id: str,
        resource_name: str,
        location_name: Optional[str],
        date: datetime,
        start_time: str,
        refund_amount: float,
        new_balance: float,
        booking_id: Optional[str] = None,
        duration: Optional[int] = None,
        remaining: str = "",
        refund_percent: float = 0.5,
        not_charged: bool = False,
    ) -> bool:
        """Notify the original owner that their re-rent-listed slot was
        taken by someone else. They get the refund (50% by policy) and a
        balance update line.

        09.11: пересдача, выставленная раньше правила «только меньше суток»,
        забрана за сутки и больше до начала — возврат 100 % (refund_percent=1.0).
        Бронь ещё не списана (not_charged) — пишем, что ничего не спишем, а не «+0,00 ₾»."""
        if not chat_id:
            return False
        date_label = self._fmt_date(date)
        loc_line = f" · {escape(location_name)}" if location_name else ""
        pct_label = f"{refund_percent * 100:g}%"
        if not_charged and refund_amount < 0.01:
            bal_line = "💰 Бронь ещё не была оплачена — за это время ничего не спишем."
        else:
            bal_line = (
                f"💰 Возвращено: <b>+{refund_amount:.2f} ₾</b> ({pct_label} за занятое время)\n"
                f"💼 Баланс: <b>{new_balance:+.2f} ₾</b>"
            )
        when = f"{escape(start_time)}, {duration} мин" if duration else escape(start_time)
        # Заняли часть брони — остальное время всё ещё за владельцем (04.11).
        rest_line = (f"🕐 Осталось за вами и на пересдаче: {escape(remaining)}\n\n" if remaining else "")
        id_line = f"\n<code>#{booking_id[:8]}</code>" if booking_id else ""
        text = (
            f"♻️ <b>Слот переарендован</b>\n\n"
            f"📅 {escape(date_label)}, {when}\n"
            f"📍 {escape(resource_name)}{loc_line}\n\n"
            f"{rest_line}"
            f"{bal_line}"
            f"{id_line}"
        )
        return self._send_message(chat_id=chat_id, text=text, parse_mode="HTML")

    def send_booking_rescheduled(
        self,
        *,
        chat_id: str,
        resource_name: str,
        old_date: datetime,
        old_start_time: str,
        new_date: datetime,
        new_start_time: str,
        duration_minutes: int,
        booking_id: Optional[str] = None,
    ) -> bool:
        """Notify the booking owner that their booking moved to a new slot."""
        if not chat_id:
            return False

        old_label = f"{self._fmt_date(old_date)}, {old_start_time}"
        new_end = self._compute_end(new_start_time, duration_minutes)
        new_label = f"{self._fmt_date(new_date)}, {new_start_time}–{new_end}"
        id_line = f"\n<code>#{booking_id[:8]}</code>" if booking_id else ""

        text = (
            f"↻ <b>Бронь перенесена</b>\n\n"
            f"📍 {escape(resource_name)}\n"
            f"\n"
            f"Было: <s>{escape(old_label)}</s>\n"
            f"Стало: <b>{escape(new_label)}</b>{id_line}"
        )
        return self._send_message(chat_id=chat_id, text=text, parse_mode="HTML")

    def send_booking_reminder(
        self,
        *,
        chat_id: str,
        resource_name: str,
        location_name: Optional[str],
        location_address: Optional[str],
        date: datetime,
        start_time: str,
        duration_minutes: int,
        booking_id: Optional[str] = None,
    ) -> bool:
        """Send a T-minus-2h reminder. Caller should stamp reminder_sent_at on
        the booking when this returns True so we never double-notify."""
        if not chat_id:
            return False

        date_label = self._fmt_date(date)
        end_time = self._compute_end(start_time, duration_minutes)
        loc_line = f" · {escape(location_name)}" if location_name else ""
        address_line = f"\n<i>{escape(location_address)}</i>" if location_address else ""
        id_line = f"\n<code>#{booking_id[:8]}</code>" if booking_id else ""

        text = (
            f"⏰ <b>Напоминание</b>\n"
            f"\n"
            f"Через 2 часа — ваша бронь:\n"
            f"\n"
            f"📅 {escape(date_label)}, <b>{escape(start_time)} — {escape(end_time)}</b>\n"
            f"📍 {escape(resource_name)}{loc_line}{address_line}{id_line}"
        )
        return self._send_message(chat_id=chat_id, text=text, parse_mode="HTML")

    # ─── Напоминания, которые помогают (шаг 4 мобильной брони, 28.11) ────────
    #
    # Два сообщения владельцу брони: «завтра у вас бронь — отменить с возвратом
    # можно до …» и «бронь заканчивается, кабинет после вас свободен — можно
    # продлить». Кого и когда спрашивать, решает services/booking_reminders.py;
    # здесь только текст, кнопки и отправка.
    #
    # Кнопки — ТОЛЬКО ссылки на сайт (url), без callback_data: из бота ничего не
    # отменяется, не переносится и не списывается. Человек попадает на экран
    # сайта, где видит цену и сам подтверждает действие.

    DAY_REMINDER_MAX_LINES = 12  # длиннее список не читается; остальное — «и ещё N»

    @staticmethod
    def _site_link(path: str) -> str:
        """Адрес на сайте: база — только из настроек (SITE_URL). Запасной адрес —
        на случай, если этот файл окажется на сервере раньше нового config.py:
        сообщение «слот освободился» не должно из-за этого пропасть."""
        return (getattr(settings, "SITE_URL", None) or _SITE_URL_FALLBACK).rstrip("/") + path

    @staticmethod
    def _plural_bookings(n: int) -> str:
        """1 бронь · 2–4 брони · 5–20 броней · 21 бронь …"""
        if n % 10 == 1 and n % 100 != 11:
            return "бронь"
        if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
            return "брони"
        return "броней"

    @staticmethod
    def booking_day_reminder_markup(items: List["DayReminderItem"]) -> dict:
        """Кнопки напоминания накануне. Одна бронь — «Открыть бронь» и, пока до
        начала больше суток, «Перенести» (сразу на её день); несколько — одна
        «Мои брони». Позже суток клиенту перенос уже закрыт (кроме бесплатных
        переносов абонемента — они в самой брони), кнопку-тупик не показываем."""
        link = TelegramService._site_link
        if len(items) == 1:
            it = items[0]
            row = [{"text": "Открыть бронь", "url": link(f"/m/bookings?open={it.booking_id}")}]
            if it.refund_open:
                row.append({"text": "Перенести",
                            "url": link(f"/m/find?reschedule={it.booking_id}&date={it.date.strftime('%Y-%m-%d')}")})
            return {"inline_keyboard": [row]}
        return {"inline_keyboard": [[{"text": "Мои брони", "url": link("/m/bookings")}]]}

    @staticmethod
    def booking_day_reminder_text(items: List["DayReminderItem"]) -> str:
        """Текст напоминания накануне: `items` — брони ОДНОГО человека на завтра,
        по времени начала. Срок отмены с возвратом — за сутки до начала, то
        есть сегодня в час начала брони; `refund_open=False` — он уже прошёл."""
        day_label = escape(TelegramService._fmt_date_short(items[0].date))
        if len(items) == 1:
            it = items[0]
            where = escape(it.resource_name)
            if it.location_name:
                where += f" · {escape(it.location_name)}"
            deadline = (
                f"Отменить с полным возвратом можно до сегодня {escape(it.start_time)}. "
                "Позже — только «Пересдать»."
                if it.refund_open else
                "Отмена с возвратом уже закрыта — бронь можно пересдать."
            )
            return (
                f"📅 <b>Завтра, {day_label}, {escape(it.start_time)}–{escape(it.end_time)}</b>\n"
                f"📍 {where}\n"
                f"\n"
                f"{deadline}"
            )

        n = len(items)
        any_open = any(it.refund_open for it in items)
        # Кабинеты с одинаковым названием есть в разных центрах — центр
        # дописываем, только если брони человека завтра в разных.
        several_places = len({it.location_name for it in items}) > 1
        lines = []
        for it in items[:TelegramService.DAY_REMINDER_MAX_LINES]:
            line = f"• {escape(it.start_time)}–{escape(it.end_time)} · {escape(it.resource_name)}"
            if several_places and it.location_name:
                line += f" · {escape(it.location_name)}"
            if it.refund_open:
                line += f" — отмена с возвратом до {escape(it.start_time)}"
            elif any_open:
                line += " — отмена с возвратом уже закрыта"
            lines.append(line)
        if n > len(lines):
            lines.append(f"… и ещё {n - len(lines)}")
        footer = (
            "Позже указанного времени бронь можно только пересдать."
            if any_open else
            "Отмена с возвратом уже закрыта — брони можно пересдать."
        )
        return (
            f"📅 <b>Завтра, {day_label} — {n} {TelegramService._plural_bookings(n)}</b>\n"
            f"\n"
            + "\n".join(lines) + "\n"
            f"\n"
            f"{footer}"
        )

    def send_booking_day_reminder(self, *, chat_id: str, items: List["DayReminderItem"]) -> bool:
        """ОДНО сообщение человеку про все его брони на завтра. Вызывающий
        ставит отметку (Booking.reminder_day_sent_for) только при True."""
        if not chat_id or not items:
            return False
        return self._send_message(
            chat_id=chat_id,
            text=self.booking_day_reminder_text(items),
            parse_mode="HTML",
            reply_markup=self.booking_day_reminder_markup(items),
        )

    @staticmethod
    def booking_end_reminder_markup(booking_id) -> dict:
        """Кнопка «Продлить на 30 минут» — ссылка на бронь на сайте: цену и
        подтверждение человек видит там, из бота ничего не списывается."""
        return {"inline_keyboard": [[{
            "text": "Продлить на 30 минут",
            "url": TelegramService._site_link(f"/m/bookings?open={booking_id}&do=extend"),
        }]]}

    @staticmethod
    def booking_end_reminder_text(*, resource_name: str, end_time: str, free_until: str,
                                  minutes_left: int = 10) -> str:
        return (
            f"⏳ <b>Через {int(minutes_left)} минут бронь заканчивается</b>\n"
            f"📍 {escape(resource_name)}, до {escape(end_time)}\n"
            f"\n"
            f"После вас кабинет свободен до {escape(free_until)}. "
            f"Можно продлить на 30 минут — цену покажем до подтверждения."
        )

    def send_booking_end_reminder(
        self,
        *,
        chat_id: str,
        resource_name: str,
        end_time: str,
        free_until: str,
        booking_id: str,
        minutes_left: int = 10,
    ) -> bool:
        """«Бронь заканчивается, после вас свободно — можно продлить». Шлётся
        только когда следующие 30 минут в кабинете действительно свободны
        (проверяет вызывающий). Отметка — Booking.reminder_end_sent_for."""
        if not chat_id:
            return False
        return self._send_message(
            chat_id=chat_id,
            text=self.booking_end_reminder_text(
                resource_name=resource_name, end_time=end_time,
                free_until=free_until, minutes_left=minutes_left,
            ),
            parse_mode="HTML",
            reply_markup=self.booking_end_reminder_markup(booking_id),
        )

    # ─── Helpers ──────────────────────────────────────────────────────────────

    # Названия по-русски вписаны сюда, а не берутся из локали системы: на
    # сервере русской локали нет, strftime('%B') дал бы «December».
    _RU_MONTHS_GEN = ("января", "февраля", "марта", "апреля", "мая", "июня",
                      "июля", "августа", "сентября", "октября", "ноября", "декабря")

    @staticmethod
    def _fmt_date(d: datetime) -> str:
        weekdays = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
        return f"{weekdays[d.weekday()].capitalize()}, {d.day} {TelegramService._RU_MONTHS_GEN[d.month - 1]}"

    @staticmethod
    def _fmt_date_short(d: datetime) -> str:
        """«вт, 1 декабря» — короткий день недели, как в ленте админов (_RU_WD)."""
        return f"{TelegramService._RU_WD[d.weekday()]}, {d.day} {TelegramService._RU_MONTHS_GEN[d.month - 1]}"

    @staticmethod
    def _compute_end(start_time: str, duration_minutes: int) -> str:
        try:
            h, m = map(int, start_time.split(":"))
            dt = datetime(2000, 1, 1, h, m) + timedelta(minutes=duration_minutes)
            return dt.strftime("%H:%M")
        except Exception:
            return "??:??"

    @staticmethod
    def _fmt_duration(minutes: int) -> str:
        hours = minutes / 60
        if hours == int(hours):
            return f"{int(hours)} ч."
        return f"{hours:.1f} ч."


telegram_service = TelegramService()
