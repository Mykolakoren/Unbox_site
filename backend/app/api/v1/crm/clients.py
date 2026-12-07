"""CRM Clients — CRUD for specialist's therapy clients."""
from typing import List, Optional
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlmodel import Session, select, func
from app.api import deps
from app.models.user import User
from app.models.therapist_client import (
    TherapistClient, TherapistClientCreate, TherapistClientRead, TherapistClientUpdate,
)
from app.models.therapy_session import TherapySession
from app.models.therapist_payment import TherapistPayment
from app.models.therapist_note import TherapistNote
from app.services import session_balance as sb
from app.api.v1.crm import BILLABLE_STATUSES, profile_base_price

router = APIRouter()


class MergeClientsRequest(BaseModel):
    target_id: str
    source_ids: List[str]
    name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    telegram: Optional[str] = None


@router.post("/clients/merge")
def merge_clients(
    data: MergeClientsRequest,
    session: Session = Depends(deps.get_session),
    current_user: User = Depends(deps.require_specialist),
):
    """Merge source clients into target client. Reassign all sessions, payments, notes."""
    uid = str(current_user.id)

    # Validate target
    target = session.get(TherapistClient, data.target_id)
    if not target or target.specialist_id != uid:
        raise HTTPException(404, "Карточка, в которую склеиваете, не найдена")

    if not data.source_ids:
        raise HTTPException(400, "Выберите карточки для склейки")

    if data.target_id in data.source_ids:
        raise HTTPException(400, "Нельзя склеить карточку саму с собой")

    # Validate all source clients
    sources = []
    for sid in data.source_ids:
        src = session.get(TherapistClient, sid)
        if not src or src.specialist_id != uid:
            raise HTTPException(404, f"Source client {sid} not found")
        sources.append(src)

    # Update target fields if provided
    if data.name:
        target.name = data.name
    if data.phone is not None:
        target.phone = data.phone or None
    if data.email is not None:
        target.email = data.email or None
    if data.telegram is not None:
        target.telegram = data.telegram or None

    # Merge tags from all sources
    all_tags = set(target.tags or [])
    for src in sources:
        all_tags.update(src.tags or [])
    target.tags = list(all_tags) if all_tags else []

    # Preserve alias codes from merged clients for sync
    merged_codes = set(target.merged_alias_codes or [])
    if target.alias_code:
        merged_codes.add(target.alias_code)
    for src in sources:
        if src.alias_code:
            merged_codes.add(src.alias_code)
    target.merged_alias_codes = list(merged_codes)

    target.updated_at = datetime.now()
    session.add(target)

    # Reassign all related records from source clients to target
    reassigned = {"sessions": 0, "payments": 0, "notes": 0}
    for sid in data.source_ids:
        for s in session.exec(select(TherapySession).where(TherapySession.client_id == sid, TherapySession.specialist_id == uid)).all():
            s.client_id = data.target_id
            session.add(s)
            reassigned["sessions"] += 1

        for p in session.exec(select(TherapistPayment).where(TherapistPayment.client_id == sid, TherapistPayment.specialist_id == uid)).all():
            if p.amount and float(p.amount) > 0:
                p.client_id = data.target_id
                session.add(p)
                reassigned["payments"] += 1
            else:
                # Delete garbage 0-amount payments instead of merging them
                session.delete(p)

        for n in session.exec(select(TherapistNote).where(TherapistNote.client_id == sid, TherapistNote.specialist_id == uid)).all():
            n.client_id = data.target_id
            session.add(n)
            reassigned["notes"] += 1

    # Delete source clients
    for src in sources:
        session.delete(src)

    session.commit()
    session.refresh(target)

    return {
        "ok": True,
        "target_id": data.target_id,
        "merged_count": len(data.source_ids),
        "reassigned": reassigned,
    }


@router.get("/clients")
def list_clients(
    session: Session = Depends(deps.get_session),
    current_user: User = Depends(deps.require_specialist),
    active_only: bool = Query(False),
    with_stats: bool = Query(False),
    specialist_id: Optional[str] = Query(
        None,
        description="Admin-proxy only: scope to a specific specialist's CRM. "
                    "Admins use this when booking on behalf of a specialist; "
                    "non-admins always see only their own clients regardless of this param.",
    ),
):
    """List CRM clients — strictly per-specialist.

    Visibility:
      - specialists → only their own (specialist_id param ignored, privacy).
      - admins/owner/senior_admin → their own by default. Can pass
        `specialist_id` to view a specific specialist's roster (used by the
        admin-proxy booking flow where admin attaches a session to a CRM
        client of the target specialist).

    There is **no global cross-specialist listing** — therapy notes are
    sensitive and admins must explicitly choose whose CRM they're acting on.
    """
    uid = str(current_user.id)

    # 2026-08-27, решение владельца: Psy-CRM изолирован ПОЛНОСТЬЮ — список
    # клиентов специалиста не видит никто, кроме него самого (ни admin, ни
    # senior_admin, ни owner). Прежний admin-proxy (`?specialist_id=`)
    # закрыт: явный 403, чтобы фронт-флоу не деградировал молча.
    # Следствие: админ, бронируя ОТ ИМЕНИ специалиста, больше не может
    # привязать бронь к его CRM-клиенту — привязку делает сам специалист.
    if specialist_id and specialist_id != uid:
        raise HTTPException(
            status_code=403,
            detail="Список клиентов Psy-CRM доступен только самому специалисту",
        )
    target_uid = uid

    stmt = select(TherapistClient).where(TherapistClient.specialist_id == target_uid)
    if active_only:
        stmt = stmt.where(TherapistClient.is_active == True)
    stmt = stmt.order_by(TherapistClient.name)
    clients = session.exec(stmt).all()

    if not with_stats:
        return clients

    # Enrich with stats: sessionCount, totalPaid, unpaidSum.
    # Stats key off `target_uid` so admin-proxy views read the right specialist's
    # session/payment rows (using current_user.id would zero out everything).
    #
    # Two queries for the whole list, not two per client: this loop used to fire
    # a sessions SELECT and a payments SELECT for every single client, so a
    # specialist with 100 clients paid 201 round-trips to open the main CRM
    # screen. Fetch both sets in one go and group them in memory.
    from app.models.therapist_payment import TherapistPayment as _TP
    from collections import defaultdict

    client_ids = [str(c.id) for c in clients]
    sessions_by_client: dict[str, list] = defaultdict(list)
    paid_by_client: dict[str, float] = defaultdict(float)
    # Долг = цена минус внесённое (services/session_balance), в валюте клиента.
    from app.api.v1.settings import get_exchange_rates
    rates = get_exchange_rates(session)
    pays_by_session = sb.load_payments_by_session(session, target_uid)

    if client_ids:
        for s in session.exec(
            select(TherapySession).where(
                TherapySession.specialist_id == target_uid,
                TherapySession.client_id.in_(client_ids),
                TherapySession.status.notin_(["CANCELLED_CLIENT", "CANCELLED_THERAPIST"]),
            )
        ).all():
            sessions_by_client[s.client_id].append(s)

        for p in session.exec(
            select(_TP).where(
                _TP.specialist_id == target_uid,
                _TP.client_id.in_(client_ids),
            )
        ).all():
            paid_by_client[p.client_id] += float(p.amount or 0)

    result = []
    now_utc = datetime.utcnow()
    for c in clients:
        c_dict = TherapistClientRead.model_validate(c).model_dump()
        sessions_all = sessions_by_client.get(str(c.id), [])

        c_dict["sessionCount"] = len(sessions_all)
        # Цена каждой сессии — в валюте САМОЙ сессии; в сумму по клиенту идёт в валюте клиента.
        c_dict["totalCost"] = sum(sb.price_in(s, c, rates, c.currency) for s in sessions_all)

        # Last session date
        if sessions_all:
            last_date = max(s.date for s in sessions_all)
            c_dict["lastSessionDate"] = last_date.isoformat() if last_date else None
        else:
            c_dict["lastSessionDate"] = None

        # Волна 3, шаг 0: «Была» и «Следующая» для списка клиентов и
        # «Без следующей встречи». lastSessionDate выше — максимум по ВСЕМ
        # сессиям (в т.ч. будущим), его смысл не трогаем. Здесь — раздельно:
        # последняя прошедшая и ближайшая будущая. Те же уже загруженные
        # сессии (свой специалист, без отменённых), без новых запросов.
        # Даты в базе — UTC-naive, поэтому сравниваем с utcnow().
        past_dates = [s.date for s in sessions_all if s.date and s.date < now_utc]
        future_dates = [s.date for s in sessions_all if s.date and s.date >= now_utc]
        c_dict["lastPastSessionDate"] = max(past_dates).isoformat() if past_dates else None
        c_dict["nextSessionDate"] = min(future_dates).isoformat() if future_dates else None

        # Unpaid sum — only COMPLETED (и NO_SHOW «неявка, оплачивается») count as debt
        unpaid = [s for s in sessions_all if not s.is_paid and s.status in BILLABLE_STATUSES]
        c_dict["unpaidSum"] = round(sum(
            sb.remaining_in(s, c, pays_by_session.get(s.id, ()), rates, c.currency) for s in unpaid
        ), 2)

        # LTV = sum of REAL payments the client made. Earlier we computed
        # this from is_paid+COMPLETED sessions × price; that double-counts
        # whenever a session was force-marked paid by import/sync without
        # an actual payment row (Petrov: 54 sessions × 5000 RUB = 270 000
        # while only 7 real payments totalling 35 000 ever landed).
        # Real payments are the source of truth — that's the actual money.
        c_dict["totalPaid"] = round(paid_by_client.get(str(c.id), 0.0), 2)

        result.append(c_dict)

    return result


@router.get("/clients/{client_id}", response_model=TherapistClientRead)
def get_client(
    client_id: str,
    session: Session = Depends(deps.get_session),
    current_user: User = Depends(deps.require_specialist),
):
    client = session.get(TherapistClient, client_id)
    if not client or client.specialist_id != str(current_user.id):
        raise HTTPException(404, "Клиент не найден — возможно, его удалили или склеили с другим")
    return client


@router.get("/clients/{client_id}/balance")
def get_client_balance(
    client_id: str,
    session: Session = Depends(deps.get_session),
    current_user: User = Depends(deps.require_specialist),
):
    """Calculate client's financial balance: debt, prepayment, totals — grouped by currency."""
    client = session.get(TherapistClient, client_id)
    if not client or client.specialist_id != str(current_user.id):
        raise HTTPException(404, "Клиент не найден — возможно, его удалили или склеили с другим")

    uid = str(current_user.id)
    base = client.base_price or 0
    default_cur = client.currency or "GEL"

    from app.api.v1.settings import get_exchange_rates
    rates = get_exchange_rates(session)
    pays_by_session = sb.load_payments_by_session(session, uid)

    def _group_by_currency(sessions_list):
        # Долг по сессии = цена минус внесённое, в валюте самой сессии.
        totals = {}
        for s in sessions_list:
            m = sb.session_money(s, client, pays_by_session.get(s.id, ()), rates)
            totals[m.currency] = round(totals.get(m.currency, 0) + m.remaining, 2)
        return totals

    # Unpaid COMPLETED/NO_SHOW sessions only (future PLANNED sessions are not debt)
    unpaid_sessions = session.exec(
        select(TherapySession).where(
            TherapySession.specialist_id == uid,
            TherapySession.client_id == client_id,
            TherapySession.is_paid == False,
            TherapySession.status.in_(BILLABLE_STATUSES),
        )
    ).all()

    debt_by_currency = _group_by_currency(unpaid_sessions)
    debt = sum(debt_by_currency.values())

    # LTV = sum of REAL payments. Same reasoning as in list_clients above:
    # is_paid+COMPLETED sessions overcount when an import flagged sessions
    # paid without creating payment rows. Use TherapistPayment as the
    # source of truth so LTV reflects actual money.
    from app.models.therapist_payment import TherapistPayment as _TP
    client_payments = session.exec(
        select(_TP).where(
            _TP.specialist_id == uid,
            _TP.client_id == str(client_id),
        )
    ).all()
    paid_by_currency: dict = {}
    for p in client_payments:
        cur = (p.currency or default_cur).upper()
        paid_by_currency[cur] = round(paid_by_currency.get(cur, 0) + float(p.amount or 0), 2)
    total_paid = sum(paid_by_currency.values())

    # Total expected (all non-cancelled sessions)
    all_sessions = session.exec(
        select(TherapySession).where(
            TherapySession.specialist_id == uid,
            TherapySession.client_id == client_id,
            TherapySession.status.notin_(["CANCELLED_CLIENT", "CANCELLED_THERAPIST"]),
        )
    ).all()
    total_expected = sum((s.price if s.price is not None else base) for s in all_sessions)

    return {
        "total_paid": round(total_paid, 2),
        "paid_by_currency": paid_by_currency,
        "total_expected": round(total_expected, 2),
        "debt": round(debt, 2),
        "debt_by_currency": debt_by_currency,
        "prepayment": round(max(0, total_paid - total_expected), 2),
        "unpaid_sessions_count": len(unpaid_sessions),
    }


@router.post("/clients", response_model=TherapistClientRead)
def create_client(
    data: TherapistClientCreate,
    session: Session = Depends(deps.get_session),
    current_user: User = Depends(deps.require_specialist),
):
    payload = data.model_dump()
    # 09.11 (решение владельца 2): ставку не указали — берём «Базовую цену
    # сессии» из анкеты специалиста. Раньше выходил 0, и «Отметить оплату»
    # ставила «оплачено» без денег. Явно введённый 0 уважаем. Цена в анкете —
    # в лари, поэтому подставляем только клиенту в лари.
    if "base_price" not in data.model_fields_set and (payload.get("currency") or "GEL").upper() == "GEL":
        payload["base_price"] = profile_base_price(session, current_user.id)
    client = TherapistClient(
        **payload,
        specialist_id=str(current_user.id),
    )
    session.add(client)
    session.commit()
    session.refresh(client)
    return client


@router.patch("/clients/{client_id}", response_model=TherapistClientRead)
def update_client(
    client_id: str,
    data: TherapistClientUpdate,
    apply_price_to: Optional[str] = Query(None),  # "all_unpaid" | "future_only"
    session: Session = Depends(deps.get_session),
    current_user: User = Depends(deps.require_specialist),
):
    client = session.get(TherapistClient, client_id)
    if not client or client.specialist_id != str(current_user.id):
        raise HTTPException(404, "Клиент не найден — возможно, его удалили или склеили с другим")

    update_data = data.model_dump(exclude_unset=True)
    new_price = update_data.get("base_price")
    new_currency = update_data.get("currency")
    new_account = update_data.get("default_account")

    # ── Заморозка истории (09.09, кейс «Роман и Анжелика») ────────────────
    # Смена ставки/валюты/счёта у клиента действует ТОЛЬКО ВПЕРЁД. Прошлые
    # сессии без проставленных значений отображались бы в НОВОЙ валюте
    # (показ идёт как «session.currency ?? client.currency») — 75 USDT
    # задним числом превращались в «75 UAH». Поэтому до применения правки
    # штампуем в прошлые сессии СТАРЫЕ значения клиента.
    _old_price, _old_currency, _old_account = client.base_price, client.currency, client.default_account
    _freeze_fields = {
        k for k, old, new in (
            ("price", _old_price, new_price),
            ("currency", _old_currency, new_currency),
            ("account", _old_account, new_account),
        ) if new is not None and new != old and old
    }
    if _freeze_fields:
        _uid = str(current_user.id)
        _past = session.exec(
            select(TherapySession).where(
                TherapySession.specialist_id == _uid,
                TherapySession.client_id == client_id,
                TherapySession.date < datetime.utcnow(),
            )
        ).all()
        for _ts in _past:
            if "price" in _freeze_fields and _ts.price is None:
                _ts.price = _old_price
            if "currency" in _freeze_fields and not _ts.currency:
                _ts.currency = _old_currency
            # Счёт замораживаем только у оплаченных: у них он нужен для истории.
            # У неоплаченной сессии счёт — это «куда примем оплату»: если заморозить
            # старый, то после смены счёта по умолчанию (Cash → TBC) оплата прошлой
            # сессии всё равно уходила на Cash (01.10, кейс «Андрей и Надежда»).
            if "account" in _freeze_fields and not _ts.account and _ts.is_paid:
                _ts.account = _old_account
            session.add(_ts)

    for key, value in update_data.items():
        setattr(client, key, value)
    client.updated_at = datetime.now()

    # Apply new price/currency/account to existing unpaid sessions
    if apply_price_to in ("all_unpaid", "future_only"):
        uid = str(current_user.id)
        q = select(TherapySession).where(
            TherapySession.specialist_id == uid,
            TherapySession.client_id == client_id,
            TherapySession.is_paid == False,
        )
        if apply_price_to == "future_only":
            q = q.where(TherapySession.status == "PLANNED")
        unpaid = session.exec(q).all()
        for ts in unpaid:
            if new_price is not None:
                ts.price = new_price
            if new_currency is not None:
                ts.currency = new_currency
            if new_account is not None:
                ts.account = new_account
            ts.updated_at = datetime.now()
            session.add(ts)

    session.add(client)
    session.commit()
    session.refresh(client)
    return client


@router.delete("/clients/{client_id}")
def delete_client(
    client_id: str,
    permanent: bool = Query(False),
    session: Session = Depends(deps.get_session),
    current_user: User = Depends(deps.require_specialist),
):
    client = session.get(TherapistClient, client_id)
    if not client or client.specialist_id != str(current_user.id):
        raise HTTPException(404, "Клиент не найден — возможно, его удалили или склеили с другим")

    if permanent:
        if current_user.role not in ("owner", "senior_admin"):
            raise HTTPException(403, "Удалить карточку навсегда может только владелец или старший администратор")
        from app.services import senior_watch
        senior_watch.mark(current_user, "в своём кабинете специалиста удалил(а) карточку клиента навсегда "
                          "(вместе с сессиями, оплатами и заметками)")

        for model in (TherapySession, TherapistPayment, TherapistNote):
            rows = session.exec(select(model).where(model.client_id == client_id)).all()
            for r in rows:
                session.delete(r)

        session.delete(client)
        session.commit()
        return {"ok": True, "permanent": True}

    client.is_active = False
    client.updated_at = datetime.now()
    session.add(client)
    session.commit()
    return {"ok": True}
