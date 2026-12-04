"""СТОРОЖ «сессии без кабинета» в шахматке CRM (владелец 05.10, этапы 1–2).

Встречи из Google-календаря (CRM-сессии без аренды) видны полупрозрачно;
своя аренда без сессии — полупрозрачно «нет сессии». Действия: привязать
к своей аренде (обновить существующую сессию) или снять кабинет — и
привязать ЭТУ же сессию, а не создавать вторую. Деньги — только через
обычное окно брони.

    python3 backend/tests/guard_crm_ghosts_2026_10.py
"""
import pathlib, sys
ROOT = pathlib.Path(__file__).parent.parent.parent
SRC = (ROOT / "src/components/crm/CrmChessboardView.tsx").read_text(encoding="utf-8")


def test_ghosts_only_unbooked_live_sessions():
    i = SRC.index("const ghostSessions = useMemo")
    body = SRC[i:i + 900]
    assert "sess.bookingId" in body and "CANCELLED_CLIENT" in body and "CANCELLED_THERAPIST" in body
    assert "utcNaiveToTbilisi(sess.date)" in body, "время сессии — UTC-naive → по Тбилиси"


def test_book_cabinet_links_existing_session_not_new():
    i = SRC.index("const handleBooked = async")
    body = SRC[i:i + 900]
    assert "ghostLinkRef.current" in body and "updateSession(ghost.sessionId, { bookingId, isBooked: true })" in body
    assert body.index("updateSession(ghost.sessionId") < body.index("createSessionResolvingCalendar"), \
        "сначала привязка существующей сессии, новая — только без «призрака»"
    assert "useEffect(() => { if (!bookSlot) ghostLinkRef.current = null; }, [bookSlot]);" in SRC, \
        "закрыли окно брони — привязка сбрасывается, следующая бронь чужую сессию не заберёт"


def test_series_for_calendar_session_only_on_exact_time():
    """05.10: у встречи из календаря серии не было (боялись задвоить первую встречу).
    04.12 (владелец): серия можно — сервер привязывает кабинет к существующей встрече
    клиента в то же время; но только если бронь начинается ровно во время встречи."""
    assert "const seriesAllowed = !presetClientId || presetSessionTime === slot.time;" in SRC
    assert "{seriesAllowed && <div>" in SRC, "выбор серии спрятан за проверкой точного времени"
    assert "time: ghostTarget.time }" in SRC, "время встречи передаётся в окно брони"
    assert SRC.count("presetSessionTime={ghostLinkRef.current?.time}") == 2, "оба места окна брони (экран и телефон)"
    routes = (ROOT / "backend/app/api/v1/bookings/routes.py").read_text(encoding="utf-8")
    assert "existing.booking_id = str(booking.id)" in routes and "same_day_existing" in routes, \
        "сервер серии больше не привязывает существующую встречу — серия у встречи из календаря задвоит её"


def test_own_booking_without_session_marked():
    assert "const noSession = isMine && linkedSessions.length === 0;" in SRC
    assert "(noSession ? ' · нет сессии' : '')" in SRC


def test_ghost_row_uses_table_cells():
    """05.10: плитки стояли абсолютными пикселями по SLOT_W и уезжали от колонок,
    когда таблица шире экрана (14:30 оказывалось на 13:30)."""
    assert "colSpan={x.span}" in SRC, "строка «без кабинета» — настоящими клетками таблицы"
    assert "absolute h-7" not in SRC, "абсолютное позиционирование плиток вернулось"
    assert "есть ваша аренда — привязать" in SRC


if __name__ == "__main__":
    f = 0
    for n, fn in sorted(globals().items()):
        if n.startswith("test_"):
            try: fn(); print(f"  ✓ {n}")
            except AssertionError as e: f += 1; print(f"  ✗ {n}: {e}")
    print("OK" if not f else f"УПАЛО: {f}"); sys.exit(1 if f else 0)
