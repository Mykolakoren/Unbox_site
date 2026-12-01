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
  D  адрес и ссылка на карту — в одном месте;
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


def test_d_address_in_one_place():
    src = _code("src/utils/centerNotice.ts")
    assert "export const UNBOX_99_ADDRESS = 'Парнаваз Мепе, 99';" in src
    assert "google.com/maps/search/?api=1&query=" in src and "encodeURIComponent('Парнаваз Мепе 99, Батуми')" in src
    for rel in ("src/components/public/CenterNotice.tsx", "src/components/MoveNotice.tsx"):
        assert "google.com/maps" not in _code(rel), f"{rel}: своя ссылка на карту мимо utils/centerNotice.ts"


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
