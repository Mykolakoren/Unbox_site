"""СТОРОЖ crm-sessions-last-week — «Сессии» в CRM видят прошлую неделю (01.12.2026).

Владелец 01.12.2026: «не вижу в CRM прошлой недели». Страница /crm/sessions
(компьютер) грузила сессии только с 1-го числа выбранного месяца. 1-го декабря
список «прошли» был пуст, а неделя 23–29 ноября (узкий экран, стрелка «←»)
показывалась пустой — данных за неё просто не запрашивали.

Что ловит (по тексту src/pages/crm/CrmSessions.tsx):
  * загрузка начинается не позже начала недели, которую листают стрелками;
  * в текущем месяце список «прошли» берёт ещё и прошлые 7 дней (listFrom);
  * загрузка с запасом в сутки — сессии в базе по UTC, дни на экране по Батуми;
  * итоги месяца по-прежнему считаются только по дням выбранного месяца.

    python3 backend/tests/guard_crm_sessions_last_week_2026_12.py
"""
import os
import sys

SRC = os.path.join(os.path.dirname(__file__), "..", "..", "src", "pages", "crm", "CrmSessions.tsx")


def _fails() -> list:
    code = open(SRC, encoding="utf-8").read()
    fails = []

    if "const dateFrom = monthStart;" in code:
        fails.append("загрузка снова начинается с 1-го числа месяца — прошлая неделя пропадёт")
    if "startOfWeek(weekAnchor" not in code or "weekFrom < listFrom" not in code:
        fails.append("загрузка не учитывает неделю, которую листают стрелками")
    if "addDays(new Date(), -7)" not in code or "isCurrentMonth" not in code:
        fails.append("в текущем месяце список «прошли» не берёт прошлые 7 дней")
    if "day >= listFrom && day <= monthEnd" not in code:
        fails.append("список «прошли» отсекает по началу месяца, а не по listFrom")
    if "-1), 'yyyy-MM-dd')" not in code:
        fails.append("нет запаса в сутки на разницу UTC и Батуми")
    if "return day >= monthStart && day <= monthEnd;" not in code:
        fails.append("итоги месяца больше не отсекаются по месяцу — в декабрь попадёт ноябрь")
    return fails


def test_crm_sessions_show_last_week():
    fails = _fails()
    assert not fails, "; ".join(fails)


def main() -> int:
    fails = _fails()
    if fails:
        print("СТОРОЖ crm-sessions-last-week: ПРОВАЛ")
        for f in fails:
            print("  -", f)
        return 1
    print("СТОРОЖ crm-sessions-last-week: ок")
    return 0


if __name__ == "__main__":
    sys.exit(main())
