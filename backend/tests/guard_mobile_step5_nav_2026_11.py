"""СТОРОЖ mobile-step5 — одна навигация на три раздела (30.11.2026, шаг 5 плана мобильной брони).

Только чтение исходников, без сети и базы.

Что ловит:
  Переключатель — в личном кабинете (/m), Psy-CRM (/m/crm) и админке (/m/admin)
              один и тот же: общий WorkspaceBar слева вверху (кнопка «<раздел> ▾»
              не меньше 44 px, шторка «Куда перейти» на общих Sheet + ListRow).
              Своих шторок и своих кнопок у оболочек нет.
  Названия  — разделов ровно три: «Мой кабинет», «Psy-CRM», «Админка». Не «CRM»
              и не «Кабинет» («кабинет» — ещё и помещение).
  Вход      — «может ли человек в админку» решает ОДНА функция
              (crmAccess.canUseMobileAdmin): оболочка админки, список разделов
              и уход из Psy-CRM не считают это каждый по-своему.
  Вкладки   — у админки ровно пять: Сегодня · Брони · Клиенты · Касса (только с
              правом на кассу) · Ещё. «Задачи» и «Заявки» в нижнее меню не
              возвращаются.
  Счётчик   — число заявок, ждущих решения, стоит на вкладке «Ещё» и на строке
              «Заявки» внутри; экран «Ещё» берёт его у оболочки, а не вторым
              запросом к серверу. Расчёт прежний: событие, «не чаще раза в
              минуту, на «Заявках» — всегда».
  Клиент    — обычному клиенту (один раздел) полоса с переключателем не
              показывается; не показывается она и в админ-брони, при переносе и
              при брони кабинета под сессию. Отступ под «чёлку» не удваивается.
  «Ещё»     — все экраны, ушедшие из меню и из списка внизу «Сегодня», достижимы
              с экрана «Ещё», у каждого есть маршрут, стрелка «←» ведёт назад на
              «Ещё», а вкладка «Ещё» подсвечена на всех них.
  Экскурсия — шаги показывают вкладки по меткам data-tour (а не по адресу
              ссылки), вкладок «Задачи» и «Заявки» в ней нет, версия поднята.

    python3 backend/tests/guard_mobile_step5_nav_2026_11.py
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).parent.parent.parent
M = "src/pages/mobile/"
SWITCHER = M + "WorkspaceSwitcher.tsx"
WORKSPACES = M + "workspaces.ts"
ACCESS = M + "crmAccess.ts"
CLIENT_SHELL = M + "MobileLayout.tsx"
CRM_SHELL = M + "crm/MobileCrmLayout.tsx"
ADMIN_SHELL = M + "admin/MobileAdminLayout.tsx"
ADMIN_OUTLET = M + "admin/adminOutlet.ts"
MORE = M + "admin/MobileAdminMore.tsx"
TOUR = M + "admin/MobileAdminTour.tsx"
APP = "src/App.tsx"

# Четыре главные вкладки админки и экраны, чей дом — «Ещё» (в порядке строк).
MAIN_TABS = ["/m/admin/dashboard", "/m/admin/bookings", "/m/admin/users", "/m/admin/finance"]
MORE_SCREENS = ["/m/admin/inbox", "/m/admin/tasks", "/m/admin/crm", "/m/admin/cabinets",
                "/m/admin/specialists", "/m/admin/team", "/m/admin/kb", "/m/admin/access-rights"]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _code(rel: str) -> str:
    src = _read(rel)
    src = re.sub(r"\{/\*.*?\*/\}", "", src, flags=re.S)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)(^|[^:'\"`\\])//.*$", r"\1", src)


def _block(src: str, start: str, end: str) -> str:
    i = src.find(start)
    assert i != -1, f"не нашли «{start}»"
    j = src.find(end, i + len(start))
    assert j != -1, f"не нашли конец блока после «{start}»"
    return src[i:j]


# ── Один переключатель на три оболочки ──────────────────────────────────

def test_one_switcher_in_all_three_shells():
    for rel, current in ((CLIENT_SHELL, "cabinet"), (CRM_SHELL, "crm"), (ADMIN_SHELL, "admin")):
        src = _code(rel)
        assert "from '../WorkspaceSwitcher'" in src or "from './WorkspaceSwitcher'" in src, \
            f"{rel}: переключатель разделов не общий"
        assert f'<WorkspaceBar current="{current}"' in src or f'<WorkspaceBar\n                    current="{current}"' in src, \
            f"{rel}: оболочка не показывает общий переключатель своего раздела ({current})"
        for own in ("function SectionSwitcher", "switcherItem", "switcherStyle", "<ChevronDown", 'title="Куда перейти"'):
            assert own not in src, f"{rel}: у оболочки снова свой переключатель ({own})"
        assert "'../../../components/ui/Sheet'" not in src or rel == CLIENT_SHELL, \
            f"{rel}: оболочка снова рисует свою шторку разделов"


def test_switcher_is_built_from_shared_parts():
    sw = _code(SWITCHER)
    assert "from '../../components/ui/Sheet'" in sw and "<Sheet" in sw, "шторка «Куда перейти» не на общем Sheet"
    assert 'title="Куда перейти"' in sw
    assert sw.count("<ListGroup bare") == 2 and "<ListRow" in sw, "строки шторки не на общих ListGroup bare + ListRow"
    assert "<button" in sw and "minHeight: 44, minWidth: 44" in sw, "кнопка «<раздел> ▾» меньше 44 px"
    assert 'aria-haspopup="dialog"' in sw and "aria-expanded={open}" in sw
    assert "<ChevronDown" in sw, "у кнопки раздела нет «▾» — не видно, что она открывает список"
    # Текущий раздел — и словом для диктора, и галочкой.
    rows = _block(sw, "{workspacesFor(user).map(w => (", "</ListGroup>")
    assert "aria-current={w.id === current ? 'true' : undefined}" in rows, "текущий раздел не отмечен aria-current"
    assert "trail={w.id === current ? <CurrentMark /> : undefined}" in rows, "у текущего раздела нет галочки"
    assert "onClick={() => go(w.to)}" in rows
    # Разделы — первыми, пункты оболочки (extraItems) — ниже.
    assert sw.index("{workspacesFor(user).map(w => (") < sw.index("{extraItems.map(it => ("), \
        "пункты раздела стоят выше списка разделов"
    assert "showSignedInAs && userName ? `Вы вошли как ${userName}` : undefined" in sw, "пропало «Вы вошли как …»"


def test_three_names_and_routes():
    ws = _code(WORKSPACES)
    rows = re.findall(r"\{ id: '(\w+)', label: '([^']+)', hint: '([^']+)', to: '([^']+)' \}", ws)
    assert rows == [
        ("cabinet", "Мой кабинет", "Брони кабинетов, абонемент, баланс", "/m"),
        ("crm", "Psy-CRM", "Клиенты, сессии, заметки", "/m/crm/today"),
        ("admin", "Админка", "Брони, касса, клиенты", "/m/admin/dashboard"),
    ], f"разделов должно быть ровно три, с этими названиями и адресами: {rows}"
    # Названия нигде не подменяются своими.
    for rel in (SWITCHER, CLIENT_SHELL, CRM_SHELL, ADMIN_SHELL):
        src = _code(rel)
        for bad in ("label: 'CRM'", "label: 'Кабинет'", ">Кабинет<", ">CRM<"):
            assert bad not in src, f"{rel}: раздел снова назван по-своему ({bad})"


# ── Одна функция входа в админку ────────────────────────────────────────

def test_one_admin_entry_rule():
    access = _code(ACCESS)
    fn = _block(access, "export function canUseMobileAdmin(", "\n}")
    assert "return isBookingAdmin(user) || !!user?.isAdmin;" in fn, "правило входа в админку изменилось"
    ws = _code(WORKSPACES)
    assert "if (w.id === 'admin') return canUseMobileAdmin(user);" in ws, "пункт «Админка» не по общему правилу"
    assert "if (w.id === 'crm') return canUsePsyCrm(user);" in ws, "пункт «Psy-CRM» не по правилу сервера"
    admin = _code(ADMIN_SHELL)
    assert "const isAdmin = canUseMobileAdmin(currentUser);" in admin, "оболочка админки снова считает «админ ли» сама"
    assert 'if (!isAdmin) return <Navigate to="/m" replace />;' in admin, "не админа больше не уводят из админки"
    crm = _code(CRM_SHELL)
    assert "return <Navigate to={canUseMobileAdmin(currentUser) ? '/m/admin' : '/m'} replace />;" in crm
    # Никто из оболочек и сам переключатель не решает это своим выражением.
    for rel in (ADMIN_SHELL, CRM_SHELL, SWITCHER, WORKSPACES):
        src = _code(rel)
        assert ".role === 'admin'" not in src and ".role === 'senior_admin'" not in src and ".isAdmin" not in src, \
            f"{rel}: своя проверка «админ ли» мимо canUseMobileAdmin"
        assert "isBookingAdmin(" not in src, f"{rel}: вход в админку снова по isBookingAdmin (без устаревшего флага)"
    # «Сегодня» и «Я» показывают дорогу в админку по тому же правилу (01.12): раньше
    # у каждого экрана было своё выражение из трёх ролей и флага.
    for rel in ("src/pages/mobile/MobileToday.tsx", "src/pages/mobile/MobileProfile.tsx"):
        src = _code(rel)
        assert "const isAdmin = canUseMobileAdmin(currentUser);" in src, f"{rel}: «админ ли» снова считается своим выражением"
        assert "currentUser.role === 'senior_admin'" not in src and "|| currentUser.isAdmin" not in src, \
            f"{rel}: своя проверка «админ ли» мимо canUseMobileAdmin"


# ── Вкладки админки ─────────────────────────────────────────────────────

def test_admin_has_exactly_five_tabs():
    lay = _code(ADMIN_SHELL)
    nav = _block(lay, '<nav aria-label="Разделы админки"', "</nav>")
    tabs = re.findall(r'<TabLink to="([^"]+)" icon=\{\w+\} label="([^"]+)"', nav)
    assert tabs == [
        ("/m/admin/dashboard", "Сегодня"), ("/m/admin/bookings", "Брони"), ("/m/admin/users", "Клиенты"),
        ("/m/admin/finance", "Касса"), ("/m/admin/more", "Ещё"),
    ], f"вкладки админки: Сегодня · Брони · Клиенты · Касса · Ещё, а не {tabs}"
    assert nav.count("<TabLink") == 5, "в нижнем меню админки лишняя вкладка"
    assert '{canCash && <TabLink to="/m/admin/finance"' in nav, "вкладка «Касса» видна без права на кассу"
    assert nav.count("{canCash && ") == 1, "по праву на кассу прячется не только «Касса»"
    assert "const canCash = userCanAccessFinance(currentUser);" in lay
    assert "gridTemplateColumns: `repeat(${canCash ? 5 : 4}, 1fr)`" in nav, "ширина ячеек меню не по числу вкладок"
    assert "zIndex: Z_TABBAR" in nav


def test_more_tab_is_lit_for_everything_under_it():
    outlet = _code(ADMIN_OUTLET)
    main = re.findall(r"'(/m/admin/[\w-]+)',", _block(outlet, "export const ADMIN_MAIN_TABS = [", "] as const;"))
    assert main == MAIN_TABS, f"главные вкладки в adminOutlet разошлись с нижним меню: {main}"
    lay = _code(ADMIN_SHELL)
    assert ("const underMore = !ADMIN_MAIN_TABS.some(t => location.pathname === t "
            "|| location.pathname.startsWith(`${t}/`));") in lay, \
        "«Ещё» подсвечивается не на всём, что не главные вкладки"
    assert 'tourId="tab-admin-more" badge={requests ?? 0} active={underMore}' in lay
    tab = lay[lay.index("function TabLink("):]
    assert "const isActive = active ?? (pathname === to || pathname.startsWith(`${to}/`));" in tab
    assert "aria-current={isActive ? 'page' : undefined}" in tab, "активная вкладка не названа диктору"
    assert "color: isActive ? COLOR.accentInk : COLOR.ink60," in tab
    # Каждый экран под «Ещё» — не главная вкладка (иначе подсветилась бы не она).
    for to in MORE_SCREENS + ["/m/admin/more"]:
        assert not any(to == t or to.startswith(t + "/") for t in MAIN_TABS), to


# ── Счётчик заявок ──────────────────────────────────────────────────────

def test_requests_counter_lives_on_more():
    lay = _code(ADMIN_SHELL)
    nav = _block(lay, '<nav aria-label="Разделы админки"', "</nav>")
    assert nav.count("badge={") == 1 and 'label="Ещё" tourId="tab-admin-more" badge={requests ?? 0}' in nav, \
        "число заявок не на вкладке «Ещё» (или ещё на какой-то)"
    assert "<Counter value={badge}" in lay
    # Расчёт — прежний: событие, не чаще раза в минуту, на «Заявках» — всегда.
    assert "window.addEventListener(ADMIN_REQUESTS_CHANGED, onChanged)" in lay
    eff = _block(lay, "const onInbox = location.pathname.startsWith('/m/admin/inbox');",
                 "}, [currentUser, isAdmin, viewOnly, location.pathname, requestsTick]);")
    assert "if (!onInbox && (requestsInFlight.current || Date.now() - requestsAt.current < 60_000)) return;" in eff
    assert "bookingsApi.getPendingApprovals()," in eff and "specialistsApi.adminList()," in eff
    assert eff.index("Promise.allSettled([") < eff.index("requestsAt.current = Date.now();")
    # Экран «Ещё» получает то же число от оболочки — без второго запроса.
    assert "const outletContext = useMemo<MobileAdminOutletContext>(() => ({ requests }), [requests]);" in lay
    assert "<Outlet context={outletContext} />" in lay
    outlet = _code(ADMIN_OUTLET)
    assert "export function useAdminRequests(): number | null {" in outlet and "return ctx?.requests ?? null;" in outlet
    more = _code(MORE)
    assert "const requests = useAdminRequests() ?? 0;" in more
    row = _block(more, 'to="/m/admin/inbox"', "/>\n                    <ListRow")
    assert 'title="Заявки"' in row and 'subtitle="Срочные брони и анкеты специалистов"' in row
    assert "<Counter value={requests}" in row, "на строке «Заявки» нет счётчика"
    for api in ("bookingsApi", "specialistsApi", "getPendingApprovals", "adminList", "useEffect"):
        assert api not in more, f"экран «Ещё» сам ходит на сервер за числом заявок ({api})"


# ── Личный кабинет: кому показывать полосу ──────────────────────────────

def test_client_shell_shows_switcher_only_to_staff_and_not_mid_task():
    ws = _code(WORKSPACES)
    assert "return workspacesFor(user).length > 1;" in _block(ws, "export function hasSeveralWorkspaces(", "\n}"), \
        "«есть куда переключаться» считается не по списку разделов"
    cabinet = _block(ws, "export function workspacesFor(", "\n}")
    assert "return true;" in cabinet, "«Мой кабинет» должен быть у всех"
    lay = _code(CLIENT_SHELL)
    assert ("const midTaskUrl = taskParams.has('linkSession') || taskParams.has('reschedule');") in lay
    assert "const showWorkspaceBar = hasSeveralWorkspaces(currentUser) && !showAdminStrip && !midTaskUrl;" in lay, \
        "полоса раздела в личном кабинете: только сотрудникам, не в админ-брони и не посреди переноса"
    assert '{showWorkspaceBar && <WorkspaceBar current="cabinet" user={currentUser} />}' in lay
    assert lay.count("<WorkspaceBar") == 1
    # Режим админ-брони не тронут: вместо меню — полоса «В админку».
    assert ("const showAdminStrip = adminFlowActive && isBookingAdmin(currentUser) "
            "&& isAdminFlowPath(location.pathname);") in lay
    assert "{showAdminStrip ? (\n                <AdminFlowStrip" in lay
    # Колокольчик в эту полосу не переезжает.
    assert "NotificationsBell" not in lay, "колокольчик переехал в полосу раздела личного кабинета"
    # Вкладки клиента прежние.
    tabs = re.findall(r'<TabLink to="([^"]+)"', lay)
    assert tabs == ["/m/today", "/m/bookings", "/m/find", "/m/me"], tabs


def test_notch_padding_is_not_doubled():
    sw = _code(SWITCHER)
    assert "padding: 'calc(6px + env(safe-area-inset-top, 0px)) 12px 6px'," in sw, "полоса раздела не заливает зону чёлки"
    lay = _code(CLIENT_SHELL)
    assert "paddingTop: showWorkspaceBar ? 0 : 'env(safe-area-inset-top, 0px)'," in lay, \
        "в личном кабинете отступ под чёлку удвоится (или пропадёт без полосы)"
    for rel in (CRM_SHELL, ADMIN_SHELL):
        assert "safe-area-inset-top" not in _code(rel), f"{rel}: свой отступ под чёлку поверх отступа полосы"


# ── Экран «Ещё» ─────────────────────────────────────────────────────────

def test_everything_under_more_is_reachable():
    more = _code(MORE)
    assert '<MobilePageHeader variant="large" title="Ещё" />' in more, "«Ещё» — корень вкладки: крупная общая шапка"
    assert "<ListGroup>" in more and more.count("<ListRow") == len(MORE_SCREENS), "строки «Ещё» не на общих ListGroup + ListRow"
    assert re.findall(r'to="(/m/admin/[\w-]+)"', more) == MORE_SCREENS, "строки экрана «Ещё» — не те или не в том порядке"
    titles = re.findall(r'\btitle="([^"]+)"', more)
    assert titles == ["Ещё", "Заявки", "Задачи", "CRM клиентов", "Кабинеты", "Специалисты", "Команда",
                      "База знаний", "Права доступа"], f"названия строк «Ещё»: {titles}"
    rights = more[more.index("{canRights && ("):]
    assert rights.index('to="/m/admin/access-rights"') < rights.index(")}"), "«Права доступа» видны без права"
    assert "const canRights = userCanAccessRights(currentUser);" in more
    assert more.index("{canRights && (") > more.index('to="/m/admin/kb"'), "по праву спрятано больше, чем «Права доступа»"
    # У каждой строки и у самого экрана есть маршрут.
    app = _read(APP)
    admin_routes = _block(app, '<Route path="/m/admin"', '<Route path="*"')
    assert '<Route path="more" element={<MobileAdminMore />} />' in admin_routes
    assert "const MobileAdminMore = lazy(() => import('./pages/mobile/admin/MobileAdminMore')" in app, "«Ещё» грузится не лениво"
    for to in MORE_SCREENS:
        path = to.rsplit("/", 1)[1]
        assert f'<Route path="{path}" element={{<MobileAdmin' in admin_routes, f"у строки «Ещё» нет маршрута: {to}"
    # «Ожидание слотов» — вкладка в «Кабинетах», старый адрес ведёт туда.
    assert '<Route path="waitlist" element={<Navigate to="/m/admin/cabinets?tab=waitlist" replace />} />' in admin_routes
    cab = _code(M + "admin/MobileAdminCabinets.tsx")
    assert "params.get('tab')" in cab and "{ value: 'waitlist', label: 'Ожидание' }" in cab


def test_screens_under_more_lead_back_to_it():
    # «Задачи» и «Заявки» перестали быть корнями вкладок: шапка внутреннего экрана со «←».
    for name in ("MobileAdminTasks.tsx", "MobileAdminInbox.tsx"):
        src = _code(M + "admin/" + name)
        head = _block(src, "<MobilePageHeader", "/>")
        assert 'variant="bar"' in head and 'fallbackTo="/m/admin/more"' in head, \
            f"{name}: экран под «Ещё» без стрелки назад на «Ещё»"
        assert 'variant="large"' not in src, f"{name}: снова шапка корня раздела"
    for name in ("MobileAdminCrm.tsx", "MobileAdminCabinets.tsx", "MobileAdminSpecialists.tsx",
                 "MobileAdminTeam.tsx", "MobileAdminKB.tsx", "MobileAdminAccessRights.tsx"):
        src = _code(M + "admin/" + name)
        head = _block(src, "<MobilePageHeader", "/>")
        assert 'fallbackTo="/m/admin/more"' in head and 'variant="large"' not in head, \
            f"{name}: стрелка «←» ведёт не на «Ещё»"
    # На «Сегодня» второго списка тех же разделов нет; плитка «На подтверждении → Заявки» осталась.
    dash = _code(M + "admin/MobileAdminDashboard.tsx")
    assert 'aria-label="Ещё разделы"' not in dash and "QuickLink" not in dash, "внизу «Сегодня» снова список разделов"
    for to in MORE_SCREENS:
        if to != "/m/admin/inbox":
            assert f'to="{to}"' not in dash, f"«Сегодня» снова ведёт в {to} мимо «Ещё»"
    tile = _block(dash, "label={statusLabel('booking', 'pending_approval', 'staff')}", "/>")
    assert 'to="/m/admin/inbox"' in tile, "плитка «На подтверждении» больше не ведёт в «Заявки»"


# ── Экскурсия админки ───────────────────────────────────────────────────

def test_admin_tour_follows_new_tabs():
    tour = _code(TOUR)
    assert "export const ADMIN_TOUR_PREFIX = 'unbox.mobile.admin.tour.v2.';" in tour, \
        "версия экскурсии не поднята — админы не увидят, что вкладки поменялись"
    assert "a[href" not in tour, "цель шага снова ищется по адресу ссылки — подсветка сядет на ссылку в экране"
    targets = re.findall(r"""targetSelector: (?:'([^']+)'|(TAB_CASH))""", tour)
    targets = [a or "[data-tour=\"tab-admin-cash\"]" for a, _ in targets]
    assert "const TAB_CASH = '[data-tour=\"tab-admin-cash\"]';" in tour
    assert targets == [
        '[data-tour="tab-admin-today"]', '[data-tour="tab-admin-bookings"]', '[data-tour="tab-admin-clients"]',
        '[data-tour="tab-admin-cash"]', '[data-tour="tab-admin-more"]', '[data-tour="workspace-switcher"]',
    ], f"шаги экскурсии не по новым вкладкам: {targets}"
    # Каждая метка шага действительно стоит на вкладке / на кнопке раздела.
    lay = _code(ADMIN_SHELL)
    for t in targets[:5]:
        tour_id = re.search(r'data-tour="([^"]+)"', t).group(1)
        assert f'tourId="{tour_id}"' in lay, f"у вкладки нет метки {tour_id}"
    assert "data-tour={tourId}" in lay[lay.index("function TabLink("):]
    assert 'data-tour="workspace-switcher"' in _code(SWITCHER)
    titles = re.findall(r"title: '([^']+)'", tour)
    assert titles == ["Админка на телефоне", "Сегодня", "Брони", "Клиенты", "Касса", "Ещё", "Готово"], titles
    assert "Заявки, задачи и остальное — во вкладке «Ещё»" in tour
    assert "слева вверху" in tour, "экскурсия не говорит, где переключатель разделов"
    assert "последняя вкладка" not in tour and "«Админка ▾» сверху" not in tour, "в экскурсии старые подсказки"
    # Без права на кассу шага про «Кассу» нет.
    assert "return canCash ? steps : steps.filter(s => s.targetSelector !== TAB_CASH);" in tour
    assert "<MobileAdminTour canCash={canCash}" in lay
    # Карточка экскурсии поднимается над меню только для меток вкладок [data-tour="tab-…"].
    runner = _code(M + "OnboardingTour.tsx")
    assert "current.targetSelector?.startsWith('[data-tour=\"tab-')" in runner


def test_crm_tour_still_true():
    crm = _code(M + "crm/MobileCrmTour.tsx")
    assert "export const CRM_TOUR_PREFIX = 'unbox.mobile.crm.tour.v2.';" in crm, "версию экскурсии Psy-CRM не поднимали"
    assert crm.count("«Psy-CRM» слева вверху") == 2, "экскурсия Psy-CRM больше не говорит, где меню раздела"
    # То, что она обещает в меню, там есть: «Анкета», «Часы приёма» и дорога в «Мой кабинет».
    lay = _code(CRM_SHELL)
    for needle in ("to: '/m/crm/profile', label: 'Анкета'", "to: '/m/crm/schedule', label: 'Часы приёма'",
                   "label: 'Календарь и счета'", "extraItems={sectionItems}", "<CalendarSetupSheet"):
        assert needle in lay, f"в меню «Psy-CRM ▾» нет: {needle}"


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except AssertionError as exc:
                failures += 1
                print(f"  ✗ {name}: {exc}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"  ✗ {name}: {exc!r}")
    print("СТОРОЖ mobile-step5: OK" if not failures else f"СТОРОЖ mobile-step5 УПАЛ ({failures}) — деплой НЕ выкатывать")
    sys.exit(1 if failures else 0)
