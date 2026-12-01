"""24-hour deferred billing for bookings.

Replaces the legacy "charge balance/subscription on create" model with:
  - On create  : if start > T+24h → payment_status=pending, no money/hours moved.
                 if start ≤ T+24h → charge immediately (legacy path), payment_status=paid.
  - At T-24h   : cron sweeps `pending` bookings where start_dt - now ≤ 24h and charges.
  - On cancel  : `pending` → just cancel; `paid` → existing >24h-refund rule.
  - Admin waive: cancel the charge with a reason. `pending` → just mark `waived`;
                 `paid` → refund + mark `waived`. Audit trail stays on the row.

TZ: bookings store Tbilisi-naive midnight `date` + "HH:MM" `start_time`. We
compute start_dt in Tbilisi and compare with Tbilisi-now (datetime.utcnow + 4h).
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from datetime import datetime, timedelta
from typing import Optional, Tuple

from sqlmodel import Session, select

from app.models.booking import Booking
from app.models.user import User
from app.services import subscription_pool
from app.services import wallet

logger = logging.getLogger(__name__)

DEFER_WINDOW_HOURS = 24

# Tbilisi is fixed UTC+4 (no DST). Server runs UTC; bookings carry naive Tbilisi
# `date` + "HH:MM". For comparisons we lift naive UTC `now()` into Tbilisi by
# adding 4 hours so the deltas are directly meaningful.
_TBS = timedelta(hours=4)


def booking_start_dt_tbilisi(b: Booking) -> Optional[datetime]:
    """Reconstruct the booking's start moment in Tbilisi local (naive)."""
    try:
        if not b.date or not b.start_time:
            return None
        h, m = b.start_time.split(":")
        return b.date.replace(hour=int(h), minute=int(m), second=0, microsecond=0)
    except Exception:
        return None


def tbilisi_now() -> datetime:
    return datetime.utcnow() + _TBS


def hours_until_start(b: Booking) -> Optional[float]:
    start = booking_start_dt_tbilisi(b)
    if start is None:
        return None
    delta = start - tbilisi_now()
    return delta.total_seconds() / 3600.0


def should_defer_charge(b: Booking) -> bool:
    """True iff the slot is more than DEFER_WINDOW_HOURS away from now.

    `b` only needs `date` + `start_time` populated; safe to call on a
    not-yet-persisted Booking object (for the create path). Returns False
    on parse failure so callers default to the legacy charge-now path
    rather than silently skipping a deduction.
    """
    h = hours_until_start(b)
    if h is None:
        return False
    return h > DEFER_WINDOW_HOURS


def find_due_pending(session: Session, *, lookahead_hours: float = 24.0,
                     paused: Optional[list] = None) -> list[Booking]:
    """Return confirmed `pending` bookings whose start is within the next
    `lookahead_hours`. The cron typically passes 24 — meaning "anything that
    has crossed the T-24h gate".

    Bookings whose start has already passed are also returned: a momentarily
    stalled cron should still settle them rather than leave the user
    perpetually un-billed.
    """
    # Pull the candidate set narrowly via SQL (status + payment_status), then
    # filter by start_dt in Python — start_dt is computed from two columns
    # (`date` + `start_time` string) so it's not a single SQL expression.
    candidates = session.exec(
        select(Booking).where(
            Booking.status == "confirmed",
            Booking.payment_status == "pending",
        )
    ).all()
    cutoff = tbilisi_now() + timedelta(hours=lookahead_hours)
    out: list[Booking] = []
    # 01.12.2026 (владелец: «пауза списаний» по Абусеридзе). Центр на дату брони
    # уже не работает (Location.open_until), а бронь в нём осталась — за кабинет,
    # который Unbox в этот день не сдаёт, деньги и часы абонемента не берём: в
    # первый же день после закрытия сайт списал так 211 ₾ у пяти человек. Бронь
    # остаётся «ожидает списания»: перенесут её в работающий центр — спишется
    # как обычно, отменят — возвращать нечего.
    from app.services.location_dates import closure_reason
    for b in candidates:
        start = booking_start_dt_tbilisi(b)
        if start is None:
            continue
        if start <= cutoff:
            if closure_reason(session, b.resource_id, b.date) is not None:
                # Сколько броней пауза держит — в ответ крона: опечатка в дате
                # закрытия любого центра иначе тихо остановила бы все списания по нему.
                if paused is not None:
                    paused.append(b)
                continue
            out.append(b)
    # Charge nearer-due first so cron iteration latency hurts the right rows.
    out.sort(key=lambda b: booking_start_dt_tbilisi(b) or datetime.max)
    return out


CREDIT_TOPUP_WARNING_RATIO = 0.8  # warn user when credit-line utilisation crosses this


def _resource_type(session: Session, resource_id: Optional[str]) -> Optional[str]:
    """Тип помещения брони ('capsule' | 'cabinet' | …) — для доп. пула абонемента."""
    if not resource_id:
        return None
    from app.models.resource import Resource
    r = session.get(Resource, resource_id)
    return getattr(r, "type", None) if r else None


# ── Деньги абонементной брони: ЕДИНОЕ ПРАВИЛО (ревизия 03.10) ────────────────
# У брони по абонементу две части:
#   * часы — hours_deducted (из них extra_hours_deducted — доп. пул);
#   * деньги — final_price: пиковая надбавка (5 ₾/ч), допы (песочница, кофе…) и
#     деньги за продление, на которое часов не хватило.
# Пока бронь оплачена часами (hours_deducted > 0), деньги = final_price, и КАЖДЫЙ
# путь списания снимает их с баланса В ТОТ ЖЕ МОМЕНТ, что и часы: создание ≤24 ч,
# крон T-24ч, одобрение горячей брони, корзина, серия, продление. Поэтому отмена
# и снятие штрафа возвращают часы → в пул, final_price → на баланс — ровно то,
# что взяли (subscription_money_taken).
# Если часов не хватило / абонемент не действует — бронь целиком деньгами
# (subscription_cash_price): hours_deducted = 0, charge_amount = снятые ₾, возврат
# — по charge_amount.
# charge_amount у брони С ЧАСАМИ для денег не читается: исторически там два
# «диалекта» — крон пишет часы, немедленный путь писал ₾. Старые брони так и
# лежат, и их возврат этим правилом не меняется (final_price, как и раньше).

# Ярлыки пула, которые stamp_booking ставит, когда бронь оплачена ЧАСАМИ
# (pool_label(h, x) → 'main' | 'extra' | 'mixed'; при 0 часов — None).
_HOURS_POOL_LABELS = ("main", "extra", "mixed")

# Отклонение срочной брони на сайте (/reject) и в Telegram пишет в cancelled_by
# «admin:<почта>» — только оно (обычная отмена пишет почту админа без префикса,
# переаренда — «system:re-rent»). По этому полю (а не по тексту причины, который
# админ может набрать и при обычной отмене) «Снять штраф» узнаёт отклонённую бронь.
REJECTED_BY_PREFIX = "admin:"


def subscription_hours_held(b: Booking) -> float:
    """Сколько часов абонемента держит бронь по абонементу.

    hours_deducted > 0 — оно и есть. Старые брони серий (ревизия 03.10, прод
    b894240e): крон снимал часы и ставил пул (hours_pool = main/extra/mixed), но
    hours_deducted оставался 0/None, а снимок часов лежал в charge_amount. Такая
    бронь оплачена ЧАСАМИ: часы = charge_amount (не больше длительности брони).
    hours_pool пустой при 0 часов (stamp_booking(b, 0, 0) пишет None) — бронь
    ушла в деньги, часов 0."""
    h = float(b.hours_deducted or 0)
    if h > 0:
        return h
    if (getattr(b, "hours_pool", None) or "") in _HOURS_POOL_LABELS and float(b.charge_amount or 0) > 0:
        cap = float(b.duration or 0) / 60.0 if b.duration else float(b.charge_amount)
        # Снимок часов не бывает больше длительности брони: charge_amount = 36
        # у брони 2 ч — это деньги (₾), а не часы. Такую строку считаем
        # денежной, даже если ярлык пула по ошибке остался (ревизия 04.10).
        if b.duration and float(b.charge_amount) > cap + 0.01:
            return 0.0
        return round(min(float(b.charge_amount), cap), 4)
    return 0.0


def heal_legacy_subscription_hours(b: Booking) -> None:
    """Старая «часовая» бронь (часы сняты, hours_deducted = 0/None) — дописать
    часы в бронь, чтобы возврат и правки работали с часами, а не с деньгами.
    Только в памяти: в базу уйдёт вместе с правкой, которая её вызвала."""
    if (b.payment_method or "").lower() != "subscription" or float(b.hours_deducted or 0) > 0:
        return
    held = subscription_hours_held(b)
    if held > 0:
        b.hours_deducted = held
        subscription_pool.stamp_booking(b, held, b.extra_hours_deducted)


def subscription_money_due(final_price) -> float:
    """Сколько ₾ снять с баланса вместе с часами абонемента: вся денежная часть
    брони (пик + допы) — её final_price. Отрицательной не бывает."""
    try:
        return round(max(0.0, float(final_price or 0)), 2)
    except (TypeError, ValueError):
        return 0.0


def subscription_money_taken(b: Booking) -> float:
    """Сколько ₾ реально снято за денежную часть абонементной брони, оплаченной
    часами (см. правило выше) — столько и возвращают отмена и снятие штрафа."""
    return subscription_money_due(b.final_price)


def subscription_cash_price(session: Session, user: User, b: Booking) -> float:
    """Цена абонементной брони ДЕНЬГАМИ — когда часов не хватило или абонемент не
    действует (запасной путь крона T-24ч и одобрения горячей брони).

    Аренда — движком на момент списания (скидка тарифа SUBSCRIPTION_DISCOUNT
    остаётся, покрытие часами выключено — иначе при «почти хватает» часов
    котировка вернула бы 0 ₾ и комната ушла бы бесплатно) + допы, уже входящие в
    цену брони (раньше выпадали: песочница при нехватке часов была бесплатной).
    Бросает исключение, если цену посчитать нельзя — вызывающий решает, что делать
    (крон оставляет бронь pending и шлёт алерт, одобрение отказывает)."""
    from app.services.pricing import PricingService, booking_extras_money
    hrs = float(b.hours_deducted or (b.duration or 0) / 60.0)
    start_dt = booking_start_dt_tbilisi(b) or b.date
    breakdown = PricingService(session).calculate_price(
        user=user,
        resource_id=b.resource_id,
        start_time=start_dt,
        duration_minutes=int(b.duration or round(hrs * 60)),
        format_type=(b.format or "individual"),
        exclude_booking_id=str(b.id) if b.id else None,
        subscription_hours_cover=False,
    )
    return round(float(breakdown.final_price or 0) + booking_extras_money(b), 2)


def undo_early_charge(session: Session, b: Booking, owner: Optional[User], actor: Optional[User] = None, *,
                      new_date: datetime, new_start_time: str) -> dict:
    """Перенос оплаченной брони дальше чем на сутки — оплата возвращается, бронь
    снова «спишется за сутки до начала» (pending), как новая (владелец 12.10).

    Кейс Марии Кирдун 30.09: бронь 23.10 перенесли на сегодня — сайт сразу списал;
    утром вернули на 23.10, а бронь осталась «оплаченной» заранее: её деньги сидели
    на 23.10, а ближняя 16.10 горела долгом в раскладке.

    Зовётся ПЕРЕД _reprice_for_move (после неё бронь pending → меняется только
    цена, без доплаты и проверки средств), со слотом, куда бронь едет (booking.date
    ещё старый). «Всё или ничего»: если часы абонемента вернуть нельзя (недельный
    пакет прошлой недели, абонемент истёк, пул не сходится — часы сняты со
    старого абонемента), не возвращаем и деньги — бронь остаётся оплаченной, как
    раньше. Бонус-часы и «Час в подарок» не трогаем: они тратятся при создании, их
    вернёт отмена (иначе бонус вернулся бы дважды). Не коммитит.
    """
    res = {"undone": False, "reason": "", "money": 0.0, "hours": 0.0, "extra_hours": 0.0}
    if owner is None:
        res["reason"] = "no_owner"
        return res
    # Ревизия денег 12.10: только ЯВНО оплаченная бронь (у старых строк без
    # статуса NULL — «не знаем, брали ли»; вернуть по ним — деньги из воздуха)
    # и только способы, которые списывает крон.
    if (b.status or "") != "confirmed" or b.payment_status != "paid":
        res["reason"] = "not_paid"
        return res
    if (b.payment_method or "balance").lower() not in ("balance", "bonus", "subscription"):
        res["reason"] = "method"
        return res
    try:
        hh, mm = (int(x) for x in str(new_start_time).split(":")[:2])
        new_start = new_date.replace(hour=hh, minute=mm, second=0, microsecond=0)
    except (ValueError, TypeError, AttributeError):
        res["reason"] = "bad_time"
        return res
    if (new_start - tbilisi_now()).total_seconds() / 3600.0 <= DEFER_WINDOW_HOURS:
        res["reason"] = "not_far"
        return res

    # Замки: бронь, потом клиент (как у крона) — крон, выбравший эту бронь, не
    # спишет её поверх возврата.
    session.flush()
    locked = session.exec(
        select(Booking).where(Booking.id == b.id).with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if locked is None or locked.payment_status != "paid" or (locked.status or "") != "confirmed":
        res["reason"] = "not_paid"
        return res
    b = locked
    owner = session.exec(
        select(User).where(User.id == owner.id).with_for_update()
        .execution_options(populate_existing=True)
    ).first() or owner

    method = (b.payment_method or "balance").lower()
    heal_legacy_subscription_hours(b)
    money = 0.0
    hours = 0.0
    extra = 0.0
    new_sub = None
    if method == "subscription":
        held = subscription_hours_held(b)
        if held > 0:
            sub = owner.subscription
            if not sub:
                res["reason"] = "no_pool"
                return res
            if not subscription_pool.hours_return_allowed(sub, b.date):
                res["reason"] = "weekly_package_past_week"
                return res
            if subscription_pool.is_expired(sub, datetime.utcnow()):
                res["reason"] = "pool_expired"
                return res
            # Абонемент кончится раньше нового времени: час вернули бы, а крон за
            # сутки взял бы уже деньги (20 ₾ вместо 1 ч) — бронь остаётся оплаченной.
            if not subscription_valid_for_booking(sub, SimpleNamespace(date=new_date, start_time=new_start_time)):
                res["reason"] = "pool_expires_before_new_date"
                return res
            extra = subscription_pool.booking_extra(b)
            kind = subscription_pool.kind_for_resource(_resource_type(session, b.resource_id))
            new_sub = subscription_pool.credit_hours(sub, held, extra=extra, kind=kind)
            # Пул сходится: возврат ровно +held (остаток) и −held (израсходовано),
            # без «не ниже 0» — иначе часы сняты со старого абонемента.
            gain = (subscription_pool.get_float(new_sub, "remaining_hours") - subscription_pool.get_float(sub, "remaining_hours")
                    + subscription_pool.get_float(new_sub, "extra_hours_remaining") - subscription_pool.get_float(sub, "extra_hours_remaining"))
            spent = (subscription_pool.get_float(sub, "used_hours") - subscription_pool.get_float(new_sub, "used_hours")
                     + subscription_pool.get_float(sub, "extra_hours_used") - subscription_pool.get_float(new_sub, "extra_hours_used"))
            if abs(gain - held) > 1e-6 or abs(spent - held) > 1e-6:
                res["reason"] = "pool_mismatch"
                return res
            hours = held
            money = subscription_money_taken(b)
        else:
            money = round(float(b.charge_amount or 0), 2)   # ушла в деньги — ₾
    elif method == "bonus":
        money = round(float(b.charge_amount or 0), 2)       # только денежный остаток
    else:
        money = round(float(b.charge_amount if b.charge_amount is not None else (b.final_price or 0)), 2)

    # Сверка с лентой: по брони реально снято (списания минус уже возвращённое)
    # не меньше, чем возвращаем. Меньше — ярлыки брони неточные (старые строки):
    # не трогаем совсем, иначе крон спишет полную цену поверх неполного возврата.
    if money >= 0.01:
        from app.models.balance_ledger import BalanceLedger
        _net = -sum(float(r.delta) for r in session.exec(
            select(BalanceLedger).where(BalanceLedger.ref_type == "booking", BalanceLedger.ref_id == str(b.id))
        ).all())
        if _net + 0.01 < money:
            res["reason"] = "ledger_mismatch"
            return res
    if money >= 0.01:
        wallet.credit(session, owner, money, reason="booking_charge_revert",
                      description="Перенос дальше чем на сутки — оплата возвращена, спишется за сутки до начала",
                      ref_type="booking", ref_id=str(b.id), actor=actor)
    if new_sub is not None:
        owner.subscription = new_sub
        session.add(owner)
    b.payment_status = "pending"
    b.charged_at = None
    b.charge_amount = None
    b.updated_at = datetime.now()
    session.add(b)
    try:
        from app.services.timeline import timeline_service
        timeline_service.log_event(
            session=session, actor_id=(actor.id if actor else owner.id),
            actor_role=(actor.role if actor else "system"), target_id=str(b.id), target_type="booking",
            event_type="booking_charge_reverted",
            description=("Перенос дальше чем на сутки: оплата возвращена "
                         f"({money:g} ₾{f', {hours:g} ч абонемента' if hours else ''}), спишется за сутки до начала"),
            metadata={"money": money, "hours": hours, "extra_hours": extra, "method": method,
                      "new_date": new_start.isoformat()},
            commit=False,
        )
    except Exception:  # noqa: BLE001 — журнал не валит возврат
        logger.exception("[undo_early_charge] timeline failed for %s", b.id)
    res.update(undone=True, reason="undone", money=money, hours=hours, extra_hours=extra)
    return res


def undo_closed_center_charge(session: Session, b: Booking, actor: Optional[User] = None, *, note: str) -> dict:
    """Центр закрылся, а бронь в нём крон успел списать — вернуть деньги и снова
    поставить бронь «ожидает списания» (владелец 01.12.2026: пауза списаний по
    Абусеридзе и возврат списанных 211 ₾).

    Почему не «снять списание» (waive): та метка запрещает перенос брони, а при
    ручной правке оставила бы её бесплатной и в работающем центре. Здесь бронь
    возвращается ровно в то состояние, в каком она была до крона — как остальные
    брони закрытого центра: перенесут в работающий — спишется как обычно,
    отменят — возвращать нечего. Пока центр закрыт, крон её не возьмёт
    (find_due_pending).

    Только простой случай, который и случился: оплата с баланса без часов
    абонемента и бонусов. Остальное — отказ с причиной, деньги не трогаем.
    Замки: бронь, потом клиент (как у крона). Не коммитит.
    """
    res = {"undone": False, "reason": "", "money": 0.0}
    from app.services.location_dates import closure_reason
    session.flush()
    locked = session.exec(
        select(Booking).where(Booking.id == b.id).with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if locked is None or locked.payment_status != "paid" or (locked.status or "") != "confirmed":
        res["reason"] = "not_paid"
        return res
    b = locked
    if closure_reason(session, b.resource_id, b.date) is None:
        res["reason"] = "center_open"
        return res
    if (b.payment_method or "balance").lower() != "balance" or float(b.hours_deducted or 0) > 0:
        res["reason"] = "method"
        return res
    owner = session.exec(
        select(User).where(User.id == b.user_uuid).with_for_update()
        .execution_options(populate_existing=True)
    ).first() if b.user_uuid else None
    if owner is None:
        res["reason"] = "no_owner"
        return res
    # Только явно записанная сумма списания: у брони без неё мы не знаем, сколько
    # взял крон, — вернуть «цену брони» значило бы выдать деньги из воздуха.
    money = round(float(b.charge_amount or 0), 2)
    if money < 0.01:
        res["reason"] = "nothing_charged"
        return res
    # Сверка с лентой, как в undo_early_charge: по брони реально снято не меньше,
    # чем возвращаем (списания минус уже возвращённое).
    from app.models.balance_ledger import BalanceLedger
    net = -sum(float(r.delta) for r in session.exec(
        select(BalanceLedger).where(BalanceLedger.ref_type == "booking", BalanceLedger.ref_id == str(b.id))
    ).all())
    if net + 0.01 < money:
        res["reason"] = "ledger_mismatch"
        return res
    wallet.credit(session, owner, money, reason="booking_charge_revert", description=note.strip(),
                  ref_type="booking", ref_id=str(b.id), actor=actor)
    b.payment_status = "pending"
    b.charged_at = None
    b.charge_amount = None
    b.updated_at = datetime.now()
    session.add(b)
    try:
        from app.services.timeline import timeline_service
        timeline_service.log_event(
            session=session, actor_id=(actor.id if actor else owner.id),
            actor_role=(actor.role if actor else "system"), target_id=str(b.id), target_type="booking",
            event_type="booking_charge_reverted",
            description=f"{note.strip()} ({money:g} ₾)",
            metadata={"money": money, "method": "balance", "why": "closed_center"},
            commit=False,
        )
    except Exception:  # noqa: BLE001 — журнал не валит возврат
        logger.exception("[undo_closed_center_charge] timeline failed for %s", b.id)
    res.update(undone=True, reason="undone", money=money)
    return res


def settle_pending_charge(session: Session, b: Booking, *, respect_window: bool = False) -> Tuple[bool, str]:
    """Apply the deferred charge to a `pending` booking.

    Returns (success, reason). Success means payment_status is now `paid`.
    Reasons strings: `ok` | `ok_topup_warn` (charged + 80%-utilization warn)
    | `ok_over_limit` (charged but exceeded credit_limit; user/admin alerted)
    | `not_pending` | `user_missing`.

    Strategy by payment_method:
      - balance      : balance -= final_price; allowed to go negative within
                       `credit_limit`. If that would breach the limit, we
                       still charge (the slot is already booked and clients
                       must not be surprised at the door), but tag the
                       result so the caller can fire a TG alert.
      - subscription : subscription.remaining_hours -= hours_deducted; if pool
                       expired or insufficient → fall back to balance debt.
      - bonus        : try bonus pool, fall back to balance debt.
      - else (cash, etc.): no-op, just mark paid (record-keeping).

    Caller commits.
    """
    # ── Атомарный claim против двойного списания ──
    # Раньше проверка ниже читала payment_status БЕЗ блокировки строки: два
    # прогона крона внахлёст (или ручной запуск поверх крона) читали 'pending'
    # оба и списывали ОДНУ бронь дважды, без возврата (12 случаев 21.07–07.08).
    # Перечитываем строку брони с FOR UPDATE (populate_existing — чтобы лок
    # реально ушёл в БД, а не вернулся кэш из identity-map): второй прогон
    # упрётся в блокировку, дождётся коммита первого и увидит 'paid' → пропустит.
    # Лок снимается commit'ом (успех) или rollback'ом вызывающего (пропуск/ошибка).
    # На SQLite (dev/tests) FOR UPDATE — no-op, там конкуренции нет.
    b = session.exec(
        select(Booking)
        .where(Booking.id == b.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if b is None:
        return False, "gone"
    if b.payment_status != "pending":
        return False, f"not_pending(status={b.payment_status!r})"
    # 12.10 (ревизия денег): крон выбрал бронь как «пора», а её перенесли дальше
    # суток (undo_early_charge) — не списываем раньше времени. Только для крона
    # (respect_window=True): одобрение и сторожа зовут списание напрямую.
    # Там же статус: бронь отменили/отклонили между выборкой крона и замком —
    # не списываем (ревизия денег 12.10; выборка крона — только confirmed).
    if respect_window and ((b.status or "") != "confirmed" or should_defer_charge(b)):
        return False, "not_due"
    # 01.12.2026: центр на дату брони закрыт — крон за неё не берёт (см.
    # find_due_pending). Здесь та же проверка второй раз: новый вызов списания
    # «по расписанию» не должен обойти паузу, забыв про выборку.
    if respect_window:
        from app.services.location_dates import closure_reason
        if closure_reason(session, b.resource_id, b.date) is not None:
            return False, "center_closed"

    # Строка клиента под замком (ревизор денег 09.10): крон, «Снять паузу»
    # админа и бронь клиента в ту же секунду иначе затирают пул часов /
    # баланс друг друга. Порядок замков — бронь, потом клиент (как в одобрении).
    user = session.exec(
        select(User).where(User.id == b.user_uuid).with_for_update()
        .execution_options(populate_existing=True)
    ).first() if b.user_uuid else None
    if not user:
        return False, "user_missing"

    method = (b.payment_method or "balance").lower()
    amount = float(b.final_price or 0)
    snapshot: float = amount
    # True когда абонементная бронь не покрылась часами и ушла в баланс-долг —
    # тогда снимаем реальные деньги и проверяем кредитный лимит как для balance.
    sub_fell_back_to_balance = False

    if method == "subscription":
        # Read via subscription_pool: an admin top-up writes the camelCase pool,
        # and reading snake-only here made those hours invisible — the booking
        # then fell through to the cash fallback below and charged the client's
        # balance for hours they had already paid for.
        rem = subscription_pool.get_float(user.subscription, "remaining_hours")
        hrs = float(b.hours_deducted or (b.duration or 0) / 60.0)
        # Доп. пул (часы капсулы / «4 ч индивидуально»): раскладку «сколько из
        # доп., сколько из основного» считаем ЗДЕСЬ, по живому пулу — при
        # создании брони заранее она была только прикидкой (несколько будущих
        # броней могли «рассчитывать» на один и тот же час капсулы). Без доп.
        # пула для этой брони — ровно прежнее правило (остаток ≥ часов).
        extra = 0.0
        if subscription_pool.extra_applies(user.subscription, _resource_type(session, b.resource_id), b.format):
            _x = subscription_pool.plan_split(
                user.subscription, hrs,
                resource_type=_resource_type(session, b.resource_id), format_type=b.format,
            )
            covered = _x is not None and hrs > 0
            extra = _x or 0.0
        else:
            covered = rem >= hrs > 0
        # Истёкший к началу брони абонемент часами не платит — бронь деньгами
        # (как одобрение срочной); на паузе — примерка снятия паузы на копии.
        if covered and not subscription_valid_for_booking(user.subscription, b):
            covered = False
        if covered:
            lift_pause_for_hours_charge(session, user, b, via="списание за сутки")
            user.subscription = subscription_pool.debit_hours(user.subscription, hrs, extra=extra)
            # Ревизия 03.10: снятые часы — в бронь ВСЕГДА. Раньше у старых броней
            # серий hours_deducted был 0/None (часы брались из длительности), он
            # таким и оставался — и бронь, оплаченная часами, выглядела как
            # ушедшая в деньги (отмена вернула бы 1 ₾ вместо 1 ч).
            b.hours_deducted = hrs
            subscription_pool.stamp_booking(b, hrs, extra)
            snapshot = hrs
            # Пиковая надбавка абонемента (pricing: final_price = subscription_peak_debt)
            # — это РЕАЛЬНЫЕ деньги, часами не покрывается. Немедленный путь списывает
            # её отдельно (routes ~975), а отложенный (крон) раньше не списывал —
            # Unbox недополучал ~5₾/ч на пиковых абонементных бронях, забронированных
            # заранее (>24ч). Списываем с баланса тут, как немедленный путь.
            # Ревизия 03.10: та же денежная часть (пик + допы), что снимают все
            # остальные пути — subscription_money_due.
            _money = subscription_money_due(b.final_price)
            if _money >= 0.01:
                wallet.debit(session, user, _money, reason="booking_charge",
                             description="пиковая надбавка абонемента (T-24ч)",
                             ref_type="booking", ref_id=str(b.id))
        else:
            # Subscription can't cover (expired / depleted) — fall back to
            # cash balance debt so the slot stays bookable. §5#1 fix
            # (2026-07-06): списываем РЕАЛЬНУЮ кэш-цену комнаты, пересчитанную
            # на момент списания, а не сохранённый `final_price` — у
            # абонементной брони он ≈0 (стоимость была в часах), из-за чего
            # истёкший абонемент давал бесплатную комнату.
            # Ревизия 03.10: общая функция с одобрением горячей брони; допы,
            # входящие в цену брони, больше не выпадают.
            try:
                cash_amount = subscription_cash_price(session, user, b)
            except Exception as e:
                # Аудит 2026-08-27: раньше здесь был фолбэк «спишем сохранённый
                # final_price» — у броней абонементных серий он 0₾, и падение
                # пересчёта (например, кабинет переименован/удалён за долгую
                # жизнь серии) ТИХО дарило комнату: списывалось 0 и бронь
                # помечалась paid. Теперь честный отказ: бронь остаётся pending,
                # sweep кладёт её в failures → TG-алерт админам (§5#6).
                logger.error(
                    "[billing] booking %s sub-fallback price recompute failed: %r — оставляю pending",
                    b.id, e,
                )
                return False, f"price_recompute_failed:{type(e).__name__}"
            wallet.debit(session, user, cash_amount, reason="booking_charge",
                         description="абонемент исчерпан → списание с баланса (T-24ч)",
                         ref_type="booking", ref_id=str(b.id))
            snapshot = cash_amount
            sub_fell_back_to_balance = True
            # §5#12: часы НЕ списаны (ушли в баланс) — обнуляем hours_deducted,
            # чтобы waive/refund вернул ДЕНЬГИ, а не фантомные часы в пул.
            b.hours_deducted = 0
            subscription_pool.stamp_booking(b, 0, 0)
            logger.info(
                "[billing] booking %s sub-fallback to balance: had %.2fh, needed %.2fh, charged %.2f₾ (cash-recomputed)",
                b.id, rem, hrs, cash_amount,
            )
    elif method == "bonus":
        # Бесплатные часы уже списаны при СОЗДАНИИ брони (bonus_service.
        # consume_free_hours в create_booking), и final_price там уменьшен до
        # НЕпокрытой части. Здесь просто снимаем этот остаток с баланса —
        # ровно как для balance-брони. Пул бонусов тут не трогаем.
        wallet.debit(session, user, amount, reason="booking_charge",
                     description="бонус: остаток сверх бесплатного (T-24ч)",
                     ref_type="booking", ref_id=str(b.id))
        snapshot = amount
    else:
        # balance (default) and unknown methods
        wallet.debit(session, user, amount, reason="booking_charge",
                     description="списание с баланса (T-24ч)",
                     ref_type="booking", ref_id=str(b.id))
        snapshot = amount

    b.payment_status = "paid"
    # `charged_at` — event timestamp (когда списали), не slot time. Хранится
    # в UTC-naive (intentionally — отличается от `Booking.date`, которая
    # Tbilisi-day midnight). Frontend парсит через parseUTC. Все наши гейты
    # (find_due_pending) сравнивают tbilisi_now() с booking_start_dt_tbilisi —
    # `charged_at` в эти сравнения не входит.
    b.charged_at = datetime.utcnow()
    b.charge_amount = snapshot
    session.add(user)
    session.add(b)

    # ── Credit-line utilisation classification ─────────────────────────────
    # We only consider this for cash-balance debts (subscription burns hours,
    # not credit). After the deduction:
    #   utilisation = max(0, -balance) / credit_limit
    # We tag the result so the caller can fire targeted TG alerts:
    #   * crossed 100% → over_limit (red, also pings admin)
    #   * crossed 80%  → topup_warn (amber, owner only)
    if method != "subscription" or sub_fell_back_to_balance:
        credit = float(user.credit_limit or 0)
        debt = max(0.0, -(user.balance or 0))
        if credit > 0:
            ratio = debt / credit
            if ratio > 1.0:
                return True, "ok_over_limit"
            if ratio >= CREDIT_TOPUP_WARNING_RATIO:
                return True, "ok_topup_warn"
        elif debt > 0:
            # No credit set, balance went negative → effectively over limit.
            return True, "ok_over_limit"

    return True, "ok"


def booking_refunded_money(session: Session, b: Booking) -> float:
    """Сколько ₾ по брони уже вернули клиенту при отмене (лента баланса, ref_id
    брони, reason='booking_refund'). Возвраты при отмене всегда пишутся с ref_id
    — и у старых броней тоже, поэтому «уже возвращено» по ленте надёжно."""
    from app.models.balance_ledger import BalanceLedger
    rows = session.exec(
        select(BalanceLedger).where(
            BalanceLedger.ref_type == "booking",
            BalanceLedger.ref_id == str(b.id),
            BalanceLedger.reason == "booking_refund",
        )
    ).all()
    return round(sum(float(r.delta) for r in rows if float(r.delta) > 0), 2)


def _refund_percent_from_text(desc: str, event_type: str = "booking_cancelled") -> Optional[float]:
    """Доля возврата из текста старого события отмены (до 04.10 доля политики не
    хранилась отдельным полем). Имя админа стоит В НАЧАЛЕ текста и может само
    содержать «Refund: 5%» или «возврат 30%» (ревизия 04.10), поэтому шаблон
    выбирается по типу события, привязан к своему хвосту, и берётся ПОСЛЕДНЕЕ
    совпадение:
      переаренда       — «… Owner refunded 50%, rest → Unbox income.»;
      отмена серии     — «Отмена серии: возврат 50%» (имени нет, с начала);
      одиночная отмена — «… Refund: 50%. Time to start: …»."""
    import re as _re
    if event_type == "booking_auto_cancelled_re_rent":
        found = _re.findall(r"Owner refunded (\d+(?:\.\d+)?)%, rest", desc)
    else:
        found = (_re.findall(r"^Отмена серии: возврат (\d+(?:\.\d+)?)%", desc)
                 or _re.findall(r"Refund: (\d+(?:\.\d+)?)%\. Time to start", desc))
    return (float(found[-1]) / 100.0) if found else None


def _cancel_refund_share(session: Session, b: Booking, money_base: float, refunded: float) -> float:
    """Какую долю брони вернула отмена (1.0 — всё, 0.0 — штраф 100 %).

    Отмена возвращает часы и деньги ОДНОЙ долей, поэтому если у брони есть
    деньги — доля точно по ленте. Нет денег (бронь по абонементу без пика и
    допов) — доля из события отмены в ленте событий брони (refund_percent пишут
    отмена брони, отмена серии и переаренда). Ничего не нашли — считаем, что
    вернули всё: второй раз часы не вернём.

    Доля политики — policy_refund_percent (с 04.10). В старых событиях отмены
    брони, по которой денег ещё не брали (skipped_reason = pending/waived),
    refund_percent перетёрт нулём («денег не брали»), хотя бонус-часы отмена
    вернула долей политики — тогда доля берётся из текста события («Refund:
    50%», «возврат 50%», «refunded 50%»)."""
    if money_base >= 0.01:
        return max(0.0, min(1.0, refunded / money_base))
    pct = _policy_refund_share(session, b)
    return 1.0 if pct is None else pct


def _policy_refund_share(session: Session, b: Booking) -> Optional[float]:
    """Доля возврата ПО ПРАВИЛУ из события отмены (0.5 при 50 %), None — события
    нет. С 09.11 деньги частичного возврата округляются вверх до 50 тетри, так
    что доля по ленте денег (9 из 17,5) уже не равна доле правила — часы и
    бонус-часы считаем по этой."""
    try:
        from app.models.timeline import TimelineEvent
        ev = session.exec(
            select(TimelineEvent)
            .where(TimelineEvent.target_id == str(b.id),
                   TimelineEvent.event_type.in_(("booking_cancelled", "booking_auto_cancelled_re_rent")))
            .order_by(TimelineEvent.timestamp.desc())
        ).first()
        if ev is not None:
            md = ev.metadata_dump or {}
            pct = md.get("policy_refund_percent")
            if pct is None and md.get("skipped_reason"):
                pct = _refund_percent_from_text(ev.description or "", ev.event_type)
            elif pct is None:
                pct = md.get("refund_percent")
            if pct is not None:
                return max(0.0, min(1.0, float(pct)))
    except Exception:
        logger.warning("[waive] booking %s: доля возврата при отмене не прочиталась", b.id, exc_info=True)
    return None


def _left_after_cancel(hours: float, share_returned: float) -> float:
    """Сколько бонус-часов осталось у брони после отмены: отмена вернула ровно
    round(часы × доля, 2) (_refund_booking_to_owner), снятие штрафа отдаёт
    остаток — разностью, а не вторым округлением доли. Ревизия 04.10 (seed
    411): 0,67 ч при отмене 50 % — 0,34 отмена + 0,34 waive = 0,68."""
    h = float(hours or 0)
    return round(max(0.0, h - round(h * share_returned, 2)), 2)


def subscription_valid_for_booking(sub: Optional[dict], b: Booking, now: Optional[datetime] = None) -> bool:
    """Может ли абонемент покрыть ЭТУ бронь часами (крон T-24ч и одобрение
    срочной — одно правило, ревизия 09.10):
      • срок сверяем с НАЧАЛОМ брони, а не с моментом списания — сессия в срок
        идёт часами, даже если крон опоздал; сессия после конца абонемента —
        деньгами;
      • на паузе — примеряем снятие паузы на КОПИИ пула (end_freeze продлевает
        срок): пауза поверх уже истёкшего абонемента часы не воскрешает.
    Остаток часов и формат — отдельно (plan_split / remaining_hours)."""
    import copy
    if not sub:
        return False
    now = now or datetime.utcnow()
    trial = sub
    if subscription_pool.get(sub, "is_frozen", False):
        from app.services import subscription_perks
        try:
            trial, _fact, _ext = subscription_perks.end_freeze(copy.deepcopy(sub), now)
        except Exception:  # noqa: BLE001 — не смогли примерить: часами не платим
            return False
    start_tb = booking_start_dt_tbilisi(b)
    at = (start_tb - timedelta(hours=4)) if start_tb is not None else now
    return not subscription_pool.is_expired(trial, at)


def lift_pause_for_hours_charge(session: Session, user: User, b: Booking, *, via: str,
                                actor: Optional[User] = None) -> Optional[dict]:
    """Бронь по абонементу списывается часами, а абонемент на паузе (клиент
    поставил паузу ПОСЛЕ того, как забронировал, и бронь не отменил) — правило
    владельца 03.10 «бронь снимает паузу, неизрасходованные дни остаются»:
    паузу снимаем тем же subscription_perks.end_freeze, что и при создании
    брони и кнопкой «Снять паузу». Зовут крон T-24ч и одобрение срочной брони —
    ТОЛЬКО когда часы её покрывают (иначе бронь уходит в деньги, пауза
    остаётся). Ревизия 09.10: крон списывал часы с пула на паузе (пауза шла
    дальше и продлевала срок), а одобрение в той же ситуации брало деньги.
    Не коммитит. Возвращает сведения о снятии или None (паузы не было)."""
    if not subscription_pool.get(user.subscription, "is_frozen", False):
        return None
    from app.services import subscription_perks
    from app.services.timeline import timeline_service
    now = datetime.utcnow()
    new_sub, fact, extend = subscription_perks.end_freeze(user.subscription, now)
    user.subscription = new_sub
    session.add(user)
    days_left = subscription_pool.get(new_sub, "freeze_days_left")
    when = f"{b.date:%d.%m} {b.start_time}"
    timeline_service.log_event(
        session=session,
        actor_id=(actor.id if actor is not None else None),
        actor_role=(getattr(actor, "role", None) or "system"),
        target_id=str(user.id),
        target_type="user",
        event_type="subscription_freeze",
        description=(f"Пауза снята: бронь {when} списана часами абонемента ({via}). "
                     f"Срок +{extend:g} дн., осталось дней паузы {float(days_left or 0):g}"),
        metadata={"action": "AutoUnfreezeOnCharge", "booking_id": str(b.id), "fact_days": fact,
                  "extended_days": extend, "freeze_days_left": days_left, "via": via},
        commit=False,   # одним коммитом со списанием (вызывающий коммитит; лок брони держим)
    )
    return {"fact_days": fact, "extended_days": extend, "freeze_days_left": days_left}


GIFT_LIVE_STATUSES = ("confirmed", "pending_approval", "completed")


def pass_gift_on(session: Session, b: Booking) -> bool:
    """«Час в подарок» после «Разделить» / вырезки (ревизия 09.10, ревизор денег):
    бонус-час держит одна строка (BONUS_HOUR), а скидка подарка — у всех частей
    (BONUS_HOUR_PART). Если строку с часом отменяют / прощают / переводят на
    абонемент, пока живы другие части той же подарочной брони, час НЕ
    возвращаем — он переходит к ближайшей живой части (её скидка — тот же
    подарок). Вернётся, когда уйдёт последняя часть. Было: отмена первой части
    возвращала час целиком, вторая часть оставалась со скидкой (~11 ₾ + час).
    Части узнаём по клиенту, дню и метке BONUS_HOUR_PART (метку ставят только
    деление и вырезка подарочной брони). True — передали (возвращать нечего).
    """
    if (b.applied_rule or "") != "BONUS_HOUR":
        return False
    q = select(Booking).where(
        Booking.id != b.id,
        Booking.applied_rule == "BONUS_HOUR_PART",
        Booking.status.in_(GIFT_LIVE_STATUSES),  # type: ignore[attr-defined]
        Booking.date == b.date,
    )
    # Прощённая часть («Снять штраф») подарок больше не держит и не принимает.
    q = q.where(Booking.user_uuid == b.user_uuid) if b.user_uuid else q.where(Booking.user_id == b.user_id)
    nxt = sorted((x for x in session.exec(q).all() if (x.payment_status or "") != "waived"),
                 key=lambda x: (x.start_time or "", str(x.id)))
    # Два подарка у клиента в один день (10.10, ревизор): если есть ещё одна
    # «головная» подарочная бронь, чужая группа могла бы забрать час. Тогда
    # «сестра» — только в том же кабинете; не нашли — час возвращаем клиенту.
    other_heads = session.exec(
        select(Booking.id).where(
            Booking.id != b.id, Booking.applied_rule == "BONUS_HOUR", Booking.date == b.date,
            Booking.status.in_(GIFT_LIVE_STATUSES),  # type: ignore[attr-defined]
            (Booking.user_uuid == b.user_uuid) if b.user_uuid else (Booking.user_id == b.user_id),
        )
    ).first()
    if other_heads is not None:
        nxt = [x for x in nxt if x.resource_id == b.resource_id]
    if not nxt:
        return False
    nxt[0].applied_rule = "BONUS_HOUR"
    session.add(nxt[0])
    b.applied_rule = "BONUS_HOUR_PART"   # эта строка часа больше не держит
    session.add(b)
    return True


def _return_gift_hour(session: Session, b: Booking, user: Optional[User], share_returned: float) -> float:
    """«Час в подарок» (applied_rule = BONUS_HOUR): бонус-час клиента погашен
    при подарке. Снятие штрафа делает бронь бесплатной — бонус-час возвращаем
    ту долю, что ещё у брони (отмена вернула свою долю). После возврата бронь
    его больше не держит: метка — просто ручная цена (MANUAL_OVERRIDE), чтобы
    отмена waived-брони не вернула его второй раз. Ревизия 04.10."""
    if (b.applied_rule or "") != "BONUS_HOUR":
        return 0.0
    if pass_gift_on(session, b):
        return 0.0
    back = _left_after_cancel(1.0, share_returned)
    if back > 0 and user is not None:
        from app.services.bonus_service import refund_free_hours
        refund_free_hours(session, user.id, back, reason="Снятие штрафа: «Час в подарок»")
    else:
        back = 0.0
    b.applied_rule = "MANUAL_OVERRIDE"
    return back


def waive_charge(session: Session, b: Booking, *, reason: str, by_user: User,
                 result: Optional[dict] = None) -> Tuple[bool, str]:
    """Admin: cancel the charge.

    `pending` → status moves to `waived`, no money touched (cron will skip).
    `paid`    → вернуть то, что бронь ЕЩЁ держит, и пометить `waived`.

    Ревизия 03.10: снятие штрафа после отмены возвращало всё второй раз (бронь
    20 ₾ отменили со 100 % возвратом, потом waive — ещё +20 ₾). Теперь:
      деньги = взято (единое правило: у брони с часами — final_price, у денежной
               и ушедшей в деньги — charge_amount) − уже возвращено отменой
               (лента, ref_id брони);
      часы   = hours_deducted × (1 − доля, которую вернула отмена).
    Штраф после отмены с 0 % возврата так и снимается целиком (прощение штрафа);
    у неотменённой брони «уже возвращено» = 0 — как раньше.
    `result` (необязательно) — сюда кладём, сколько вернули (₾ и ч) для текста.
    """
    if not reason or not reason.strip():
        return False, "reason_required"

    if b.payment_status == "waived":
        return False, "already_waived"

    # Срочная бронь, ждущая подтверждения, ничего не держит (часы и деньги
    # снимаются при одобрении) — снимать нечего, а «снят штраф» + одобрение
    # давали разное: денежная всё равно списывалась (100 → 80), бонусная
    # выходила бесплатной с возвращённым часом (ревизия 04.10). Решение админа
    # здесь — подтвердить или отклонить; штраф снимается после подтверждения.
    if b.status == "pending_approval":
        return False, "pending_approval"
    # Отклонённая срочная бронь (сайт /reject и ответ в Telegram пишут
    # «admin:…» в cancelled_by) ни разу не оплачивалась: бонус-часы вернуло
    # отклонение — платить и прощать нечего. Оплаченную бронь, отменённую админом
    # с причиной «Отклонено админом…», это не задевает (ревизия 04.10).
    if (b.status == "cancelled" and (b.payment_status or "") == "pending"
            and (b.cancelled_by or "").startswith(REJECTED_BY_PREFIX)):
        return False, "rejected"

    if b.payment_status == "pending":
        # Денег по брони ещё не брали (их возьмёт крон) — их и не возвращаем.
        # Но у бонусной брони бонус-часы сняты СРАЗУ при создании: снятие
        # штрафа делает бронь бесплатной, и бонус-часы возвращаются ту долю,
        # что ещё у брони (как в оплаченной ветке ниже). Ревизия 04.10: раньше
        # здесь был ранний выход — бронь бесплатна, а бонус-час сгорел.
        bonus_back = 0.0
        if (b.payment_method or "").lower() == "bonus" and float(b.hours_deducted or 0) > 0:
            owner = session.get(User, b.user_uuid) if b.user_uuid else None
            share_returned = _cancel_refund_share(session, b, 0.0, 0.0) if b.status == "cancelled" else 0.0
            bonus_back = _left_after_cancel(float(b.hours_deducted), share_returned)
            if bonus_back > 0 and owner is not None:
                from app.services.bonus_service import refund_free_hours
                refund_free_hours(session, owner.id, bonus_back, reason="Снятие штрафа за бронь")
            elif owner is None:
                bonus_back = 0.0
            # Бронь больше не держит бонус-часов — отмена waived-брони не
            # вернёт их второй раз.
            b.hours_deducted = 0.0
            subscription_pool.stamp_booking(b, 0, 0)
        if (b.applied_rule or "") == "BONUS_HOUR":
            _owner = session.get(User, b.user_uuid) if b.user_uuid else None
            _share = _cancel_refund_share(session, b, 0.0, 0.0) if b.status == "cancelled" else 0.0
            bonus_back = round(bonus_back + _return_gift_hour(session, b, _owner, _share), 4)
        b.payment_status = "waived"
        b.waiver_reason = reason.strip()
        b.waived_at = datetime.utcnow()
        b.waived_by = by_user.id
        session.add(b)
        if result is not None:
            result.update(money=0.0, hours=0.0, bonus_hours=bonus_back,
                          cancelled=(b.status == "cancelled"))
        return True, "waived_pending"

    # paid (or NULL == legacy paid)
    user = session.get(User, b.user_uuid) if b.user_uuid else None
    if not user:
        return False, "user_missing"

    method = (b.payment_method or "balance").lower()
    heal_legacy_subscription_hours(b)
    # §5#12: часы — только у абонементной брони, где они реально списаны
    # (hours_deducted>0); ушедшая в баланс-долг (hours_deducted=0) — деньгами.
    hours_used = float(b.hours_deducted or 0) if method == "subscription" else 0.0
    if hours_used > 0:
        money_base = subscription_money_taken(b)
    else:
        money_base = round(float(b.charge_amount if b.charge_amount is not None else (b.final_price or 0)), 2)
    refunded = booking_refunded_money(session, b)
    money_back = round(max(0.0, money_base - refunded), 2)
    share_returned = _cancel_refund_share(session, b, money_base, refunded) if b.status == "cancelled" else 0.0
    # Часы — долей правила, если она известна: деньги частичного возврата с 09.11
    # округляются вверх до 50 тетри, и доля по деньгам часы бы недодала.
    if b.status == "cancelled" and hours_used > 0:
        _pol = _policy_refund_share(session, b)
        if _pol is not None:
            share_returned = _pol
    hours_back = round(hours_used * (1.0 - share_returned), 4)
    extra_back = round(subscription_pool.booking_extra(b) * (1.0 - share_returned), 4)

    if hours_back > 0 and subscription_pool.hours_return_allowed(user.subscription, b.date):
        # Часы — ровно в тот пул, откуда сняты (доп. / основной).
        user.subscription = subscription_pool.credit_hours(
            user.subscription, hours_back, extra=extra_back,
            kind=subscription_pool.kind_for_resource(_resource_type(session, b.resource_id)),
        )
    elif hours_back > 0:
        hours_back = 0.0  # неделя недельного пакета прошла — часы сгорели
    # Бонусная бронь: бонус-часы потрачены при создании — снятие штрафа
    # возвращает их ту долю, что ещё у брони (после отмены 0 % — все, после 50 %
    # — половину). Ревизия 03.10: раньше waive их не возвращал вовсе. Бронь
    # больше не держит бонус-часов — иначе отмена waived-брони вернула бы их
    # второй раз.
    bonus_back = 0.0
    # Бонус-часы и подарок отмена вернула долей ПОЛИТИКИ (refund_percent), а не
    # долей денег по ленте (та может отличаться на копейку округления).
    _bonus_share = _cancel_refund_share(session, b, 0.0, 0.0) if b.status == "cancelled" else 0.0
    if method == "bonus" and float(b.hours_deducted or 0) > 0:
        bonus_back = _left_after_cancel(float(b.hours_deducted), _bonus_share)
        if bonus_back > 0:
            from app.services.bonus_service import refund_free_hours
            refund_free_hours(session, user.id, bonus_back, reason="Снятие штрафа за бронь")
        b.hours_deducted = 0.0
        subscription_pool.stamp_booking(b, 0, 0)
    bonus_back = round(bonus_back + _return_gift_hour(session, b, user, _bonus_share), 4)
    if money_back >= 0.01:
        # Аудит 2026-08-27: у абонементной брони это пиковая надбавка/допы —
        # деньги, снятые отдельно от часов; у денежной — сама цена.
        wallet.credit(session, user, money_back, reason="booking_refund",
                      description=("снятие штрафа (waive) — возврат пиковой надбавки" if hours_used > 0
                                   else "снятие штрафа (waive) — возврат на баланс"),
                      ref_type="booking", ref_id=str(b.id), actor=by_user)
    if result is not None:
        result.update(money=money_back, hours=hours_back, bonus_hours=bonus_back,
                      cancelled=(b.status == "cancelled"))

    b.payment_status = "waived"
    b.waiver_reason = reason.strip()
    b.waived_at = datetime.utcnow()
    b.waived_by = by_user.id
    session.add(user)
    session.add(b)
    return True, "waived_paid_refunded"
