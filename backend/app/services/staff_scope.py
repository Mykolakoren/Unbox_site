"""Кто из сотрудников что может менять на сайте.

Переезд 21.11.2026 (решение владельца): в новом центре UNBOX 99 администратор
один — Валентина. Елизавета и Егор до 30.11 работают в старых центрах как
обычно, но в UNBOX 99 чужие брони не трогают; с 01.12 у них «только просмотр».
Кабинет 1 в UNBOX 99 — практика владельца: он виден всем, но бронь там может
стоять только на людей из списка.

Три правила, все проверяет сервер:

1. Закреплённый кабинет — ``Resource.allowed_user_ids``. Проверка стоит в
   ``check_availability`` (через неё идёт любое создание, перенос и продление):
   бронь на человека не из списка не пройдёт, кто бы её ни ставил.
2. Администраторы филиала — ``Location.staff_ids``. Если список задан, чужие
   брони, блокировки и карточки кабинетов этого филиала меняют только владелец
   и люди из списка. Остальные администраторы там — как обычные клиенты.
3. «Только просмотр» — ``User.view_only_from``. С этой даты администратор видит
   админку, но менять может только своё: свои брони, профиль, свою Psy-CRM.

С 01.12.2026 (решение владельца: «только просмотр и только информации о бронях,
финансы скрываем и всё остальное тоже») правило 3 закрывает и ЧТЕНИЕ: такой
администратор видит расписание броней и своё личное, а кассу, отчёты, карточки
клиентов, задачи и остальные разделы админки сервер ему не отдаёт
(``read_refusal``; список людей — без денег и контактов, ``mask_user_for_view_only``).

Правила 2 и 3 проверяет один «турникет» — ``write_refusal``. Он стоит на входе
всего API (api/staff_guard.py) и смотрит только на изменяющие запросы. Почему
не в каждой ручке: изменяющих ручек 134, многие проверяют лишь роль — в каждой
не допишешь и новую легко забыть. Турникет для «только просмотра» запрещает всё,
чего нет в коротком списке «своё», поэтому новая ручка по умолчанию закрыта.

Владельца правила 2 и 3 не касаются. Обычных клиентов и специалистов — тоже.
"""
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Optional
from uuid import UUID

from sqlmodel import Session, select

from app.core.permissions import ADMIN_ROLES
from app.models.booking import Booking
from app.models.location import Location
from app.models.resource import Resource
from app.models.user import User

logger = logging.getLogger("unbox.staff_scope")

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")

VIEW_ONLY_TEXT = (
    "У вас доступ только на просмотр. Менять можно свои брони и свой профиль; "
    "всё остальное на сайте делает действующий администратор."
)

# Запросы, которые только считают и ничего не записывают.
_READ_LIKE = {"/bookings/check-availability", "/bookings/recurring/quote", "/pricing/quote"}

# Действия с бронью, которые делает только администратор (не клиент над своей).
_ADMIN_BOOKING_ACTIONS = ("/price", "/bonus-hour", "/approve", "/reject",
                          "/add-extras", "/remove-extra", "/to-subscription")
# Действия со своей бронью, которые не трогают ни время, ни деньги.
_HARMLESS_OWN_ACTIONS = ("/link-client", "/dismiss-end-reminder")

VIEW_ONLY_READ_TEXT = (
    "У вас доступ только к расписанию броней. Остальные разделы закрыты — "
    "обратитесь к действующему администратору."
)

LATE_TEXT = (
    "У вас доступ только на просмотр. Свою бронь на ближайшие сутки (или уже прошедшую) "
    "оформляет и меняет действующий администратор — напишите ему."
)

# Адреса сверяем целиком (fullmatch). Вместо «похоже на id» берём любой кусок
# пути и разбираем его так же, как ручка: сервер принимает id и без дефисов,
# и в фигурных скобках — узкий шаблон такой запрос пропускал мимо (ревизия 21.11).
_RE_BOOKING = re.compile(r"/bookings/([^/]+)(/[\w-]+)?")
_RE_SERIES = re.compile(r"/bookings/recurring/([^/]+)(/[\w-]+)?")
_RE_WAIVE = re.compile(r"/billing/bookings/([^/]+)/[\w-]+")
_RE_BLOCK = re.compile(r"/maintenance-blocks/([^/]+)")
_RE_BLOCK_GROUP = re.compile(r"/maintenance-blocks/group/([^/]+)")
_RE_RESOURCE = re.compile(r"/resources/([^/]+)")
_RE_LOCATION = re.compile(r"/locations/([^/]+)")
_RE_SPECIALIST = re.compile(r"/specialists/([^/]+)/(schedule|appointments)(/[^/]+)?")
_RE_WAITLIST_ENTRY = re.compile(r"/waitlist/([^/]+)")


def _as_uuid(value) -> Optional[UUID]:
    try:
        return UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


# «Своё» для режима «только просмотр» (кроме броней — они проверяются по хозяину).
_SELF_EXACT = {
    "/users/me", "/users/me/vacation", "/telegram/link-token",
    "/specialists/me", "/specialists/apply", "/upload", "/waitlist",
}
_SELF_PREFIXES = ("/auth/", "/notifications/", "/crm/")
_NOT_SELF_PREFIXES = ("/crm/access-requests/",)  # одобрение чужих заявок — работа админа


# ── Чтение в режиме «только просмотр» (01.12.2026) ───────────────────────────
# Список РАЗРЕШЁННОГО, а не запрещённого: новая читающая ручка по умолчанию
# закрыта, пока её не внесут сюда (за этим следит сторож
# guard_view_only_reads_2026_12.py — он перебирает все GET-адреса сервера).
#
# Открыто: (а) то, что видит любой посетитель сайта; (б) своё личное — как у
# обычного клиента и специалиста; (в) расписание: брони, блокировки, кабинеты
# и список людей (он нужен, чтобы у брони было имя, — отдаётся без денег).
# Закрыто всё остальное: касса, отчёты, аналитика, чужие балансы и бонусы,
# задачи, лента событий, заявки, админские списки.
_VIEW_ONLY_READ_EXACT = {
    "/", "/health", "/health/integrations", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json",
    # открытые страницы сайта
    "/locations", "/resources", "/settings/exchange_rates", "/specialists", "/team", "/posts",
    # своё личное
    "/users/me", "/users/me/balance-ledger", "/users/me/discount-progress",
    "/bonuses/my", "/notifications", "/notifications/unread-count", "/waitlist/my",
    "/specialists/me", "/bookings/me",
    # расписание
    "/bookings", "/bookings/public", "/bookings/pending-approval", "/bookings/recurring-groups",
    "/bookings/external-events", "/maintenance-blocks", "/users",
}
_VIEW_ONLY_READ_PATTERNS = tuple(re.compile(x) for x in (
    r"/auth/.+",
    r"/locations/[^/]+", r"/resources/[^/]+",
    r"/articles/[^/]+", r"/news/[^/]+", r"/posts/(?!admin$)[^/]+",
    r"/specialists/(?!admin(/|$))[^/]+(/(schedule|available-slots))?",
    r"/users/[^/]+/avatar",
    # своя Psy-CRM (данные там и так только свои); заявки на доступ — работа админа
    r"/crm/(?!access-requests(/|$)|access-status(/|$)).+",
))


def view_only_may_read(path: str) -> bool:
    """Можно ли администратору «только просмотр» читать этот адрес (без /api/v1)."""
    path = path.rstrip("/") or "/"
    if path in _VIEW_ONLY_READ_EXACT:
        return True
    return any(rx.fullmatch(path) for rx in _VIEW_ONLY_READ_PATTERNS)


def read_refusal(user: Optional[User], path: str, today: Optional[date] = None,
                 session: Optional[Session] = None) -> Optional[str]:
    """Текст отказа на читающий запрос или None. Касается только администраторов
    с наступившей датой «только просмотр»; все остальные проходят всегда.
    ``session`` нужна для единственного «своего» адреса, который по пути не
    отличить от чужого, — своих записей к специалисту."""
    if not is_view_only(user, today):
        return None
    if view_only_may_read(path):
        return None
    if session is not None and own_specialist_path(session, user, path):
        return None
    return VIEW_ONLY_READ_TEXT


# Что о человеке видит администратор «только просмотр»: кто это (чтобы у брони
# было имя) — и больше ничего. Деньги, скидки, абонемент, телефон, Telegram,
# заметки и история остаются у действующих администраторов.
_VIEW_ONLY_USER_BLANKS = {
    "phone": None, "balance": 0.0, "credit_limit": 0.0, "subscription": None,
    "personal_discount_percent": 0, "pricing_system": "standard", "permissions": [],
    "tags": [], "admin_tasks": [], "comment_history": [], "discount_history": [],
    "additional_contacts": [], "crm_data": {}, "manual_status": None,
    "responsible_admin_id": None, "attracted_by_admin_id": None,
    "google_id": None, "telegram_id": None, "archived_reason": None,
}


def view_only_alias(user_uuid) -> str:
    """Что администратор «только просмотр» видит вместо почты клиента. Почта —
    это контакт, но экраны склеивают бронь с человеком именно по ней, поэтому
    и в списке людей, и в бронях стоит ОДИН И ТОТ ЖЕ псевдоним (ревизия 01.12)."""
    return f"{user_uuid}@hidden"


def mask_user_for_view_only(row: dict, viewer: User) -> dict:
    """Карточка человека для списка у администратора «только просмотр».
    Свою карточку он видит целиком."""
    if str(row.get("id")) == str(viewer.id):
        return row
    out = dict(row)
    for field, blank in _VIEW_ONLY_USER_BLANKS.items():
        if field in out:
            out[field] = blank
    out["email"] = view_only_alias(row.get("id"))
    return out


# Что о ЧУЖОЙ брони видит администратор «только просмотр»: когда, где, чья (имя
# берётся из списка людей), статус, формат и цена кабинета по прейскуранту. Всё,
# по чему читаются деньги клиента — скидка, чем оплачено, часы абонемента,
# списано ли, причины отмены и «прощения», кто отменил, — скрыто.
_VIEW_ONLY_BOOKING_BLANKS = {
    "applied_rule": None, "discount_amount": 0.0, "discount_percent": 0,
    "payment_method": "balance", "payment_source": None, "payment_status": None,
    "hours_deducted": None, "hours_pool": None, "extra_hours_deducted": None,
    "charge_amount": None, "charged_at": None,
    "waiver_reason": None, "waived_at": None, "waived_by": None,
    "cancellation_reason": None, "cancelled_by": None, "approval_note": None,
    "crm_client_id": None, "gcal_event_id": None, "gcal_calendar_id": None,
}


def mask_booking_for_view_only(row: dict, viewer: User, owner_by_email: dict,
                               room_rates: Optional[dict] = None) -> dict:
    """Бронь для администратора «только просмотр». Свою он видит целиком."""
    owner = row.get("user_uuid")
    email = str(row.get("user_id") or "").strip().lower()
    if (owner is not None and str(owner) == str(viewer.id)) or (email and email == (viewer.email or "").strip().lower()):
        return row
    out = dict(row)
    for field, blank in _VIEW_ONLY_BOOKING_BLANKS.items():
        if field in out:
            out[field] = blank
    # Цена — по прейскуранту кабинета: сумма со скидкой выдала бы скидку клиента.
    # У старых броней «цены до скидки» нет — считаем её по ставке кабинета.
    if out.get("base_price") is not None:
        out["final_price"] = out["base_price"]
    else:
        rate = (room_rates or {}).get(out.get("resource_id"))
        if rate is not None:
            out["final_price"] = round(float(rate) * float(out.get("duration") or 0) / 60.0, 2)
    owner = owner or owner_by_email.get(email)
    out["user_id"] = view_only_alias(owner) if owner else "unknown@hidden"
    return out


def bookings_for_viewer(session: Session, viewer: Optional[User], bookings: list) -> list:
    """Список броней в том виде, в каком его можно отдать этому человеку.
    Всем, кроме администратора «только просмотр», — как есть."""
    if not is_view_only(viewer):
        return bookings
    from app.models.booking import BookingRead
    # no_autoflush: списки броней приходят сюда уже с подправленным «на лету»
    # статусом прошедших («прошла») — это правка только для ответа. Обычный
    # запрос отправил бы её в базу и держал замки на тысячах строк до конца
    # запроса (ревизия денег 01.12).
    with session.no_autoflush:
        owner_by_email = {
            (email or "").strip().lower(): uid
            for uid, email in session.exec(select(User.id, User.email)).all()
        }
        room_rates = {rid: rate for rid, rate in session.exec(select(Resource.id, Resource.hourly_rate)).all()}
    return [
        mask_booking_for_view_only(BookingRead.model_validate(b).model_dump(), viewer, owner_by_email, room_rates)
        for b in bookings
    ]


def own_specialist_path(session: Session, viewer: User, path: str) -> bool:
    """Свои записи к специалисту (/specialists/{id}/appointments) — часть своей
    Psy-CRM. Чужие закрыты: там клиенты других специалистов."""
    m = re.fullmatch(r"/specialists/([^/]+)/appointments", path.rstrip("/"))
    spec_id = _as_uuid(m.group(1)) if m else None
    if spec_id is None:
        return False
    from app.models.specialist import Specialist
    spec = session.get(Specialist, spec_id)
    return bool(spec is not None and str(getattr(spec, "user_id", "")) == str(viewer.id))


def now_tbilisi() -> datetime:
    from app.services.billing_defer import tbilisi_now
    return tbilisi_now()


def today_tbilisi() -> date:
    return now_tbilisi().date()


def is_view_only(user: Optional[User], today: Optional[date] = None) -> bool:
    """Администратор с наступившей датой «только просмотр». Владелец — никогда."""
    if user is None or user.role not in ADMIN_ROLES or user.role == "owner":
        return False
    raw = getattr(user, "view_only_from", None)
    if not raw:
        return False
    try:
        start = date.fromisoformat(str(raw).strip()[:10])
    except ValueError:
        # Дату вписывают в базу руками. Опечатка не должна молча снять
        # ограничение — считаем, что оно уже действует, и пишем в журнал.
        logger.error("view_only_from у %s не разобрать: %r — считаю «только просмотр»", user.email, raw)
        return True
    return (today or today_tbilisi()) >= start


# ── Правило 1: закреплённый кабинет ──────────────────────────────────────────

def room_access_reason(session: Session, resource_id: str, booking_owner_uuid) -> Optional[str]:
    """None — на этого человека бронь в кабинете ставить можно; иначе текст отказа."""
    room = session.get(Resource, resource_id)
    allowed = [str(x) for x in (getattr(room, "allowed_user_ids", None) or [])] if room else []
    if not allowed:
        return None
    if booking_owner_uuid is not None and str(booking_owner_uuid) in allowed:
        return None
    loc = session.get(Location, room.location_id)
    where = f" в «{loc.name}»" if loc else ""
    return (
        f"{room.name}{where} закреплён за специалистами центра и не сдаётся. "
        "Выберите другой кабинет."
    )


# Закреплённый кабинет на общих экранах занятости (решение владельца 01.12.2026:
# «показывай, но занятым для других, кроме меня, Иры и Вали; нам — реальные
# часы, которые заняты»). Свои — владелец, люди из списка кабинета и
# администраторы его филиала. Всем остальным (гостям, клиентам, специалистам,
# прочим администраторам) сервер отдаёт вместо настоящих броней «занято весь
# день»: настоящее расписание кабинета не уходит с сервера вовсе.
# «Весь день» — это рабочие часы, которые рисуют сетки сайта: 9:00–22:00
# (src/pages/mobile/dayGridModel.ts и шахматки). Запись с началом в 00:00 сетки
# не нарисовали бы вовсе — кабинет выглядел бы свободным (проверено на снимке
# 01.12). Бронь вне этих часов чужому всё равно не поставить: её отклонит
# room_access_reason.
PINNED_BUSY_START = "09:00"
PINNED_BUSY_MINUTES = 13 * 60


def pinned_room_insider(session: Session, room: Resource, viewer: Optional[User]) -> bool:
    """Видит ли человек настоящую занятость закреплённого кабинета."""
    if viewer is None:
        return False
    if viewer.role == "owner":
        return True
    if str(viewer.id) in [str(x) for x in (getattr(room, "allowed_user_ids", None) or [])]:
        return True
    loc = session.get(Location, room.location_id)
    return str(viewer.id) in [str(x) for x in (getattr(loc, "staff_ids", None) or [])] if loc else False


def public_occupancy_for_viewer(session: Session, viewer: Optional[User], rows: list,
                                first_day: datetime, last_day: datetime) -> list:
    """Занятость для общих экранов (/bookings/public) в том виде, в каком её
    можно отдать этому человеку: закреплённые кабинеты чужим — «занято весь день»."""
    from uuid import NAMESPACE_URL, uuid5
    from app.models.booking import BookingPublicRead
    with session.no_autoflush:      # rows уже с подправленным «на лету» статусом — в базу его не шлём
        hidden = [r for r in session.exec(select(Resource)).all()
                  if (getattr(r, "allowed_user_ids", None) or []) and not pinned_room_insider(session, r, viewer)]
    if not hidden:
        return rows
    hidden_ids = {r.id for r in hidden}
    out = [b for b in rows if b.resource_id not in hidden_ids]
    day = first_day.replace(hour=0, minute=0, second=0, microsecond=0)
    last = last_day.replace(hour=0, minute=0, second=0, microsecond=0)
    while day <= last:
        for r in hidden:
            out.append(BookingPublicRead(
                id=uuid5(NAMESPACE_URL, f"unbox-pinned:{r.id}:{day:%Y-%m-%d}"),
                resource_id=r.id, location_id=r.location_id, date=day,
                start_time=PINNED_BUSY_START, duration=PINNED_BUSY_MINUTES,
                status="confirmed", format="individual", is_re_rent_listed=False, created_at=day,
            ))
        day += timedelta(days=1)
    return out


# ── Правило 2: администраторы филиала ────────────────────────────────────────

def _staff_names(session: Session, staff_ids: Iterable[str]) -> str:
    names = []
    for sid in staff_ids:
        key = _as_uuid(sid)
        u = session.get(User, key) if key else None
        if u is not None and u.name:
            names.append(u.name)
    return ", ".join(names)


def branch_refusal(session: Session, user: User, location_ids: Iterable[str]) -> Optional[str]:
    """Отказ, если филиал ведут другие администраторы. None — можно."""
    if user.role == "owner":
        return None
    me = str(user.id)
    for lid in {x for x in location_ids if x}:
        loc = session.get(Location, lid)
        staff = [str(x) for x in (getattr(loc, "staff_ids", None) or [])] if loc else []
        if staff and me not in staff:
            who = _staff_names(session, staff)
            who = f" ({who})" if who else ""
            return (
                f"В «{loc.name}» чужие брони и настройки кабинетов меняет только "
                f"администратор этого центра{who}. Свои брони здесь вы ставите как обычно."
            )
    return None


def _locations_of(session: Session, resource_ids: Iterable[str]) -> set:
    out = set()
    for rid in {x for x in resource_ids if x}:
        room = session.get(Resource, str(rid))
        if room is not None and room.location_id:
            out.add(room.location_id)
    return out


# ── Турникет ────────────────────────────────────────────────────────────────

def _booking_rows(session: Session, where) -> list:
    # Только колонки, не объекты: турникет не должен оставлять в сессии «снимок»
    # брони — ручки потом берут её с блокировкой строки и обязаны увидеть свежую.
    return list(session.exec(select(
        Booking.user_uuid, Booking.resource_id, Booking.user_id,
        Booking.date, Booking.start_time, Booking.status).where(where)).all())


def _is_mine(user: User, owner_uuid, owner_key) -> bool:
    """Бронь этого человека. У старых броней хозяин записан только почтой (user_id)."""
    if owner_uuid is not None:
        return str(owner_uuid) == str(user.id)
    key = str(owner_key or "").strip()
    return bool(key) and (key.lower() == str(user.id).lower() or key == (user.email or "").strip())


def _same_person(target, user: User) -> bool:
    # Почту сверяем точно, как ручки (User.email == target): в базе бывают
    # двойники, отличающиеся регистром.
    t = str(target or "").strip()
    return not t or t.lower() == str(user.id).lower() or t == (user.email or "").strip()


def _start_of(day, hhmm) -> Optional[datetime]:
    """Начало брони по Тбилиси (без пояса) из даты и «ЧЧ:ММ»; None — не разобрать."""
    try:
        if isinstance(day, datetime):
            d = day
        else:
            d = datetime.fromisoformat(str(day).strip().replace("Z", "+00:00"))
        if d.tzinfo is not None:
            d = (d.astimezone(timezone.utc) + timedelta(hours=4)).replace(tzinfo=None)
        h, m = str(hhmm).split(":")[:2]
        return d.replace(hour=int(h), minute=int(m), second=0, microsecond=0)
    except (ValueError, TypeError, AttributeError):
        return None


def _is_soon(start: Optional[datetime], now: datetime) -> bool:
    """Меньше суток до начала или уже началась/прошла."""
    return start is not None and start - now < timedelta(hours=24)


def _is_hot(start: Optional[datetime], now: datetime) -> bool:
    """Новая бронь попадает в «срочное» окно (клиенту её подтверждает админ) или в прошлое."""
    if start is None:
        return False
    if start <= now:
        return True
    from app.services.booking_policy import is_hot_start
    return is_hot_start(start, (now - timedelta(hours=4)).replace(tzinfo=timezone.utc))


class _Scope:
    """Что трогает запрос про брони."""
    def __init__(self, foreign: bool, rooms: set, late_own: bool = False):
        self.foreign, self.rooms, self.late_own = foreign, rooms, late_own


def _booking_scope(session: Session, user: User, path: str, body: dict, now: datetime) -> Optional[_Scope]:
    """Чьи брони и какие кабинеты трогает запрос. None — запрос не про брони.

    ``late_own`` — своя бронь, но на ближайшие сутки/в прошлом: у обычного клиента
    на это есть правила и штрафы, у администратора — послабления. В режиме
    «только просмотр» послаблений быть не должно, такие действия — через админа.
    """
    rooms = {body.get("resource_id"), body.get("new_resource_id")}
    slots = [x for x in (body.get("slots") or []) if isinstance(x, dict)]
    rooms |= {x.get("resource_id") for x in slots}
    rooms.discard(None)

    if path in ("/bookings", "/bookings/multi-slot", "/bookings/recurring"):
        starts = [_start_of(body.get("date") or body.get("first_date"), body.get("start_time"))]
        starts += [_start_of(x.get("date"), x.get("start_time")) for x in slots]
        return _Scope(not _same_person(body.get("target_user_id"), user), rooms,
                      late_own=any(_is_hot(st, now) for st in starts))

    m = _RE_SERIES.fullmatch(path)
    if m:
        rows = _booking_rows(session, Booking.recurring_group_id == m.group(1))
        action = m.group(2) or ""
        # Серия: прошедшие встречи не в счёт, важны только те, что вот-вот начнутся.
        late = any(st is not None and now < st and _is_soon(st, now)
                   for st in (_start_of(d, t) for _, _, _, d, t, status in rows
                              if status in ("confirmed", "pending_approval")))
    else:
        m = _RE_BOOKING.fullmatch(path) or _RE_WAIVE.fullmatch(path)
        if not m:
            return None
        key = _as_uuid(m.group(1))
        if key is None:
            return None  # это не id брони — ручка сама ответит «не найдено»
        rows = _booking_rows(session, Booking.id == key)
        action = (m.group(2) or "") if m.re is _RE_BOOKING else "/waive"
        late = any(_is_soon(_start_of(d, t), now) for _, _, _, d, t, _ in rows)
    foreign = any(not _is_mine(user, owner, key_) for owner, _, key_, _, _, _ in rows)
    rooms |= {rid for _, rid, _, _, _, _ in rows if rid}
    admin_action = action == "/waive" or action in _ADMIN_BOOKING_ACTIONS
    return _Scope(foreign or admin_action, rooms,
                  late_own=late and action not in _HARMLESS_OWN_ACTIONS)


def _own_specialist(session: Session, user: User, specialist_id: str) -> bool:
    try:
        from app.models.specialist import Specialist
        sp = session.get(Specialist, _as_uuid(specialist_id) or specialist_id)
        return sp is not None and str(getattr(sp, "user_id", "")) == str(user.id)
    except Exception:
        return False  # не смогли проверить — значит, не своё


def _is_self_service(session: Session, user: User, method: str, path: str) -> bool:
    if path in _SELF_EXACT:
        return True
    if path.startswith(_NOT_SELF_PREFIXES):
        return False
    if (path + "/").startswith(_SELF_PREFIXES):
        return True
    m = _RE_WAITLIST_ENTRY.fullmatch(path)
    if m and method == "DELETE":
        # Снять можно только свою запись в листе ожидания (ручка админу разрешает любую).
        from app.models.waitlist import Waitlist
        key = _as_uuid(m.group(1))
        row = session.exec(select(Waitlist.user_uuid, Waitlist.user_id).where(Waitlist.id == key)).first() if key else None
        return row is not None and _is_mine(user, row[0], row[1])
    m = _RE_SPECIALIST.fullmatch(path)
    if m:
        # Записаться на приём к специалисту может любой; расписание и отмена
        # записей — только у своей карточки специалиста.
        if m.group(2) == "appointments" and method == "POST":
            return True
        return _own_specialist(session, user, m.group(1))
    return False


def write_refusal(session: Session, user: Optional[User], method: str, path: str,
                  body: Optional[dict] = None, today: Optional[date] = None,
                  now: Optional[datetime] = None) -> Optional[str]:
    """Текст отказа для изменяющего запроса администратора или None, если можно.

    ``path`` — без префикса /api/v1. Владелец, клиенты и специалисты проходят всегда.
    """
    if method.upper() in SAFE_METHODS or user is None:
        return None
    if user.role not in ADMIN_ROLES or user.role == "owner":
        return None
    path = path.rstrip("/") or "/"
    body = body if isinstance(body, dict) else {}
    if path in _READ_LIKE:
        # Примерка цены за ДРУГОГО человека показывает его абонемент, бонусы и
        # скидку — администратору «только просмотр» это закрыто (ревизия 01.12).
        target = body.get("target_user_id") or body.get("targetUserId")
        mine = (str(user.id), (user.email or "").strip().lower())
        day = today or (now.date() if now else today_tbilisi())
        if target and str(target).strip().lower() not in mine and is_view_only(user, day):
            return VIEW_ONLY_READ_TEXT
        return None
    if now is None:  # ``today`` — для проверок: полдень этого дня
        now = datetime.combine(today, datetime.min.time()).replace(hour=12) if today else now_tbilisi()
    view_only = is_view_only(user, now.date())

    scope = _booking_scope(session, user, path, body, now)
    if scope is not None:
        if not scope.foreign:
            # своя бронь — как у любого клиента; в «только просмотре» без админских послаблений
            return LATE_TEXT if (view_only and scope.late_own) else None
        if view_only:
            return VIEW_ONLY_TEXT
        return branch_refusal(session, user, _locations_of(session, scope.rooms))

    if view_only and not _is_self_service(session, user, method.upper(), path):
        return VIEW_ONLY_TEXT

    # Блокировки кабинетов и карточки кабинетов/филиалов — тоже «по филиалу».
    locations: set = set()
    if path == "/maintenance-blocks":
        locations = _locations_of(session, [body.get("resource_id")])
    elif path == "/resources":
        locations = {body.get("location_id")} - {None}  # новый кабинет в чужом филиале
    else:
        m = _RE_BLOCK.fullmatch(path)
        mg = _RE_BLOCK_GROUP.fullmatch(path)
        mr = _RE_RESOURCE.fullmatch(path)
        ml = _RE_LOCATION.fullmatch(path)
        if mg:
            locations = _locations_of(session, [
                r[1] for r in _booking_rows(session, Booking.recurring_group_id == mg.group(1))])
        elif m:
            key = _as_uuid(m.group(1))
            locations = _locations_of(session, [
                r[1] for r in _booking_rows(session, Booking.id == key)]) if key else set()
        elif mr:
            locations = _locations_of(session, [mr.group(1)])
        elif ml:
            locations = {ml.group(1)}
    return branch_refusal(session, user, locations) if locations else None
