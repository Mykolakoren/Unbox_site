import { Navigate, NavLink, Outlet, useNavigate, useLocation, useNavigationType } from 'react-router-dom';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
    CalendarDays, ClipboardList, FileText, Users, Wallet,
} from 'lucide-react';
import { useUserStore } from '../../../store/userStore';
import { crmApi } from '../../../api/crm';
import type { MobileCrmOutletContext } from './crmDataVersion';
import { hasCompletedTour } from '../OnboardingTour';
import { MobileCrmTour, CRM_TOUR_PREFIX } from './MobileCrmTour';
import { NotificationsBell } from '../NotificationsBell';
import { loginPathWithRedirect } from '../../../utils/loginRedirect';
import { forceUnlockScroll } from '../useScrollLock';
import { canUseMobileAdmin, canUsePsyCrm } from '../crmAccess';
// Wave 1: шрифт IBM Plex и общие токены, как в клиентской оболочке /m.
import { COLOR, FONT, TEXT, Z } from '../../../design/tokens';
import { useTouchDensity } from '../../../hooks/useTouchDensity';
import { Skeleton, SkeletonList } from '../../../components/ui/Skeleton';
import { useCrmStore } from '../../../store/crmStore';
import { CalendarSetupSheet } from './CalendarSetupSheet';
import { WorkspaceBar, WORKSPACE_BAR_INK, type WorkspaceExtraItem } from '../WorkspaceSwitcher';

/**
 * Mobile CRM shell — separate workspace from /m (cabinet).
 *
 * Волна 3 (решение В4): вкладки Сегодня · Клиенты · Сессии · Финансы ·
 * Заметки. «Анкета» и «Часы приёма» — в переключателе «Psy-CRM ▾» в шапке
 * (X2-07): он же уводит в «Мой кабинет» и, по роли, в «Админку». Стрелки
 * «←» в шапке больше нет — она путалась со стрелкой «назад» в карточке.
 * Шаг 5 (30.11): сама полоса и шторка «Куда перейти» — общий WorkspaceBar
 * (../WorkspaceSwitcher.tsx), один на три оболочки; отсюда приходят только
 * пункты раздела: «Анкета», «Часы приёма», «Календарь и счета».
 * При переходе на новый экран прокрутка сбрасывается наверх, при «назад» —
 * восстанавливается (X5-08). Пока грузим пользователя — оболочка со
 * скелетоном, а не одинокий спиннер (X5-05).
 *
 * Access gate: как на сервере — specialist / owner / senior_admin или право
 * psy_crm.access (см. ../crmAccess.ts). Админ без CRM → /m/admin, остальные → /m.
 */
export function MobileCrmLayout() {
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

    // X5-08: прокручивается документ. Новый экран — сверху, «назад» —
    // туда, где был. Позиции помним по ключу записи истории.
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
        // Только смена экрана: ?date= на «Сегодня» прокрутку не трогает.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [location.pathname]);

    useEffect(() => {
        const token = localStorage.getItem('token');
        // На вход — с возвратом на этот же экран CRM.
        const toLogin = () => navigate(loginPathWithRedirect(location.pathname + location.search));
        if (!token) { toLogin(); return; }
        if (!currentUser) fetchCurrentUser().catch(toLogin);
    }, [currentUser, fetchCurrentUser, navigate, location.pathname, location.search]);

    // Fire the CRM-specific tour on first visit. ?tour=1 forces it for admins
    // previewing the experience. Cabinet vs CRM tours track independently.
    useEffect(() => {
        if (!currentUser) return;
        const forced = new URLSearchParams(location.search).get('tour') === '1';
        if (forced) { setTourOpen(true); return; }
        if (!hasCompletedTour(currentUser.id, CRM_TOUR_PREFIX)) {
            const t = setTimeout(() => setTourOpen(true), 350);
            return () => clearTimeout(t);
        }
    }, [currentUser, location.search]);

    // Автозавершение прошедших сессий — как делает десктопный дашборд
    // (CrmDashboard.tsx). Без него у тех, кто ведёт CRM только с телефона
    // и не жмёт «Прошла», прошедшие сессии висели «запланированными», и в
    // «Финансах» / карточке клиента долг был меньше реального (долг
    // считается только по завершённым). Запускаем при входе и когда
    // приложение снова открыли (PWA живёт днями), не чаще раза в 10 минут.
    // Если что-то закрылось — поднимаем crmDataVersion, экраны перечитают данные.
    const [crmDataVersion, setCrmDataVersion] = useState(0);
    const lastAutoCompleteAt = useRef(0);
    // Волна 2 (X2-ia-navigation-M3): вход в CRM — по тому же правилу, что на
    // сервере (require_specialist). Раньше пускали любого админа, а сервер
    // отвечал ему 403: пустая «Сегодня» без клиентов и сессий.
    const canUseCrm = canUsePsyCrm(currentUser);
    useEffect(() => {
        if (!canUseCrm) return;
        const run = () => {
            if (Date.now() - lastAutoCompleteAt.current < AUTO_COMPLETE_EVERY_MS) return;
            lastAutoCompleteAt.current = Date.now();
            crmApi.autoCompleteSessions()
                .then(r => { if ((r?.autoCompleted ?? 0) > 0) setCrmDataVersion(v => v + 1); })
                .catch(() => { lastAutoCompleteAt.current = 0; });
        };
        run();
        const onVisible = () => { if (document.visibilityState === 'visible') run(); };
        document.addEventListener('visibilitychange', onVisible);
        return () => document.removeEventListener('visibilitychange', onVisible);
    }, [canUseCrm]);
    // 09.11 (ревью п. 6): подключён ли Google Календарь — от этого зависят кнопка
    // синхронизации на «Сегодня» и пустой список клиентов. Шторка подключения
    // «Календарь и счета» живёт здесь: её открывают меню «Psy-CRM ▾» и экраны.
    const crmSettings = useCrmStore(s => s.crmSettings);
    const fetchCrmSettings = useCrmStore(s => s.fetchCrmSettings);
    const [calendarOpen, setCalendarOpen] = useState(false);
    useEffect(() => {
        if (canUseCrm) fetchCrmSettings();
    }, [canUseCrm, fetchCrmSettings]);
    // Не загрузилось — null: экраны ведут себя как раньше (кнопка ⟳ видна).
    const calendarConnected: boolean | null = crmSettings ? !!crmSettings.calendarId : null;
    const outletContext = useMemo<MobileCrmOutletContext>(() => ({
        crmDataVersion,
        calendarConnected,
        openCalendarSetup: () => setCalendarOpen(true),
    }), [crmDataVersion, calendarConnected]);

    if (!currentUser) {
        // X5-05: сразу оболочка с вкладками и скелетоном — экран не прыгает.
        return (
            <div style={{ minHeight: '100vh', background: COLOR.sunken, display: 'flex', justifyContent: 'center' }}>
                <div style={{
                    // 09.11 фаза 3: фон экрана — бумага (карточки и группы строк — card поверх неё).
                    width: '100%', maxWidth: 480, minHeight: '100vh', background: COLOR.paper,
                    fontFamily: FONT.sans, color: COLOR.ink,
                }}>
                    <WorkspaceBar current="crm" user={null} />
                    <div role="status" aria-busy="true" style={{ padding: 16, display: 'flex', flexDirection: 'column', gap: 14 }}>
                        <span className="sr-only">Загружаем CRM…</span>
                        <Skeleton height={32} width="45%" />
                        <Skeleton height={56} />
                        <SkeletonList count={3} label="Загружаем сессии" cardHeight={72} />
                    </div>
                </div>
                <TabBar />
            </div>
        );
    }

    if (!canUseCrm) {
        // 2026-06-02: bounce to /m (mobile home) instead of /dashboard
        // (десктоп-в-мобиле) — последовательно с тем, что /m теперь основной
        // на телефоне для всех ролей.
        // Админ без Psy-CRM — в свою мобильную админку, остальные — на /m.
        // <Navigate>, а не navigate() во время отрисовки (обход 10.10).
        // Шаг 5 (30.11): «может ли в админку» — одно правило на все оболочки.
        return <Navigate to={canUseMobileAdmin(currentUser) ? '/m/admin' : '/m'} replace />;
    }

    // Пункты раздела в шторке «Куда перейти» — под общим списком разделов.
    const sectionItems: WorkspaceExtraItem[] = [
        {
            key: 'profile', to: '/m/crm/profile', label: 'Анкета',
            hint: 'Как вас видят клиенты в каталоге',
            current: location.pathname.startsWith('/m/crm/profile'),
        },
        {
            key: 'schedule', to: '/m/crm/schedule', label: 'Часы приёма',
            hint: 'Когда к вам можно записаться на сайте',
            current: location.pathname.startsWith('/m/crm/schedule'),
        },
        {
            // 09.11: шторка подключения Google Календаря.
            key: 'calendar', onClick: () => setCalendarOpen(true), label: 'Календарь и счета',
            hint: calendarConnected === false
                ? 'Google Календарь не подключён — подключить'
                : 'Google Календарь, счета для оплаты',
        },
    ];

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
                // 09.11 фаза 3: бумага, как в клиентском /m — группы строк (card) на ней видны.
                background: COLOR.paper,
                display: 'flex',
                flexDirection: 'column',
                paddingBottom: 'calc(72px + env(safe-area-inset-bottom, 0px))',
                fontFamily: FONT.sans,
                color: COLOR.ink,
                boxShadow: `0 0 0 1px ${COLOR.ink05}`,
            }}>
                {/* Шапка рабочего места: «Psy-CRM ▾» и уведомления — общая полоса
                    WorkspaceBar (шаг 5, 30.11). Отступ под «чёлку» iPhone она
                    несёт сама (скрин владельца 31.08).
                    Wave 1: кнопка «десктоп» убрана, как в админке 02.06 и в
                    /m/me (аудит G6-04, X2-03). */}
                <WorkspaceBar
                    current="crm"
                    user={currentUser}
                    extraItems={sectionItems}
                    right={<NotificationsBell color={WORKSPACE_BAR_INK} />}
                />

                <main data-mobile-scroll style={{ flex: 1, overflow: 'auto' }}>
                    <div key={location.pathname} className="mobile-page">
                        <Outlet context={outletContext} />
                    </div>
                </main>
            </div>

            <TabBar />

            <CalendarSetupSheet open={calendarOpen} onClose={() => setCalendarOpen(false)} />

            {tourOpen && <MobileCrmTour onClose={() => setTourOpen(false)} />}
        </div>
    );
}

const AUTO_COMPLETE_EVERY_MS = 10 * 60 * 1000;

/** Нижние вкладки (В4): Сегодня · Клиенты · Сессии · Финансы · Заметки. */
function TabBar() {
    return (
        <nav aria-label="Разделы CRM" style={{
            position: 'fixed',
            bottom: 0,
            left: '50%',
            transform: 'translateX(-50%)',
            width: '100%',
            maxWidth: 480,
            background: COLOR.card,
            borderTop: `1px solid ${COLOR.ink08}`,
            display: 'grid',
            gridTemplateColumns: 'repeat(5, 1fr)',
            paddingBottom: 'env(safe-area-inset-bottom, 0px)',
            zIndex: Z.nav,
        }}>
            <TabLink to="/m/crm/today" icon={CalendarDays} label="Сегодня" />
            <TabLink to="/m/crm/clients" icon={Users} label="Клиенты" />
            <TabLink to="/m/crm/sessions" icon={ClipboardList} label="Сессии" />
            <TabLink to="/m/crm/finance" icon={Wallet} label="Финансы" />
            <TabLink to="/m/crm/notes" icon={FileText} label="Заметки" />
        </nav>
    );
}

function TabLink({ to, icon: Icon, label }: { to: string; icon: React.ElementType; label: string }) {
    return (
        <NavLink
            to={to}
            style={({ isActive }) => ({
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                justifyContent: 'center',
                gap: 4,
                padding: '10px 0 12px',
                color: isActive ? COLOR.accentInk : COLOR.ink60,
                textDecoration: 'none',
                fontSize: TEXT.caption,
                fontWeight: isActive ? 600 : 500,
                lineHeight: 1,
            })}
        >
            <Icon size={22} strokeWidth={2} />
            <span>{label}</span>
        </NavLink>
    );
}
