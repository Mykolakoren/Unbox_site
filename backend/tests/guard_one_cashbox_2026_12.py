"""СТОРОЖ: одна касса UNBOX 99 (владелец 03.12.2026: «1 делай»).

С 01.12 центр один — касса одна. Остатки наличных касс «Unbox One» и «Unbox Uni»
перенесены в «UNBOX 99» разовым переводом (scripts/one_cashbox_2026_12.py).

Что не должно сломаться:
  A  новая операция — в UNBOX 99: окна кассы на компьютере и телефоне предлагают
     и подставляют только её; деньги по любой брони (и по старой в Uni) — в неё;
     смена закрывается по ней, даже если на экране открыт журнал старой кассы;
  B  сервер сам переводит НОВУЮ операцию с датой с 01.12 из кассы закрытого
     центра в UNBOX 99 (вкладка, открытая до обновления сайта); до 01.12 и при
     правке старой операции касса не меняется;
  C  «Итоги дня» до 01.12 — как раньше (One и Uni), с 01.12 — UNBOX 99;
  D  строки переноса — перевод, а не приход и не расход: «Итоги дня»,
     итоги периода, аналитика кассы и владельца, утренняя сводка их не считают;
     остаток кассы UNBOX 99 после переноса = перенесённые наличные;
  E  история видна: фильтры журнала знают старые кассы.

    python3 backend/tests/guard_one_cashbox_2026_12.py
"""
import os
import re
import sys
from datetime import date, datetime
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ENVIRONMENT", "development")

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")


def _read(rel: str) -> str:
    return open(os.path.join(ROOT, rel), encoding="utf-8").read()


def _code(rel: str) -> str:
    src = _read(rel)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"\{/\*.*?\*/\}", "", src, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", src)


# ── A ────────────────────────────────────────────────────────────────────────

def test_a_screens_offer_only_unbox99():
    util = _code("src/utils/cashBranch.ts")
    assert "export const CASH_BRANCHES = ['UNBOX 99'] as const;" in util
    assert "export const CASH_BRANCHES_HISTORY = ['UNBOX 99', 'Unbox One', 'Unbox Uni'] as const;" in util
    assert "if (CASH_BRANCHES.length === 1) return CASH_BRANCHES[0];" in util, \
        "деньги по старой брони снова ищут кассу закрытого центра"
    for path in ("src/components/admin/cashbox/OpenShiftModal.tsx", "src/components/admin/cashbox/EndShiftModal.tsx",
                 "src/components/admin/modals/AddFundsModal.tsx"):
        src = _code(path)
        assert "const BRANCHES: readonly string[] = CASH_BRANCHES;" in src and "'Unbox One'" not in src, \
            f"{path}: новая операция или смена снова в кассу закрытого центра"
        assert "DEFAULT_CASH_BRANCH" in src
    for path in ("src/components/admin/cashbox/EndShiftModal.tsx", "src/components/admin/cashbox/OpenShiftModal.tsx"):
        assert "branch && BRANCHES.includes(branch) ? branch" in _code(path), \
            f"{path}: журнал старой кассы на экране снова открывает/закрывает её смену"
    add = _code("src/components/admin/cashbox/AddCashboxTransactionModal.tsx")
    assert "...CASH_BRANCHES.map(id =>" in add and "{ id: 'Unbox One'" not in add
    assert "CASH_BRANCHES.length === 1 ? DEFAULT_CASH_BRANCH" in _code("src/components/admin/modals/AssignSubscriptionModal.tsx")
    assert "CASH_BRANCHES.length === 1 ? CASH_BRANCHES[0] : ''" in _code("src/pages/mobile/admin/TopupSheet.tsx")
    fin = _code("src/pages/mobile/admin/MobileAdminFinance.tsx")
    assert "if (CASH_BRANCHES.length === 1 && branch !== CASH_BRANCHES[0]) { setBranch(CASH_BRANCHES[0]); setCloseShiftOpen(true); }" in fin
    assert "const branchOptions: string[] = initial ? [...CASH_BRANCHES_HISTORY, 'Neo School'] : [...CASH_BRANCHES];" in fin, \
        "на телефоне новую операцию снова можно записать в старую кассу"
    desk = _code("src/pages/admin/Finance.tsx")
    assert "{CASH_BRANCHES.map(b => <option key={b} value={b}>{b}</option>)}" in desk
    assert "includes(p.selectedBranch) ? p.selectedBranch : ''" in desk, \
        "корректировка остатка снова уходит в старую кассу, когда на экране её журнал"


# ── B ────────────────────────────────────────────────────────────────────────

def test_b_server_moves_new_operation_to_unbox99():
    from app.services.one_cashbox import cash_branch_for_new
    assert cash_branch_for_new("Unbox One", datetime(2026, 12, 3, 8, 0)) == "UNBOX 99"
    assert cash_branch_for_new("Unbox Uni", datetime(2026, 11, 30, 21, 0)) == "UNBOX 99", "01.12 01:00 по Тбилиси — уже декабрь"
    assert cash_branch_for_new("Unbox Uni", datetime(2026, 11, 30, 19, 0)) == "Unbox Uni", "30.11 23:00 по Тбилиси — ещё ноябрь"
    # 03.12: касса одна — операция «без кассы» с 01.12 тоже ложится в UNBOX 99
    # (курьер 8 ₾ выпал из остатка); до 01.12 — как было.
    assert cash_branch_for_new(None, datetime(2026, 12, 3)) == "UNBOX 99", "операция без кассы выпала из остатка UNBOX 99"
    assert cash_branch_for_new("", datetime(2026, 12, 3)) == "UNBOX 99"
    assert cash_branch_for_new(None, datetime(2026, 11, 20)) is None, "старые операции без кассы не трогаем"
    assert cash_branch_for_new("Neo School", datetime(2026, 12, 3)) == "Neo School"
    src = _read("backend/app/api/v1/cashbox/transactions.py")
    create = src[src.index("def create_transaction("):]
    create = create[:create.index("\n@router.")]
    assert "branch=cash_branch_for_new(payload.branch, _normalise_tx_date(payload.date))," in create
    assert "cash_branch_for_new" not in src[src.index("def update_transaction("):] if "def update_transaction(" in src else True, \
        "правка старой операции не должна менять её кассу — остатки старых касс уже перенесены"


# ── C, D ─────────────────────────────────────────────────────────────────────

def _world():
    from sqlmodel import Session
    import guard_staff_scope_2026_11 as S
    from app.models.cashbox_transaction import CashboxTransaction
    from app.services.one_cashbox import TRANSFER_ADMIN_ID

    eng = S._engine()
    s = Session(eng)

    def tx(when, amount, branch, type="income", method="cash", admin="a1", desc=None):
        s.add(CashboxTransaction(type=type, amount=amount, payment_method=method, branch=branch, date=when,
                                 admin_id=admin, admin_name="Админ", description=desc))
    tx(datetime(2026, 11, 20, 8), 300, "Unbox One")
    tx(datetime(2026, 11, 20, 9), 500, "Unbox Uni")
    tx(datetime(2026, 12, 3, 6), 40, "UNBOX 99")                     # обычный приход 03.12
    when = datetime(2026, 12, 3, 9)
    for old, amt in (("Unbox One", 300.0), ("Unbox Uni", 500.0)):    # ровно как пишет скрипт
        d = f"Перевод: Наличные {old} → Наличные UNBOX 99 (одна касса с 01.12.2026)"
        tx(when, amt, old, type="expense", admin=TRANSFER_ADMIN_ID, desc=d)
        tx(when, amt, "UNBOX 99", type="income", admin=TRANSFER_ADMIN_ID, desc=d)
    s.commit()
    return s


def test_c_day_summary_by_date():
    from app.services.day_summary import compute_day_summary, cash_branches_on
    assert cash_branches_on(date(2026, 11, 30)) == ("Unbox One", "Unbox Uni")
    assert cash_branches_on(date(2026, 12, 1)) == ("UNBOX 99",)
    s = _world()
    nov = compute_day_summary(s, date(2026, 11, 20), now_utc=datetime(2026, 11, 21, 9))
    assert [b["branch"] for b in nov["branches"]][:2] == ["Unbox One", "Unbox Uni"], "история до 01.12 изменилась"
    dec = compute_day_summary(s, date(2026, 12, 3), now_utc=datetime(2026, 12, 3, 16))
    names = [b["branch"] for b in dec["branches"]]
    assert names[0] == "UNBOX 99", f"касса UNBOX 99 не первая в итогах дня: {names}"
    s.close()


def test_d_transfer_is_not_income():
    from app.services.day_summary import compute_day_summary, is_transfer
    from app.models.cashbox_transaction import CashboxTransaction
    from app.api.v1.cashbox.transactions import get_period_summary
    from app.api.v1.cashbox.shifts import get_analytics, _lifetime_cash
    from app.api.v1.analytics import compute_owner_analytics
    from sqlmodel import select
    s = _world()
    rows = s.exec(select(CashboxTransaction).where(CashboxTransaction.description.like("Перевод:%"))).all()
    assert len(rows) == 4 and all(is_transfer(r) for r in rows), "строки переноса не узнаются как перевод"
    dec = compute_day_summary(s, date(2026, 12, 3), now_utc=datetime(2026, 12, 3, 16))
    assert dec["total"]["income"]["total"] == 40, f"перенос попал в «Пришло за день»: {dec['total']['income']}"
    assert dec["total"]["transfer"]["count"] == 4
    user = SimpleNamespace(id="x", role="owner", permissions=[])
    summ = get_period_summary(session=s, current_user=user, date_from="2026-12-01", date_to="2026-12-31", branch=None)
    assert summ["income"] == 40 and summ["expense"] == 0, f"перенос попал в итоги периода: {summ}"
    an = get_analytics(session=s, current_user=user, date_from="2026-12-01", date_to="2026-12-31")
    total_in = an.get("total_income", an.get("totalIncome"))
    assert total_in == 40, f"перенос попал в аналитику кассы: {an}"
    owner = compute_owner_analytics(s, datetime(2026, 12, 1), datetime(2027, 1, 1), 31)
    assert "Перенос кассы" not in str(owner) and "system:one-cashbox" not in str(owner), "перенос — «админ» в аналитике владельца"
    assert round(_lifetime_cash(s, "UNBOX 99"), 2) == 840.0, "остаток UNBOX 99 ≠ перенесённые наличные + приход"
    assert round(_lifetime_cash(s, "Unbox One"), 2) == 0 and round(_lifetime_cash(s, "Unbox Uni"), 2) == 0
    tg = _read("backend/app/api/v1/telegram.py")
    assert "if is_one_cashbox_transfer(t):\n            continue" in tg, "утренняя сводка снова считает перенос приходом"
    s.close()


def test_d_script_marks_rows():
    src = _read("backend/scripts/one_cashbox_2026_12.py")
    assert "from app.services.one_cashbox import TRANSFER_ADMIN_ID as ADMIN_ID" in src, \
        "скрипт пишет перенос без отметки — отчёты посчитают его приходом"
    assert 'desc = f"Perевод' not in src and 'desc = f"Перевод: Наличные {src} → Наличные {dst}' in src
    assert 'if not apply:' in src and 'main("--apply" in sys.argv)' in src, "скрипт пишет без --apply"


# ── E ────────────────────────────────────────────────────────────────────────

def test_e_history_filters():
    assert "const BRANCHES: readonly string[] = CASH_BRANCHES_HISTORY;" in _code("src/pages/admin/Finance.tsx")
    assert "const BRANCHES: readonly string[] = CASH_BRANCHES_HISTORY;" in _code("src/components/admin/cashbox/CashboxTransactionTable.tsx")
    assert "const BRANCHES = ['all', ...CASH_BRANCHES_HISTORY, 'Neo School'] as const;" in _code("src/pages/mobile/admin/MobileAdminFinance.tsx")


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except AssertionError as exc:
                failures += 1
                print(f"  ✗ {name}: {exc}"[:700])
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"  ✗ {name}: {exc!r}"[:700])
    print("СТОРОЖ one-cashbox: OK" if not failures else f"СТОРОЖ one-cashbox УПАЛ ({failures}) — деплой НЕ выкатывать")
    sys.exit(1 if failures else 0)
