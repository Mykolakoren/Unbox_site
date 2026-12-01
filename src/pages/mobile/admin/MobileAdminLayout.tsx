import { Link, Navigate, Outlet, useNavigate, useLocation, useNavigationType } from 'react-router-dom';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { CalendarClock, CalendarDays, MoreHorizontal, Users, Wallet } from 'lucide-react';
import { useUserStore } from '../../../store/userStore';
import { bookingsApi } from '../../../api/bookings';
import { specialistsApi } from '../../../api/specialists';
import { hasCompletedTour } from '../OnboardingTour';
import { MobileAdminTour, ADMIN_TOUR_PREFIX } from './MobileAdminTour';
import { NotificationsBell } from '../NotificationsBell';
import { ADMIN_REQUESTS_CHANGED, Z_TABBAR } from './sheetLayers';
import { loginPathWithRedirect } from '../../../utils/loginRedirect';
import { forceUnlockScroll } from '../useScrollLock';
import { canUseMobileAdmin } from '../crmAccess';
import { isViewOnlyStaff, userCanAccessFinance, VIEW_ONLY_HOME_MOBILE } from '../../../utils/permissions';
// Wave 1: шрифт IBM Plex и общие токены, как в клиентской оболочке /m.
import { COLOR, FONT, TEXT } from '../../../design/tokens';
import { useTouchDensity } from '../../../hooks/useTouchDensity';
import { Counter } from '../../../components/ui/Counter';
import { WorkspaceBar, WORKSPACE_BAR_INK } from '../WorkspaceSwitcher';
import { ADMIN_MAIN_TABS, type MobileAdminOutletContext } from './adminOutlet';

/**
 * Mobile admin shell — separate workspace at /m/admin.
 *
 * Шаг 5 плана мобильной брони (30.11) — пять вкладок вместо шести:
 *   Сегодня (лента дня, кто должен) / Брони / Клиенты (поиск, пополнение)
 *   / Касса (только с правом на кассу) / Ещё.
 * За 14 дней «Сегодня» и «Брони» открывали 2240 и 1533 раза, «Задачи» — 40,
 * «Заявки» — 103 (их решают кнопками в Telegram): двум редким экранам не
 * место в нижнем меню. Они, а с ними CRM клиентов, Кабинеты, Специалисты,
 * Команда, База знаний и Права доступа, живут на экране «Ещё»
 * (MobileAdminMore). Число заявок, ждущих решения (G9-admin-mobile-M2), —
 * на вкладке «Ещё» и на строке «Заявки» внутри.
 *
 * Шапка «Админка ▾» — общий переключатель разделов WorkspaceBar
 * (../WorkspaceSwitcher.tsx), один на три оболочки.
 * При переходе на новый экран прокрутка сбрасывается наверх, при «назад» —
 * восстанавливается (X5-08).
 *
 * Gate: canUseMobileAdmin (owner / senior_admin / admin или устаревший флаг
 * isAdmin). Anyone else hits /m fallback.
 */
export function MobileAdminLayout() {
    const currentUser = useUserStore(s => s.currentUser);
    const fetchCurrentUser = useUserStore(s => s.fetchCurrentUser);
    const navigate = useNavigate();
    const location = useLocation();
    // Страховка, как в MobileLayout: при смене экрана снимаем лок прокрутки,
    // если шторка не сняла его сама (лок держит и html, и body).
    useEffect(() => {
        forceUnlockScroll();
    }, [location.pathname]);
    const [tourOpen, setTourOpen] = useState(false);
    useTouchDensity();
    // Шаг 5 (30.11): одно правило входа в админку на все оболочки (crmAccess.ts).
    const isAdmin = canUseMobileAdmin(currentUser);

    // X5-08: прокручивается документ. Новый экран — сверху, «назад» — туда, где был.
    const navType = useNavigationType();
    const scrollPositions = useRef(new Map<string, number>());
    const currentKey = useRef(location.key);
    useEffect(() => {
        const onScroll = () => { scrollPositions.current.set(currentKey.current, window.scrollY); };
        window.addEventListener('scroll', onScroll, { passive: true });
        return () => window.removeEventListener('scroll', onScroll);
    }, []);
    useLayoutEffect(() => {
        currentKey.current = location.key;
        const saved = navType === 'POP' ? scrollPositions.current.get(location.key) : undefined;
        window.scrollTo(0, saved ?? 0);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [location.pathname]);

    useEffect(() => {
        const token = localStorage.getItem('token');
        // На вход — с возвратом на этот же экран админки.
        const toLogin = () => navigate(loginPathWithRedirect(location.pathname + location.search));
        if (!token) { toLogin(); return; }
        if (!currentUser) fetchCurrentUser().catch(toLogin);
    }, [currentUser, fetchCurrentUser, navigate, location.pathname, location.search]);

    // «Только просмотр» (владелец 01.12.2026): из админки остаётся одно
    // расписание броней. Экскурсия и счётчик заявок такому человеку не нужны —
    // вкладок, о которых они рассказывают, у него нет.
    const viewOnly = isViewOnlyStaff(currentUser);

    useEffect(() => {
        if (!currentUser || !isAdmin || viewOnly) return;
        const forced = new URLSearchParams(location.search).get('tour') === '1';
        if (forced) { setTourOpen(true); return; }
        if (!hasCompletedTour(currentUser.id, ADMIN_TOUR_PREFIX)) {
            const t = setTimeout(() => setTourOpen(true), 350);
            return () => clearTimeout(t);
        }
    }, [currentUser, isAdmin, viewOnly, location.search]);

    // Счётчик заявок (с 30.11 — на вкладке «Ещё» и на строке «Заявки» внутри):
    // срочные брони + анкеты на проверке — то, что ждёт РЕШЕНИЯ админа.
    // Колокольчик в шапке считает другое: непрочитанные
    // уведомления (поэтому числа могут не совпадать — это разные вещи).
    // Обновляем при смене экрана, не чаще раза в минуту.
    // Ревью 09.11 (№5): раньше отметка времени ставилась ДО запроса, а первый
    // запрос отменялся повторным запуском эффекта (пришёл currentUser) — второй
    // блокировался «не чаще раза в минуту», и число не появлялось, пока не зайдёшь
    // в «Заявки». Теперь отметка — только после ответа, а поздний ответ старого
    // запроса отбрасывается по номеру, а не флагом «эффект перезапущен».
    const [requests, setRequests] = useState<number | null>(null);
    const requestsAt = useRef(0);
    const requestsSeq = useRef(0);
    const requestsInFlight = useRef(false);
    const [requestsTick, setRequestsTick] = useState(0);
    useEffect(() => {
        const onChanged = () => { requestsAt.current = 0; setRequestsTick(t => t + 1); };
        window.addEventListener(ADMIN_REQUESTS_CHANGED, onChanged);
        return () => window.removeEventListener(ADMIN_REQUESTS_CHANGED, onChanged);
    }, []);
    useEffect(() => {
        // Не админу эти запросы сервер отклоняет (403) — он и так уйдёт на /m.
        if (!currentUser || !isAdmin || viewOnly) return;
        const onInbox = location.pathname.startsWith('/m/admin/inbox');
        if (!onInbox && (requestsInFlight.current || Date.now() - requestsAt.current < 60_000)) return;
        const seq = ++requestsSeq.current;
        requestsInFlight.current = true;
        Promise.allSettled([
            bookingsApi.getPendingApprovals(),
            specialistsApi.adminList(),
        ]).then(([hot, specs]) => {
            if (seq === requestsSeq.current) requestsInFlight.current = false;
            if (seq !== requestsSeq.current) return;
            if (hot.status === 'rejected' && specs.status === 'rejected') return; // повторим при следующем экране
            const a = hot.status === 'fulfilled' ? hot.value.length : 0;
            const b = specs.status === 'fulfilled' ? specs.value.filter(s => s.applicationStatus === 'pending').length : 0;
            requestsAt.current = Date.now();
            setRequests(a + b);
        });
    }, [currentUser, isAdmin, viewOnly, location.pathname, requestsTick]);
    // Экран «Ещё» показывает то же число, что вкладка, — берёт его отсюда
    // (Outlet context), а не вторым запросом к серверу.
    const outletContext = useMemo<MobileAdminOutletContext>(() => ({ requests }), [requests]);

    if (!currentUser) {
        return (
            <div style={{ minHeight: '100vh', display: 'grid', placeItems: 'center', background: COLOR.paper }}>
                <div role="status" aria-label="Загружаем" className="w-8 h-8 border-2 border-ink-20 border-t-ink rounded-full animate-spin" />
            </div>
        );
    }

    // <Navigate>, а не navigate() во время отрисовки — React ругался
    // «Cannot update a component while rendering» (обход 10.10).
    if (!isAdmin) return <Navigate to="/m" replace />;
    // «Только просмотр»: любой другой экран админки открывает расписание броней.
    if (viewOnly && !(location.pathname === VIEW_ONLY_HOME_MOBILE || location.pathname.startsWith(`${VIEW_ONLY_HOME_MOBILE}/`))) {
        return <Navigate to={VIEW_ONLY_HOME_MOBILE} replace />;
    }
    // Вкладка «Касса» — только с правом на кассу (как «Финансы» на компьютере).
    const canCash = userCanAccessFinance(currentUser);
    // Всё, что не четыре главные вкладки, живёт под «Ещё» (шаг 5, 30.11):
    // на таких экранах подсвечена она.
    const underMore = !ADMIN_MAIN_TABS.some(t => location.pathname === t || location.pathname.startsWith(`${t}/`));

    return (
        <div style={{
            minHeight: '100vh',
            background: COLOR.sunken,
            display: 'flex',
            justifyContent: 'center',
        }}>
            <div style={{
                width: '100%',
                maxWidth: 480,
                minHeight: '100vh',
                // 09.11 фаза 3: фон страницы — тёплая бумага (как /m и /m/crm), карточки
                // и группы строк (card) лежат на ней; раньше всё было одного цвета card.
                background: COLOR.paper,
                display: 'flex',
                flexDirection: 'column',
                // У «только просмотра» нижних вкладок нет — экран один.
                paddingBottom: viewOnly ? 'env(safe-area-inset-bottom, 0px)' : 'calc(72px + env(safe-area-inset-bottom, 0px))',
                fontFamily: FONT.sans,
                color: COLOR.ink,
                boxShadow: `0 0 0 1px ${COLOR.ink05}`,
            }}>
                {/* Шапка «Админка ▾» и уведомления — общая полоса WorkspaceBar (шаг 5,
                    30.11): отступ под «чёлку» iPhone и вид в тёмной теме — в ней.
                    Имя — в шторке «Куда перейти» («Вы вошли как …»), а не мелким
                    полупрозрачным текстом посреди шапки (admin-design №25). */}
                <WorkspaceBar
                    current="admin"
                    user={currentUser}
                    showSignedInAs
                    right={<NotificationsBell color={WORKSPACE_BAR_INK} />}
                />

                <main data-mobile-scroll style={{ flex: 1, overflow: 'auto' }}>
                    <div key={location.pathname} className="mobile-page">
                        <Outlet context={outletContext} />
                    </div>
                </main>
            </div>

            {!viewOnly && <nav aria-label="Разделы админки" style={{
                position: 'fixed',
                bottom: 0,
                left: '50%',
                transform: 'translateX(-50%)',
                width: '100%',
                maxWidth: 480,
                background: COLOR.card,
                borderTop: `1px solid ${COLOR.ink08}`,
                display: 'grid',
                gridTemplateColumns: `repeat(${canCash ? 5 : 4}, 1fr)`,
                paddingBottom: 'env(safe-area-inset-bottom, 0px)',
                // Шторки страниц — общий Sheet (слой выше), меню их не закрывает.
                zIndex: Z_TABBAR,
            }}>
                <TabLink to="/m/admin/dashboard" icon={CalendarClock} label="Сегодня" tourId="tab-admin-today" />
                <TabLink to="/m/admin/bookings" icon={CalendarDays} label="Брони" tourId="tab-admin-bookings" />
                <TabLink to="/m/admin/users" icon={Users} label="Клиенты" tourId="tab-admin-clients" />
                {canCash && <TabLink to="/m/admin/finance" icon={Wallet} label="Касса" tourId="tab-admin-cash" />}
                <TabLink to="/m/admin/more" icon={MoreHorizontal} label="Ещё" tourId="tab-admin-more" badge={requests ?? 0} active={underMore} />
            </nav>}

            {tourOpen && <MobileAdminTour canCash={canCash} onClose={() => setTourOpen(false)} />}
        </div>
    );
}

function TabLink({ to, icon: Icon, label, badge = 0, tourId, active }: {
    to: string;
    icon: React.ElementType;
    label: string;
    /** Сколько заявок ждёт решения (только у «Ещё»). */
    badge?: number;
    /** Метка для экскурсии: [data-tour="tab-admin-…"]. По адресу цель искать
     *  нельзя — та же ссылка есть на экранах («На подтверждении → Заявки»,
     *  строки «Ещё»), и подсветка могла сесть на неё. */
    tourId?: string;
    /** Своя подсветка: у «Ещё» — весь её «дом». Не задана — по адресу вкладки. */
    active?: boolean;
}) {
    // 5 вкладок: на 360 px это 72 px на ячейку — «Клиенты» 12 px Plex
    // помещается с запасом. Подпись 12 px — минимум шкалы.
    const { pathname } = useLocation();
    const isActive = active ?? (pathname === to || pathname.startsWith(`${to}/`));
    return (
        <Link
            to={to}
            data-tour={tourId}
            aria-current={isActive ? 'page' : undefined}
            aria-label={badge > 0 ? `${label}. Заявки ждут решения: ${badge}` : undefined}
            title={badge > 0 ? `Заявки ждут решения: ${badge} (срочные брони и анкеты)` : undefined}
            style={{
                position: 'relative',
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                justifyContent: 'center',
                gap: 3,
                padding: '9px 0 11px',
                color: isActive ? COLOR.accentInk : COLOR.ink60,
                textDecoration: 'none',
                fontSize: TEXT.caption,
                fontWeight: isActive ? 600 : 500,
                lineHeight: 1,
                whiteSpace: 'nowrap',
            }}
        >
            <Icon size={20} strokeWidth={2} />
            <span>{label}</span>
            {/* 09.11 фаза 3: один вид счётчика во всём приложении (components/ui/Counter):
                danger-solid + белая цифра + обводка цветом фона, не коричневое пятно. */}
            <Counter value={badge} style={{ position: 'absolute', top: 4, left: 'calc(50% + 6px)' }} />
        </Link>
    );
}
