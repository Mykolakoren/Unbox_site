"""Одна касса UNBOX 99 (владелец 03.12.2026: «1 делай»).

С 01.12.2026 центр один — касса одна, «UNBOX 99». Кассы «Unbox One» и «Unbox Uni»
остаются в журнале как история; их наличные перенесены в UNBOX 99 разовым
переводом (scripts/one_cashbox_2026_12.py).

Здесь — два правила, общие для сервера:
  * новая операция с датой с 01.12 в кассу закрытого центра (вкладка, открытая
    до обновления сайта, старая ссылка) записывается в UNBOX 99 — деньги не
    ложатся молча в кассу, которую никто не смотрит;
  * строки разового переноса — не приход и не расход: их не считают отчёты
    периода (/cashbox/summary, /cashbox/analytics, аналитика владельца,
    утренняя сводка в Telegram). «Итоги дня» и так видят их переводом.
"""
from datetime import date, datetime, timedelta
from typing import Optional

ONE_CASHBOX_FROM = date(2026, 12, 1)
ONE_CASHBOX = "UNBOX 99"
CLOSED_CASHBOXES = ("Unbox One", "Unbox Uni")

# Отметка строк разового переноса (admin_id) — по ней отчёты их пропускают.
TRANSFER_ADMIN_ID = "system:one-cashbox-2026-12"

_TBILISI = timedelta(hours=4)


def cash_branch_for_new(branch: Optional[str], when_utc_naive: Optional[datetime]) -> Optional[str]:
    """Касса для НОВОЙ операции. Правку старых операций не трогаем.

    Без кассы (пусто) с 01.12 тоже пишем в UNBOX 99: касса одна, а операция
    «без филиала» выпадает из её остатка (курьер 8 ₾, 03.12 — владелец 03.12).
    """
    if when_utc_naive is None:
        return branch
    if branch and branch not in CLOSED_CASHBOXES:
        return branch
    if (when_utc_naive + _TBILISI).date() >= ONE_CASHBOX_FROM:
        return ONE_CASHBOX
    return branch


def is_one_cashbox_transfer(tx) -> bool:
    return (getattr(tx, "admin_id", None) or "") == TRANSFER_ADMIN_ID
