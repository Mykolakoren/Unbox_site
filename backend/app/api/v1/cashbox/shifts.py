"""Cashbox — shift reports + analytics."""
import logging
from typing import List, Optional
from datetime import datetime, timedelta
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlmodel import Session, select, func, col, desc
from app.db.session import get_session
from app.models.user import User
from app.models.expense_category import ExpenseCategory
from app.models.cashbox_transaction import CashboxTransaction
from app.models.shift_report import ShiftReport, ShiftReportCreate, ShiftReportRead
from app.models.shift_open_log import ShiftOpenLog, ShiftOpenLogCreate, ShiftOpenLogRead
from app.api.v1.cashbox import require_cashbox, require_reports, cash_hidden_for
from app.services.one_cashbox import is_one_cashbox_transfer

logger = logging.getLogger(__name__)

router = APIRouter()

# Категория авто-проводок, которыми выравнивается касса при закрытии смены.
RECON_CAT = "cash_reconciliation"


def _lifetime_cash(session: Session, branch: Optional[str]) -> float:
    """Наличные «за всё время» — ровно то число, что показано в Финансах.

    Это и есть эталон для сверки смены. Раньше `expected` считался как
    «остаток прошлой смены + движение за окно», и любая проводка, попавшая
    мимо окна (задним числом, или заведённая без филиала), навсегда
    расходила показанный итог с физическим пересчётом — расхождение
    всплывало снова на каждом следующем закрытии.

    Считая от лайфтайм-суммы, выравнивание самолечащееся: после записи
    корректировки итог кассы РАВЕН пересчитанным деньгам, всегда.
    Recon-проводки здесь НЕ исключаются — они часть этого итога.
    """
    inc_q = (
        select(func.coalesce(func.sum(CashboxTransaction.amount), 0))
        .where(CashboxTransaction.type == "income")
        .where(CashboxTransaction.payment_method == "cash")
    )
    exp_q = (
        select(func.coalesce(func.sum(CashboxTransaction.amount), 0))
        .where(CashboxTransaction.type == "expense")
        .where(CashboxTransaction.payment_method == "cash")
    )
    if branch:
        inc_q = inc_q.where(CashboxTransaction.branch == branch)
        exp_q = exp_q.where(CashboxTransaction.branch == branch)
    return round(float(session.exec(inc_q).one()) - float(session.exec(exp_q).one()), 2)


def _lock_shift_close(session: Session, branch: Optional[str]) -> None:
    """Очередь закрытий смены одного филиала (pg advisory lock) — по образцу
    _lock_client_for_payment в transactions.py.

    Двойное нажатие «Закрыть смену» (или два устройства сразу) без неё: оба
    запроса до commit видят одно и то же «ожидалось» и оба пишут корректировку —
    расхождение вычитается из кассы дважды. С замком второй запрос ждёт, пока
    первый запишет отчёт и корректировку (одним commit), и видит уже закрытую
    смену: расхождение 0, второй корректировки нет. Замок транзакционный —
    снимается сам на commit/rollback. В SQLite (тесты, dev) параллельных
    писателей нет — замок не нужен.
    """
    if session.get_bind().dialect.name != "postgresql":
        return
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError
    # Ждём очередь не дольше 5 с, как приход по клиенту: зависший держатель
    # замка не должен вешать запрос и занимать соединение пула.
    session.execute(text("SET LOCAL lock_timeout = '5s'"))
    try:
        session.execute(
            text("SELECT pg_advisory_xact_lock(7102, hashtext(:k))"),
            {"k": f"shift-close:{branch or '*'}"},
        )
    except OperationalError as e:
        # 55P03 = lock_not_available (вышло время ожидания замка).
        if getattr(getattr(e, "orig", None), "pgcode", None) != "55P03":
            raise
        session.rollback()
        raise HTTPException(
            409,
            "Смену этого филиала сейчас уже закрывают. Обновите страницу через минуту — "
            "если смена закрыта, повторять не нужно.",
        )
    session.execute(text("SET LOCAL lock_timeout TO DEFAULT"))


@router.post("/shifts/open", response_model=ShiftOpenLogRead)
def open_shift(
    payload: ShiftOpenLogCreate,
    session: Session = Depends(get_session),
    current_user: User = Depends(require_cashbox),
):
    """Mark the start of a shift for this admin (Excel #61, Иры).

    Doesn't change cash math — the close in `end_shift` still windows from the
    previous close. This is purely an audit + UX marker so admins have a clear
    "I started" action and we can later show "open since 09:12 by Ира".
    """
    log = ShiftOpenLog(
        branch=payload.branch,
        starting_balance=payload.starting_balance,
        notes=payload.notes,
        admin_id=str(current_user.id),
        admin_name=current_user.name or "",
    )
    session.add(log)
    session.commit()
    session.refresh(log)
    return log


@router.get("/shifts/preview")
def preview_close_shift(
    branch: Optional[str] = Query(None),
    session: Session = Depends(get_session),
    current_user: User = Depends(require_reports),
):
    """Preview the shift-close math WITHOUT writing a ShiftReport (Excel #13).

    Admins reported phantom discrepancies even when totals looked right.
    This endpoint returns the exact same breakdown `end_shift` would use
    (starting_balance, cash_in, cash_out, expected, plus the window
    [shift_start, now]) so the admin can see WHERE the disagreement is
    before submitting — and we can diff against the frontend balance
    (which counts globally). If preview.expected != cashboxStore.balance.cash
    for the same branch, there's a backdated tx somewhere.
    """
    now = datetime.now()

    last_query = select(ShiftReport).order_by(desc(ShiftReport.shift_end)).limit(1)
    if branch:
        last_query = last_query.where(ShiftReport.branch == branch)
    else:
        last_query = last_query.where(ShiftReport.branch.is_(None))  # type: ignore
    last_shift = session.exec(last_query).first()

    shift_start = last_shift.shift_end if last_shift else datetime.min
    starting_balance = float(last_shift.actual_balance) if last_shift else 0.0

    # cash_in/cash_out — справочное «движение за смену» (что админ увидит в
    # разбивке). Recon-проводки прошлого закрытия из окна исключаем: они уже
    # зашиты в starting_balance = actual прошлой смены, иначе тот же дельта
    # показывался бы фантомом на каждой следующей смене.
    cash_in_q = (
        select(func.coalesce(func.sum(CashboxTransaction.amount), 0))
        .where(CashboxTransaction.type == "income")
        .where(CashboxTransaction.payment_method == "cash")
        .where(CashboxTransaction.date >= shift_start)
        .where(CashboxTransaction.category_id != RECON_CAT)
    )
    cash_out_q = (
        select(func.coalesce(func.sum(CashboxTransaction.amount), 0))
        .where(CashboxTransaction.type == "expense")
        .where(CashboxTransaction.payment_method == "cash")
        .where(CashboxTransaction.date >= shift_start)
        .where(CashboxTransaction.category_id != RECON_CAT)
    )
    if branch:
        cash_in_q = cash_in_q.where(CashboxTransaction.branch == branch)
        cash_out_q = cash_out_q.where(CashboxTransaction.branch == branch)

    cash_in = float(session.exec(cash_in_q).one())
    cash_out = float(session.exec(cash_out_q).one())
    # Эталон — итог кассы за всё время, а не арифметика окна (см. _lifetime_cash).
    expected = _lifetime_cash(session, branch)
    window_expected = round(starting_balance + cash_in - cash_out, 2)

    # Count of transactions that make up this window — gives the admin a
    # "did I expect this many?" sanity check. Same recon exclusion.
    tx_count_q = (
        select(func.count(CashboxTransaction.id))  # type: ignore
        .where(CashboxTransaction.payment_method == "cash")
        .where(CashboxTransaction.date >= shift_start)
        .where(CashboxTransaction.category_id != RECON_CAT)
    )
    if branch:
        tx_count_q = tx_count_q.where(CashboxTransaction.branch == branch)
    tx_count = int(session.exec(tx_count_q).one())

    # Решение владельца 3 (09.11): роль admin до закрытия не видит ни «ожидалось»,
    # ни цифр, из которых его можно сложить (остаток прошлой смены + приход − расход).
    # Закрытие смены от этого не зависит: end_shift считает сам и возвращает
    # expected_balance / discrepancy в ответе — экран показывает их ПОСЛЕ отправки.
    if cash_hidden_for(current_user):
        return {
            "starting_balance": None,
            "cash_in": None,
            "cash_out": None,
            "expected": None,
            "window_expected": None,
            "off_window": None,
            "tx_count": tx_count,
            "shift_start": shift_start.isoformat() if shift_start != datetime.min else None,
            "now": now.isoformat(),
            "branch": branch,
            "prev_close_id": str(last_shift.id) if last_shift else None,
            "cash_hidden": True,
        }

    return {
        "starting_balance": round(starting_balance, 2),
        "cash_in": round(cash_in, 2),
        "cash_out": round(cash_out, 2),
        "expected": expected,
        # Диагностика: если window_expected != expected, значит какая-то
        # наличная проводка прошла мимо окна смены (задним числом или без
        # филиала). На сверку не влияет — expected берётся от итога кассы.
        "window_expected": window_expected,
        "off_window": round(expected - window_expected, 2),
        "tx_count": tx_count,
        "shift_start": shift_start.isoformat() if shift_start != datetime.min else None,
        "now": now.isoformat(),
        "branch": branch,
        "prev_close_id": str(last_shift.id) if last_shift else None,
    }


@router.get("/shifts/open/current", response_model=Optional[ShiftOpenLogRead])
def get_current_open_shift(
    branch: Optional[str] = Query(None),
    session: Session = Depends(get_session),
    current_user: User = Depends(require_reports),
):
    """Most recent open event since the last close.

    If `branch` is provided we scope to that branch. Otherwise we return the
    very last open event globally (used to show the "current shift" banner on
    the finance dashboard).

    Returns null if the most recent close happened after the most recent open
    (shift is fully closed) or if there's never been an open event.
    """
    open_q = select(ShiftOpenLog).order_by(desc(ShiftOpenLog.opened_at)).limit(1)
    close_q = select(ShiftReport).order_by(desc(ShiftReport.shift_end)).limit(1)
    if branch:
        open_q = open_q.where(ShiftOpenLog.branch == branch)
        close_q = close_q.where(ShiftReport.branch == branch)

    last_open = session.exec(open_q).first()
    if not last_open:
        return None

    last_close = session.exec(close_q).first()
    if last_close and last_close.shift_end >= last_open.opened_at:
        return None  # close is newer → shift is closed

    if cash_hidden_for(current_user):
        # 09.11: остаток на открытии — точка отсчёта «ожидалось»; роли admin не отдаём.
        data = ShiftOpenLogRead.model_validate(last_open, from_attributes=True)
        data.starting_balance = None
        return data
    return last_open


@router.get("/shifts/pending-close")
def pending_close_shifts(
    session: Session = Depends(get_session),
    current_user: User = Depends(require_reports),
):
    """Филиалы, где смена открыта и НЕ закрыта с прошлого дня (т.е. «вчера не
    закрыли»). Раньше баннер строился на «был ли close с датой ровно вчера»,
    но смену закрывают НАУТРО (shift_end = сегодня), из-за чего надпись «вчера
    не закрыта» висела даже после закрытия. Тут — честно: для каждого филиала
    берём последнее открытие и последнее закрытие (в т.ч. глобальное branch=NULL);
    смена «висит», если открытие новее закрытия И открыта ДО начала сегодняшнего
    дня (по Тбилиси, UTC+4). Открытая сегодня утром смена — это текущая работа,
    не «вчерашний хвост».
    """
    now = datetime.utcnow()
    tb_today = (now + timedelta(hours=4)).date()
    # начало сегодняшнего тбилисского дня в UTC (таймстемпы в БД — UTC-naive)
    today_start_utc = datetime(tb_today.year, tb_today.month, tb_today.day) - timedelta(hours=4)

    branches: set[str] = set()
    for b in session.exec(select(ShiftOpenLog.branch).distinct()).all():
        if b:
            branches.add(b)

    pending = []
    for br in branches:
        last_open = session.exec(
            select(ShiftOpenLog).where(ShiftOpenLog.branch == br)
            .order_by(desc(ShiftOpenLog.opened_at)).limit(1)
        ).first()
        if not last_open:
            continue
        # последнее закрытие: филиальное ИЛИ глобальное (branch IS NULL закрывает всё)
        last_close = session.exec(
            select(ShiftReport)
            .where((ShiftReport.branch == br) | (ShiftReport.branch.is_(None)))  # type: ignore
            .order_by(desc(ShiftReport.shift_end)).limit(1)
        ).first()
        is_open = last_close is None or last_close.shift_end < last_open.opened_at
        if is_open and last_open.opened_at < today_start_utc:
            pending.append({
                "branch": br,
                "opened_at": last_open.opened_at.isoformat(),
                "admin_name": last_open.admin_name,
            })

    return {"any_pending": len(pending) > 0, "pending": pending}


@router.get("/shifts", response_model=List[ShiftReportRead])
def list_shifts(
    session: Session = Depends(get_session),
    current_user: User = Depends(require_reports),
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
):
    stmt = (
        select(ShiftReport)
        .order_by(desc(ShiftReport.shift_end))
        .offset(skip)
        .limit(limit)
    )
    rows = session.exec(stmt).all()
    if cash_hidden_for(current_user):
        # 09.11: «фактически» прошлой смены = остаток на старте следующей; роли
        # admin отдаём только расхождение (для разбора), без самих сумм.
        out = []
        for r in rows:
            d = ShiftReportRead.model_validate(r, from_attributes=True)
            d.expected_balance = None
            d.actual_balance = None
            out.append(d)
        return out
    return rows


@router.post("/shifts", response_model=ShiftReportRead)
def end_shift(
    payload: ShiftReportCreate,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    current_user: User = Depends(require_cashbox),
):
    """End the shift (reconcile cash).

    Fixes Excel #13: previously branch-scoped close summed ALL history for
    that branch (→ huge discrepancy every time), and global close picked
    branch-scoped reports as its baseline (→ wrong starting_balance). Now
    branch closes isolate to their own history via shift_reports.branch,
    and global closes skip branch-scoped rows entirely.
    """
    # Сначала — очередь по филиалу (до чтения прошлой смены и «ожидалось»):
    # второй одновременный запрос считает уже после записи первого.
    _lock_shift_close(session, payload.branch)

    now = datetime.now()
    branch = payload.branch

    # Find the last SAME-SCOPE close as our starting point. Branch close →
    # previous close of that same branch. Global close → previous global close.
    last_query = select(ShiftReport).order_by(desc(ShiftReport.shift_end)).limit(1)
    if branch:
        last_query = last_query.where(ShiftReport.branch == branch)
    else:
        last_query = last_query.where(ShiftReport.branch.is_(None))  # type: ignore
    last_shift = session.exec(last_query).first()

    shift_start = last_shift.shift_end if last_shift else datetime.min
    starting_balance = float(last_shift.actual_balance) if last_shift else 0.0

    # Движение за смену — справочные цифры для отчёта. Recon прошлого
    # закрытия исключаем: он уже сидит в starting_balance.
    cash_in_q = (
        select(func.coalesce(func.sum(CashboxTransaction.amount), 0))
        .where(CashboxTransaction.type == "income")
        .where(CashboxTransaction.payment_method == "cash")
        .where(CashboxTransaction.date >= shift_start)
        .where(CashboxTransaction.category_id != RECON_CAT)
    )
    cash_out_q = (
        select(func.coalesce(func.sum(CashboxTransaction.amount), 0))
        .where(CashboxTransaction.type == "expense")
        .where(CashboxTransaction.payment_method == "cash")
        .where(CashboxTransaction.date >= shift_start)
        .where(CashboxTransaction.category_id != RECON_CAT)
    )
    if branch:
        cash_in_q = cash_in_q.where(CashboxTransaction.branch == branch)
        cash_out_q = cash_out_q.where(CashboxTransaction.branch == branch)

    cash_in = float(session.exec(cash_in_q).one())
    cash_out = float(session.exec(cash_out_q).one())

    # Сверяемся с итогом кассы за всё время (см. _lifetime_cash), а не с
    # арифметикой окна — иначе расхождение переживает закрытие и всплывает
    # снова. После recon-проводки ниже итог кассы == пересчитанным деньгам.
    expected = _lifetime_cash(session, branch)
    discrepancy = round(payload.actual_balance - expected, 2)

    # Keep legacy [Branch] prefix in notes for UI back-compat with older clients
    # that expect it; the canonical source now is the `branch` column.
    notes = payload.notes
    if branch and not (notes or "").startswith(f"[{branch}]"):
        prefix = f"[{branch}]"
        notes = f"{prefix} {notes}" if notes else prefix

    report = ShiftReport(
        expected_balance=expected,
        actual_balance=payload.actual_balance,
        discrepancy=discrepancy,
        notes=notes,
        branch=branch,
        shift_start=shift_start,
        shift_end=now,
        admin_id=str(current_user.id),
        admin_name=current_user.name or "",
    )
    # Отчёт и корректировка — одним commit: замок очереди держится до конца
    # записи обоих (раньше было два commit, и замок снялся бы после первого).
    session.add(report)

    # Reconciliation entry: when actual ≠ expected, write a balancing
    # CashboxTransaction so the lifetime cash sum (the headline number on
    # the finance dashboard and the next shift's expected baseline) stays
    # aligned with the till's physically-counted amount. Without this, the
    # ~half-thousand ₾ drift Unbox One accumulated keeps re-appearing as
    # phantom discrepancies on every subsequent close.
    #
    # discrepancy = actual − expected
    #   > 0 → admin had MORE cash than expected → write an income entry
    #   < 0 → admin had LESS cash than expected → write an expense entry
    if abs(discrepancy) >= 0.01:
        sign_type = "income" if discrepancy > 0 else "expense"
        amt = abs(round(discrepancy, 2))
        admin_label = current_user.name or "admin"
        recon = CashboxTransaction(
            type=sign_type,
            amount=amt,
            currency="GEL",
            payment_method="cash",
            category_id="cash_reconciliation",
            description=(
                f"Корректировка при закрытии смены ({admin_label}). "
                f"Ожидалось {expected:.2f} ₾, фактически {payload.actual_balance:.2f} ₾."
            ),
            branch=branch,
            date=now,
            admin_id=str(current_user.id),
            admin_name=current_user.name or "",
            shift_report_id=str(report.id),
        )
        session.add(recon)
    session.commit()
    session.refresh(report)

    # Владельцу — в Telegram, если |расхождение| больше порога (5 ₾, решение
    # 02.10): раньше корректировка выше писалась молча, и о недостаче в кассе
    # владелец не узнавал. Шлём ПОСЛЕ записи отчёта и корректировки, в фоне:
    # смена уже закрыта, сбой Telegram её не роняет (только лог), повторный
    # запрос второго сообщения не даёт (см. services/shift_alert.py).
    try:
        from app.services.shift_alert import notify_shift_discrepancy
        notify_shift_discrepancy(
            background_tasks,
            branch=branch,
            admin_name=current_user.name or "",
            expected=expected,
            actual=payload.actual_balance,
            discrepancy=discrepancy,
            notes=payload.notes,
        )
    except Exception:  # noqa: BLE001
        logger.exception("[shift-alert] не удалось поставить сообщение о расхождении кассы")

    return report


@router.get("/analytics")
def get_analytics(
    session: Session = Depends(get_session),
    current_user: User = Depends(require_reports),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
):
    now = datetime.now()
    try:
        dt_from = datetime.fromisoformat(date_from) if date_from else now - timedelta(days=30)
    except ValueError:
        dt_from = now - timedelta(days=30)
    try:
        dt_to = datetime.fromisoformat(date_to) if date_to else now
    except ValueError:
        dt_to = now

    # All transactions in range
    txs = session.exec(
        select(CashboxTransaction)
        .where(CashboxTransaction.date >= dt_from)
        .where(CashboxTransaction.date <= dt_to)
        .order_by(CashboxTransaction.date)
    ).all()

    # Daily aggregation
    daily: dict[str, dict] = {}
    cat_totals: dict[str, float] = {}
    total_income = 0.0
    total_expense = 0.0

    for tx in txs:
        if is_one_cashbox_transfer(tx):
            continue  # разовый перенос остатков в UNBOX 99 — не приход и не расход
        day_key = tx.date.strftime("%Y-%m-%d") if isinstance(tx.date, datetime) else str(tx.date)
        if day_key not in daily:
            daily[day_key] = {"date": day_key, "income": 0.0, "expense": 0.0}

        if tx.type == "income":
            daily[day_key]["income"] += tx.amount
            total_income += tx.amount
        else:
            daily[day_key]["expense"] += tx.amount
            total_expense += tx.amount
            cat_key = tx.category_id or "__uncategorized__"
            cat_totals[cat_key] = cat_totals.get(cat_key, 0.0) + tx.amount

    # Resolve category names
    cat_ids = [k for k in cat_totals if k != "__uncategorized__"]
    cat_names_map = {}
    if cat_ids:
        cats = session.exec(
            select(ExpenseCategory).where(col(ExpenseCategory.id).in_(cat_ids))
        ).all()
        cat_names_map = {c.id: c.name for c in cats}

    category_breakdown = []
    for cat_id, total in sorted(cat_totals.items(), key=lambda x: -x[1]):
        name = cat_names_map.get(cat_id, "Без категории")
        pct = round(total / total_expense * 100, 1) if total_expense > 0 else 0
        category_breakdown.append({
            "category_name": name,
            "total": round(total, 2),
            "percentage": pct,
        })

    # Current cash balance
    cash_in = session.exec(
        select(func.coalesce(func.sum(CashboxTransaction.amount), 0))
        .where(CashboxTransaction.type == "income")
        .where(CashboxTransaction.payment_method == "cash")
    ).one()
    cash_out = session.exec(
        select(func.coalesce(func.sum(CashboxTransaction.amount), 0))
        .where(CashboxTransaction.type == "expense")
        .where(CashboxTransaction.payment_method == "cash")
    ).one()

    daily_data = [daily[k] for k in sorted(daily.keys())]
    for d in daily_data:
        d["income"] = round(d["income"], 2)
        d["expense"] = round(d["expense"], 2)

    return {
        "daily_data": daily_data,
        "category_breakdown": category_breakdown,
        "total_income": round(total_income, 2),
        "total_expense": round(total_expense, 2),
        # 09.11 (ревизия безопасности): итог наличных — тот же «ожидалось»,
        # роль admin его до закрытия смены не видит.
        "current_balance": None if cash_hidden_for(current_user) else round(float(cash_in) - float(cash_out), 2),
    }
