"""Надзор за действиями «сверх прав администратора» (07.12.2026).

Владелец, повышая Валентину до старшего администратора: «повышаем, но с записью в
истории по клиентам и уведомлением меня — всё, что выше сценария администратора».

Как устроено:
  * в каждом месте кода, куда обычного администратора не пускают, а старшего
    пускают, стоит одна строка — mark(кто, «что сделал», client=клиент). Она
    ничего не пишет в базу и не может помешать действию: только запоминает
    отметку на время запроса;
  * когда запрос закончился успехом, http_middleware отдельным соединением с
    базой пишет запись в историю клиента (TimelineEvent «above_admin», клиент её
    не видит — см. api/v1/timeline.py) и строку в очередь OwnerAlert; запрос
    упал или был отклонён — отметки просто выбрасываются;
  * очередь сразу уходит владельцу в Telegram (его личный чат с ботом); не
    ушло — досылает расписание (каждые 10 минут, сутки);
  * владельца не отмечаем: его действия — не «сверх прав».

Свой сеанс базы — нарочно: ручки броней после своего коммита правят объекты «для
ответа» (статус completed), и чужой коммит в их сеансе записал бы это в базу.
"""
from __future__ import annotations

import logging
import threading
from contextvars import ContextVar, Token
from datetime import datetime, timedelta
from html import escape
from typing import Optional
from urllib.parse import quote
from uuid import UUID

from sqlmodel import Session, select

from app.core.config import settings
from app.models.owner_alert import OwnerAlert
from app.models.timeline import TimelineEvent
from app.models.user import User

logger = logging.getLogger(__name__)

EVENT_TYPE = "above_admin"
ROLE_LABEL = {"senior_admin": "старший администратор", "admin": "администратор"}
RETRY_HOURS = 24          # сколько досылаем неушедшее сообщение
FALLBACK_AFTER_MIN = 60   # чат владельца не принимает дольше — пишем владельцам в личку
BATCH = 30                # сообщений владельцу за один раз
MAX_MARKS = 12            # отметок на один запрос
TEXT_LIMIT = 600
MESSAGE_LIMIT = 3500      # знаков в одном сообщении (у Telegram предел 4096)
UNSURE_NOTE = " ⚠️ Сервер ответил ошибкой — проверьте, выполнилось ли действие."
TBILISI = timedelta(hours=4)
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")

_bucket: ContextVar[Optional[dict]] = ContextVar("unbox_senior_watch", default=None)
_deliver_lock = threading.Lock()


def enabled() -> bool:
    return bool(getattr(settings, "OWNER_ALERTS_ENABLED", True))


# ── Отметки на время запроса ─────────────────────────────────────────────────

def begin() -> tuple[dict, Token]:
    bucket: dict = {"marks": []}
    return bucket, _bucket.set(bucket)


def end(token: Token) -> None:
    try:
        _bucket.reset(token)
    except Exception:       # другой контекст (поток) — корзина всё равно больше не нужна
        pass


def _clip(text: str) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= TEXT_LIMIT else text[:TEXT_LIMIT].rstrip() + "…"


def num(value) -> str:
    """Сумма или количество для текста отметки: до копеек, без «1.25e+06» и без
    потери копеек у больших сумм. Никогда не бросает."""
    try:
        out = f"{float(value or 0):.2f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return str(value)
    return "0" if out in ("", "-0") else out


def mark(actor, text: str, *, client=None, client_ref=None, link=None) -> None:
    """Сейчас использовано право, которого у обычного администратора нет.

    actor — кто действует (User); client — клиент, которого это касается (User),
    если он есть; client_ref — его id или почта, когда самого клиента под рукой
    нет (найдём при записи); link — почта для ссылки на карточку, если она в этом
    же запросе меняется. Никогда не бросает исключений и не трогает базу."""
    try:
        role = getattr(actor, "role", None)
        if actor is None or role in (None, "owner"):
            return
        bucket = _bucket.get()
        if bucket is None:      # не запрос сайта (скрипт, расписание) — отмечать некому
            return
        cid = getattr(client, "id", None) if client is not None else None
        text = _clip(text)
        seen = bucket["marks"]
        if len(seen) >= MAX_MARKS or any(m["text"] == text and m["actor_id"] == str(actor.id) for m in seen):
            return          # серия из 50 броней — не 50 сообщений владельцу
        bucket["marks"].append({
            "actor_id": str(actor.id),
            "actor_name": _clip(actor.name or actor.email or "сотрудник")[:80],
            "actor_role": role,
            "text": text,
            "client_id": str(cid) if cid else None,
            "client_name": _clip(getattr(client, "name", None) or getattr(client, "email", None) or "")[:80]
            if cid else None,
            "client_ref": (link or getattr(client, "email", None)) if cid else None,
            "lookup": str(client_ref) if (client_ref and not cid) else None,
        })
    except Exception:
        logger.exception("[senior_watch] не удалось отметить действие")


def client_of(session: Session, ref) -> Optional[User]:
    """Клиент по id или почте — для отметки. Не нашёлся — None (отметка всё равно уйдёт)."""
    if not ref:
        return None
    try:
        user = session.get(User, ref if isinstance(ref, UUID) else UUID(str(ref)))
        if user is not None:
            return user
    except (ValueError, TypeError, AttributeError):
        pass
    try:
        return session.exec(select(User).where(User.email == str(ref))).first()
    except Exception:
        return None


# ── Запись после успешного запроса ───────────────────────────────────────────

def flush(marks: list[dict], session: Optional[Session] = None, unsure: bool = False) -> int:
    """Записать отметки: история клиента + очередь сообщений владельцу.

    unsure — запрос закончился ошибкой сервера: действие могло успеть выполниться,
    поэтому запись не выбрасываем, а помечаем «проверьте»."""
    if not marks:
        return 0
    if unsure:
        marks = [{**m, "text": m["text"] + UNSURE_NOTE} for m in marks]
    own = session is None
    if own:
        from app.db.session import engine
        session = Session(engine)
    try:
        for m in marks:
            if m.get("lookup") and not m["client_id"]:
                found = client_of(session, m["lookup"])
                if found is not None:
                    m.update(client_id=str(found.id), client_name=_clip(found.name or found.email or "")[:80],
                             client_ref=found.email)
            who = f"{m['actor_name']} ({ROLE_LABEL.get(m['actor_role'], m['actor_role'])})"
            session.add(TimelineEvent(
                actor_id=UUID(m["actor_id"]),
                actor_req_role=m["actor_role"],
                target_id=m["client_id"],
                target_type="user" if m["client_id"] else "system",
                event_type=EVENT_TYPE,
                description=f"Сверх прав администратора — {who}: {m['text']}",
                metadata_dump={"above_admin": True, "actor_name": m["actor_name"]},
                timestamp=datetime.now(),
            ))
            session.add(OwnerAlert(
                actor_id=m["actor_id"], actor_name=m["actor_name"], actor_role=m["actor_role"],
                text=m["text"], client_id=m["client_id"], client_name=m["client_name"],
                client_ref=m["client_ref"],
            ))
        session.commit()
        return len(marks)
    finally:
        if own:
            session.close()


def flush_safe(marks: list[dict], unsure: bool = False) -> None:
    try:
        flush(marks, unsure=unsure)
    except Exception:
        # Действие уже выполнено — терять его молча нельзя: в журнал и владельцу напрямую.
        logger.exception("[senior_watch] отметки НЕ записаны: %r", marks)
        _send_unsaved(marks, unsure)
        return
    threading.Thread(target=deliver_safe, daemon=True).start()


def _send_unsaved(marks: list[dict], unsure: bool) -> None:
    """База не приняла запись (история клиента пуста) — сообщение владельцу уходит
    сразу, без очереди: иначе о действии не узнал бы никто."""
    try:
        chat = (getattr(settings, "TELEGRAM_OWNER_CHAT_ID", None) or "").strip()
        if not (enabled() and chat):
            return
        rows = [OwnerAlert(actor_id=m["actor_id"], actor_name=m["actor_name"], actor_role=m["actor_role"],
                           text=m["text"] + (UNSURE_NOTE if unsure else ""), client_id=m["client_id"],
                           client_name=m["client_name"], client_ref=m["client_ref"]) for m in marks]
        from app.services.telegram import telegram_service
        for part in _portions(rows):
            telegram_service._send_message(
                chat_id=chat, parse_mode="HTML",
                text=compose(part) + "\n\n⚠️ В историю клиента это не записалось — сбой базы.")
    except Exception:
        logger.exception("[senior_watch] и напрямую владельцу отправить не удалось")


# ── Сообщение владельцу ──────────────────────────────────────────────────────

def owner_chats(session: Session) -> list[str]:
    """Куда писать владельцу: его чат из настроек, иначе личка владельцев с
    подключённым Telegram. В общую ленту бота такие сообщения не идут."""
    raw = (getattr(settings, "TELEGRAM_OWNER_CHAT_ID", None) or "").strip()
    if raw:
        return [raw]
    return _personal_owner_chats(session)


def _personal_owner_chats(session: Session) -> list[str]:
    owners = session.exec(select(User).where(User.role == "owner", User.archived_at.is_(None))).all()
    return sorted({str(u.telegram_id).strip() for u in owners
                   if u.telegram_id and str(u.telegram_id).strip().lstrip("-").isdigit()})


def waiting(session: Session) -> int:
    """Сколько сообщений владельцу не ушло дольше часа — видно в журнале расписания."""
    from sqlalchemy import func
    now = datetime.utcnow()
    return int(session.exec(
        select(func.count()).select_from(OwnerAlert).where(
            OwnerAlert.sent_at.is_(None),
            OwnerAlert.created_at < now - timedelta(minutes=FALLBACK_AFTER_MIN),
            OwnerAlert.created_at >= now - timedelta(days=7))
    ).one() or 0)


def compose(rows: list[OwnerAlert]) -> str:
    lines = ["🔐 <b>Сверх прав администратора</b>"]
    last_actor = None
    for r in rows:
        if r.actor_id != last_actor:
            last_actor = r.actor_id
            lines.append(f"\n<b>{escape(r.actor_name)}</b> · {escape(ROLE_LABEL.get(r.actor_role, r.actor_role))}")
        when = (r.created_at + TBILISI).strftime("%d.%m %H:%M")
        item = f"• {when} — {escape(r.text)}"
        if r.client_id:
            name = escape(r.client_name or "клиент")
            if r.client_ref:
                link = f"{settings.SITE_URL.rstrip('/')}/admin/users/{quote(r.client_ref, safe='@')}"
                item += f'\n   клиент: <a href="{link}">{name}</a>'
            else:
                item += f"\n   клиент: {name}"
        lines.append(item)
    return "\n".join(lines)


def _portions(rows: list[OwnerAlert]) -> list[list[OwnerAlert]]:
    """Разложить строки по сообщениям так, чтобы каждое влезло в Telegram."""
    out, cur = [], []
    for r in rows:
        if cur and len(compose(cur + [r])) > MESSAGE_LIMIT:
            out.append(cur)
            cur = []
        cur.append(r)
    if cur:
        out.append(cur)
    return out


def deliver_pending(session: Session, wait: float = 0.0) -> int:
    """Отправить владельцу всё неотправленное (не старше суток). Отмечаем после
    успешной отправки: лучше редкий повтор, чем потерянное сообщение.

    wait — сколько секунд ждать, если прямо сейчас отправляет соседний поток."""
    if not enabled():
        return 0
    if not (_deliver_lock.acquire(timeout=wait) if wait > 0 else _deliver_lock.acquire(blocking=False)):
        return 0            # отправляет соседний поток; что он не забрал — дошлёт расписание
    try:
        since = datetime.utcnow() - timedelta(hours=RETRY_HOURS)
        rows = session.exec(
            select(OwnerAlert).where(OwnerAlert.sent_at.is_(None), OwnerAlert.created_at >= since)
            .order_by(OwnerAlert.created_at).limit(BATCH)
        ).all()
        if not rows:
            return 0
        chats = owner_chats(session)
        if not chats:
            logger.warning("[senior_watch] владельцу некуда писать — %d сообщений ждут", len(rows))
            return 0
        rows = sorted(rows, key=lambda r: (r.actor_name, r.created_at))
        from app.services.telegram import telegram_service
        done = 0
        for part in _portions(rows):
            text = compose(part)
            sent = False
            for chat in chats:
                try:
                    sent = bool(telegram_service._send_message(chat_id=str(chat), text=text, parse_mode="HTML")) or sent
                except Exception:
                    logger.exception("[senior_watch] сообщение владельцу не ушло")
            if not sent and part[0].created_at < datetime.utcnow() - timedelta(minutes=FALLBACK_AFTER_MIN):
                # Чат владельца не принимает уже больше часа — пишем владельцам в личку.
                for chat in _personal_owner_chats(session):
                    if chat in chats:
                        continue
                    try:
                        sent = bool(telegram_service._send_message(chat_id=chat, text=text, parse_mode="HTML")) or sent
                    except Exception:
                        logger.exception("[senior_watch] и в личку владельцу не ушло")
            if not sent:
                logger.warning("[senior_watch] сообщение владельцу не ушло — %d ждут", len(rows) - done)
                break           # остальное дошлёт расписание
            now = datetime.utcnow()
            for r in part:
                r.sent_at = now
                session.add(r)
            session.commit()
            done += len(part)
        return done
    finally:
        _deliver_lock.release()


def deliver_safe() -> None:
    try:
        from app.db.session import engine
        with Session(engine) as session:
            deliver_pending(session, wait=20.0)
    except Exception:
        logger.exception("[senior_watch] отправка владельцу не удалась — дошлёт расписание")


# ── Подключение к серверу ────────────────────────────────────────────────────

async def http_middleware(request, call_next):
    """На каждый изменяющий запрос — корзина отметок. Успех — записываем. Отказ
    (4xx) — действия не было, выбрасываем. Ошибка сервера — действие могло успеть
    выполниться до сбоя, поэтому записываем с пометкой «проверьте». Чтения не
    трогаем вовсе."""
    if request.method in SAFE_METHODS:
        return await call_next(request)
    bucket, token = begin()
    try:
        response = await call_next(request)
    except BaseException:
        # Сбой или обрыв соединения (человек нажал «Сохранить» и закрыл вкладку):
        # действие могло успеть выполниться. Ждать здесь нельзя — оборванный запрос
        # ждать не умеет, — поэтому записываем отдельным потоком.
        end(token)
        if bucket["marks"]:
            threading.Thread(target=_once(list(bucket["marks"]), True), daemon=True).start()
        raise
    end(token)
    if bucket["marks"] and not 400 <= response.status_code < 500:
        job = _once(list(bucket["marks"]), response.status_code >= 500)
        try:
            from starlette.concurrency import run_in_threadpool
            await run_in_threadpool(job)
        except BaseException:
            threading.Thread(target=job, daemon=True).start()   # оборвали на ожидании — дописываем сами
            raise
    return response


def _once(marks: list[dict], unsure: bool):
    """Запись отметок, которая выполнится ровно один раз, сколько бы её ни звали."""
    lock, state = threading.Lock(), {"ran": False}

    def job() -> None:
        with lock:
            if state["ran"]:
                return
            state["ran"] = True
        flush_safe(marks, unsure)

    return job
