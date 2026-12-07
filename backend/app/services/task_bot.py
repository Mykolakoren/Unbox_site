"""Задачи команды в Telegram: кнопки, команды и ответы (07.12.2026).

Что умеет бот (только для команды: админ / старший админ / владелец с
подключённым Telegram; администратору «только просмотр» задачи закрыты):

  кнопки под сообщением о задаче
      🛠 Взять в работу · ✅ Готово · ↩️ Вернуть в работу · Открыть на сайте
  /task <текст>   — завести задачу; в личке с ботом или в рабочем чате.
                    Ответить командой /task на чужое сообщение — оно станет
                    задачей. «срочно» и срок («до пятницы», «завтра», «до 15.12»)
                    бот понимает из текста и показывает, что понял.
                    После создания спрашивает кнопками, кому назначить.
  /tasks          — мои открытые задачи (в рабочем чате — все открытые).
  ответ на сообщение бота о задаче — становится комментарием к ней.

Подключается из api/v1/telegram.py тремя короткими вызовами: handle_callback,
handle_command, handle_reply. Тексты и получатели — в services/task_notify.py.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from html import escape
from typing import Optional

import requests
from sqlmodel import Session

from app.core.config import settings
from app.models.admin_task import AdminTask, AdminTaskComment
from app.models.user import User
from app.services import task_notify as tn

logger = logging.getLogger(__name__)

TG_API_BASE = "https://api.telegram.org"
CALLBACK_PREFIX = "tk:"
CREATE_COMMANDS = {"/task", "/todo", "/задача"}
LIST_COMMANDS = {"/tasks", "/задачи"}
COMMANDS = CREATE_COMMANDS | LIST_COMMANDS

NOT_TEAM_TEXT = "Задачи доступны команде Unbox. Подключите Telegram в профиле на сайте."
TASK_REF_RE = re.compile(r"задача №(\d+)", re.IGNORECASE)
LIST_BUTTONS_MAX = 10


# ── Транспорт (одна функция — её подменяют проверки) ─────────────────────────

def _tg(method: str, payload: dict) -> Optional[dict]:
    token = settings.TELEGRAM_BOT_TOKEN
    if not token:
        logger.info("[tasks:bot] бот выключен, %s не отправлен", method)
        return None
    try:
        r = requests.post(f"{TG_API_BASE}/bot{token}/{method}", json=payload, timeout=5)
        data = r.json() if r.content else {}
        if not data.get("ok"):
            logger.warning("[tasks:bot] %s: %s", method, str(data)[:200])
        return data
    except (requests.RequestException, ValueError) as e:
        # только тип ошибки: в тексте исключения requests есть адрес с токеном бота
        logger.error("[tasks:bot] %s: сеть: %s", method, type(e).__name__)
        return None


def _say(chat_id, text: str, kb: Optional[dict] = None, reply_to: Optional[int] = None) -> None:
    payload: dict = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                     "disable_web_page_preview": True}
    if kb is not None:
        payload["reply_markup"] = kb
    if reply_to:
        payload["reply_to_message_id"] = reply_to
        payload["allow_sending_without_reply"] = True
    _tg("sendMessage", payload)


def _edit(chat_id, message_id, text: str, kb: Optional[dict] = None) -> None:
    payload: dict = {"chat_id": chat_id, "message_id": message_id, "text": text,
                     "parse_mode": "HTML", "disable_web_page_preview": True}
    if kb is not None:
        payload["reply_markup"] = kb
    _tg("editMessageText", payload)


def _answer(callback_id, text: str = "", alert: bool = False) -> None:
    if not callback_id:
        return
    payload: dict = {"callback_query_id": callback_id}
    if text:
        payload["text"] = text
    if alert:
        payload["show_alert"] = True
    _tg("answerCallbackQuery", payload)


def _react(chat_id, message_id, emoji: str = "👍") -> bool:
    data = _tg("setMessageReaction", {
        "chat_id": chat_id, "message_id": message_id,
        "reaction": [{"type": "emoji", "emoji": emoji}],
    })
    return bool(data and data.get("ok"))


# ── Кто пишет ────────────────────────────────────────────────────────────────

def _actor(session: Session, tg_user_id, task_id: str = "x") -> tuple[Optional[User], Optional[str]]:
    """(сотрудник, None) или (None, текст отказа). Те же ограничения, что на сайте."""
    user = tn.user_by_tg(session, tg_user_id)
    if user is None or not tn.is_team_member(user):
        from app.services.staff_scope import is_view_only
        if user is not None and is_view_only(user):
            return None, "У вас доступ только на просмотр броней — задачи закрыты."
        return None, NOT_TEAM_TEXT
    from app.services.staff_scope import write_refusal
    refusal = write_refusal(session, user, "PATCH", f"/admin/tasks/{task_id}")
    if refusal:
        return None, refusal
    return user, None


def _is_group(chat: dict) -> bool:
    return (chat or {}).get("type") in ("group", "supergroup")


def _is_team_chat(chat_id) -> bool:
    team = tn.team_chat_id()
    return bool(team) and str(chat_id) == str(team)


def _foreign_group(chat: dict) -> bool:
    """Группа, но не рабочий чат команды. Бот состоит и в других группах (лента,
    чаты центров) — там задачам не место: список и карточки увидели бы чужие."""
    return _is_group(chat) and not _is_team_chat((chat or {}).get("id"))


def _bot_id() -> Optional[str]:
    """Числовой id нашего бота — часть токена до двоеточия."""
    head = (settings.TELEGRAM_BOT_TOKEN or "").split(":", 1)[0].strip()
    return head if head.isdigit() else None


def _for_other_bot(text: str) -> bool:
    """«/task@ЧужойБот» в группе с несколькими ботами — команда не нам."""
    first = (text or "").split(None, 1)[0] if (text or "").strip() else ""
    if "@" not in first:
        return False
    ours = (settings.TELEGRAM_BOT_USERNAME or "").lstrip("@").lower()
    return bool(ours) and first.split("@", 1)[1].lower() != ours


# ── Разбор текста задачи ─────────────────────────────────────────────────────

_WEEKDAY_STEMS = [
    ("понедельник", 0), ("вторник", 1), ("сред", 2), ("четверг", 3),
    ("пятниц", 4), ("суббот", 5), ("воскресен", 6),
]
_RE_URGENT_HEAD = re.compile(r"^(?:!+\s*|срочно[\s:,!.\-—]+)", re.IGNORECASE)
_RE_URGENT_TAIL = re.compile(r"(?:[\s,.\-—]+срочно[!.]*|\s*!{2,})$", re.IGNORECASE)
_RE_DAY_WORD = re.compile(r"[\s,]+(?:(?:до|к|на)\s+)?(сегодня|завтра|послезавтра)[.!]*$", re.IGNORECASE)
_RE_WEEKDAY = re.compile(r"[\s,]+(?:до|к|в|во)\s+([а-яё]+)[.!]*$", re.IGNORECASE)
_RE_DATE = re.compile(r"[\s,]+(?:до|к)\s+(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?[.!]*$", re.IGNORECASE)


def parse_task_text(text: str, today: date) -> tuple[str, str, Optional[date]]:
    """«Купить лампу срочно до пятницы» → («Купить лампу», HIGH, дата пятницы).
    Понимает только однозначное и только в начале/конце; всё остальное остаётся
    в названии как есть."""
    title = (text or "").strip()
    priority = "MEDIUM"
    due: Optional[date] = None
    for _ in range(3):  # «… срочно до пятницы» и «… до пятницы срочно» — в любом порядке
        changed = False
        for rx in (_RE_URGENT_HEAD, _RE_URGENT_TAIL):
            cut = rx.sub("", title).strip()
            if cut and cut != title:
                title, priority, changed = cut, "HIGH", True
        if due is None:
            m = _RE_DAY_WORD.search(title)
            if m and title[:m.start()].strip():
                due = today + timedelta(days={"сегодня": 0, "завтра": 1, "послезавтра": 2}[m.group(1).lower()])
                title, changed = title[:m.start()].strip(), True
        if due is None:
            m = _RE_DATE.search(title)
            if m and title[:m.start()].strip():
                try:
                    year = int(m.group(3)) if m.group(3) else today.year
                    if year < 100:
                        year += 2000
                    d = date(year, int(m.group(2)), int(m.group(1)))
                    if not m.group(3) and d < today:
                        d = date(today.year + 1, d.month, d.day)
                    due, title, changed = d, title[:m.start()].strip(), True
                except ValueError:
                    pass
        if due is None:
            m = _RE_WEEKDAY.search(title)
            if m and title[:m.start()].strip():
                word = m.group(1).lower()
                for stem, wd in _WEEKDAY_STEMS:
                    if word.startswith(stem):
                        due = today + timedelta(days=(wd - today.weekday()) % 7)
                        title, changed = title[:m.start()].strip(), True
                        break
        if not changed:
            break
    return title.rstrip(" ,;:—-"), priority, due


def _end_of_day_utc(d: date) -> datetime:
    """Конец дня по Батуми в серверном времени (UTC, без зоны) — как ставит сайт."""
    return datetime(d.year, d.month, d.day, 23, 59, 59) - tn.TBILISI


# ── Клавиатуры ───────────────────────────────────────────────────────────────

def _assign_markup(session: Session, task: AdminTask, actor: User, in_group: bool) -> dict:
    n = task.number
    rows = [[{"text": "🙋 Беру себе", "callback_data": f"tk:a:{n}:m"}]]
    for pos in tn.positions(session):
        rows.append([{"text": f"👥 {pos.title}", "callback_data": f"tk:a:{n}:p:{pos.id}"}])
    people = [u for u in tn.team(session) if u.id != actor.id]
    row: list = []
    for u in people[:12]:
        row.append({"text": u.name or u.email, "callback_data": f"tk:a:{n}:u:{u.id}"})
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([{"text": "Пока никому" if in_group else "Пока никому — спросить в общем чате",
                  "callback_data": f"tk:a:{n}:n"}])
    return {"inline_keyboard": rows}


# ── Кнопки ───────────────────────────────────────────────────────────────────

def handle_callback(session: Session, callback: dict) -> dict:
    callback_id = callback.get("id")
    data = callback.get("data") or ""
    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    message_id = message.get("message_id")
    from_id = (callback.get("from") or {}).get("id")
    try:
        if not tn.enabled():
            _answer(callback_id, "Задачи в боте сейчас выключены", alert=True)
            return {"ok": True}
        if _foreign_group(chat):
            _answer(callback_id, "Задачи работают в рабочем чате команды и в личке с ботом", alert=True)
            return {"ok": True}
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""
        task = tn.task_by_number(session, parts[2]) if len(parts) > 2 else None
        if task is None:
            _answer(callback_id, "Этой задачи уже нет — возможно, её удалили", alert=True)
            return {"ok": True}
        actor, refusal = _actor(session, from_id, task.id)
        if actor is None:
            _answer(callback_id, refusal or NOT_TEAM_TEXT, alert=True)
            return {"ok": True}
        in_group = _is_group(chat)

        if action == "o":      # открыть карточку из списка /tasks
            _say(chat_id, tn.card(task, tn.head("📌", task, _status_word(task))), tn.markup(task))
            _answer(callback_id)
            return {"ok": True}

        if action == "a":      # кому назначить (после /task)
            return _assign(session, callback_id, chat_id, message_id, task, actor, parts[3:], in_group)

        if action == "t":
            if task.status == "DONE":
                _answer(callback_id, "Задача уже закрыта", alert=True)
                return {"ok": True}
            if task.status == "IN_PROGRESS" and str(task.assignee_id or "") == str(actor.id):
                _answer(callback_id, "Она уже у вас в работе")
                return {"ok": True}
            outs, _ = tn.apply_update(session, task, {
                "status": "IN_PROGRESS", "assignee_id": str(actor.id),
            }, actor)
            note, word = "Взяли в работу", f"в работе — {tn.name_of(actor)}"
        elif action == "d":
            if task.status == "DONE":
                _answer(callback_id, "Задача уже закрыта")
                return {"ok": True}
            outs, spawned = tn.apply_update(session, task, {"status": "DONE"}, actor)
            note, word = "Готово!", f"готово — {tn.name_of(actor)}"
            if spawned is not None and tn.deadline_day(spawned):
                note = f"Готово! Следующая — до {tn.fmt_day(tn.deadline_day(spawned))}"
        elif action == "r":
            if task.status != "DONE":
                _answer(callback_id, "Задача и так открыта")
                return {"ok": True}
            outs, _ = tn.apply_update(session, task, {"status": "TODO"}, actor)
            note, word = "Вернули в работу", f"возвращена в работу — {tn.name_of(actor)}"
        else:
            _answer(callback_id)
            return {"ok": True}

        icon = {"t": "🛠", "d": "✅", "r": "↩️"}[action]
        # Само сообщение с кнопкой обновляем: видно, кто и что сделал.
        if in_group:
            text = tn.card(task, tn.team_head(icon, task, escape(word.upper())), quote=True, extra=tn.TEAM_TAG)
        else:
            text = tn.card(task, tn.head(icon, task, escape(word)))
        _edit(chat_id, message_id, text, tn.markup(task))
        _answer(callback_id, note)
        # В общем чате карточка уже обновилась — второе сообщение туда не шлём.
        if in_group and _is_team_chat(chat_id):
            outs = [o for o in outs if str(o.chat_id) != str(chat_id)]
        tn.deliver(outs)
    except Exception:
        logger.exception("[tasks:bot] кнопка не сработала: %s", data)
        session.rollback()
        _answer(callback_id, "Что-то пошло не так — попробуйте ещё раз", alert=True)
    return {"ok": True}


def _status_word(task: AdminTask) -> str:
    return {"TODO": "к выполнению", "IN_PROGRESS": "в работе", "DONE": "готово"}.get(task.status, task.status)


def _assign(session: Session, callback_id, chat_id, message_id, task: AdminTask, actor: User,
            target: list, in_group: bool) -> dict:
    kind = target[0] if target else ""
    changes: dict = {}
    if kind == "m":
        changes = {"assignee_id": str(actor.id)}
        label = tn.name_of(actor)
    elif kind == "u" and len(target) > 1:
        person = tn.user_by_id(session, target[1])
        if person is None or not tn.is_team_member(person):
            _answer(callback_id, "Этот человек больше не в команде", alert=True)
            return {"ok": True}
        changes = {"assignee_id": str(person.id)}
        label = tn.name_of(person)
    elif kind == "p" and len(target) > 1:
        pos = tn.position_by_id(session, target[1])
        if pos is None:
            _answer(callback_id, "Такой должности уже нет", alert=True)
            return {"ok": True}
        changes = {"position_id": pos.id, "assignee_id": None}
        label = pos.title
    elif kind == "n":
        label = "пока никому"
    else:
        _answer(callback_id)
        return {"ok": True}

    # Кнопки «кому назначить» могли устареть: пока сообщение висело, задачу уже
    # назначили (на сайте или вторым нажатием) или взяли в работу. Не перебиваем.
    if task.status != "TODO" or task.assignee_id or task.position_id:
        status = _status_word(task)
        text = (tn.card(task, tn.team_head("📌", task, escape(status.upper())), quote=True, extra=tn.TEAM_TAG)
                if in_group else tn.card(task, tn.head("📌", task, escape(status))))
        _edit(chat_id, message_id, text, tn.markup(task))
        _answer(callback_id, f"Уже назначена: {tn.who_label(task)}", alert=True)
        return {"ok": True}

    # «Пока никому» дважды (двойное нажатие, сообщение не успело обновиться) —
    # в рабочий чат вопрос «кто возьмёт?» уходит один раз.
    if not changes and not tn.once(session, f"ask-team:{task.id}"):
        _answer(callback_id, "Уже спросили в рабочем чате")
        return {"ok": True}

    if changes:
        for key, value in changes.items():
            setattr(task, key, value)
        tn.sync_names(session, task)
        task.updated_at = datetime.now()
        session.add(task)
        session.commit()
        session.refresh(task)
    # Задача только что создана — для получателя это «новая», а не «изменили».
    author = tn.user_by_id(session, task.created_by) or actor
    outs = tn.safe_plan(tn.plan_created, session, task, author,
                        team_already=in_group and _is_team_chat(chat_id))
    if in_group:
        text = tn.card(task, tn.team_head("📌", task, f"НОВАЯ → {escape(label.upper())}"),
                       quote=True, extra=f"{escape(tn.name_of(author))} · {tn.TEAM_TAG}")
    else:
        text = tn.card(task, tn.head("📌", task, f"создана → {escape(label)}"))
    _edit(chat_id, message_id, text, tn.markup(task))
    _answer(callback_id, f"Назначено: {label}" if changes else "Оставили без исполнителя")
    if actor.telegram_id:
        outs = [o for o in outs if str(o.chat_id) != str(actor.telegram_id)]
    tn.deliver(outs)
    return {"ok": True}


# ── Команды ──────────────────────────────────────────────────────────────────

def handle_command(session: Session, message: dict, first_word: str) -> dict:
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    from_id = (message.get("from") or {}).get("id")
    in_group = _is_group(chat)
    try:
        if not tn.enabled():
            return {"ok": True}
        # Чужая группа или команда другому боту — молчим, как будто не слышали.
        if _foreign_group(chat) or _for_other_bot(message.get("text") or ""):
            return {"ok": True}
        actor, refusal = _actor(session, from_id)
        if actor is None:
            # В группе молчим: рабочий чат не место для «у вас нет прав».
            if not in_group:
                _say(chat_id, refusal or NOT_TEAM_TEXT)
            return {"ok": True}
        if first_word in LIST_COMMANDS:
            return _list_tasks(session, chat_id, actor, in_group)
        return _create_from_message(session, message, actor, in_group)
    except Exception:
        logger.exception("[tasks:bot] команда %s не сработала", first_word)
        session.rollback()
        _say(chat_id, "Не получилось — попробуйте ещё раз или заведите задачу на сайте.")
    return {"ok": True}


def _create_from_message(session: Session, message: dict, actor: User, in_group: bool) -> dict:
    chat_id = (message.get("chat") or {}).get("id")
    text = (message.get("text") or "").strip()
    own = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
    quoted_msg = message.get("reply_to_message") or {}
    quoted = (quoted_msg.get("text") or quoted_msg.get("caption") or "").strip()
    quoted_from = quoted_msg.get("from") or {}
    quoted_author = " ".join(x for x in (quoted_from.get("first_name"), quoted_from.get("last_name")) if x)

    if not own and not quoted:
        _say(chat_id,
             "Напишите задачу после команды, например:\n"
             "<code>/task Купить лампу в кабинет 3 до пятницы</code>\n\n"
             "Или ответьте командой /task на сообщение — оно станет задачей.\n"
             "«срочно» и срок («завтра», «до пятницы», «до 15.12») я пойму из текста.",
             reply_to=message.get("message_id"))
        return {"ok": True}

    today = tn.now_local().date()
    source = own or quoted
    first_line, _, rest = source.partition("\n")
    title, priority, due = parse_task_text(first_line, today)
    if not title:
        title = first_line.strip() or "Задача"
    description = rest.strip()
    if len(title) > 200:
        description = (title[200:] + ("\n" + description if description else "")).strip()
        title = title[:200].rstrip() + "…"
    if own and quoted:
        who = f" ({quoted_author})" if quoted_author else ""
        description = (description + "\n\n" if description else "") + f"Из чата{who}: {quoted}"
    elif quoted and quoted_author:
        description = (description + "\n\n" if description else "") + f"Из чата: {quoted_author}"

    task, _ = tn.create_task(session, actor, {
        "title": title,
        "description": description[:4000],
        "status": "TODO",
        "priority": priority,
        "deadline": _end_of_day_utc(due) if due else None,
    })
    head_tail = "создана — кому назначить?"
    if in_group:
        text_out = tn.card(task, tn.team_head("📌", task, head_tail.upper()), quote=True,
                           extra=f"{escape(tn.name_of(actor))} · {tn.TEAM_TAG}")
    else:
        text_out = tn.card(task, tn.head("📌", task, head_tail))
    _say(chat_id, text_out, _assign_markup(session, task, actor, in_group),
         reply_to=message.get("message_id"))
    return {"ok": True}


def _list_tasks(session: Session, chat_id, actor: User, in_group: bool) -> dict:
    today = tn.now_local().date()
    open_tasks = tn.list_open(session)
    board = {"inline_keyboard": [[{"text": "Открыть доску задач",
                                   "url": f"{settings.SITE_URL.rstrip('/')}/admin/tasks"}]]}
    if in_group:
        if not open_tasks:
            _say(chat_id, "📌 <b>ЗАДАЧИ</b> · открытых нет", board)
            return {"ok": True}
        open_tasks.sort(key=lambda t: (0 if tn.is_overdue(t, today) else 1,
                                       0 if t.priority == "HIGH" else 1,
                                       tn.deadline_day(t) or date.max, t.number or 0))
        lines = [f"📌 <b>ЗАДАЧИ · ОТКРЫТО {len(open_tasks)}</b>"]
        lines += [tn.line(t, today, with_who=True) for t in open_tasks[:20]]
        if len(open_tasks) > 20:
            lines.append(f"…и ещё {len(open_tasks) - 20}")
        lines.append(tn.TEAM_TAG)
        _say(chat_id, "\n".join(lines), board)
        return {"ok": True}

    mine_pos = tn.position_ids_of(session, actor)
    mine = [t for t in open_tasks if tn.is_mine(t, actor, mine_pos)]
    text = tn.digest_text(mine, today)
    if not text:
        _say(chat_id, "На вас сейчас нет открытых задач.\nЗавести новую: <code>/task Что сделать</code>", board)
        return {"ok": True}
    mine.sort(key=lambda t: (0 if tn.is_overdue(t, today) else 1, 0 if t.priority == "HIGH" else 1,
                             tn.deadline_day(t) or date.max, t.number or 0))
    rows = [[{"text": f"{tn.ref(t)} · {tn.clip(t.title, 40)}", "callback_data": f"tk:o:{t.number}"}]
            for t in mine[:LIST_BUTTONS_MAX] if t.number]
    rows += board["inline_keyboard"]
    _say(chat_id, text.replace("Список с кнопками — /tasks", "Нажмите задачу, чтобы открыть её с кнопками."),
         {"inline_keyboard": rows})
    return {"ok": True}


# ── Ответ на сообщение бота = комментарий ────────────────────────────────────

def handle_reply(session: Session, message: dict) -> bool:
    """True — сообщение было ответом на карточку задачи и стало комментарием."""
    if not tn.enabled():
        return False
    reply_to = message.get("reply_to_message") or {}
    text = (message.get("text") or "").strip()
    if not reply_to or not text or text.startswith("/"):
        return False
    if _foreign_group(message.get("chat") or {}):
        return False
    # Отвечать нужно именно на сообщение НАШЕГО бота: пересланный текст или
    # чужое сообщение с «Задача №5» комментарием не становится. Сверяем по id
    # бота (он в токене); имя — запасной вариант, если id не узнать.
    reply_from = reply_to.get("from") or {}
    if not reply_from.get("is_bot"):
        return False
    bot_id = _bot_id()
    if bot_id and reply_from.get("id") is not None:
        if str(reply_from.get("id")) != bot_id:
            return False
    else:
        bot_username = (settings.TELEGRAM_BOT_USERNAME or "").lstrip("@").lower()
        reply_username = (reply_from.get("username") or "").lstrip("@").lower()
        if not bot_username or reply_username != bot_username:
            return False
    first_line = (reply_to.get("text") or "").split("\n", 1)[0]
    m = TASK_REF_RE.search(first_line)
    if not m:
        return False
    task = tn.task_by_number(session, m.group(1))
    if task is None:
        return False
    chat_id = (message.get("chat") or {}).get("id")
    actor, refusal = _actor(session, (message.get("from") or {}).get("id"), task.id)
    if actor is None:
        if not _is_group(message.get("chat") or {}):
            _say(chat_id, refusal or NOT_TEAM_TEXT)
            return True
        return False

    comment = AdminTaskComment(task_id=task.id, text=text[:4000],
                               author_id=str(actor.id), author_name=actor.name or actor.email or "")
    session.add(comment)
    session.commit()
    outs = tn.safe_plan(tn.plan_comment, session, task, text, actor)
    if not _react(chat_id, message.get("message_id")):
        _say(chat_id, f"Добавил комментарий к задаче {tn.ref(task)}.", reply_to=message.get("message_id"))
    tn.deliver(outs)
    return True
