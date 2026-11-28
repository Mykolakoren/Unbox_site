"""СТОРОЖ public-occupancy — список занятого времени не обрезается молча (28.11.2026).

Все экраны (сетка «Свободно», шахматки, оформление) рисуют занятость по
GET /bookings/public — брони на 60 дней вперёд. Сервер отдавал не больше 1000
строк БЕЗ порядка: Postgres возвращает такие строки в порядке вставки, поэтому
за потолком первыми пропали бы САМЫЕ НОВЫЕ брони — только что занятое время
выглядело бы свободным, человек выбирал бы его и получал отказ на оформлении.
На 28.11 в списке было 570 строк; ту же ошибку у админского списка уже чинили
(read_bookings: «the most recently-added recurring bookings silently fell off»).

Что ловит:
  * ответ отсортирован по дате и времени — если потолок когда-нибудь достигнут,
    отрезается дальний конец окна, а не свежие брони;
  * потолок выше физического предела окна (4 кабинета × 13 часов × 61 день);
  * достижение потолка пишется в журнал — обрезка не бывает молчаливой.

Без сети и без боевой базы (SQLite в памяти).

    python3 backend/tests/guard_public_occupancy_cap_2026_11.py
"""
import os
import re
import sys
from datetime import datetime, timedelta
from uuid import uuid4

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("ENVIRONMENT", "development")

ROUTES = os.path.join(os.path.dirname(__file__), "..", "app", "api", "v1", "bookings", "routes.py")


def _engine():
    from sqlalchemy.pool import StaticPool
    from sqlmodel import SQLModel, create_engine
    import app.models  # noqa: F401 — регистрирует все таблицы
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(eng)
    return eng


def _booking(day: datetime, n: int):
    from app.models.booking import Booking
    return Booking(id=uuid4(), resource_id=f"room_{n % 4}", location_id="x", date=day,
                   start_time=f"{9 + n % 12:02d}:00", duration=60, status="confirmed", final_price=20,
                   payment_method="balance", format="individual", user_id="someone@x.ge", user_uuid=None)


def test_fresh_bookings_survive_a_long_list():
    """1100 давно созданных броней на дальние дни и 50 только что созданных на
    завтра. Раньше (1000 строк в порядке вставки) все 50 свежих выпадали."""
    from fastapi.testclient import TestClient
    from sqlmodel import Session
    from app.db.session import get_session
    from app.main import app

    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    eng = _engine()
    with Session(eng) as s:
        for i in range(1100):
            s.add(_booking(today + timedelta(days=10 + i % 40), i))
        s.commit()
        fresh = [_booking(today + timedelta(days=1), i) for i in range(50)]
        for b in fresh:
            s.add(b)
        s.commit()
        fresh_ids = {str(b.id) for b in fresh}

    def _sess():
        with Session(eng) as s:
            yield s
    app.dependency_overrides[get_session] = _sess
    try:
        r = TestClient(app).get("/api/v1/bookings/public")
    finally:
        app.dependency_overrides.pop(get_session, None)
    assert r.status_code == 200, (r.status_code, r.text[:200])
    rows = r.json()
    assert len(rows) == 1150, f"список занятости обрезан: {len(rows)} строк из 1150"
    missing = fresh_ids - {row["id"] for row in rows}
    assert not missing, f"из списка занятости выпали свежие брони: {len(missing)} из 50 — занятое выглядит свободным"
    keys = [(row["date"], row["start_time"]) for row in rows]
    assert keys == sorted(keys), "список занятости не по порядку дат — при обрезке пропадёт что попало"


def test_cap_is_above_what_the_window_can_hold():
    src = open(ROUTES, encoding="utf-8").read()
    m = re.search(r"^PUBLIC_BOOKINGS_CAP\s*=\s*(\d+)", src, re.M)
    assert m, "у списка занятости нет названного потолка (PUBLIC_BOOKINGS_CAP)"
    cap = int(m.group(1))
    physical = 4 * 13 * 61  # 4 кабинета UNBOX 99 × часы работы 9–22 × дни окна (60 + сегодняшний)
    assert cap > physical, f"потолок {cap} ниже того, что помещается в окно ({physical} часовых броней)"
    fn = src[src.index("def read_public_bookings("):]
    fn = fn[:fn.index("\n@router.")]
    assert ".order_by(Booking.date, Booking.start_time, Booking.id)" in fn, \
        "список занятости без порядка — за потолком пропадут самые новые брони"
    assert ".limit(PUBLIC_BOOKINGS_CAP)" in fn and ".limit(1000)" not in fn
    assert "logger.warning(" in fn and "PUBLIC_BOOKINGS_CAP" in fn[fn.index("logger.warning("):], \
        "обрезка списка занятости снова молчаливая"


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"  ✗ {name}: {exc!r}"[:400])
    print("СТОРОЖ public-occupancy: OK" if not failures else f"СТОРОЖ public-occupancy УПАЛ ({failures}) — деплой НЕ выкатывать")
    sys.exit(1 if failures else 0)
