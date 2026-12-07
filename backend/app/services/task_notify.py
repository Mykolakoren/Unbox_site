"""Задачи команды в Telegram: кому и что пишет бот (07.12.2026).

Владелец 07.12: «чтобы в бот приходил прогресс» + «ответственным должна быть
скорее должность: будет новый админ — подключили и работаем» + «в общем чате
сообщения о задачах должны выделяться».

Как устроено:
  * ответственный у задачи — человек (assignee_id) или должность (position_id,
    StaffPosition). Задачу на должности получают все, кто должность сейчас
    занимает; кто нажал «Взять в работу» — становится исполнителем;
  * личные сообщения: назначили задачу, взяли в работу, закрыли, вернули,
    прокомментировали, перенесли срок, задача стала срочной;
  * общий чат команды: только важное — срочная задача, задача без исполнителя,
    «сделано», итоги недели. Вид у них свой: заголовок прописными, текст задачи
    цитатой, метка #задачи — на фоне переписки их видно сразу;
  * каждое сообщение о задаче начинается с «Задача №N» — по этому номеру ответ
    на сообщение бота становится комментарием (services/task_bot.py);
  * по расписанию (ручка /telegram/send-reminders, каждые 10 минут): утренняя
    сводка каждому, итоги недели по понедельникам и напоминания о сроке —
    накануне вечером («срок завтра») и в день срока днём («срок сегодня, а
    задача открыта»). Что уже отправлено — AdminTaskNotifyLog, второй раз не уйдёт.

Этот модуль только СОБИРАЕТ сообщения (plan_*) и отдаёт их списком; отправка —
deliver(). Так ручки сайта отвечают сразу, а Telegram ждёт в фоне.

Время: задачи хранят время как на сервере (UTC, без зоны); «сегодня» и сроки
считаем по Батуми (UTC+4).
"""
from __future__ import annotations

import calendar
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from html import escape
from typing import Iterable, Optional
from uuid import UUID

from sqlalchemy import func, update
from sqlmodel import Session, select

from app.core.config import settings
from app.core.permissions import ADMIN_ROLES
from app.models.admin_task import AdminTask, AdminTaskCounter, AdminTaskNotifyLog, StaffPosition
from app.models.user import User

logger = logging.getLogger(__name__)

TBILISI = timedelta(hours=4)
WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня",
          "июля", "августа", "сентября", "октября", "ноября", "декабря"]

RECURRENCE_PREFIX = "regular:"
RECURRENCE_LABEL = {
    "daily": "ежедневно", "weekly": "еженедельно",
    "biweekly": "раз в 2 недели", "monthly": "ежемесячно",
}
TEAM_TAG = "#задачи"
TWIN_WINDOW_MIN = 5
STATUSES = ("TODO", "IN_PROGRESS", "DONE")
PRIORITIES = ("LOW", "MEDIUM", "HIGH")
_ROLE_ORDER = {"owner": 0, "senior_admin": 1, "admin": 2}


class TaskError(ValueError):
    """Задачу нельзя сохранить в таком виде; текст — для человека."""
DIGEST_FROM_HOUR, DIGEST_TO_HOUR = 9, 12   # утренняя сводка — с 09:00 до 12:00 по Батуми
DIGEST_MAX_LINES = 15

# Напоминания о сроке (владелец 07.12: «пусть бот напоминает о приближающемся
# дедлайне»). Вид → (с какого часа по Батуми, за сколько дней до срока).
#   eve — накануне вечером: «срок завтра»;
#   day — в день срока днём: «срок сегодня, а задача ещё открыта».
# Просроченное каждое утро стоит первым в утренней сводке — отдельно не шлём.
DUE_KINDS = {"eve": (18, 1), "day": (15, 0)}
DUE_WINDOW_HOURS = 3      # если сервер в нужный час лежал — догоняем в течение трёх часов
DUE_MAX_LINES = 12
SEED_POSITIONS = ("Старший администратор", "Администратор", "Каталог специалистов")


# ── Включено ли и куда писать ────────────────────────────────────────────────

def enabled() -> bool:
    return bool(getattr(settings, "TASKS_BOT_ENABLED", True))


def team_chat_id() -> Optional[str]:
    """Рабочий чат команды. В ленту бота (TELEGRAM_ADMIN_CHAT_ID) задачи не идут."""
    raw = (getattr(settings, "TELEGRAM_TASKS_CHAT_ID", None) or "").strip()
    if raw:
        return raw
    for part in (getattr(settings, "TELEGRAM_ARCHIVE_CHAT_IDS", None) or "").split(","):
        if part.strip():
            return part.strip()
    return None


def site_link(task: AdminTask) -> str:
    return f"{settings.SITE_URL.rstrip('/')}/admin/tasks?task={task.id}"


# ── Время ────────────────────────────────────────────────────────────────────

def now_utc() -> datetime:
    return datetime.utcnow()


def now_local() -> datetime:
    return now_utc() + TBILISI


def _utc_naive(dt):
    if dt is None:
        return None
    if getattr(dt, "tzinfo", None) is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def deadline_day(task: AdminTask) -> Optional[date]:
    """День срока по Батуми."""
    dl = _utc_naive(task.deadline)
    return (dl + TBILISI).date() if dl else None


def is_overdue(task: AdminTask, today: Optional[date] = None) -> bool:
    d = deadline_day(task)
    return bool(d) and task.status != "DONE" and d < (today or now_local().date())


def fmt_day(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]}, {d.day} {MONTHS[d.month - 1]}"


def due_phrase(d: date, today: date, done: bool = False) -> str:
    delta = (d - today).days
    if delta == 0:
        return "срок сегодня"
    if delta == 1:
        return "срок завтра"
    if delta < 0 and not done:
        return f"срок был {'вчера' if delta == -1 else fmt_day(d)} — просрочено"
    return f"срок до {fmt_day(d)}"


# ── Люди и должности ─────────────────────────────────────────────────────────

def _uuid(value) -> Optional[UUID]:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def tg_ready(user: Optional[User]) -> bool:
    """Боту есть куда писать: в профиле числовой id Telegram. Вписанный от руки
    ник (@name) подключением не считается — по нику бот написать не может."""
    return bool(user is not None and user.telegram_id and str(user.telegram_id).strip().isdigit())


def is_team_member(user: Optional[User]) -> bool:
    """Действующий сотрудник: админ / старший админ / владелец, не в архиве и не
    «только просмотр» (таким задачи закрыты решением владельца 01.12)."""
    if user is None or user.role not in ADMIN_ROLES or user.archived_at is not None:
        return False
    from app.services.staff_scope import is_view_only
    return not is_view_only(user)


def team(session: Session) -> list[User]:
    rows = session.exec(
        select(User).where(User.role.in_(list(ADMIN_ROLES)), User.archived_at.is_(None))
    ).all()
    return sorted([u for u in rows if is_team_member(u)], key=lambda u: (u.name or "").lower())


def user_by_id(session: Session, uid) -> Optional[User]:
    key = _uuid(uid)
    return session.get(User, key) if key else None


def user_by_tg(session: Session, tg_id) -> Optional[User]:
    """Человек по его Telegram. У одного Telegram бывает два аккаунта (дубли) —
    тогда берём тот, что в команде: иначе сотруднику откажут из-за его же дубля."""
    if tg_id is None:
        return None
    rows = session.exec(
        select(User).where(User.telegram_id == str(tg_id), User.archived_at.is_(None))
    ).all()
    # порядок всегда один и тот же: сначала команда (владелец → старший → админ)
    rows = sorted(rows, key=lambda u: (0 if is_team_member(u) else 1, _ROLE_ORDER.get(u.role, 9), str(u.id)))
    return rows[0] if rows else None


def positions(session: Session) -> list[StaffPosition]:
    rows = session.exec(select(StaffPosition).where(StaffPosition.archived_at.is_(None))).all()
    return sorted(rows, key=lambda p: (p.sort_order, (p.title or "").lower()))


def position_by_id(session: Session, pid) -> Optional[StaffPosition]:
    if not pid:
        return None
    pos = session.get(StaffPosition, str(pid))
    return pos if pos and pos.archived_at is None else None


def holders(session: Session, pos: Optional[StaffPosition]) -> list[User]:
    if pos is None:
        return []
    out = []
    for uid in pos.holder_ids or []:
        u = user_by_id(session, uid)
        if is_team_member(u):
            out.append(u)
    return out


def position_ids_of(session: Session, user: User) -> set[str]:
    me = str(user.id)
    return {p.id for p in positions(session) if me in [str(x) for x in (p.holder_ids or [])]}


def responsible(session: Session, task: AdminTask) -> list[User]:
    """Кто сейчас отвечает за задачу: исполнитель, а если его нет — все, кто
    занимает должность задачи."""
    if task.assignee_id:
        u = user_by_id(session, task.assignee_id)
        if is_team_member(u):
            return [u]
    return holders(session, position_by_id(session, task.position_id))


def participants(session: Session, task: AdminTask) -> list[User]:
    out = []
    for p in task.participants or []:
        u = user_by_id(session, (p or {}).get("id"))
        if is_team_member(u):
            out.append(u)
    return out


def author(session: Session, task: AdminTask) -> Optional[User]:
    u = user_by_id(session, task.created_by)
    return u if is_team_member(u) else None


def watchers(session: Session, task: AdminTask) -> list[User]:
    """Все, кому интересен ход задачи: ответственные, участники, автор."""
    seen, out = set(), []
    for u in [*responsible(session, task), *participants(session, task), author(session, task)]:
        if u is not None and u.id not in seen:
            seen.add(u.id)
            out.append(u)
    return out


def is_mine(task: AdminTask, user: User, my_positions: set[str]) -> bool:
    """«Моя» задача: я исполнитель — или она на моей должности и её ещё никто не взял."""
    if task.assignee_id:
        return str(task.assignee_id) == str(user.id)
    return bool(task.position_id) and str(task.position_id) in my_positions


def who_label(task: AdminTask) -> str:
    if task.assignee_name and task.position_name:
        return f"{task.assignee_name} ({task.position_name})"
    return task.assignee_name or task.position_name or "исполнителя нет"


def name_of(user: Optional[User]) -> str:
    return (user.name or user.email or "кто-то") if user else "бот"


# ── Повтор ───────────────────────────────────────────────────────────────────

def recurrence_of(task) -> Optional[str]:
    for label in (getattr(task, "labels", None) or []):
        if isinstance(label, str) and label.startswith(RECURRENCE_PREFIX):
            period = label[len(RECURRENCE_PREFIX):]
            if period in RECURRENCE_LABEL:
                return period
    return None


def _shift(dt: datetime, period: str) -> datetime:
    if period == "daily":
        return dt + timedelta(days=1)
    if period == "weekly":
        return dt + timedelta(days=7)
    if period == "biweekly":
        return dt + timedelta(days=14)
    year, month = (dt.year + 1, 1) if dt.month == 12 else (dt.year, dt.month + 1)
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def next_deadline(prev: Optional[datetime], period: str, now: Optional[datetime] = None) -> datetime:
    """Срок следующего повтора: прежний срок + период; если задачу закрыли с
    опозданием — сдвигаем дальше, пока срок не окажется в будущем."""
    now = now or now_utc()
    prev = _utc_naive(prev)
    if prev is None:
        # срока не было — конец дня по Батуми через период
        local_end = (now + TBILISI).replace(hour=23, minute=59, second=59, microsecond=0)
        return _shift(local_end, period) - TBILISI
    nxt = _shift(prev, period)
    for _ in range(400):
        if nxt > now:
            break
        nxt = _shift(nxt, period)
    return nxt


def _same_owner(a: AdminTask, b: AdminTask) -> bool:
    """Одна и та же «чья»: та же должность, а у личных — тот же человек."""
    if (a.position_id or None) != (b.position_id or None):
        return False
    return bool(a.position_id) or (a.assignee_id or None) == (b.assignee_id or None)


def open_twin(session: Session, title: str, period: str, exclude_id: Optional[str] = None,
              owner_of: Optional[AdminTask] = None) -> Optional[AdminTask]:
    """Открытая задача с тем же названием и тем же повтором — «следующая» уже
    есть. owner_of — считать двойняшкой только задачу того же ответственного:
    «Уборка» администратора и «Уборка» Ирины — две разные задачи."""
    rows = session.exec(
        select(AdminTask).where(AdminTask.title == title, AdminTask.status != "DONE")
    ).all()
    for t in rows:
        if t.id == exclude_id or recurrence_of(t) != period:
            continue
        if owner_of is not None and not _same_owner(t, owner_of):
            continue
        return t
    return None


def just_closed(session: Session, title: str, period: str) -> bool:
    """Такую же повторяющуюся задачу закрыли только что (TWIN_WINDOW_MIN минут)."""
    since = now_utc() - timedelta(minutes=TWIN_WINDOW_MIN)
    rows = session.exec(
        select(AdminTask).where(AdminTask.title == title, AdminTask.status == "DONE",
                                AdminTask.completed_at >= since)
    ).all()
    return any(recurrence_of(t) == period for t in rows)


def spawn_next(session: Session, task: AdminTask) -> Optional[AdminTask]:
    """Закрыли повторяющуюся задачу — завести следующую. Раньше это делал только
    телефон: с компьютера (и из бота) повтор обрывался."""
    period = recurrence_of(task)
    if not period or open_twin(session, task.title, period, exclude_id=task.id, owner_of=task):
        return None
    nxt = AdminTask(
        title=task.title,
        description=task.description or "",
        status="TODO",
        priority=task.priority,
        # задача должности возвращается всей должности; личная — тому же человеку
        assignee_id=None if task.position_id else task.assignee_id,
        assignee_name=None if task.position_id else task.assignee_name,
        position_id=task.position_id,
        position_name=task.position_name,
        participants=list(task.participants or []),
        deadline=next_deadline(task.deadline, period),
        labels=list(task.labels or []),
        checklist=[{**(c or {}), "done": False} for c in (task.checklist or [])],
        attachments=list(task.attachments or []),
        sort_order=task.sort_order or 0,
        created_by=task.created_by,
        created_by_name=task.created_by_name,
        number=next_number(session),
    )
    session.add(nxt)
    return nxt


# ── Номера, должности по умолчанию ───────────────────────────────────────────

def next_number(session: Session) -> int:
    """Следующий номер задачи. Номера не переиспользуются (AdminTaskCounter):
    «самый большой номер + 1» после удаления последней задачи выдал бы её номер
    заново, и старые кнопки в Telegram попали бы по новой задаче. Увеличение —
    одним UPDATE: два одновременных создания не получат один номер."""
    if session.get(AdminTaskCounter, 1) is None:
        session.add(AdminTaskCounter(id=1, last_number=0))
        session.flush()
    session.exec(
        update(AdminTaskCounter).where(AdminTaskCounter.id == 1)
        .values(last_number=AdminTaskCounter.last_number + 1)
    )
    counter = session.get(AdminTaskCounter, 1)
    session.refresh(counter)
    top = session.exec(select(func.max(AdminTask.number))).one()
    if isinstance(top, (tuple, list)):
        top = top[0]
    if counter.last_number <= (top or 0):      # счётчик отстал (первый запуск, старые задачи)
        counter.last_number = (top or 0) + 1
        session.add(counter)
        session.flush()
    return counter.last_number


def backfill_numbers(session: Session) -> int:
    rows = session.exec(
        select(AdminTask).where(AdminTask.number.is_(None)).order_by(AdminTask.created_at)
    ).all()
    if not rows:
        return 0
    for t in rows:
        t.number = next_number(session)
        session.add(t)
        session.flush()
    session.commit()
    return len(rows)


def seed_positions(session: Session) -> list[StaffPosition]:
    """Один раз заводим должности (владелец 07.12: «Валя — старший администратор,
    пока одна, но будут помощники; Ира Межевец — как администратор, но только по
    каталогу специалистов и анкетам»):
      «Старший администратор» и «Администратор» — те, кто записан
        администратором работающего центра. Пока человек один, он стоит в обеих:
        придёт помощник — его добавят в «Администратора», и обычные задачи сразу его;
      «Каталог специалистов» — пустая: человека вписывают на сайте.
    Дальше владелец правит сам; если должности уже есть — ничего не трогаем."""
    if session.exec(select(StaffPosition)).first() is not None:
        return []
    from app.models.location import Location
    from app.services.location_dates import location_closure_reason
    today = now_local().date()
    ids: list[str] = []
    for loc in session.exec(select(Location)).all():
        if location_closure_reason(loc, today):
            continue
        for uid in (loc.staff_ids or []):
            if is_team_member(user_by_id(session, uid)) and str(uid) not in ids:
                ids.append(str(uid))
    made = []
    for order, title in enumerate(SEED_POSITIONS):
        pos = StaffPosition(title=title, sort_order=order,
                            holder_ids=[] if title == "Каталог специалистов" else list(ids))
        session.add(pos)
        made.append(pos)
    session.commit()
    return made


# ── Изменение статуса (одно место для сайта и бота) ──────────────────────────

def snapshot(task: AdminTask) -> dict:
    return {
        "status": task.status,
        "priority": task.priority,
        "assignee_id": task.assignee_id,
        "position_id": task.position_id,
        "deadline": deadline_day(task),
        "participants": {str((p or {}).get("id")) for p in (task.participants or [])},
    }


def stamp_status(task: AdminTask, old_status: str, actor: Optional[User]) -> None:
    """Отметить закрытие / снять отметку. Вызывать после смены task.status."""
    if task.status == "DONE" and old_status != "DONE":
        task.completed_at = now_utc()
        task.completed_by_name = name_of(actor) if actor else None
    elif task.status != "DONE":
        task.completed_at = None
        task.completed_by_name = None


def sync_names(session: Session, task: AdminTask) -> None:
    """Имена исполнителя и должности — из базы, а не из того, что прислал экран."""
    if task.assignee_id:
        u = user_by_id(session, task.assignee_id)
        if u is not None:
            task.assignee_name = u.name or u.email
    else:
        task.assignee_id = None
        task.assignee_name = None
    if task.position_id:
        pos = position_by_id(session, task.position_id)
        if pos is None:
            task.position_id = None
            task.position_name = None
        else:
            task.position_name = pos.title
    else:
        task.position_id = None
        task.position_name = None


def check_fields(session: Session, fields: dict, current: Optional[AdminTask] = None) -> None:
    """Проверить то, что прислал экран. Исполнителя проверяем, только когда его
    МЕНЯЮТ: у старых задач исполнителем может быть человек, который уже не в
    команде, — правка названия такой задачи не должна упираться в отказ."""
    if fields.get("status") is not None and fields["status"] not in STATUSES:
        raise TaskError("Неизвестный статус задачи")
    if fields.get("priority") is not None and fields["priority"] not in PRIORITIES:
        raise TaskError("Неизвестный приоритет задачи")
    new_assignee = fields.get("assignee_id")
    if new_assignee and (current is None or str(new_assignee) != str(current.assignee_id or "")):
        if not is_team_member(user_by_id(session, new_assignee)):
            raise TaskError("Исполнителем можно назначить только действующего сотрудника")
    new_position = fields.get("position_id")
    if new_position and (current is None or str(new_position) != str(current.position_id or "")):
        if position_by_id(session, new_position) is None:
            raise TaskError("Такой должности нет — обновите страницу")


def create_task(session: Session, actor: User, fields: dict) -> tuple[AdminTask, bool]:
    """Завести задачу (сайт и бот). Возвращает (задача, создана ли она сейчас).
    Старая версия сайта в телефоне, закрыв повторяющуюся задачу, сама шлёт
    «создать следующую» — а следующую уже завёл сервер. Узнаём этот случай по
    двум признакам сразу: такую же задачу закрыли только что И открытая
    «следующая» уже есть — тогда возвращаем её, вторую не заводим. В остальное
    время одноимённые повторяющиеся задачи заводятся как обычно (у разных
    должностей может быть своя «Уборка»)."""
    check_fields(session, fields)
    probe = AdminTask(**fields)
    period = recurrence_of(probe)
    if period and just_closed(session, probe.title, period):
        twin = open_twin(session, probe.title, period)
        if twin is not None:
            return twin, False
    task = probe
    task.created_by = str(actor.id)
    task.created_by_name = actor.name or actor.email or ""
    task.number = next_number(session)
    sync_names(session, task)
    if task.status == "DONE":
        stamp_status(task, "TODO", actor)
    session.add(task)
    session.commit()
    session.refresh(task)
    return task, True


def safe_plan(fn, *args, **kwargs) -> list:
    """Собрать сообщения, не роняя сохранение задачи: сбой в сообщениях бота —
    не повод отвечать сайту ошибкой, когда задача уже сохранена."""
    try:
        return fn(*args, **kwargs) or []
    except Exception:
        logger.exception("[tasks:tg] не удалось собрать сообщения (%s)", getattr(fn, "__name__", fn))
        return []


def apply_update(session: Session, task: AdminTask, changes: dict,
                 actor: Optional[User]) -> tuple[list["Out"], Optional[AdminTask]]:
    """Изменить задачу (сайт и бот) и собрать сообщения о том, что изменилось.
    Возвращает (сообщения, следующая повторяющаяся задача или None)."""
    check_fields(session, changes, current=task)
    before = snapshot(task)
    old_status = task.status
    for key, value in changes.items():
        setattr(task, key, value)
    sync_names(session, task)
    # «В работе» без человека не бывает: кто взял — тот и исполнитель. Только
    # если это его задача по должности или задача вообще ничья.
    # Если исполнителя в этом же действии сняли нарочно — не возвращаем.
    if (task.status == "IN_PROGRESS" and old_status != "IN_PROGRESS" and "assignee_id" not in changes
            and not task.assignee_id and actor is not None and is_team_member(actor)):
        if not task.position_id or str(task.position_id) in position_ids_of(session, actor):
            task.assignee_id = str(actor.id)
            task.assignee_name = actor.name or actor.email
    stamp_status(task, old_status, actor)
    task.updated_at = datetime.now()
    session.add(task)
    spawned = spawn_next(session, task) if (task.status == "DONE" and old_status != "DONE") else None
    session.commit()
    session.refresh(task)
    if spawned is not None:
        session.refresh(spawned)
    return safe_plan(plan_updated, session, before, task, actor), spawned


def task_by_number(session: Session, number) -> Optional[AdminTask]:
    try:
        n = int(number)
    except (TypeError, ValueError):
        return None
    return session.exec(select(AdminTask).where(AdminTask.number == n)).first()


# ── Текст сообщений ──────────────────────────────────────────────────────────

def ref(task: AdminTask) -> str:
    return f"№{task.number}" if task.number else "без номера"


def clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def head(icon: str, task: AdminTask, tail: str) -> str:
    # «Задача №N» в первой строке обязательна: по ней ответ становится комментарием.
    return f"{icon} <b>Задача {ref(task)}</b> · {tail}"


def team_head(icon: str, task: AdminTask, tail: str) -> str:
    return f"{icon} <b>ЗАДАЧА {ref(task)}</b> · {tail}"


def _meta(task: AdminTask, today: date) -> str:
    bits = []
    done = task.status == "DONE"
    if task.priority == "HIGH" and not done:
        bits.append("🔥 срочно")
    d = deadline_day(task)
    if d:
        bits.append("⏰ " + due_phrase(d, today, done))
    bits.append("👤 " + escape(who_label(task)))
    period = recurrence_of(task)
    if period:
        bits.append("🔁 " + RECURRENCE_LABEL[period])
    items = [c for c in (task.checklist or []) if isinstance(c, dict)]
    if items:
        bits.append(f"☑ {sum(1 for c in items if c.get('done'))} из {len(items)}")
    return " · ".join(bits)


def card(task: AdminTask, headline: str, *, quote: bool = False, extra: str = "") -> str:
    """Карточка задачи для сообщения. quote=True — вид для общего чата."""
    today = now_local().date()
    inner = [f"<b>{escape(clip(task.title, 200))}</b>"]
    if task.description:
        inner.append(f"<i>{escape(clip(task.description, 300))}</i>")
    inner.append(_meta(task, today))
    body = "\n".join(inner)
    if quote:
        body = f"<blockquote>{body}</blockquote>"
    text = f"{headline}\n{body}"
    if extra:
        text += f"\n{extra}"
    return text


def markup(task: AdminTask) -> dict:
    """Кнопки под карточкой. Номер задачи в кнопке короткий — влезает в 64 байта."""
    n = task.number
    rows = []
    if n:
        if task.status == "DONE":
            rows.append([{"text": "↩️ Вернуть в работу", "callback_data": f"tk:r:{n}"}])
        else:
            row = []
            if task.status != "IN_PROGRESS":
                row.append({"text": "🛠 Взять в работу", "callback_data": f"tk:t:{n}"})
            row.append({"text": "✅ Готово", "callback_data": f"tk:d:{n}"})
            rows.append(row)
    rows.append([{"text": "Открыть на сайте", "url": site_link(task)}])
    return {"inline_keyboard": rows}


def team_card(task: AdminTask, icon: str, tail: str, actor: Optional[User] = None) -> str:
    footer = TEAM_TAG
    if actor is not None:
        footer = f"{escape(name_of(actor))} · {TEAM_TAG}"
    return card(task, team_head(icon, task, tail), quote=True, extra=footer)


# ── Сборка сообщений по событиям ─────────────────────────────────────────────

@dataclass
class Out:
    chat_id: str
    text: str
    markup: Optional[dict] = None


class _Plan:
    """Список сообщений по одному событию: один человек — одно сообщение."""

    def __init__(self, actor: Optional[User]):
        self.actor = actor
        self.seen: set = set()
        self.outs: list[Out] = []

    def dm(self, users: Iterable[Optional[User]], text: str, kb: Optional[dict]) -> None:
        for u in users:
            if u is None or u.id in self.seen:
                continue
            if self.actor is not None and u.id == self.actor.id:
                continue
            self.seen.add(u.id)
            if tg_ready(u):
                self.outs.append(Out(str(u.telegram_id).strip(), text, kb))

    def team(self, text: str, kb: Optional[dict]) -> None:
        chat = team_chat_id()
        if chat:
            self.outs.append(Out(chat, text, kb))


def _unreachable(users: list[User], actor: Optional[User]) -> bool:
    """Есть ответственный, которому бот написать не может (Telegram не подключён)."""
    return any((actor is None or u.id != actor.id) and not tg_ready(u) for u in users)


def plan_created(session: Session, task: AdminTask, actor: Optional[User],
                 *, team_already: bool = False) -> list[Out]:
    """Новая задача. team_already — карточка уже стоит в общем чате (создали
    командой /task прямо там), второй раз туда не пишем."""
    if not enabled():
        return []
    plan = _Plan(actor)
    resp = responsible(session, task)
    kb = markup(task)
    plan.dm(resp, card(task, head("📌", task, f"новая · автор: {escape(name_of(actor))}")), kb)
    plan.dm(participants(session, task),
            card(task, head("👥", task, f"вас добавили · автор: {escape(name_of(actor))}")), kb)
    if team_already or task.status == "DONE":
        return plan.outs
    urgent = task.priority == "HIGH"
    if not resp:
        plan.team(team_card(task, "📌", "НОВАЯ, СРОЧНО 🔥 — кто возьмёт?" if urgent else "НОВАЯ — кто возьмёт?", actor), kb)
    elif urgent:
        plan.team(team_card(task, "🔥", "СРОЧНО", actor), kb)
    elif _unreachable(resp, actor):
        plan.team(team_card(task, "📌", "НОВАЯ", actor), kb)
    return plan.outs


def plan_updated(session: Session, before: dict, task: AdminTask, actor: Optional[User]) -> list[Out]:
    """Задачу изменили. before — snapshot() до изменения."""
    if not enabled():
        return []
    plan = _Plan(actor)
    kb = markup(task)
    who = escape(name_of(actor))
    old_status, new_status = before.get("status"), task.status
    resp = responsible(session, task)

    if new_status != old_status:
        if new_status == "DONE":
            plan.dm(watchers(session, task), card(task, head("✅", task, f"готово — {who}")), kb)
            plan.team(team_card(task, "✅", "СДЕЛАНО", actor), kb)
        elif old_status == "DONE":
            plan.dm([*resp, author(session, task)],
                    card(task, head("↩️", task, f"возвращена в работу — {who}")), kb)
        elif new_status == "IN_PROGRESS":
            plan.dm(watchers(session, task), card(task, head("🛠", task, f"в работе — {who}")), kb)

    if new_status != "DONE":
        resp_changed = (before.get("assignee_id") != task.assignee_id
                        or before.get("position_id") != task.position_id)
        if resp_changed:
            plan.dm(resp, card(task, head("📌", task, f"назначена вам — {who}")), kb)
            prev = user_by_id(session, before.get("assignee_id")) if before.get("assignee_id") else None
            if prev is not None and is_team_member(prev) and prev.id not in {u.id for u in resp}:
                plan.dm([prev], card(task, head("➡️", task, f"больше не на вас — {who}")), None)
        became_urgent = task.priority == "HIGH" and before.get("priority") != "HIGH"
        if became_urgent:
            plan.dm(resp, card(task, head("🔥", task, f"стала срочной — {who}")), kb)
            plan.team(team_card(task, "🔥", "СРОЧНО", actor), kb)
        if before.get("deadline") != deadline_day(task):
            tail = "срок изменён" if deadline_day(task) else "срок снят"
            plan.dm(resp, card(task, head("⏰", task, f"{tail} — {who}")), kb)
        added = [p for p in participants(session, task) if str(p.id) not in (before.get("participants") or set())]
        if added:
            plan.dm(added, card(task, head("👥", task, f"вас добавили — {who}")), kb)
    return plan.outs


def plan_comment(session: Session, task: AdminTask, text: str, actor: Optional[User]) -> list[Out]:
    if not enabled():
        return []
    plan = _Plan(actor)
    body = (
        f"{head('💬', task, escape(name_of(actor)) + ' пишет:')}\n"
        f"{escape(clip(text, 1500))}\n\n"
        f"<i>{escape(clip(task.title, 120))}</i>\n"
        f"Ответьте на это сообщение — ответ станет комментарием."
    )
    plan.dm(watchers(session, task), body, markup(task))
    return plan.outs


def plan_position_joined(session: Session, pos: StaffPosition, newcomers: list[User],
                         actor: Optional[User]) -> list[Out]:
    """Человека подключили к должности — сказать ему, сколько задач его ждёт."""
    if not enabled() or not newcomers:
        return []
    waiting = [t for t in list_open(session) if str(t.position_id or "") == pos.id and not t.assignee_id]
    plan = _Plan(actor)
    text = (
        f"👥 <b>Вы теперь на должности «{escape(pos.title)}»</b>\n"
        f"Задачи этой должности будут приходить вам. Сейчас открыто: {len(waiting)}.\n"
        f"Список с кнопками — /tasks"
    )
    plan.dm(newcomers, text, None)
    return plan.outs


def deliver(outs: Iterable[Out]) -> int:
    """Отправить собранное. Сбой одного сообщения остальным не мешает."""
    from app.services.telegram import telegram_service
    sent = 0
    for o in outs or []:
        try:
            if telegram_service._send_message(
                chat_id=str(o.chat_id), text=o.text, parse_mode="HTML", reply_markup=o.markup,
            ):
                sent += 1
        except Exception:
            logger.exception("[tasks:tg] сообщение не ушло: chat_id=%s", o.chat_id)
    return sent


# ── По расписанию: утренняя сводка и итоги недели ────────────────────────────

def once(session: Session, key: str) -> bool:
    """True — ещё не отправляли (и теперь отмечено). Отмечаем ДО отправки: сбой
    Telegram не должен превращаться в письмо каждые 10 минут."""
    if session.get(AdminTaskNotifyLog, key) is not None:
        return False
    session.add(AdminTaskNotifyLog(key=key))
    session.commit()
    return True


def line(task: AdminTask, today: date, with_who: bool = False) -> str:
    bits = [f"• {ref(task)}"]
    if task.priority == "HIGH":
        bits.append("🔥")
    bits.append(escape(clip(task.title, 70)))
    tail = []
    if with_who:
        tail.append(escape(who_label(task)))
    d = deadline_day(task)
    if d and d < today:
        tail.append(f"срок был {fmt_day(d)}")
    elif d and (d - today).days > 1:
        tail.append(f"до {fmt_day(d)}")
    return " ".join(bits) + (" — " + ", ".join(tail) if tail else "")


def list_open(session: Session) -> list[AdminTask]:
    return session.exec(select(AdminTask).where(AdminTask.status != "DONE")).all()


def digest_text(tasks: list[AdminTask], today: date) -> Optional[str]:
    """Утренняя сводка одному человеку. None — писать не о чем."""
    if not tasks:
        return None
    groups: list[tuple[str, list[AdminTask]]] = [
        ("Просрочено", []), ("Сегодня", []), ("Завтра", []), ("В работе", []), ("Дальше и без срока", []),
    ]
    for t in tasks:
        d = deadline_day(t)
        if d and d < today:
            groups[0][1].append(t)
        elif d == today:
            groups[1][1].append(t)
        elif d and (d - today).days == 1:
            groups[2][1].append(t)
        elif t.status == "IN_PROGRESS":
            groups[3][1].append(t)
        else:
            groups[4][1].append(t)
    lines = [f"☀️ <b>Ваши задачи</b> · {fmt_day(today)}"]
    shown = 0
    for title, items in groups:
        if not items or shown >= DIGEST_MAX_LINES:
            continue
        items.sort(key=lambda t: (0 if t.priority == "HIGH" else 1, deadline_day(t) or date.max, t.number or 0))
        lines.append(f"\n<b>{title}</b>")
        for t in items:
            if shown >= DIGEST_MAX_LINES:
                break
            lines.append(line(t, today))
            shown += 1
    if len(tasks) > shown:
        lines.append(f"\n…и ещё {len(tasks) - shown}")
    lines.append(f"\nВсего открыто: {len(tasks)}. Список с кнопками — /tasks")
    return "\n".join(lines)


def weekly_text(session: Session, today: date) -> Optional[str]:
    """Итоги недели для общего чата. None — задач нет вовсе."""
    open_tasks = list_open(session)
    since = now_utc() - timedelta(days=7)
    done = [
        t for t in session.exec(select(AdminTask).where(AdminTask.status == "DONE")).all()
        if (_utc_naive(t.completed_at) or _utc_naive(t.updated_at) or datetime.min) >= since
    ]
    if not open_tasks and not done:
        return None
    overdue = sorted([t for t in open_tasks if is_overdue(t, today)], key=lambda t: deadline_day(t))
    urgent = [t for t in open_tasks if t.priority == "HIGH"]
    stats = [
        f"✅ Сделано за неделю: {len(done)}",
        f"📌 Открыто: {len(open_tasks)}" + (f" · срочных: {len(urgent)}" if urgent else ""),
    ]
    if overdue:
        stats.append(f"⏰ Просрочено: {len(overdue)}")
    lines = [f"📊 <b>ЗАДАЧИ · ИТОГИ НЕДЕЛИ</b> · {fmt_day(today)}",
             "<blockquote>" + "\n".join(stats) + "</blockquote>"]
    if overdue:
        lines.append("<b>Просрочено</b>")
        lines += [line(t, today, with_who=True) for t in overdue[:10]]
        if len(overdue) > 10:
            lines.append(f"…и ещё {len(overdue) - 10}")
    by_who: dict[str, int] = {}
    for t in open_tasks:
        key = t.assignee_name or t.position_name or "без исполнителя"
        by_who[key] = by_who.get(key, 0) + 1
    if by_who:
        lines.append("<b>Открыто по людям</b>")
        lines.append(", ".join(f"{escape(k)} — {v}" for k, v in sorted(by_who.items(), key=lambda kv: -kv[1])))
    lines.append(TEAM_TAG)
    return "\n".join(lines)


# ── Напоминания о сроке ──────────────────────────────────────────────────────

# вид → (одна задача лично, несколько лично, одна в чат, несколько в чат)
_DUE_WORDS = {
    "eve": ("срок завтра", "Срок завтра", "СРОК ЗАВТРА", "СРОК ЗАВТРА"),
    "day": ("срок сегодня, задача ещё открыта", "Срок сегодня — ещё открыты",
            "СРОК СЕГОДНЯ, ЕЩЁ ОТКРЫТА", "СРОК СЕГОДНЯ, ЕЩЁ ОТКРЫТЫ"),
}


def due_tasks(open_tasks: list[AdminTask], kind: str, today: date) -> list[AdminTask]:
    """Открытые задачи, о сроке которых пора напомнить."""
    target = today + timedelta(days=DUE_KINDS[kind][1])
    # ежедневные не трогаем: у них срок каждый день, и каждое утро они стоят в
    # сводке — напоминание о них превратилось бы в ежедневный шум
    out = [t for t in open_tasks
           if t.status != "DONE" and deadline_day(t) == target and recurrence_of(t) != "daily"]
    return sorted(out, key=lambda t: (0 if t.priority == "HIGH" else 1, t.number or 0))


def _due_list(tasks: list[AdminTask], today: date, with_who: bool) -> list[str]:
    rows = [line(t, today, with_who=with_who) for t in tasks[:DUE_MAX_LINES]]
    if len(tasks) > DUE_MAX_LINES:
        rows.append(f"…и ещё {len(tasks) - DUE_MAX_LINES}")
    return rows


def due_personal(tasks: list[AdminTask], kind: str, today: date) -> tuple[str, Optional[dict]]:
    """Напоминание человеку. Одна задача — карточкой с кнопками (на неё можно
    ответить комментарием), несколько — одним списком, а не пачкой сообщений."""
    small, title = _DUE_WORDS[kind][:2]
    if len(tasks) == 1:
        return card(tasks[0], head("⏰", tasks[0], f"напоминание: {small}")), markup(tasks[0])
    text = "\n".join([f"⏰ <b>{title}</b> · задач: {len(tasks)}", *_due_list(tasks, today, False),
                      "", "Список с кнопками — /tasks"])
    return text, None


def due_team(session: Session, tasks: list[AdminTask], kind: str, today: date) -> tuple[str, Optional[dict]]:
    """Напоминание в рабочий чат — о задачах, про которые лично написать некому."""
    big_one, big_many = _DUE_WORDS[kind][2:]
    if len(tasks) == 1:
        nobody = not responsible(session, tasks[0])
        return team_card(tasks[0], "⏰", f"{big_one} — кто возьмёт?" if nobody else big_one), markup(tasks[0])
    text = "\n".join([f"⏰ <b>ЗАДАЧИ · {big_many}</b>",
                      "<blockquote>" + "\n".join(_due_list(tasks, today, True)) + "</blockquote>",
                      TEAM_TAG])
    return text, None


def plan_due(session: Session, kind: str, today: date, open_tasks: list[AdminTask]) -> list[Out]:
    """Напоминания одного вида за сегодня: каждому — одно сообщение о его задачах,
    в рабочий чат — одно о задачах, до хозяина которых бот дотянуться не может
    (исполнителя нет или у него не подключён Telegram).

    Отметку «на сегодня напомнили» ставим всем сразу, даже тем, кому писать не о
    чем: иначе задача, заведённая через час с сегодняшним сроком, тут же вернулась
    бы напоминанием — следом за сообщением «новая задача»."""
    stamp = today.isoformat()
    mine: dict = {}
    for_team: list[AdminTask] = []
    for t in due_tasks(open_tasks, kind, today):
        reachable = [u for u in responsible(session, t) if tg_ready(u)]
        for u in reachable:
            mine.setdefault(u.id, []).append(t)
        if not reachable:
            for_team.append(t)
    outs: list[Out] = []
    for user in team(session):
        if not once(session, f"due:{kind}:{user.id}:{stamp}"):
            continue
        tasks = mine.get(user.id) or []
        if tasks and tg_ready(user):
            text, kb = due_personal(tasks, kind, today)
            outs.append(Out(str(user.telegram_id).strip(), text, kb))
    chat = team_chat_id()
    if chat and once(session, f"due:{kind}:team:{stamp}") and for_team:
        text, kb = due_team(session, for_team, kind, today)
        outs.append(Out(chat, text, kb))
    return outs


def run_scheduled(session: Session) -> dict:
    """Вызывается каждые 10 минут. Шлёт утреннюю сводку (каждому — раз в день),
    итоги недели (в общий чат — раз в понедельник) и напоминания о сроке
    (накануне вечером и в день срока днём — по разу)."""
    result = {"enabled": enabled(), "digests": 0, "weekly": 0, "due": 0}
    if not enabled():
        return result
    now = now_local()
    today = now.date()
    open_tasks = list_open(session)
    outs: list[Out] = []
    if DIGEST_FROM_HOUR <= now.hour < DIGEST_TO_HOUR:
        for user in team(session):
            if not tg_ready(user):
                continue
            mine_pos = position_ids_of(session, user)
            text = digest_text([t for t in open_tasks if is_mine(t, user, mine_pos)], today)
            if text and once(session, f"digest:{user.id}:{today.isoformat()}"):
                outs.append(Out(str(user.telegram_id).strip(), text, None))
                result["digests"] += 1
        chat = team_chat_id()
        if chat and today.weekday() == 0:
            text = weekly_text(session, today)
            if text and once(session, f"weekly:{today.isoformat()}"):
                outs.append(Out(chat, text, None))
                result["weekly"] = 1
    for kind, (from_hour, _) in DUE_KINDS.items():
        if from_hour <= now.hour < from_hour + DUE_WINDOW_HOURS:
            try:
                due = plan_due(session, kind, today, open_tasks)
            except Exception:       # сбой напоминаний не должен съесть уже собранную сводку
                logger.exception("[tasks:tg] напоминания о сроке (%s) не собрались", kind)
                session.rollback()
                due = []
            outs += due
            result["due"] += len(due)
    deliver(outs)
    return result
