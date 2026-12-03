"""СТОРОЖ: следов прежней структуры центров на сайте нет (владелец 03.12.2026:
«нужно убрать все артефакты прошлой структуры и офисов с сайта, чтобы не путаться
и не путать клиентов. Пересмотри все и везде»).

С 01.12 работает один центр — UNBOX 99. Палиашвили (Unbox One) и Абусеридзе
(Unbox Uni) закрыты, залы Neo School Unbox не сдаёт. Их данные остаются в базе
и в utils/data.ts только ради истории броней.

Что не должно сломаться:
  A  один список работающих центров (utils/activeCenters.ts): закрытые и Neo School
     в выборах и фильтрах не появляются; фильтр «по филиалам» при одном центре скрыт —
     в шахматках админа и специалиста, в бронях админа (компьютер и телефон),
     в «Моих бронях», в «Кабинетах» админки, в «Наших центрах» на телефоне;
  B  страница специалиста: сервер не отдаёт окна расписания в закрытых центрах
     (у специалистов в расписании остались окна в One и Uni — клиент видел их и мог
     записаться в закрытый центр) и не принимает запись туда; экран — тоже
     только работающие центры, легенда без One/Uni;
  C  анкета и профиль специалиста не предлагают закрытые центры, карточки
     каталога не пишут «капсула»; новое окно расписания — в UNBOX 99;
  D  тексты: группа — «нет подходящих кабинетов в этом центре», а не «только в Unbox Uni»;
     лист ожидания — «в этом центре»; кабинет специалиста — «UNBOX 99», а не
     «Unbox One · Uni · Neo»; «В календарь» берёт адрес из данных центра.

    python3 backend/tests/guard_old_structure_cleanup_2026_12.py
"""
import json
import os
import re
import subprocess
import sys
from datetime import date, timedelta
from uuid import uuid4

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ENVIRONMENT", "development")

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
OLD = ("Unbox One", "Unbox Uni", "Neo School", "Палиашвили", "Абусеридзе", "Сулаберидзе")


def _read(rel: str) -> str:
    return open(os.path.join(ROOT, rel), encoding="utf-8").read()


def _code(rel: str) -> str:
    """Исходник без комментариев — слово в пояснении не засчитывается за код."""
    src = _read(rel)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"\{/\*.*?\*/\}", "", src, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", src)


def _node(script: str):
    r = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert r.returncode == 0, f"node: {r.stderr[-500:]}"
    return json.loads(r.stdout.strip().splitlines()[-1])


# ── A ────────────────────────────────────────────────────────────────────────

def test_a_active_centers_list():
    """Сам список: считаем по данным центров (data.ts без импортов — node читает его как есть)."""
    out = _node("""
import { LOCATIONS } from './src/utils/data.ts';
const running = (l, d) => !l.openUntil || d <= l.openUntil.slice(0, 10);
const active = d => LOCATIONS.filter(l => l.id !== 'neo_school' && l.isActive !== false && running(l, d)).map(l => l.id);
console.log(JSON.stringify({ dec: active('2026-12-03'), nov: active('2026-11-29') }));
""")
    assert out["dec"] == ["unbox_99"], f"после закрытия работающим должен остаться один UNBOX 99: {out['dec']}"
    assert "unbox_one" in out["nov"] and "neo_school" not in out["nov"]
    helper = _code("src/utils/activeCenters.ts")
    assert "l.id !== 'neo_school' && l.isActive !== false && isLocationStillRunning(l.id, today)" in helper, \
        "общий список центров перестал отбрасывать закрытые или Neo School — логика разошлась с проверкой выше"
    assert "return activeLocations(today).length > 1;" in helper


def test_a_filters_hidden_with_one_center():
    places = {
        "src/components/crm/CrmChessboardView.tsx": "hasSeveralCenters() && [{ id: 'all', name: 'Все филиалы' }, ...activeLocations()]",
        "src/components/admin/AdminChessboardView.tsx": "hasSeveralCenters() && [{ id: 'all', name: 'Все' } as const, ...activeLocations()]",
        "src/pages/MyBookingsPage.tsx": "hasSeveralCenters()",
        "src/pages/mobile/admin/MobileAdminBookings.tsx": "hasSeveralCenters() && (",
        "src/pages/crm/CrmSchedule.tsx": "activeLocations().map(",
        "src/pages/mobile/crm/MobileCrmSchedule.tsx": "activeLocations().map(",
        "src/pages/mobile/MobilePlaces.tsx": "const locations = activeLocations();",
        "src/components/Specialists/SpecialistBookingChessboard.tsx": "activeLocations().map(",
    }
    for path, needle in places.items():
        assert needle in _code(path), f"{path}: выбор центра снова не из списка работающих (или не скрыт при одном центре)"
    admin = _code("src/pages/admin/Bookings.tsx")
    assert "const branches = () => activeLocations();" in admin and "{branches().length > 1 && <div data-branch-filter" in admin, \
        "в бронях админки снова фильтр по закрытым филиалам"
    cab = _code("src/pages/admin/Cabinets.tsx")
    assert "l.id !== 'neo_school' && isLocationStillRunning(l.id)" in cab and "locations={openLocations}" in cab, \
        "в «Кабинетах» админки снова кабинеты закрытых центров"
    assert "{tabs.length > 0 && <div role=\"group\" aria-label=\"Филиал\"" in cab
    m = _code("src/pages/mobile/admin/MobileAdminBookings.tsx")
    assert "'unbox_one'" not in m and "'unbox_uni'" not in m, "на телефоне админа снова кнопки One/Uni"


def test_a_review_fixes():
    """Ревизия 03.12: подбор кабинета в CRM-неделе; окно расписания в закрытом центре
    не прячется под «Онлайн»; фильтр из уведомления — только работающий центр;
    старые метки центров в анкете читаются как «очно, уточните центр»."""
    wk = _code("src/components/crm/CrmWeekGrid.tsx")
    assert "...LOCATIONS].map(l =>" not in wk and "hasSeveralCenters() && (" in wk, \
        "подбор кабинета для сессии снова предлагает закрытые центры"
    assert _code("src/pages/crm/CrmSchedule.tsx").count("closedCenterLabel(") >= 4
    assert _code("src/pages/mobile/crm/MobileCrmSchedule.tsx").count("closedCenterLabel(") >= 4, \
        "окно в закрытом центре снова показано как «Онлайн» — специалист не увидит, что его надо перенести"
    helper = _code("src/utils/activeCenters.ts")
    assert "закрыт, выберите другое место" in helper
    assert "activeLocations().some(l => l.id === r.locationId)) setMobileLocFilter" in _code("src/pages/MyBookingsPage.tsx")
    assert "const BRANCHES = activeLocations();" not in _code("src/pages/admin/Bookings.tsx")
    prof = _code("src/pages/crm/CrmProfile.tsx")
    legacy = prof[prof.index("const OFFLINE_LEGACY"):prof.index("const LOCATION_OPTIONS")]
    for tag in ("OFFLINE_UNBOX_ONE", "OFFLINE_UNBOX_UNI", "OFFLINE_NEO_SCHOOL"):
        assert tag in legacy, f"анкета со старой меткой {tag} снова пишет «отметьте хотя бы один формат»"


# ── B ────────────────────────────────────────────────────────────────────────

def _slots_world():
    from fastapi.testclient import TestClient
    from sqlmodel import Session
    import guard_staff_scope_2026_11 as S
    from app.db.session import get_session
    from app.main import app
    from app.models.location import Location
    from app.models.specialist import Specialist
    from app.models.specialist_schedule import SpecialistSchedule

    eng = S._engine()
    spec_id = uuid4()
    with Session(eng) as s:
        s.add(Location(id="unbox_99", name="UNBOX 99", address="Парнаваз Мепе, 99", open_from="2026-11-30"))
        s.add(Location(id="unbox_uni", name="Unbox Uni", address="—", open_until="2026-11-30"))
        s.add(Specialist(id=spec_id, first_name="Анна", last_name="Тест", is_verified=True, formats=["ONLINE"]))
        for dow in range(7):
            s.add(SpecialistSchedule(specialist_id=spec_id, day_of_week=dow, start_time="10:00", end_time="12:00",
                                     location_id="unbox_uni", is_available=True))
            s.add(SpecialistSchedule(specialist_id=spec_id, day_of_week=dow, start_time="14:00", end_time="16:00",
                                     location_id="unbox_99", is_available=True))
            s.add(SpecialistSchedule(specialist_id=spec_id, day_of_week=dow, start_time="18:00", end_time="19:00",
                                     location_id=None, is_available=True))
        s.commit()

    def _sess():
        with Session(eng) as s:
            yield s
    app.dependency_overrides[get_session] = _sess
    return TestClient(app), app, get_session, spec_id


def test_b_server_hides_closed_center_slots():
    c, app, dep, spec_id = _slots_world()
    try:
        d1 = date.today() + timedelta(days=2)
        d2 = d1 + timedelta(days=6)
        r = c.get(f"/api/v1/specialists/{spec_id}/available-slots?date_from={d1}&date_to={d2}")
        assert r.status_code == 200, (r.status_code, r.text[:200])
        locs = {s["location_id"] for s in r.json()}
        assert "unbox_uni" not in locs, "клиенту снова показаны окна специалиста в закрытом центре"
        assert "unbox_99" in locs and None in locs, f"пропали окна в работающем центре или онлайн: {locs}"
        # Запись в закрытый центр — отказ с понятным текстом; в работающий — проходит.
        body = {"client_name": "Гость", "client_phone": "+995500000000", "date": str(d1), "start_time": "10:00",
                "duration": 60, "location_id": "unbox_uni"}
        r = c.post(f"/api/v1/specialists/{spec_id}/appointments", json=body)
        assert r.status_code == 400 and "UNBOX 99" in r.text, f"запись в закрытый центр принята: {r.status_code} {r.text[:200]}"
        body.update(location_id="unbox_99", start_time="14:00")
        r = c.post(f"/api/v1/specialists/{spec_id}/appointments", json=body)
        assert r.status_code == 200, f"запись в работающий центр сломалась: {r.status_code} {r.text[:200]}"
    finally:
        app.dependency_overrides.pop(dep, None)


def test_b_specialist_page_screen():
    g = _code("src/components/Specialists/SpecialistBookingChessboardGrid.tsx")
    assert "activeLocations().forEach(loc => { if (centers.has(loc.id))" in g
    assert "OFFLINE_UNBOX_ONE" not in g and "OFFLINE_UNBOX_UNI" not in g
    assert "1 · Unbox One" not in g and "['O · Онлайн', ...activeLocations()" in g, "в легенде страницы специалиста снова One/Uni"
    assert "'unbox_one', 'unbox_uni', null" not in g, "демо-неделя снова в закрытых центрах"


# ── C ────────────────────────────────────────────────────────────────────────

def test_c_specialist_profiles_and_cards():
    for path, start, end in (
        ("src/pages/SpecialistProfilePage.tsx", "const PROFILE_LOCATIONS", "const monoLabel"),
        ("src/pages/crm/CrmProfile.tsx", "const LOCATION_OPTIONS", "interface ProfileData"),
        ("src/pages/mobile/crm/MobileCrmProfile.tsx", "const FORMAT_OPTIONS", "export function MobileCrmProfile"),
        ("src/pages/BecomeSpecialistPage.tsx", "const FORMATS", "const EMPTY_FORM"),
    ):
        src = _code(path)
        block = src[src.index(start):src.index(end)]
        for word in OLD:
            assert word not in block, f"{path}: снова предлагает закрытый центр «{word}»"
        assert "UNBOX_99" in block
    card = _code("src/components/Specialists/SpecialistCard.tsx")
    assert "'Капсула'" not in card and "Каб + Капс" not in card, "в карточке специалиста снова «капсула»"
    sched = _code("src/pages/crm/CrmSchedule.tsx")
    assert "location_id: 'unbox_uni'" not in sched and sched.count("location_id: 'unbox_99'") >= 2, \
        "новое окно расписания специалиста снова ставится в закрытый Uni"


# ── D ────────────────────────────────────────────────────────────────────────

def test_d_texts():
    step = _code("src/components/Wizard/ChessboardStep.tsx")
    assert "<b>Unbox Uni</b>" not in step and step.count("в этом центре нет подходящих кабинетов") == 2
    for path in ("src/components/Wizard/ChessboardStep.tsx", "src/components/admin/AdminChessboardView.tsx",
                 "src/components/crm/CrmChessboardView.tsx", "src/pages/MyBookingsPage.tsx"):
        src = _code(path)
        assert "в этом филиале освободится" not in src, f"{path}: лист ожидания снова «в этом филиале»"
    assert "Unbox One · Uni · Neo" not in _code("src/pages/crm/CrmLayout.tsx")
    assert "Unbox One · Uni · Neo" not in _code("src/pages/crm/CrmDashboard.tsx")
    for path in ("src/pages/MyBookingsPage.tsx", "src/components/Wizard/ConfirmationStep.tsx"):
        src = _code(path)
        assert "ул. Палиашвили 4" not in src and "Тбел Абусеридзе 38, Батуми" not in src, \
            f"{path}: «В календарь» снова со списком старых адресов"
        assert "${center.name}, ${center.address}, Батуми" in src
    assert "|| 'Unbox';" in _code("src/pages/MyBookingsPage.tsx") and "'Unbox One' : 'Unbox Uni'" not in _code("src/pages/MyBookingsPage.tsx")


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
    print("СТОРОЖ old-structure: OK" if not failures else f"СТОРОЖ old-structure УПАЛ ({failures}) — деплой НЕ выкатывать")
    sys.exit(1 if failures else 0)
