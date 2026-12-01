"""СТОРОЖ: закреплённый кабинет чужим показан занятым, своим — как есть (01.12.2026).

Решение владельца 01.12 про кабинет 1 в UNBOX 99: «показывай, но занятым для
других, кроме меня, Иры и Вали. А нам — реальные часы, которые заняты».
Раньше общая занятость (/bookings/public) отдавала настоящие брони кабинета 1
всем подряд, включая гостей.

Что не должно сломаться:
  A  гость, клиент, специалист и администратор другого филиала получают по
     кабинету «занято весь день» на каждый день окна — и ни одной настоящей брони;
  B  владелец, человек из списка кабинета и администратор его филиала получают
     настоящие брони, без «занято весь день»;
  C  остальные кабинеты у всех одинаковые — как раньше;
  D  «занято весь день» — обычная запись занятости: экранам не нужно ничего знать;
  E  правило стоит в самой ручке общей занятости и решается на сервере;
  F  экраны показывают кабинет (страница центра, шахматка специалистов), но к брони
     не предлагают: в списке сдаваемых его нет.

Без сети и боевой базы: SQLite в памяти.

    python3 backend/tests/guard_pinned_room_busy_2026_12.py
"""
import os
import sys
from datetime import datetime
from uuid import UUID, uuid4

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ENVIRONMENT", "development")

import guard_staff_scope_2026_11 as S  # noqa: E402 — тот же учебный мир

ROOT = os.path.join(os.path.dirname(__file__), "..", "app")
WINDOW = "?start_date=2026-12-10&end_date=2026-12-12"      # три дня


def _client():
    from fastapi.testclient import TestClient
    from sqlmodel import Session
    from app.db.session import get_session
    from app.main import app
    from app.models.booking import Booking
    from app.models.resource import Resource
    eng = S._engine()
    with Session(eng) as s:
        S._fill(s)
        room = s.get(Resource, "n99_1")
        room.allowed_user_ids = [str(S.OWNER), str(S.SPEC)]          # владелец и «Ира»
        s.add(room)
        common = dict(location_id="unbox_99", duration=60, status="confirmed", format="individual",
                      final_price=0.0, payment_method="balance")
        s.add(Booking(id=uuid4(), resource_id="n99_1", date=datetime(2026, 12, 11), start_time="14:00",
                      user_id="Николай@x.ge", user_uuid=S.OWNER, **common))
        s.add(Booking(id=uuid4(), resource_id="n99_2", date=datetime(2026, 12, 11), start_time="16:00",
                      user_id="Клиент@x.ge", user_uuid=S.CLIENT, **common))
        s.commit()

    def _sess():
        with Session(eng) as s:
            yield s
    app.dependency_overrides[get_session] = _sess
    return TestClient(app), app, get_session


def _head(uid):
    from app.core import security
    return {"Authorization": f"Bearer {security.create_access_token(uid)}"}


def _rows(c, headers=None):
    r = c.get("/api/v1/bookings/public" + WINDOW, headers=headers or {})
    assert r.status_code == 200, (r.status_code, r.text[:200])
    data = r.json()
    return ([b for b in data if b["resource_id"] == "n99_1"], [b for b in data if b["resource_id"] != "n99_1"])


def test_a_outsiders_see_busy_all_day():
    c, app, dep = _client()
    try:
        for who, headers in (("гость", None), ("клиент", _head(S.CLIENT)), ("администратор другого филиала", _head(S.EGOR)),
                             ("администратор «только просмотр»", _head(S.LIZA))):
            pinned, _ = _rows(c, headers)
            assert len(pinned) == 3, f"{who}: по закреплённому кабинету {len(pinned)} записей, ждали «занято» на каждый из трёх дней"
            # «Весь день» = рабочие часы, которые рисуют сетки сайта (9:00–22:00): запись с
            # началом в 00:00 они не рисовали вовсе, и кабинет выглядел свободным.
            assert all(b["start_time"] == "09:00" and b["duration"] == 780 and b["status"] == "confirmed" for b in pinned), \
                f"{who}: закреплённый кабинет не «занят весь день»: {pinned}"
            assert not any(b["start_time"] == "14:00" for b in pinned), f"{who}: видна настоящая бронь закреплённого кабинета"
            assert sorted(b["date"][:10] for b in pinned) == ["2026-12-10", "2026-12-11", "2026-12-12"], pinned
    finally:
        app.dependency_overrides.pop(dep, None)


def test_b_insiders_see_real_hours():
    c, app, dep = _client()
    try:
        for who, uid in (("владелец", S.OWNER), ("человек из списка кабинета", S.SPEC), ("администратор филиала", S.VALYA)):
            pinned, _ = _rows(c, _head(uid))
            assert [(b["date"][:10], b["start_time"], b["duration"]) for b in pinned] == [("2026-12-11", "14:00", 60)], \
                f"{who} не видит настоящую занятость закреплённого кабинета: {pinned}"
    finally:
        app.dependency_overrides.pop(dep, None)


def test_c_other_rooms_same_for_everyone():
    c, app, dep = _client()
    try:
        seen = []
        for headers in (None, _head(S.CLIENT), _head(S.OWNER), _head(S.VALYA)):
            _, rest = _rows(c, headers)
            seen.append(sorted((b["resource_id"], b["date"][:10], b["start_time"], b["duration"]) for b in rest))
        assert seen[0] == seen[1] == seen[2] == seen[3] and ("n99_2", "2026-12-11", "16:00", 60) in seen[0], \
            f"занятость обычных кабинетов зависит от того, кто смотрит: {seen}"
    finally:
        app.dependency_overrides.pop(dep, None)


def test_d_busy_rows_are_plain_occupancy_rows():
    c, app, dep = _client()
    try:
        first, _ = _rows(c, None)
        again, _ = _rows(c, _head(S.CLIENT))
        ids = sorted(b["id"] for b in first)
        assert ids == sorted(b["id"] for b in again), "номера записей «занято» меняются от запроса к запросу — экраны будут мигать"
        assert len(set(ids)) == 3 and all(UUID(i) for i in ids)
        need = {"id", "resource_id", "location_id", "date", "start_time", "duration", "status", "format", "is_re_rent_listed", "created_at"}
        assert need <= set(first[0]), f"в записи «занято» не хватает полей обычной занятости: {need - set(first[0])}"
        assert first[0]["location_id"] == "unbox_99"
        assert "user_id" not in first[0] and "user_uuid" not in first[0], "в общей занятости появились данные человека"
    finally:
        app.dependency_overrides.pop(dep, None)


def test_d_busy_block_matches_the_grid_hours():
    """Сетки сайта рисуют день 9:00–22:00 — «занято» должно накрывать ровно их."""
    from app.services.staff_scope import PINNED_BUSY_MINUTES, PINNED_BUSY_START
    grid = open(os.path.join(ROOT, "..", "..", "src", "pages", "mobile", "dayGridModel.ts"), encoding="utf-8").read()
    assert "export const GRID_START_MIN = 9 * 60;" in grid and "export const GRID_END_MIN = 22 * 60;" in grid, \
        "сетка дня сменила рабочие часы — «занято весь день» у закреплённого кабинета нужно привести к ним"
    assert PINNED_BUSY_START == "09:00" and PINNED_BUSY_MINUTES == (22 - 9) * 60


def test_e_rule_lives_on_the_server():
    routes = open(os.path.join(ROOT, "api", "v1", "bookings", "routes.py"), encoding="utf-8").read()
    fn = routes[routes.index("def read_public_bookings("):routes.index("# ─── External events from Google Calendar")]
    assert "viewer: Optional[User] = Depends(deps.get_optional_current_user)," in fn
    assert "return public_occupancy_for_viewer(session, viewer, [enrich_booking_status(b) for b in bookings], s_date, e_date)" in fn, \
        "общая занятость снова отдаёт настоящие брони закреплённого кабинета всем"
    scope = open(os.path.join(ROOT, "services", "staff_scope.py"), encoding="utf-8").read()
    ins = scope[scope.index("def pinned_room_insider("):scope.index("def public_occupancy_for_viewer(")]
    assert 'if viewer.role == "owner":' in ins and "allowed_user_ids" in ins and "staff_ids" in ins, \
        "«свои» для закреплённого кабинета — владелец, список кабинета и администраторы филиала"
    occ = scope[scope.index("def public_occupancy_for_viewer("):scope.index("# ── Правило 2: администраторы филиала")]
    assert "out = [b for b in rows if b.resource_id not in hidden_ids]" in occ, \
        "настоящие брони закреплённого кабинета должны убираться из ответа, а не прятаться на экране"


def test_f_screens_show_the_room_as_busy():
    """Экраны: кабинет виден, но не предлагается к брони."""
    src = os.path.join(ROOT, "..", "..", "src")
    access = open(os.path.join(src, "utils", "roomAccess.ts"), encoding="utf-8").read()
    assert "export const PINNED_ROOMS" in access and "{ id: 'unbox_99_room_1', name: 'Кабинет 1', locationId: 'unbox_99' }" in access
    rentable = open(os.path.join(src, "utils", "data.ts"), encoding="utf-8").read()
    assert "unbox_99_room_1" not in rentable, \
        "закреплённый кабинет попал в список сдаваемых — мастер брони и сетка на телефоне начнут его предлагать"
    page = open(os.path.join(src, "pages", "LocationDetailsPage.tsx"), encoding="utf-8").read()
    assert "PINNED_ROOMS.filter(r => r.locationId === id)" in page and "data-pinned-rooms" in page and "— занят.</b>" in page, \
        "на странице центра не сказано, что закреплённый кабинет есть и занят"
    assert ".filter(r => r.locationId === id && r.isActive !== false && !isPinnedRoom(r))" in page, \
        "закреплённый кабинет попал в список с ценой и кнопкой «Забронировать»"
    chess = open(os.path.join(src, "components", "crm", "CrmChessboardView.tsx"), encoding="utf-8").read()
    block = chess[chess.index("const filteredResources = useMemo(() =>"):chess.index("[resourcesByFilter, selectedDate, bookingsOnDate]")]
    assert "canBookRoomFor(" not in block, \
        "шахматка специалистов снова прячет закреплённый кабинет от чужих — владелец просил показывать его занятым"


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
                import traceback
                print(f"  ✗ {name}: {exc!r}"[:600])
                traceback.print_exc(limit=4)
    print("СТОРОЖ pinned-room-busy: OK" if not failures else f"СТОРОЖ pinned-room-busy УПАЛ ({failures}) — деплой НЕ выкатывать")
    sys.exit(1 if failures else 0)
