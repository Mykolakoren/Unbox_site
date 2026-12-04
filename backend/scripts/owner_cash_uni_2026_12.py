"""Выдано наличными Николаю: остаток кассы Uni (владелец 03.12.2026).

Владелец: «кассу с юни спиши из общей кассы, так как я ее взял на расходы и не
клал обратно. Так и напиши что мне выдано налом». Наличные Uni (840,50 ₾) 03.12
перенесены в UNBOX 99 переводом (scripts/one_cashbox_2026_12.py), но физически
их в кассе нет — их забрал владелец. Списываем расходом из UNBOX 99, категория
«Прочее» — как прежние записи «взял Николай».

Заодно: курьер 8 ₾ (03.12, Валентина) записан без кассы и выпал из остатка
UNBOX 99 — ставим ему кассу UNBOX 99 (сервер теперь делает так сам).

    python3 scripts/owner_cash_uni_2026_12.py            # показать
    python3 scripts/owner_cash_uni_2026_12.py --apply    # записать
Повторный запуск ничего не пишет.
"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sqlmodel import Session, func, select  # noqa: E402

from app.db.session import engine  # noqa: E402
from app.models.cashbox_transaction import CashboxTransaction  # noqa: E402
from app.services.one_cashbox import TRANSFER_ADMIN_ID  # noqa: E402

TARGET = "UNBOX 99"
MARK = "system:owner-cash-uni-2026-12-03"
DESC = ("Выдано наличными Николаю Кореню: остаток кассы Unbox Uni (840,50 ₾), "
        "взят на расходы UNBOX и в кассу не возвращался (запись по просьбе владельца 03.12)")
COURIER_ID = "7171bc73-1989-4b47-bd06-42c62b739ad9"


def cash_balance(s: Session, branch: str) -> float:
    def total(kind: str) -> float:
        q = select(func.coalesce(func.sum(CashboxTransaction.amount), 0)).where(
            CashboxTransaction.type == kind, CashboxTransaction.payment_method == "cash",
            CashboxTransaction.branch == branch)
        return float(s.exec(q).one() or 0)
    return round(total("income") - total("expense"), 2)


def main(apply: bool) -> None:
    with Session(engine) as s:
        # Сумма — ровно та, что пришла из Uni переводом.
        uni_in = s.exec(select(CashboxTransaction).where(
            CashboxTransaction.admin_id == TRANSFER_ADMIN_ID, CashboxTransaction.type == "income",
            CashboxTransaction.branch == TARGET, CashboxTransaction.description.like("%Unbox Uni%"))).first()
        assert uni_in is not None, "перевода из Uni не найдено"
        amount = round(float(uni_in.amount), 2)
        print(f"Сейчас в {TARGET}: {cash_balance(s, TARGET):.2f} ₾ наличными; из Uni пришло {amount:.2f} ₾")

        done = s.exec(select(CashboxTransaction).where(CashboxTransaction.admin_id == MARK)).first()
        courier = s.get(CashboxTransaction, COURIER_ID)
        fix_courier = courier is not None and not courier.branch and courier.payment_method == "cash"
        if done and not fix_courier:
            print("Уже записано — ничего не делаю.")
            return
        if not done:
            print(f"  → расход {amount:.2f} ₾ наличными из {TARGET}: {DESC}")
        if fix_courier:
            print(f"  → курьер {courier.amount:.2f} ₾ от {courier.date:%d.%m %H:%M}: касса «нет» → {TARGET}")
        if not apply:
            print("Пробный запуск: ничего не записано. Для записи — --apply.")
            return
        if not done:
            s.add(CashboxTransaction(
                type="expense", amount=amount, payment_method="cash", branch=TARGET,
                category_id="cat-other", description=DESC, date=datetime.utcnow(),
                admin_id=MARK, admin_name="Николай Корень (запись по его просьбе)",
            ))
        if fix_courier:
            courier.branch = TARGET
            s.add(courier)
        s.commit()
        print(f"Записано. Теперь в {TARGET}: {cash_balance(s, TARGET):.2f} ₾ наличными")


if __name__ == "__main__":
    main("--apply" in sys.argv)
