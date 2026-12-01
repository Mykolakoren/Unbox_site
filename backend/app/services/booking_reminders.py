"""Напоминания о брони в Telegram, которые помогают (шаг 4 плана мобильной брони, 28.11).

Прежнее напоминание «через 2 часа — ваша бронь» только сообщает. Эти два —
подсказывают, что ещё можно сделать, и дают кнопку-ссылку на нужный экран сайта:

  * send_day_before — утром накануне ОДНО сообщение человеку про все его брони
    на завтра: до какого часа отмена с возвратом (за сутки до начала в этот же
    час крон списывает оплату, позже бронь можно только пересдать).
  * send_before_end — за 5–15 минут до конца идущей брони, и только если
    следующие 30 минут в этом кабинете свободны: «можно продлить».

Оба шага зовёт ручка POST /telegram/send-reminders (крон каждые 10 минут), и
только при включённом флаге: settings.BOOKING_REMINDER_DAY_ENABLED /
settings.BOOKING_REMINDER_END_ENABLED. По умолчанию оба выключены.

Что здесь НЕЛЬЗЯ:
  * двигать деньги, часы абонемента и сами брони. Модуль пишет в бронь только
    две свои отметки — reminder_day_sent_for и reminder_end_sent_for (это
    проверяет сторож tests/guard_booking_reminders_2026_11.py);
  * кнопки с действием. В сообщениях только ссылки на сайт: цену и
    подтверждение человек видит там.

Защита от повтора — «для какого момента отправили», а не «когда»: отметка равна
началу (накануне) или концу (перед концом) брони, про которые ушло сообщение.
Перенесли или продлили — момент другой, напоминание взводится само.

Время — Тбилиси (UTC+4, без летнего): день и «ЧЧ:ММ» брони хранятся по Тбилиси.
"""
from __future__ import annotations

import logging
import time as _time
from datetime import datetime, timedelta
from typing import Optional

from sqlmodel import Session, select

from app.models.booking import Booking
from app.models.location import Location
from app.models.resource import Resource
from app.models.user import User
from app.services.billing_defer import booking_start_dt_tbilisi, tbilisi_now
from app.services.location_dates import closure_reason
from app.services.resource_windows import RESOURCE_WINDOWS
from app.services.staff_scope import room_access_reason
from app.services.telegram import DayReminderItem, telegram_service

logger = logging.getLogger(__name__)

# Сервер живёт в UTC, а Booking.created_at пишется его часами (datetime.now) —
# к времени Тбилиси приводим этим сдвигом.
TBILISI_OFFSET = timedelta(hours=4)

# ── Накануне ─────────────────────────────────────────────────────────────────
DAY_SEND_FROM_HOUR = 8     # раньше не будим
DAY_SEND_UNTIL_HOUR = 21   # позже не пишем; проспали 08:00 — догоняем до этого часа
FRESH_BOOKING = timedelta(hours=3)        # только что созданную бронь не напоминаем
REFUND_DEADLINE = timedelta(hours=24)     # отмена с возвратом — не позже чем за сутки
# Не достучались до человека (бот заблокирован или сеть) — следующая попытка не
# раньше чем через час, а не каждые 10 минут до вечера. Память процесса:
# после перезапуска сервиса попытка просто повторится.
RETRY_COOLDOWN = timedelta(hours=1)
_retry_after: dict[str, datetime] = {}

# ── Перед концом ─────────────────────────────────────────────────────────────
END_WINDOW_FROM = timedelta(minutes=5)    # конец брони в (сейчас+5, сейчас+15] —
END_WINDOW_TO = timedelta(minutes=15)     # ширина = шагу крона: каждая бронь попадает в один запуск
EXTEND_BY = timedelta(minutes=30)         # что предлагаем: продлить на 30 минут
CLOSE_HOUR = 22                           # центр работает до 22:00

# Крон ждёт ответа ручки 30 секунд, а одна отправка в Telegram — до 5 секунд.
# Поэтому у каждого шага свой запас времени: кому не хватило — «перед концом»
# пропускаем (через 10 минут уже поздно), «накануне» уходит следующим запуском.
END_SEND_BUDGET_SEC = 6.0
DAY_SEND_BUDGET_SEC = 10.0


# ── Общие помощники ──────────────────────────────────────────────────────────

def _midnight(dt: datetime) -> datetime:
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _hhmm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def _owners(session: Session, bookings: list[Booking]) -> dict:
    """Владелец каждой брони: по user_uuid, запасной путь — почта в user_id
    (как в /telegram/send-reminders). Ключ — id брони."""
    ids = {b.user_uuid for b in bookings if b.user_uuid}
    by_id = {}
    if ids:
        by_id = {u.id: u for u in session.exec(select(User).where(User.id.in_(ids))).all()}  # type: ignore[attr-defined]
    out = {}
    by_email: dict[str, Optional[User]] = {}
    for b in bookings:
        owner = by_id.get(b.user_uuid) if b.user_uuid else None
        if owner is None and b.user_id:
            if b.user_id not in by_email:
                by_email[b.user_id] = session.exec(select(User).where(User.email == b.user_id)).first()
            owner = by_email[b.user_id]
        if owner is not None:
            out[b.id] = owner
    return out


def _places(session: Session, bookings: list[Booking]) -> tuple[dict, dict]:
    """Кабинеты и центры этих броней одним запросом на таблицу."""
    res_ids = {b.resource_id for b in bookings}
    resources = {}
    if res_ids:
        resources = {r.id: r for r in session.exec(select(Resource).where(Resource.id.in_(res_ids))).all()}  # type: ignore[attr-defined]
    loc_ids = {r.location_id for r in resources.values() if r.location_id}
    locations = {}
    if loc_ids:
        locations = {l.id: l for l in session.exec(select(Location).where(Location.id.in_(loc_ids))).all()}  # type: ignore[attr-defined]
    return resources, locations


def _reachable(owner: Optional[User], stats: dict) -> bool:
    """Есть кому писать: владелец найден, Telegram привязан, аккаунт не в архиве."""
    if owner is None or not owner.telegram_id:
        stats["skipped_no_telegram"] += 1
        return False
    if owner.archived_at:
        stats["skipped_archived"] += 1
        return False
    return True


def _cooling_down(key: str, now: datetime) -> bool:
    until = _retry_after.get(key)
    if until is not None and now < until <= now + RETRY_COOLDOWN:
        return True
    _retry_after.pop(key, None)  # срок вышел (или часы прыгнули) — пробуем снова
    return False


# ── 1. Накануне: одно сообщение про все брони на завтра ──────────────────────

def send_day_before(session: Session, now: Optional[datetime] = None, *,
                    budget_sec: float = DAY_SEND_BUDGET_SEC) -> dict:
    """Каждому, у кого завтра брони, — одно сообщение со сроком отмены.

    Отбор: подтверждённые брони на завтра (по Тбилиси), про это начало ещё не
    писали, бронь создана не меньше 3 часов назад, у владельца привязан
    Telegram и он не в архиве, центр в этот день работает. Шлём с 08:00 до
    21:00. Отметка ставится только после удачной отправки и сохраняется по
    человеку: сбой у одного не мешает остальным.

    `now` — «сейчас» по Тбилиси (для тестов). Возвращает счётчики.
    """
    now = now or tbilisi_now()
    stats = {
        "sent": 0, "bookings": 0, "failed": 0, "deferred": 0, "cooldown": 0,
        "skipped_fresh": 0, "skipped_no_telegram": 0, "skipped_archived": 0,
        "skipped_closed_location": 0, "quiet_hours": False,
    }
    if not (DAY_SEND_FROM_HOUR <= now.hour < DAY_SEND_UNTIL_HOUR):
        stats["quiet_hours"] = True
        return stats

    tomorrow = _midnight(now) + timedelta(days=1)
    rows = session.exec(
        select(Booking)
        .where(Booking.status == "confirmed")
        .where(Booking.date >= tomorrow)
        .where(Booking.date < tomorrow + timedelta(days=1))
    ).all()

    due: list[tuple[Booking, datetime]] = []
    for b in rows:
        start = booking_start_dt_tbilisi(b)
        if start is None or b.reminder_day_sent_for == start:
            continue  # время не разобрать или про это начало уже писали
        if b.created_at is not None and b.created_at + TBILISI_OFFSET > now - FRESH_BOOKING:
            stats["skipped_fresh"] += 1
            continue
        due.append((b, start))
    if not due:
        return stats

    due_bookings = [b for b, _ in due]
    owners = _owners(session, due_bookings)
    resources, locations = _places(session, due_bookings)

    people: dict = {}  # id владельца → (кому писать, [(бронь, начало, строка сообщения)])
    for b, start in due:
        owner = owners.get(b.id)
        if not _reachable(owner, stats):
            continue
        # Бронь ещё стоит в центре, который в этот день уже не работает (ждёт
        # переезда): звать человека по старому адресу нельзя. Перенесут в
        # работающий центр — напоминание уйдёт.
        if closure_reason(session, b.resource_id, b.date):
            stats["skipped_closed_location"] += 1
            continue
        res = resources.get(b.resource_id)
        loc = locations.get(res.location_id) if res is not None and res.location_id else None
        item = DayReminderItem(
            booking_id=str(b.id),
            date=b.date,
            start_time=_hhmm(start),
            end_time=_hhmm(start + timedelta(minutes=int(b.duration or 0))),
            resource_name=(res.name if res is not None and res.name else b.resource_id),
            location_name=(loc.name if loc is not None else None),
            refund_open=(start - now) > REFUND_DEADLINE,
        )
        people.setdefault(owner.id, (str(owner.id), str(owner.telegram_id), []))[2].append((b, start, item))

    # Всё, что нужно для текста, собрано ДО первой записи: после commit объекты
    # базы «протухают», и каждое обращение к ним стоило бы отдельного запроса.
    plan = sorted(people.values(), key=lambda p: min(start for _, start, _ in p[2]))
    deadline = _time.monotonic() + budget_sec
    for owner_key, chat_id, entries in plan:
        if _cooling_down(owner_key, now):
            stats["cooldown"] += 1
            continue
        if _time.monotonic() >= deadline:
            stats["deferred"] += 1  # уйдёт следующим запуском крона
            continue
        entries.sort(key=lambda e: e[1])
        try:
            if not telegram_service.send_booking_day_reminder(
                chat_id=chat_id, items=[item for _, _, item in entries],
            ):
                _retry_after[owner_key] = now + RETRY_COOLDOWN
                stats["failed"] += 1
                continue
            for b, start, _ in entries:
                b.reminder_day_sent_for = start
                session.add(b)
            session.commit()
            stats["sent"] += 1
            stats["bookings"] += len(entries)
        except Exception:
            logger.exception("[tg:day-reminder] не удалось отправить или отметить (владелец %s)", owner_key)
            session.rollback()
            # Сообщение могло уйти, а отметка не записаться — не повторяем каждые 10 минут.
            _retry_after[owner_key] = now + RETRY_COOLDOWN
            stats["failed"] += 1
    return stats


# ── 2. Перед концом: «после вас свободно — можно продлить» ──────────────────

def _closing_time(resource_id: str, day: datetime, slot_start: datetime) -> Optional[datetime]:
    """До какого часа кабинет сегодня доступен начиная с `slot_start`: обычно
    22:00, у помещений с окном доступа (Neo School) — конец их окна. None —
    в это время помещение недоступно вовсе."""
    closing = day.replace(hour=CLOSE_HOUR, minute=0, second=0, microsecond=0)
    windows = RESOURCE_WINDOWS.get(resource_id)
    if windows is None:
        return closing
    for w_start, w_end in windows.get(day.weekday(), []):
        sh, sm = map(int, w_start.split(":"))
        eh, em = map(int, w_end.split(":"))
        ws = day.replace(hour=sh, minute=sm, second=0, microsecond=0)
        we = day.replace(hour=eh, minute=em, second=0, microsecond=0)
        if ws <= slot_start < we:
            return min(closing, we)
    return None


def send_before_end(session: Session, now: Optional[datetime] = None, *,
                    budget_sec: float = END_SEND_BUDGET_SEC) -> dict:
    """За 5–15 минут до конца брони предложить продлить — только если можно.

    Отбор: подтверждённая бронь на сегодня, конец в (сейчас+5 мин, сейчас+15 мин],
    про этот конец ещё не писали, у владельца привязан Telegram и он не в архиве.
    Предлагаем, только если следующие 30 минут в этом же кабинете свободны:
    нет брони «подтверждена» или «на подтверждении» (бронь на пересдаче тоже
    считаем занятой — так проще и безопаснее), конец + 30 минут не позже 22:00,
    центр в этот день работает, кабинет не закреплён за другими людьми.

    `now` — «сейчас» по Тбилиси (для тестов). Возвращает счётчики.
    """
    now = now or tbilisi_now()
    stats = {
        "sent": 0, "failed": 0, "deferred": 0, "ending_soon": 0,
        "skipped_busy": 0, "skipped_closing": 0, "skipped_closed_location": 0,
        "skipped_room_reserved": 0, "skipped_not_extendable": 0,
        "skipped_no_telegram": 0, "skipped_archived": 0,
    }
    today = _midnight(now)
    day_rows = session.exec(
        select(Booking)
        .where(Booking.status.in_(("confirmed", "pending_approval")))  # type: ignore[attr-defined]
        .where(Booking.date >= today)
        .where(Booking.date < today + timedelta(days=1))
    ).all()

    # Занятость кабинетов на сегодня: кабинет → [(начало, конец, id брони)].
    busy: dict[str, list[tuple[datetime, datetime, object]]] = {}
    ending: list[tuple[Booking, datetime]] = []
    lo, hi = now + END_WINDOW_FROM, now + END_WINDOW_TO
    for b in day_rows:
        start = booking_start_dt_tbilisi(b)
        if start is None:
            continue
        end = start + timedelta(minutes=int(b.duration or 0))
        busy.setdefault(b.resource_id, []).append((start, end, b.id))
        if b.status == "confirmed" and lo < end <= hi and b.reminder_end_sent_for != end:
            ending.append((b, end))
    stats["ending_soon"] = len(ending)
    if not ending:
        return stats

    owners = _owners(session, [b for b, _ in ending])
    resources, _locations = _places(session, [b for b, _ in ending])

    plan = []  # (бронь, её конец, готовые поля сообщения)
    for b, end in ending:
        # Свою бронь человек выставил на пересдачу — продлевать её не предлагаем.
        # Бронь со снятым штрафом сервер продлить не даст (routes.extend_booking).
        if b.is_re_rent_listed or b.payment_status == "waived":
            stats["skipped_not_extendable"] += 1
            continue
        need_until = end + EXTEND_BY
        closing = _closing_time(b.resource_id, today, end)
        if closing is None or need_until > closing:
            stats["skipped_closing"] += 1
            continue
        others = [(s, e) for s, e, bid in busy.get(b.resource_id, []) if bid != b.id]
        if any(s < need_until and e > end for s, e in others):
            stats["skipped_busy"] += 1
            continue
        if closure_reason(session, b.resource_id, b.date):
            stats["skipped_closed_location"] += 1
            continue
        owner = owners.get(b.id)
        if not _reachable(owner, stats):
            continue
        if room_access_reason(session, b.resource_id, owner.id):
            stats["skipped_room_reserved"] += 1
            continue
        res = resources.get(b.resource_id)
        free_until = min([s for s, _ in others if s >= need_until] + [closing])
        plan.append((b, end, dict(
            chat_id=str(owner.telegram_id),
            resource_name=(res.name if res is not None and res.name else b.resource_id),
            end_time=_hhmm(end),
            free_until=_hhmm(free_until),
            booking_id=str(b.id),
            minutes_left=max(1, round((end - now).total_seconds() / 60)),
        )))

    deadline = _time.monotonic() + budget_sec
    for b, end, message in plan:
        if _time.monotonic() >= deadline:
            stats["deferred"] += 1  # не успели — через 10 минут предлагать уже поздно
            continue
        try:
            if not telegram_service.send_booking_end_reminder(**message):
                stats["failed"] += 1
                continue
            b.reminder_end_sent_for = end
            session.add(b)
            session.commit()
            stats["sent"] += 1
        except Exception:
            logger.exception("[tg:end-reminder] не удалось отправить или отметить (бронь %s)", message["booking_id"])
            session.rollback()
            stats["failed"] += 1
    return stats
