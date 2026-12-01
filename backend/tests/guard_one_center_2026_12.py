"""СТОРОЖ: один центр и «только просмотр броней» на экранах (01.12.2026).

Решения владельца 01.12: «с сегодняшнего дня мы закрыли Uni… основной центр —
UNBOX 99», нужно короткое объявление и «как найти»; другим администраторам —
«только на просмотр и только информации о бронях, финансы скрываем и всё
остальное тоже». Серверную часть доступа держит guard_view_only_reads_2026_12.py,
здесь — то, что видит человек.

Что не должно сломаться:
  A  объявление стоит и на первом экране сайта (выбор «клиент / специалист» —
     общей шапки там нет), и над шапкой остальных открытых страниц; оно само
     пропадает после срока и не меняет высоту липкой шапки;
  B  вошедший видит окно «Unbox переехал» один раз — и тот, кто закрыл ноябрьское;
  C  на открытых страницах нет адресов закрытых центров: описание сайта для
     поисковиков, подвал главной, анкета специалиста;
  D  адрес и ссылка на карту — в одном месте; ссылка ведёт в точку дома по координатам,
     а не ищет адрес текстом (так она приводила не туда); «Как найти» — без кода двери;
  E  экран узнаёт «только просмотр» так же, как сервер;
  F  такому администратору из админки открыто одно расписание броней — на
     компьютере и на телефоне, любой другой раздел уводит туда;
  G  денежных меток «к оплате» у него нет: балансы клиентов ему не отдаются,
     и экран посчитал бы каждую бронь долгом.

    python3 backend/tests/guard_one_center_2026_12.py
"""
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")


def _read(rel: str) -> str:
    return open(os.path.join(ROOT, rel), encoding="utf-8").read()


def _code(rel: str) -> str:
    """Исходник без комментариев — чтобы слово в пояснении не засчитывалось за код."""
    src = _read(rel)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", src)


OLD_PLACES = ("Палиашвили", "Абусеридзе", "Unbox One", "Unbox Uni")


def test_a_notice_on_first_screen_and_over_header():
    notice = _code("src/components/public/CenterNotice.tsx")
    assert "UNBOX&nbsp;99" in notice and "Абусеридзе закрыт" in notice and "UNBOX_99_MAP_URL" in notice, \
        "в объявлении нет главного: какой центр работает, какой закрыт и как найти"
    assert "if (new Date().toISOString().slice(0, 10) > CENTER_NOTICE_UNTIL) return null;" in notice, \
        "объявление не пропадает само — через год оно всё ещё будет «новостью»"
    assert "position: 'sticky'" not in notice and "position: 'fixed'" not in notice, \
        "полоса объявления прилипла — она закроет шапку и собьёт липкие колонки страниц"
    landing = _code("src/components/landing/GridHouseLanding.tsx")
    gate = landing[landing.index("function WelcomeGate("):landing.index("function GateColumn(")]
    assert "<CenterNotice />" in gate, \
        "на первом экране сайта (выбор «клиент / специалист») объявления нет — а общей шапки там нет тоже"
    header = _code("src/components/public/PublicHeader.tsx")
    assert header.index("<CenterNotice />") < header.index("<header"), "объявление должно стоять НАД шапкой, а не внутри неё"
    until = _code("src/utils/centerNotice.ts")
    assert re.search(r"CENTER_NOTICE_UNTIL = '20\d\d-\d\d-\d\d'", until)


def test_b_window_for_signed_in_people():
    move = _code("src/components/MoveNotice.tsx")
    assert "const ACK_KEY = 'unbox_move_notice_2026_12';" in move, \
        "у окна прежняя отметка «прочитал» — кто закрыл ноябрьское «переезжаем», не узнает, что старые центры закрыты"
    assert "Unbox переехал" in move and "Центры на Палиашвили и на Абусеридзе закрыты" in move
    assert "UNBOX_99_MAP_URL" in move and "UNBOX_99_ADDRESS" in move, "в окне нет адреса или ссылки на карту"
    assert "const SHOW_UNTIL = CENTER_NOTICE_UNTIL;" in move, "у окна и полосы разные сроки показа"
    assert "30 ноября" not in move and "переезжает" not in move, "в окне остался ноябрьский текст"


def test_c_no_closed_centers_on_public_pages():
    html = _read("index.html")
    for word in OLD_PLACES:
        assert word not in html, f"в описании сайта для поисковиков остался закрытый центр: {word}"
    assert html.count("Парнаваз Мепе") >= 4, "в описании сайта нет адреса UNBOX 99"
    landing = _code("src/components/landing/GridHouseLanding.tsx")
    footer = landing[landing.index("<footer"):landing.index("function ContactBlock(")]
    for word in OLD_PLACES:
        assert word not in footer, f"в подвале главной остался закрытый центр: {word}"
    assert 'label="UNBOX 99"' in footer and "UNBOX_99_MAP_URL" in footer
    assert "2 центра" not in landing, "на главной всё ещё «2 центра в Батуми»"
    form = _code("src/pages/BecomeSpecialistPage.tsx")
    formats = form[form.index("const FORMATS"):form.index("const EMPTY_FORM")]
    for word in ("Палиашвили", "Абусеридзе"):
        assert word not in formats, f"анкета специалиста предлагает принимать в закрытом центре: {word}"
    assert "OFFLINE_UNBOX_99" in formats


def _node(script: str) -> str:
    import subprocess
    r = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert r.returncode == 0, f"node: {r.stderr[-400:]}"
    return r.stdout.strip()


def test_d_address_in_one_place():
    src = _code("src/utils/centerNotice.ts")
    assert "export const UNBOX_99_ADDRESS = 'Парнаваз Мепе, 99';" in src
    assert "export const UNBOX_99_MAP_URL = locationMapUrl({ id: 'unbox_99' }) as string;" in src, \
        "ссылка объявления на карту снова собрана мимо общей функции"
    for rel in ("src/components/public/CenterNotice.tsx", "src/components/MoveNotice.tsx"):
        assert "google.com/maps" not in _code(rel), f"{rel}: своя ссылка на карту мимо utils/centerNotice.ts"


def test_d_map_link_points_at_the_building():
    """Владелец 01.12: «точка на карте из объявления открывается некорректно, не в том месте».
    Ссылка искала адрес по-русски текстом — Google показывал список посторонних мест."""
    import json
    import pathlib
    # ни один экран не собирает ссылку на карту сам — только utils/mapLink.ts
    own = []
    for path in pathlib.Path(ROOT, "src").rglob("*.ts*"):
        rel = str(path.relative_to(ROOT))
        if rel != "src/utils/mapLink.ts" and "google.com/maps" in _code(rel):
            own.append(rel)
    assert not own, f"ссылку на карту снова собирают по-своему (поиск по тексту адреса ведёт не туда): {own}"
    out = json.loads(_node("""
import { locationMapUrl } from './src/utils/mapLink.ts';
console.log(JSON.stringify({
  center: locationMapUrl({ id: 'unbox_99', name: 'UNBOX 99', address: 'Парнаваз Мепе, 99' }),
  bare: locationMapUrl({ id: 'unbox_99' }),
  withGeo: locationMapUrl({ id: 'x', name: 'Зал', address: 'ул. Пример, 1', lat: 41.5, lng: 41.7 }),
  zeroGeo: locationMapUrl({ id: 'x', name: 'Зал', address: 'ул. Пример, 1', lat: 0, lng: 0 }),
  old: locationMapUrl({ id: 'unbox_uni', name: 'Unbox Uni', address: 'Тбел Абусеридзе, 38' }),
  none: locationMapUrl(null), empty: locationMapUrl({ id: 'y' }),
}));
"""))
    want = "https://www.google.com/maps/search/?api=1&query=41.6458107%2C41.6322462"
    assert out["center"] == want and out["bare"] == want, \
        f"ссылка на UNBOX 99 ведёт не в точку дома 99 (ул. Царя Парнаваза, у Меликишвили): {out['center']}"
    assert "%D0%9F%D0%B0%D1%80%D0%BD%D0%B0%D0%B2%D0%B0%D0%B7" not in out["center"], "в ссылке на UNBOX 99 снова поиск по тексту адреса"
    assert out["withGeo"].endswith("query=41.5%2C41.7"), out["withGeo"]
    assert "query=41.5" not in out["zeroGeo"] and "0%2C0" not in out["zeroGeo"], "координаты 0,0 — это «нет координат», а не точка в океане"
    assert out["old"].startswith("https://www.google.com/maps/search/?api=1&query=") and "38" in __import__("urllib.parse").parse.unquote(out["old"])
    assert out["none"] is None and out["empty"] is None
    for rel in ("src/pages/mobile/bookingView.ts", "src/pages/LocationDetailsPage.tsx", "src/pages/CabinetPage.tsx",
                "src/pages/DashboardOverview.tsx"):
        assert "locationMapUrl(" in _code(rel), f"{rel}: кнопка «на карте / Маршрут» мимо общей функции"


def test_d_how_to_find_without_secrets():
    """«Как найти» — путь от улицы до двери со схемы владельца. Кода двери и пароля Wi-Fi
    в открытом коде сайта быть не должно."""
    src = _read("src/utils/data.ts")
    block = src[src.index("id: 'unbox_99', name: 'UNBOX 99'"):src.index("{ id: 'unbox_one'")]
    block = block[block.index("entry: ["):]
    assert "import " not in src.split("export const LOCATIONS")[0].replace("import type", ""), \
        "data.ts снова тянет другие файлы проекта — сторожа запускают его отдельно, и он должен оставаться самостоятельным"
    assert "справа от дома 99" in block and "поверните налево" in block and "@UnboxCenter" in block
    low = block.lower()
    for word in ("код ", "код:", "пароль", "wi-fi", "wifi", "#"):
        assert word not in low, f"в «Как найти» попало то, чему нельзя быть в открытом коде сайта: {word!r}"
    assert not re.search(r"\d{4}", block), "в «Как найти» четыре цифры подряд — не код ли это двери?"
    assert os.path.exists(os.path.join(ROOT, "public", "img", "unbox99-how-to-find.png")), "схемы «Как нас найти» нет в сборке"
    page = _code("src/pages/LocationDetailsPage.tsx")
    assert 'id="how-to-find"' in page and "howToFind.map(" in page and "src={UNBOX_99_SCHEME_IMG}" in page, \
        "на странице центра нет блока «Как найти»"
    assert "LOCATIONS.find(l => l.id === location.id)?.entry" in page, \
        "шаги на странице центра и «Как войти» в карточке брони должны браться из одного места"
    prof = _code("src/pages/mobile/MobileProfile.tsx")
    assert "l.id !== 'neo_school' && isLocationStillRunning(l.id)" in prof, "в «Помощи» профиля снова адреса закрытых центров"


def test_e_screen_reads_view_only_like_server():
    perms = _code("src/utils/permissions.ts")
    fn = perms[perms.index("export function isViewOnlyStaff("):perms.index("export const VIEW_ONLY_HOME ")]
    assert "user.role !== 'admin' && user.role !== 'senior_admin'" in fn, "владелец или клиент попал под «только просмотр»"
    assert "if (!from) return false;" in fn
    assert re.search(r"if \(!/\^\\d\{4\}-\\d\{2\}-\\d\{2\}\$/\.test\(from\)\) return true;", fn), \
        "дату, которую не разобрать, экран считает «ограничения нет» — сервер считает наоборот"
    assert "new Date(now + 4 * 3600 * 1000).toISOString().slice(0, 10) >= from" in fn, "«сегодня» считается не по Батуми"
    server = _read("backend/app/services/staff_scope.py")
    assert 'if user is None or user.role not in ADMIN_ROLES or user.role == "owner":' in server, \
        "сервер стал иначе решать, кто «только просмотр» — экранное зеркало нужно привести к нему"
    fin = perms[perms.index("export function userCanAccessFinance("):perms.index("export function userCanAccessRights(")]
    assert "if (isViewOnlyStaff(user)) return false;" in fin, "вкладка «Касса» снова видна администратору «только просмотр»"
    badge = _code("src/components/ViewOnlyBadge.tsx")
    assert "isViewOnlyStaff(user)" in badge and "todayYmd" not in badge, "плашка считает «только просмотр» по-своему"


def test_f_only_schedule_left_in_admin():
    desk = _code("src/pages/admin/AdminLayout.tsx")
    assert "const viewOnly = isViewOnlyStaff(currentUser);" in desk
    assert re.search(r"viewOnly \? \[\s*\{ title: 'Расписание', items: \[\{ path: VIEW_ONLY_HOME,", desk), \
        "в меню администратора «только просмотр» осталось что-то кроме расписания"
    assert "if (!open.some(p => here === p || here.startsWith(p + '/'))) return <Navigate to={VIEW_ONLY_HOME} replace />;" in desk, \
        "по старой закладке администратор «только просмотр» попадает в закрытый раздел (экран с ошибками)"
    phone = _code("src/pages/mobile/admin/MobileAdminLayout.tsx")
    assert "return <Navigate to={VIEW_ONLY_HOME_MOBILE} replace />;" in phone
    assert '{!viewOnly && <nav aria-label="Разделы админки"' in phone, "нижние вкладки админки видны администратору «только просмотр»"
    assert phone.count("|| viewOnly) return;") >= 2, "экскурсия или счётчик заявок запускаются у «только просмотра» (сервер ему откажет)"
    perms = _code("src/utils/permissions.ts")
    assert "export const VIEW_ONLY_HOME = '/admin/bookings';" in perms and "export const VIEW_ONLY_HOME_MOBILE = '/m/admin/bookings';" in perms
    ws = _code("src/pages/mobile/workspaces.ts")
    assert "to: VIEW_ONLY_HOME_MOBILE" in ws, "пункт «Админка» в шторке разделов ведёт «только просмотр» на закрытый экран"


def test_g_no_money_marks_for_view_only():
    for rel in ("src/components/admin/AdminChessboardView.tsx", "src/pages/admin/Bookings.tsx",
                "src/pages/mobile/admin/adminPayment.ts"):
        src = _code(rel)
        assert "const moneyHidden = useUserStore(s => isViewOnlyStaff(s.currentUser));" in src, f"{rel}: нет признака «деньги скрыты»"
        assert "if (moneyHidden) return new Map<string, DueInfo>();" in src, \
            f"{rel}: администратор «только просмотр» увидит у каждой брони ложное «к оплате» (баланс ему не отдаётся)"
        assert "allocIndex, moneyHidden]" in src, f"{rel}: метки не пересчитаются, когда станет известно, кто смотрит"
    chess = _code("src/components/admin/AdminChessboardView.tsx")
    assert "{!moneyHidden && (<>" in chess, "в легенде шахматки у «только просмотра» остались денежные плашки"
    # Ревизия 01.12: в окне брони оставалась строка «Баланс 0 ₾ · Принять оплату» (баланс — ложный
    # ноль из маски) и «С недельной»; в списке — кнопка сверки кассы «Оплачено сегодня».
    assert chess.count("<BookingMoneyHints ") == 2 and chess.count("{!moneyHidden && <BookingMoneyHints ") == 2, \
        "в окне брони на шахматке у «только просмотра» снова денежная строка"
    lst = _code("src/pages/admin/Bookings.tsx")
    assert "const moneyHiddenList = useUserStore(s => isViewOnlyStaff(s.currentUser));" in lst
    assert lst.index("{!moneyHiddenList && (") < lst.index("data-paid-today-filter"), \
        "кнопка «Оплачено сегодня» (сверка кассы) видна администратору «только просмотр»"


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
    print("СТОРОЖ one-center: OK" if not failures else f"СТОРОЖ one-center УПАЛ ({failures}) — деплой НЕ выкатывать")
    sys.exit(1 if failures else 0)
