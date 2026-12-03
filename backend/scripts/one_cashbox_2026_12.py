"""Одна касса UNBOX 99: перенос остатков наличных из касс закрытых центров.

Решение владельца 03.12.2026 («1 делай»): с 01.12 центр один — касса одна,
«UNBOX 99». Наличные, числящиеся в кассах «Unbox One» и «Unbox Uni», переносим
в неё переводом — так же, как «Перевод между счетами» из окна новой операции:
две строки «Перевод: …» (расход из старой кассы и приход в UNBOX 99), без
категории и без клиента. Итоги дня считают такие строки переводом, а не
выручкой и не расходом (services/day_summary.is_transfer).

Карты не переносим: банковские счета общие, деление карт по филиалам было
только на бумаге (по филиалам там бывают и минусы, и это нормально).

Пересчёт наличных Валентина делает при закрытии смены, как обычно: разница
с учётом запишется там же «Расхождением кассы».

    python3 scripts/one_cashbox_2026_12.py            # показать, что будет
    python3 scripts/one_cashbox_2026_12.py --apply    # записать

Повторный запуск ничего не пишет, если остатков в старых кассах уже нет.
"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sqlmodel import Session, func, select  # noqa: E402

from app.db.session import engine  # noqa: E402
from app.models.cashbox_transaction import CashboxTransaction  # noqa: E402
from app.models.shift_open_log import ShiftOpenLog  # noqa: E402
from app.models.shift_report import ShiftReport  # noqa: E402

TARGET = "UNBOX 99"
OLD = ("Unbox One", "Unbox Uni")
from app.services.one_cashbox import TRANSFER_ADMIN_ID as ADMIN_ID  # noqa: E402 — отчёты пропускают эти строки
ADMIN_NAME = "Перенос кассы (решение владельца 03.12)"


def cash_balance(session: Session, branch: str) -> float:
    def total(kind: str) -> float:
        q = select(func.coalesce(func.sum(CashboxTransaction.amount), 0)).where(
            CashboxTransaction.type == kind,
            CashboxTransaction.payment_method == "cash",
            CashboxTransaction.branch == branch,
        )
        return float(session.exec(q).one() or 0)
    return round(total("income") - total("expense"), 2)


def main(apply: bool) -> None:
    now = datetime.utcnow()
    with Session(engine) as s:
        print(f"Сейчас в кассе {TARGET}: {cash_balance(s, TARGET):.2f} ₾ наличными")
        rows = []
        for old in OLD:
            bal = cash_balance(s, old)
            print(f"  {old}: {bal:.2f} ₾ наличными")
            if abs(bal) < 0.005:
                continue
            # Минус в старой кассе тоже переносим (обратным переводом): иначе он
            # останется висеть в кассе, которой больше нет.
            src, dst = (old, TARGET) if bal > 0 else (TARGET, old)
            amount = abs(bal)
            desc = f"Перевод: Наличные {src} → Наличные {dst} (одна касса с 01.12.2026)"
            rows.append(CashboxTransaction(type="expense", amount=amount, payment_method="cash", branch=src,
                                           description=desc, date=now, admin_id=ADMIN_ID, admin_name=ADMIN_NAME))
            rows.append(CashboxTransaction(type="income", amount=amount, payment_method="cash", branch=dst,
                                           description=desc, date=now, admin_id=ADMIN_ID, admin_name=ADMIN_NAME))
        # Незакрытая смена старой кассы (Uni открыта 30.11) — закрываем её с нулём:
        # её наличные ушли переводом в UNBOX 99. Иначе «смена не закрыта» висит
        # вечно: закрыть кассу закрытого центра с экрана больше нельзя.
        closes = []
        for old in OLD:
            last_open = s.exec(select(ShiftOpenLog).where(ShiftOpenLog.branch == old)
                               .order_by(ShiftOpenLog.opened_at.desc()).limit(1)).first()
            if not last_open:
                continue
            last_close = s.exec(select(ShiftReport)
                                .where((ShiftReport.branch == old) | (ShiftReport.branch.is_(None)))
                                .order_by(ShiftReport.shift_end.desc()).limit(1)).first()
            if last_close is None or last_close.shift_end < last_open.opened_at:
                closes.append(ShiftReport(
                    expected_balance=0.0, actual_balance=0.0, discrepancy=0.0, branch=old,
                    shift_start=last_open.opened_at, shift_end=now, admin_id=ADMIN_ID, admin_name=ADMIN_NAME,
                    notes="Касса закрыта: с 01.12.2026 одна касса — UNBOX 99, наличные перенесены переводом.",
                ))
        if not rows and not closes:
            print("Переносить нечего — в старых кассах наличных нет, незакрытых смен нет.")
            return
        for r in rows:
            print(f"  → {r.type:7} {r.amount:9.2f} ₾  {r.branch:10}  {r.description}")
        for c in closes:
            print(f"  → закрыть смену {c.branch} (открыта {c.shift_start:%d.%m %H:%M} UTC) с остатком 0")
        if not apply:
            print("Пробный запуск: ничего не записано. Для записи — --apply.")
            return
        for r in rows + closes:
            s.add(r)
        s.commit()
        print(f"Записано: переводов {len(rows)}, закрытых смен {len(closes)}.")
        for b in (TARGET,) + OLD:
            print(f"  теперь {b}: {cash_balance(s, b):.2f} ₾ наличными")


if __name__ == "__main__":
    main("--apply" in sys.argv)
