import { useState, useEffect, useMemo } from 'react';
import { useSearchParams, useNavigate } from 'react-router-dom';
import { useUserStore } from '../../store/userStore';
import { RESOURCES, LOCATIONS } from '../../utils/data';
import { activeLocations } from '../../utils/activeCenters';
import { Search, LayoutGrid, List, Check, X, Loader2, MousePointerClick } from 'lucide-react';
import clsx from 'clsx';
import { AdminChessboardView } from '../../components/admin/AdminChessboardView';
import { bookingsApi } from '../../api/bookings';
import { toast } from 'sonner';
import { GH, GH_SANS, GH_MONO } from '../../hooks/useDesignFlag';
import type { BookingHistoryItem } from '../../store/types';
import { useConfirmDialog } from '../../components/ui/ConfirmDialogProvider';
import { Sheet } from '../../components/ui/Sheet';
import { Button } from '../../components/ui/Button';
import { Field, TextArea } from '../../components/ui/Field';
import { StatusBadge } from '../../components/ui/StatusBadge';
import { EmptyState } from '../../components/ui/EmptyState';
import { ErrorBar } from '../../components/ui/ErrorBar';
import { SkeletonList } from '../../components/ui/Skeleton';
import { STATUS, COLOR } from '../../design/tokens';
import { formatGel, formatDateLabel } from '../../utils/format';
import { parseUTC } from '../../utils/dateUtils';
import { DueBadge } from '../../components/admin/DueBadge';
import { computeDueByBooking, type DueInfo } from '../../utils/dueAmounts';
import { applyAllocation } from '../../utils/balanceAllocation';
import { useAllocationIndex, usePaidVia, usePaidToday } from '../../hooks/useBalanceAllocation';
import type { PaidViaItem, PaidTodayResponse } from '../../api/balanceAllocation';
import { hoursUntilBookingStart } from '../../utils/subscription';
import { AdminCancelBookingModal, seriesTailOf, type CancelScope, type SeriesTail } from '../../components/admin/AdminCancelBookingModal';
import { BookingPriceModal } from '../../components/admin/BookingPriceModal';
import { ruCountWord, ruPlural } from '../../utils/plural';
import { ExtendBookingModal, AddExtrasModal } from '../../components/admin/BookingTodayEditModals';
import { subscriptionLifecycle } from '../../utils/subscription';
import { statusLabel } from '../../design/statuses';
import { hasPermission, isViewOnlyStaff } from '../../utils/permissions';
import { useRecentWeeklyRebates } from '../../hooks/useRecentWeeklyRebates';
import { weeklyRebateNote, rebateRowsOnce } from '../../utils/weeklyRebateNote';
import { toastApiError } from '../../utils/errors';
import { branchLabel } from '../mobile/admin/branchLabel';

type ViewMode = 'list' | 'grid';
type TimeFilter = 'all' | 'today' | 'upcoming' | 'completed';

// Момент начала брони в мс (Тбилиси-наивно, как хранится). Для хронологической
// сортировки и группировки список раньше сортировался по createdAt — «когда
// оформили», а не «когда бронь» — из-за чего порядок выглядел хаотично.
function bookingStartMs(b: BookingHistoryItem): number {
    try {
        const raw: any = b.date;
        const day = typeof raw === 'string'
            ? raw.split('T')[0].split(' ')[0]
            : new Date(raw).toISOString().split('T')[0];
        const t = (b as any).startTime || '00:00';
        const ms = new Date(`${day}T${t}`).getTime();
        return isNaN(ms) ? 0 : ms;
    } catch {
        return 0;
    }
}

// Куда бронь попадает относительно сегодняшнего дня (Тбилиси = локальное время
// админки). today | upcoming | past.
function bookingBucket(ms: number, now: Date = new Date()): 'today' | 'upcoming' | 'past' {
    const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const todayEnd = todayStart + 24 * 60 * 60 * 1000;
    if (ms >= todayStart && ms < todayEnd) return 'today';
    return ms >= todayEnd ? 'upcoming' : 'past';
}

// Grid House style primitives — survive the dual-UI cleanup. These were
// originally declared at the bottom of the file alongside the inlined GH
// component; consolidating up here so they're easier to find.
const ghabMono: React.CSSProperties = {
    fontFamily: GH_MONO,
    fontSize: 12,
    letterSpacing: '0.06em',
    textTransform: 'uppercase' as const,
};
const ghabHairline = `1px solid ${GH.ink10}`;

// Card-style action button used in list view (per-booking action row).
const ghActionBtn = (color: string, borderColor: string): React.CSSProperties => ({
    fontFamily: GH_MONO,
    fontSize: 12,
    letterSpacing: '0.06em',
    textTransform: 'uppercase' as const,
    background: 'transparent',
    color,
    border: `1px solid ${borderColor}`,
    cursor: 'pointer',
    padding: '5px 10px',
});

// Underlined-text style button used inside the dense table view.
const ghTableLinkBtn = (color: string): React.CSSProperties => ({
    fontFamily: GH_MONO,
    fontSize: 12,
    letterSpacing: '0.06em',
    textTransform: 'uppercase' as const,
    background: 'transparent',
    color,
    border: 'none',
    borderBottom: `1px solid ${GH.ink10}`,
    cursor: 'pointer',
    padding: '2px 4px',
});

// Филиалы для фильтра списка — те же, что в шахматке.
// Только работающие центры (03.12.2026): закрытых в фильтре нет; при одном центре фильтра нет вовсе.
// Функция, а не константа модуля: список читает хранилище центров — считаем при показе.
const branches = () => activeLocations();

/** Филиал брони: из брони, а у старых броней без него — по кабинету. */
function bookingBranch(b: BookingHistoryItem): string | undefined {
    return b.locationId || RESOURCES.find(r => r.id === b.resourceId)?.locationId;
}

export function AdminBookings() {
    const [searchParams] = useSearchParams();
    // Excel #59 — ?view=grid deep-link from "Перенести" action flips to the
    // chessboard right away so the highlighted booking is visible.
    const viewFromQuery = searchParams.get('view');
    const navigate = useNavigate();
    const { bookings, users, fetchUsers, fetchAllBookings, cancelBooking, listForReRent, currentUser } = useUserStore();
    const [filterStatus, setFilterStatus] = useState<string>('all');
    const [timeFilter, setTimeFilter] = useState<TimeFilter>('all');
    // Филиал (владелец 06.10): выбор помним на этом компьютере.
    const [branchFilter, setBranchFilterState] = useState<string>(() => {
        // Сохранённый закрытый центр (или фильтр при одном центре) — сбрасываем на «все»:
        // иначе список молча показывал бы только брони Палиашвили или Абусеридзе.
        try {
            const v = localStorage.getItem('admin.bookings.branch') || 'all';
            const list = branches();
            return list.length > 1 && list.some(l => l.id === v) ? v : 'all';
        } catch { return 'all'; }
    });
    const setBranchFilter = (v: string) => {
        setBranchFilterState(v);
        try { localStorage.setItem('admin.bookings.branch', v); } catch { /* приватный режим */ }
    };
    // «Оплачено сегодня» (08.10, админы: свести кассу за день) — брони,
    // оплаченные деньгами, принятыми сегодня, по раскладке ленты.
    const [paidTodayOnly, setPaidTodayOnly] = useState(false);
    const paidToday = usePaidToday(paidTodayOnly, users, bookings);
    const paidTodayIds = useMemo(
        () => (paidToday.data ? new Set(paidToday.data.items.map(i => i.bookingId)) : null),
        [paidToday.data],
    );
    const [search, setSearch] = useState(searchParams.get('search') || '');
    // 25.10: ссылка «бронь №…» из карточки клиента может вести на бронь старше
    // загруженного окна дат — догружаем её дни, чтобы поиск её нашёл.
    const ensureBookingLoaded = useUserStore(s => s.ensureBookingLoaded);
    const searchRole = useUserStore(s => s.currentUser?.role);
    useEffect(() => {
        const id = search.trim();
        // Ждём роль: без неё догрузка молча откажется (админский список).
        if (!searchRole) return;
        if (/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)) void ensureBookingLoaded(id);
    }, [search, searchRole, ensureBookingLoaded]);
    // Default view = chessboard (admin team works in shahmatka day-to-day).
    // Honour ?view=list in the URL so deep-links/bookmarks still open in
    // list mode if explicitly requested.
    const [viewMode, setViewMode] = useState<ViewMode>(viewFromQuery === 'list' ? 'list' : 'grid');

    // Подтверждения — общее окно с кнопками-действиями (wave 1), вместо
    // своего ConfirmationModal с «Да, отменить».
    const { confirm } = useConfirmDialog();
    // Правка цены — своё окно (BookingPriceModal): принимает «22,5», показывает,
    // сколько вернётся или спишется с баланса клиента.
    const [priceBooking, setPriceBooking] = useState<BookingHistoryItem | null>(null);
    const [extendModalId, setExtendModalId] = useState<string | null>(null);
    const [extrasModalId, setExtrasModalId] = useState<string | null>(null);

    // Полный админский список броней. При прямом заходе на /admin/bookings
    // в сторе лежат только «мои + публичные» брони от стартового
    // fetchBookings (у публичных нет имён), и по ним «Броней не найдено»
    // было бы неправдой. Поэтому грузим всё на mount (как Dashboard) и
    // до ответа показываем силуэты, при сбое — полосу с «Повторить».
    const [allListStatus, setAllListStatus] = useState<'loading' | 'ready' | 'error'>('loading');
    const loadAllBookings = async () => {
        setAllListStatus(s => (s === 'ready' ? 'ready' : 'loading'));
        const ok = await fetchAllBookings();
        setAllListStatus(prev => (ok ? 'ready' : prev === 'ready' ? 'ready' : 'error'));
    };
    // Только для списка: шахматка (AdminChessboardView) сама грузит полный
    // список на mount — иначе два одинаковых тяжёлых запроса (6000+ броней).
    const viewerRole = useUserStore(s => s.currentUser?.role);
    useEffect(() => {
        // Роль ещё не подгрузилась — fetchAllBookings молча откажется; ждём её (02.10).
        if (!viewerRole || viewMode !== 'list' || allListStatus === 'ready') return;
        void loadAllBookings();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [viewMode, viewerRole]);

    useEffect(() => {
        // На mount — один раз. Дополнительно дёргаем при возврате на вкладку,
        // т.к. имена клиентов в шахматке зависят от users[]; если фетч на
        // mount упал по таймауту (мобильная сеть, blip) — на следующем
        // фокусе подтянется и слоты перерисуются с именами вместо email'ов.
        fetchUsers();
        const onFocus = () => {
            if (document.visibilityState === 'visible') fetchUsers();
        };
        document.addEventListener('visibilitychange', onFocus);
        window.addEventListener('focus', onFocus);
        return () => {
            document.removeEventListener('visibilitychange', onFocus);
            window.removeEventListener('focus', onFocus);
        };
    }, [fetchUsers]);

    // Скорость 23.10: поиск клиента был users.find на каждую из 5000 броней
    // при каждой перерисовке. Справочник строим один раз на список клиентов.
    const userByKey = useMemo(() => {
        const m = new Map<string, (typeof users)[number]>();
        for (const u of users) {
            if (u.id && !m.has(u.id)) m.set(u.id, u);
            if (u.email && !m.has(u.email)) m.set(u.email, u);
        }
        return m;
    }, [users]);

    const getUserName = (email: string) => {
        const u = userByKey.get(email);
        if (u?.name) return u.name;
        // Fallback: если userStore ещё не догрузил юзера (timing race на
        // мобильном) — показываем хотя бы префикс email, а не «полный
        // адрес как имя клиента». Также покрывает случай когда у юзера
        // в БД нет name (редко, но возможно для legacy-аккаунтов).
        if (typeof email === 'string' && email.includes('@')) return email.split('@')[0];
        return (email || '').slice(0, 12) || 'Гость';
    };

    // Фильтр и сортировка 5000 броней — только когда меняются брони, клиенты
    // или фильтры, а не при каждом открытии окна/наборе символа (скорость 23.10).
    // Минута как зависимость: «сегодня/предстоящие/прошедшие» сдвигаются со
    // временем и без новых данных (на ближайшей перерисовке).
    const nowMinute = Math.floor(Date.now() / 60000);
    const filteredBookings = useMemo(() => {
    const nowRef = new Date(nowMinute * 60000);
    const startMs = new Map<string, number>();
    const msOf = (b: BookingHistoryItem) => {
        let v = startMs.get(b.id);
        if (v === undefined) { v = bookingStartMs(b); startMs.set(b.id, v); }
        return v;
    };
    return bookings
        .filter(b => {
            if (filterStatus !== 'all' && b.status !== filterStatus) return false;
            if (branchFilter !== 'all' && bookingBranch(b) !== branchFilter) return false;
            if (paidTodayOnly && paidTodayIds && !paidTodayIds.has(b.id)) return false;
            if (timeFilter !== 'all') {
                const bk = bookingBucket(msOf(b), nowRef);
                if (timeFilter === 'today' && bk !== 'today') return false;
                if (timeFilter === 'upcoming' && bk !== 'upcoming') return false;
                if (timeFilter === 'completed' && bk !== 'past') return false;
            }
            if (search) {
                const term = search.toLowerCase();
                const userName = (getUserName(b.userId) || '').toLowerCase();
                const userId = (b.userId || '').toLowerCase();
                const bookingId = (b.id || '').toLowerCase();
                return userName.includes(term) || userId.includes(term) || bookingId.includes(term);
            }
            return true;
        })
        // Хронологически: сначала СЕГОДНЯШНИЕ (по времени), затем предстоящие
        // (по времени), затем прошлые (свежие сверху). Раньше сортировали по
        // createdAt — «когда оформили», из-за чего порядок не совпадал с днём.
        .sort((a, b) => {
            const ma = msOf(a);
            const mb = msOf(b);
            const rank = (ms: number) => {
                const bk = bookingBucket(ms, nowRef);
                return bk === 'today' ? 0 : bk === 'upcoming' ? 1 : 2;
            };
            const ra = rank(ma);
            const rb = rank(mb);
            if (ra !== rb) return ra - rb;
            // сегодня и предстоящие — раньше выше; прошлые — свежие выше
            return ra === 2 ? mb - ma : ma - mb;
        });
    // getUserName читает только userByKey — его и держим в зависимостях.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [bookings, userByKey, filterStatus, branchFilter, paidTodayOnly, paidTodayIds, timeFilter, search, nowMinute]);

    const handleEditPrice = (bookingId: string, _currentPrice?: number) => {
        setPriceBooking(bookings.find(b => b.id === bookingId) || null);
    };

    // Excel #66 — instead of a yes/no confirm, open the admin cancel modal
    // so the admin picks refund policy (100% / 50% / 0%) and records a reason
    // for anything other than the default full refund.
    const [cancelModal, setCancelModal] = useState<{
        open: boolean; bookingId: string; label: string;
        // Excel #24 — бронь из серии: выбор «только эту / эту и следующие»
        // делается прямо в окне отмены.
        seriesGroupId?: string; series?: SeriesTail | null;
        booking?: BookingHistoryItem | null;
    }>({ open: false, bookingId: '', label: '' });

    const handleCancel = async (bookingId: string) => {
        const b = bookings.find(x => x.id === bookingId);
        const userName = b ? getUserName(b.userId) : '';
        const label = b ? `${userName} · ${b.startTime} · ${b.finalPrice}₾` : '';

        // Аудит 29.09 (G7-admin-core-M1): раньше тут был системный confirm, где
        // «ОК» отменял ВСЮ серию, а выбранный потом штраф к серии не применялся.
        // Теперь выбор — в окне отмены, по умолчанию «только эта бронь».
        // 25.10: хвост серии — по всей серии с сервера (она может уходить дальше окна дат).
        let seriesRows: BookingHistoryItem[] | null = null;
        if (b?.recurringGroupId) {
            try { seriesRows = await bookingsApi.getSeriesBookings(b.recurringGroupId); } catch { seriesRows = null; }
        }
        const series = b ? seriesTailOf(b, seriesRows ?? bookings) : null;
        setCancelModal({
            open: true, bookingId, label,
            seriesGroupId: series ? b?.recurringGroupId : undefined,
            series,
            booking: b ?? null,
        });
    };

    const handleCancelConfirm = async (option: 'full' | 'half' | 'none', reason: string, scope: CancelScope) => {
        const refundPercent = option === 'full' ? 1.0 : option === 'half' ? 0.5 : 0.0;
        if (scope === 'series' && cancelModal.seriesGroupId) {
            // «Эта и все следующие»: якорь — эта бронь (более ранние брони серии
            // остаются), выбранный возврат применяется к каждой отменённой брони.
            try {
                const res = await bookingsApi.cancelRecurringSeries(
                    cancelModal.seriesGroupId, cancelModal.bookingId,
                    { refundPercent, reason: reason || undefined },
                );
                toast.success(
                    `Отменено ${ruCountWord(res?.cancelled ?? 0, ['бронь', 'брони', 'броней'])} серии, `
                    + `возврат ${Math.round(refundPercent * 100)}%`,
                );
            } catch (e: any) {
                const d = e?.response?.data?.detail;
                toast.error(typeof d === 'string' ? d : 'Не удалось отменить серию');
            }
            useUserStore.getState().fetchAllBookings();
            return;
        }
        try {
            await cancelBooking(cancelModal.bookingId, undefined, undefined, undefined, {
                refundPercent,
                reason: reason || undefined,
            });
            const msg = option === 'full'
                ? 'Бронь отменена, возврат 100%'
                : option === 'half'
                ? 'Бронь отменена, возврат 50%'
                : 'Бронь отменена, возврат 0% (штраф)';
            toast.success(msg);
        } catch {
            // cancelBooking slice already shows an error toast
        }
    };

    // Excel #67: same button toggles. Previously the modal always said
    // «выставить» and the toast always said «выставлен» — even when the user
    // was actually trying to remove the listing. Now we branch on current
    // state and await so the toast reflects what actually happened.
    // Wave 1: функция называется «Пересдать» (решение владельца).
    const handleReRent = async (bookingId: string) => {
        const booking = bookings.find(b => b.id === bookingId);
        const isCurrentlyListed = !!booking?.isReRentListed;
        const ok = await confirm(isCurrentlyListed
            ? {
                title: 'Снять с пересдачи?',
                body: 'Бронь останется за клиентом, другие её больше не увидят.',
                confirmLabel: 'Снять с пересдачи',
                cancelLabel: 'Оставить',
            }
            : {
                title: 'Пересдать бронь?',
                body: 'Время увидят другие. Если его займут, эту бронь отменим и вернём клиенту 50%.',
                confirmLabel: 'Пересдать',
                cancelLabel: 'Не пересдавать',
            });
        if (!ok) return;
        try {
            await listForReRent(bookingId);
            toast.success(isCurrentlyListed ? 'Бронь снята с пересдачи' : 'Бронь на пересдаче');
            // Make sure the chessboard view also picks up the new flag.
            useUserStore.getState().fetchAllBookings();
        } catch {
            // listForReRent already toasts the error
        }
    };

    // Excel #28 — restore the lost "Продлить" action for admins. Теперь с
    // выбором времени (30/60/90/120), а не жёстко +30.
    const [extendingId] = useState<string | null>(null);
    const handleExtend = (bookingId: string) => setExtendModalId(bookingId);
    const handleAddExtras = (bookingId: string) => setExtrasModalId(bookingId);

    // Перевод брони с баланса на абонемент (owner 2026-07-25). Показывается
    // только для сегодняшних броней, оплаченных с баланса, у клиента с
    // действующим абонементом. Деньги вернутся на баланс, часы спишутся.
    const [convertingId, setConvertingId] = useState<string | null>(null);
    // Можно ли предложить перевод: сегодня + не абонемент + у клиента активный абон.
    const canToSubscription = (b: BookingHistoryItem): boolean => {
        if (bookingBucket(bookingStartMs(b)) !== 'today') return false;
        if (b.paymentMethod === 'subscription') return false;
        // Бонусная бронь: бонус-час уже потрачен — перевод списал бы ещё и
        // часы абонемента за тот же слот (бэкенд тоже откажет).
        if (b.paymentMethod === 'bonus') return false;
        const client = users.find(u => u.email === b.userId || u.id === b.userId);
        return subscriptionLifecycle(client?.subscription as any) === 'active';
    };
    const handleToSubscription = async (bookingId: string) => {
        const ok = await confirm({
            title: 'Списать с абонемента?',
            body: 'Деньги за эту бронь вернутся на баланс клиента, а часы спишутся с его абонемента.',
            confirmLabel: 'Списать с абонемента',
            cancelLabel: 'Оставить как есть',
        });
        if (!ok) return;
        setConvertingId(bookingId);
        try {
            await bookingsApi.convertToSubscription(bookingId);
            toast.success('Бронь переведена на абонемент');
            useUserStore.getState().fetchAllBookings();
        } catch (e: any) {
            toastApiError(e, 'Не удалось перевести на абонемент');
        }
        setConvertingId(null);
    };

    // Excel #59 — "Перенести" navigates to the grid view with this booking
    // highlighted and scrolled into view. The admin then drags it to the new
    // slot using the existing drag-to-move handler in AdminChessboardView.
    // Волна 4: вид переключаем явно — иначе на той же странице URL менялся,
    // а список оставался списком.
    const handleMove = (bookingId: string) => {
        setViewMode('grid');
        navigate(`/admin/bookings?view=grid&highlight=${bookingId}`);
    };
    // Клик по строке списка — та же панель брони, что в шахматке.
    const openInGrid = (bookingId: string) => {
        setViewMode('grid');
        navigate(`/admin/bookings?view=grid&highlight=${bookingId}`);
    };

    // «К оплате / оплачено» в списке — та же карта, что в шахматке и «Сегодня»
    // (только computeDueByBooking + раскладка ленты applyAllocation, 03.10;
    // своих формул нет).
    const allocIndex = useAllocationIndex(users, bookings);
    const moneyHidden = useUserStore(s => isViewOnlyStaff(s.currentUser));
    const dueMap = useMemo(() => {
        // «Только просмотр» (01.12.2026): балансы клиентов такому администратору сервер
        // не отдаёт, и экран посчитал бы каждую бронь «к оплате» — ложная тревога.
        // Денежных меток у него нет вовсе.
        if (moneyHidden) return new Map<string, DueInfo>();
        const bal = new Map<string, number>();
        for (const u of users) {
            const v = Number((u as any).balance ?? 0);
            if (u.email) bal.set(u.email, v);
            if (u.id) bal.set(String(u.id), v);
        }
        const balanceOf = (uid: string) => (bal.has(uid) ? bal.get(uid)! : null);
        return applyAllocation(computeDueByBooking(bookings, balanceOf), bookings, allocIndex, balanceOf);
    }, [bookings, users, allocIndex, moneyHidden]);

    // Недельная скидка с последнего понедельника — та же метка, что в «Сегодня»
    // (ревизия 02.10): один раз на клиента, у его первой брони в списке.
    const rebates = useRecentWeeklyRebates(hasPermission(currentUser, 'finance.view_reports'));
    const canonClient = new Map<string, string>();
    for (const u of users) {
        const key = String(u.id || u.email || '');
        if (u.id) canonClient.set(String(u.id), key);
        if (u.email) canonClient.set(u.email, key);
    }
    const rebateRow = rebateRowsOnce(
        filteredBookings.map(b => ({ bookingId: b.id, clientKey: canonClient.get(b.userId) || b.userId, userId: b.userId })),
        rebates,
    );

    const [approvingId, setApprovingId] = useState<string | null>(null);
    const [rejectingId, setRejectingId] = useState<string | null>(null);

    const handleApprove = async (bookingId: string) => {
        setApprovingId(bookingId);
        try {
            const res = await bookingsApi.approveBooking(bookingId);
            toast.success(res.approvalNote || 'Бронь одобрена');
            // Refresh bookings
            useUserStore.getState().fetchAllBookings();
        } catch (e: any) {
            toastApiError(e, 'Ошибка при одобрении');
        }
        setApprovingId(null);
    };

    // Отклонение горячей брони. Причина — короткий текст для клиента (придёт
    // в TG/in-app). Раньше — window.prompt и затем ещё одно окно «Вы
    // уверены?»; теперь одна шторка с полем и кнопкой «Отклонить бронь».
    // Пустая причина → бэкенд сам подставит «Слот недоступен».
    const [rejectFor, setRejectFor] = useState<string | null>(null);
    const handleReject = (bookingId: string) => setRejectFor(bookingId);
    const submitReject = async (reason: string) => {
        const bookingId = rejectFor;
        if (!bookingId) return;
        setRejectingId(bookingId);
        try {
            await bookingsApi.rejectBooking(bookingId, reason.trim() || undefined);
            toast.success('Бронь отклонена, клиент уведомлён');
            setRejectFor(null);
            useUserStore.getState().fetchAllBookings();
        } catch (e: any) {
            toastApiError(e, 'Не удалось отклонить бронь');
        }
        setRejectingId(null);
    };

    // Shared modals rendered in both variants
    const modals = (
        <>
            <AdminCancelBookingModal
                isOpen={cancelModal.open}
                onClose={() => setCancelModal(p => ({ ...p, open: false }))}
                onConfirm={handleCancelConfirm}
                bookingLabel={cancelModal.label}
                series={cancelModal.series}
                booking={cancelModal.booking}
            />
            <RejectBookingSheet
                open={!!rejectFor}
                busy={!!rejectFor && rejectingId === rejectFor}
                onClose={() => setRejectFor(null)}
                onSubmit={submitReject}
            />
            <BookingPriceModal
                booking={priceBooking}
                onClose={() => setPriceBooking(null)}
                // fetchAllBookings, а не fetchBookings: тот грузит только «мои + публичные»
                // и после правки цены список админа терял чужие брони.
                onSaved={async () => { await useUserStore.getState().fetchAllBookings(); }}
            />
            <ExtendBookingModal
                bookingId={extendModalId}
                onClose={() => setExtendModalId(null)}
                onDone={() => useUserStore.getState().fetchAllBookings()}
            />
            <AddExtrasModal
                bookingId={extrasModalId}
                onClose={() => setExtrasModalId(null)}
                onDone={() => useUserStore.getState().fetchAllBookings()}
            />
        </>
    );

    return (

        <>
            {modals}
            <GridHouseAdminBookings
                bookings={bookings}
                filteredBookings={filteredBookings}
                viewMode={viewMode} setViewMode={setViewMode}
                filterStatus={filterStatus} setFilterStatus={setFilterStatus}
                branchFilter={branchFilter} setBranchFilter={setBranchFilter}
                paidTodayOnly={paidTodayOnly} setPaidTodayOnly={setPaidTodayOnly} paidToday={paidToday}
                timeFilter={timeFilter} setTimeFilter={setTimeFilter}
                search={search} setSearch={setSearch}
                navigate={navigate}
                getUserName={getUserName}
                handleEditPrice={handleEditPrice}
                handleCancel={handleCancel}
                handleReRent={handleReRent}
                handleExtend={handleExtend}
                handleAddExtras={handleAddExtras}
                handleToSubscription={handleToSubscription}
                canToSubscription={canToSubscription}
                convertingId={convertingId}
                handleMove={handleMove}
                handleApprove={handleApprove}
                handleReject={handleReject}
                approvingId={approvingId}
                rejectingId={rejectingId}
                extendingId={extendingId}
                allListStatus={allListStatus}
                onRetryAll={() => { void loadAllBookings(); }}
                dueMap={dueMap}
                rebateRow={rebateRow}
                onOpenInGrid={openInGrid}
            />
        </>
    );
}

type GHAdminBookingsProps = {
    bookings: BookingHistoryItem[];
    filteredBookings: BookingHistoryItem[];
    viewMode: ViewMode; setViewMode: (m: ViewMode) => void;
    filterStatus: string; setFilterStatus: (s: string) => void;
    branchFilter: string; setBranchFilter: (s: string) => void;
    paidTodayOnly: boolean; setPaidTodayOnly: (v: boolean) => void;
    paidToday: { data: PaidTodayResponse | null; loading: boolean; failed: boolean };
    timeFilter: TimeFilter; setTimeFilter: (t: TimeFilter) => void;
    search: string; setSearch: (s: string) => void;
    navigate: ReturnType<typeof useNavigate>;
    getUserName: (email: string) => string;
    handleEditPrice: (id: string, currentPrice: number) => void;
    handleCancel: (id: string) => void;
    handleReRent: (id: string) => void;
    handleExtend: (id: string) => void;
    handleAddExtras: (id: string) => void;
    handleToSubscription: (id: string) => void;
    canToSubscription: (b: BookingHistoryItem) => boolean;
    convertingId: string | null;
    handleMove: (id: string) => void;
    handleApprove: (id: string) => Promise<void>;
    handleReject: (id: string) => void;
    approvingId: string | null;
    rejectingId: string | null;
    extendingId: string | null;
    /** Полный админский список: 'ready' — только тогда можно сказать «броней нет». */
    allListStatus: 'loading' | 'ready' | 'error';
    onRetryAll: () => void;
    /** «Сколько взять» по брони — computeDueByBooking. */
    dueMap: Map<string, DueInfo>;
    /** Недельная скидка клиента (bookingId → ₾) — метка один раз на клиента. */
    rebateRow: Map<string, number>;
    /** Открыть бронь в шахматке (та же панель брони). */
    onOpenInGrid: (bookingId: string) => void;
};

/** Подпись «чем оплачено» под значком оплаты (06.10). */
function PaidViaNote({ item }: { item?: PaidViaItem }) {
    if (!item || !item.via.length) return null;
    // Оплачено сегодняшними деньгами — зелёным и жирно (сверка кассы за день).
    const color = item.kind === 'debt' ? STATUS.danger.fg : item.paidToday ? STATUS.ok.fg : GH.ink60;
    return (
        <div data-paid-via={item.kind} data-paid-today={item.paidToday ? 'yes' : undefined} style={{ fontSize: 12, color, fontWeight: item.paidToday ? 650 : 400, marginTop: 4, lineHeight: 1.35 }}>
            {item.via.join(' + ')}
        </div>
    );
}

function GridHouseAdminBookings(props: GHAdminBookingsProps) {
    const {
        bookings, filteredBookings, viewMode, setViewMode,
        filterStatus, setFilterStatus, timeFilter, setTimeFilter, search, setSearch,
        branchFilter, setBranchFilter, paidTodayOnly, setPaidTodayOnly, paidToday,
        navigate, getUserName, handleEditPrice, handleCancel,
        handleReRent, handleExtend, handleAddExtras, handleToSubscription, canToSubscription,
        convertingId, handleMove, handleApprove, handleReject,
        approvingId, rejectingId, extendingId,
        allListStatus, onRetryAll, dueMap, rebateRow, onOpenInGrid,
    } = props;

    const [narrow, setNarrow] = useState(() => typeof window !== 'undefined' && window.innerWidth < 768);
    useEffect(() => {
        const h = () => setNarrow(window.innerWidth < 768);
        window.addEventListener('resize', h);
        return () => window.removeEventListener('resize', h);
    }, []);

    // «Показать ещё 50» вместо тысячи строк разом (G7-06). Смена фильтра —
    // снова первые 50.
    const PAGE = 50;
    const [limit, setLimit] = useState(PAGE);
    useEffect(() => { setLimit(PAGE); }, [filterStatus, timeFilter, search, branchFilter, paidTodayOnly]);
    const visible = filteredBookings.slice(0, limit);
    const rest = filteredBookings.length - visible.length;
    // «Чем оплачено» (06.10): наличные в кассу / на счёт / абонемент / в долг —
    // с сервера по раскладке ленты, только для видимых строк.
    const storeUsers = useUserStore(s => s.users);
    const moneyHiddenList = useUserStore(s => isViewOnlyStaff(s.currentUser));
    const visibleIds = useMemo(() => visible.map(b => b.id), [visible]);
    const paidVia = usePaidVia(visibleIds, storeUsers, bookings);

    // «+ Бронь» — бронь за клиента делается в шахматке: выделить время → «Продолжить».
    const [pickHint, setPickHint] = useState(false);

    const MONO_LABEL: React.CSSProperties = {
        ...ghabMono,
        fontWeight: 500,
        color: GH.ink60,
    };

    const activeCount = bookings.filter((b) => b.status === 'confirmed').length;
    const pendingCount = bookings.filter((b) => b.status === 'pending_approval').length;

    // 'completed' — прошедшие: сервер отдаёт прошедшую confirmed как completed
    // (enrich_booking_status), и под «Подтверждена» их не найти. Подпись — из
    // словаря статусов («Прошла»), как в строках таблицы.
    const statusOptions = [
        { value: 'all', label: 'Все' },
        ...(['pending_approval', 'confirmed', 'completed', 'cancelled', 're-rented'] as const)
            .map(v => ({ value: v, label: statusLabel('booking', v, 'staff') })),
    ];

    // Статусы в строках — общий StatusBadge (слова из src/design/statuses.ts).

    // Кнопки действий строки — одни и те же для таблицы и карточек телефона.
    // Обработчики — прежние (отмена, перенос, продление, допы, пересдача, цена).
    const rowActions = (booking: BookingHistoryItem, touch: boolean) => {
        const linkBtn = (color: string) => (touch ? { ...ghActionBtn(color, GH.ink10), minHeight: 44 } : ghTableLinkBtn(color));
        return (
            <>
                {booking.status === 'pending_approval' && (
                    <>
                        <button
                            onClick={() => handleApprove(booking.id)}
                            disabled={approvingId === booking.id}
                            style={{
                                fontFamily: GH_MONO, fontSize: 12, fontWeight: 600,
                                letterSpacing: '0.06em', textTransform: 'uppercase' as const,
                                padding: touch ? '6px 12px' : '5px 8px', minHeight: touch ? 44 : undefined,
                                background: GH.ink, color: GH.paper,
                                border: 'none', cursor: 'pointer',
                                display: 'inline-flex', alignItems: 'center', gap: 4,
                            }}
                        >
                            {approvingId === booking.id ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />}
                            Принять
                        </button>
                        <button
                            onClick={() => handleReject(booking.id)}
                            disabled={rejectingId === booking.id}
                            style={{
                                fontFamily: GH_MONO, fontSize: 12, fontWeight: 600,
                                letterSpacing: '0.06em', textTransform: 'uppercase' as const,
                                padding: touch ? '6px 12px' : '5px 8px', minHeight: touch ? 44 : undefined,
                                background: 'transparent', color: GH.danger,
                                border: `1px solid ${GH.danger}`, cursor: 'pointer',
                                display: 'inline-flex', alignItems: 'center', gap: 4,
                            }}
                        >
                            {rejectingId === booking.id ? <Loader2 size={12} className="animate-spin" /> : <X size={12} />}
                            Отклонить
                        </button>
                    </>
                )}
                {booking.status === 'confirmed' && (
                    <>
                        <button
                            onClick={() => handleMove(booking.id)}
                            style={linkBtn(GH.ink60)}
                            title="Перенести — откроется шахматка"
                        >
                            Перенести
                        </button>
                        <button
                            onClick={() => handleExtend(booking.id)}
                            disabled={extendingId === booking.id}
                            style={linkBtn(GH.ink60)}
                            title="Продлить бронь — выбрать время"
                        >
                            {extendingId === booking.id ? '...' : 'Продлить'}
                        </button>
                        {bookingBucket(bookingStartMs(booking)) === 'today' && (
                            <button
                                onClick={() => handleAddExtras(booking.id)}
                                style={linkBtn(GH.ink60)}
                                title="Дозаказ — добавить кофе и т.п."
                            >
                                + Доп
                            </button>
                        )}
                        {canToSubscription(booking) && (
                            <button
                                onClick={() => handleToSubscription(booking.id)}
                                disabled={convertingId === booking.id}
                                style={linkBtn(GH.ink60)}
                                title="Списать с абонемента вместо баланса — деньги вернутся, спишутся часы"
                            >
                                {convertingId === booking.id ? '...' : 'На абонемент'}
                            </button>
                        )}
                        <button
                            onClick={() => handleEditPrice(booking.id, booking.finalPrice)}
                            style={linkBtn(GH.ink60)}
                        >
                            Цена
                        </button>
                        {/* 09.11 (владелец): пересдача — только меньше чем за сутки; раньше — обычная отмена. */}
                        {(booking.isReRentListed || hoursUntilBookingStart(booking) < 24) && (
                        <button
                            onClick={() => handleReRent(booking.id)}
                            style={linkBtn(GH.ink60)}
                            title={booking.isReRentListed ? 'Снять с пересдачи' : 'Пересдать: отдать время другим, клиенту вернём 50%'}
                        >
                            {booking.isReRentListed ? 'Снять с пересдачи' : 'Пересдать'}
                        </button>
                        )}
                        <button
                            onClick={() => handleCancel(booking.id)}
                            style={linkBtn(GH.danger)}
                        >
                            Отменить
                        </button>
                    </>
                )}
                {/* Завершившаяся СЕГОДНЯШНЯЯ бронь: админ всё ещё может добить
                    время по факту, дозаказать допы и поправить цену. В базе
                    статус ещё 'confirmed' (completed — только в ответе API),
                    поэтому бэкенд эти правки принимает. */}
                {booking.status === 'completed' && bookingBucket(bookingStartMs(booking)) === 'today' && (
                    <>
                        <button
                            onClick={() => handleExtend(booking.id)}
                            disabled={extendingId === booking.id}
                            style={linkBtn(GH.ink60)}
                            title="Добить время по факту — клиент занимался дольше"
                        >
                            {extendingId === booking.id ? '...' : 'Продлить'}
                        </button>
                        <button
                            onClick={() => handleAddExtras(booking.id)}
                            style={linkBtn(GH.ink60)}
                            title="Дозаказ — добавить кофе и т.п."
                        >
                            + Доп
                        </button>
                        {canToSubscription(booking) && (
                            <button
                                onClick={() => handleToSubscription(booking.id)}
                                disabled={convertingId === booking.id}
                                style={linkBtn(GH.ink60)}
                                title="Списать с абонемента вместо баланса — деньги вернутся, спишутся часы"
                            >
                                {convertingId === booking.id ? '...' : 'На абонемент'}
                            </button>
                        )}
                        <button
                            onClick={() => handleEditPrice(booking.id, booking.finalPrice)}
                            style={linkBtn(GH.ink60)}
                        >
                            Цена
                        </button>
                    </>
                )}
            </>
        );
    };

    const dateLabel = (b: BookingHistoryItem) => formatDateLabel(parseUTC(b.date), { timeZone: 'UTC', withYear: 'auto' });

    return (
        <div style={{ fontFamily: GH_SANS, color: GH.ink, background: GH.paper }}>
            {/* ── Шапка: заголовок, счётчики без нулей, «+ Бронь» и вид. */}
            <div style={{ borderBottom: `2px solid ${GH.ink}`, paddingBottom: narrow ? 12 : 16, marginBottom: narrow ? 14 : 20 }}>
                <div style={{ display: 'flex', alignItems: 'flex-end', justifyContent: 'space-between', gap: narrow ? 12 : 24, flexWrap: 'wrap' }}>
                    <div style={{ display: 'flex', alignItems: 'baseline', gap: narrow ? 16 : 28, flexWrap: 'wrap' }}>
                        <h1
                            style={{
                                fontSize: narrow ? 22 : 28,
                                fontWeight: 600,
                                letterSpacing: '-0.02em',
                                lineHeight: 1.2,
                                margin: 0,
                            }}
                        >
                            Бронирования
                        </h1>
                        <div style={{ display: 'flex', alignItems: 'baseline', gap: narrow ? 12 : 20, fontSize: 14, color: GH.ink60, flexWrap: 'wrap' }}>
                            <span><span className="num" style={{ color: GH.ink, fontWeight: 600 }}>{bookings.length}</span> в списке</span>
                            <span><span className="num" style={{ color: GH.ink, fontWeight: 600 }}>{activeCount}</span> {ruPlural(activeCount, ['активная', 'активные', 'активных'])}</span>
                            {pendingCount > 0 && (
                                <span style={{ color: STATUS.pending.fg }}>
                                    <span className="num" style={{ fontWeight: 600 }}>{pendingCount}</span> {pendingCount % 10 === 1 && pendingCount % 100 !== 11 ? 'ждёт' : 'ждут'} подтверждения
                                </span>
                            )}
                        </div>
                    </div>

                    <div style={{ display: 'flex', alignItems: 'center', gap: narrow ? 6 : 8 }}>
                        {/* G7-18 / X2-14: «+ Бронь» больше не уводит в личный кабинет —
                            бронь за клиента ставится в шахматке: выделить время → «Продолжить». */}
                        <button onClick={() => { setViewMode('grid'); setPickHint(true); }}
                            data-new-booking
                            style={{
                                padding: narrow ? '5px 10px' : '6px 16px',
                                border: ghabHairline,
                                cursor: 'pointer',
                                fontFamily: GH_MONO,
                                fontSize: 12,
                                letterSpacing: '0.06em',
                                textTransform: 'uppercase',
                                background: GH.ink,
                                color: GH.paper,
                                display: 'inline-flex', alignItems: 'center', gap: 6,
                            }}>
                            + Бронь
                        </button>
                        <div style={{ display: 'flex' }}>
                            {(['list', 'grid'] as const).map((m, i) => (
                                <button key={m} onClick={() => setViewMode(m)}
                                    aria-pressed={viewMode === m}
                                    style={{
                                        padding: narrow ? '5px 10px' : '6px 16px',
                                        border: 'none',
                                        cursor: 'pointer',
                                        fontFamily: GH_MONO,
                                        fontSize: 12,
                                        letterSpacing: '0.06em',
                                        textTransform: 'uppercase',
                                        background: viewMode === m ? GH.ink : 'transparent',
                                        color: viewMode === m ? GH.paper : GH.ink60,
                                        borderTop: ghabHairline, borderBottom: ghabHairline,
                                        borderLeft: ghabHairline,
                                        borderRight: i === 1 ? ghabHairline : 'none',
                                        display: 'inline-flex', alignItems: 'center', gap: 6,
                                    }}>
                                    {m === 'list' ? <><List size={12} /> Список</> : <><LayoutGrid size={12} /> Шахматка</>}
                                </button>
                            ))}
                        </div>
                    </div>
                </div>
            </div>

            {/* ── Grid view = chessboard ── */}
            {viewMode === 'grid' && (
                <>
                    {pickHint && (
                        <div
                            role="status"
                            data-pick-hint
                            style={{
                                display: 'flex', alignItems: 'center', gap: 12, marginBottom: 10,
                                padding: '10px 14px', border: ghabHairline, background: COLOR.accentSoft,
                                fontSize: 14, color: GH.ink,
                            }}
                        >
                            <MousePointerClick size={16} aria-hidden="true" />
                            <span style={{ flex: 1 }}>
                                <b style={{ fontWeight: 600 }}>Выделите время в сетке</b> — нажмите на свободную клетку кабинета и протяните, затем «Продолжить» и выберите клиента.
                            </span>
                            <button type="button" onClick={() => setPickHint(false)} aria-label="Скрыть подсказку"
                                style={{ background: 'transparent', border: 'none', cursor: 'pointer', color: GH.ink60, minWidth: 32, minHeight: 32 }}>
                                <X size={16} />
                            </button>
                        </div>
                    )}
                    <div style={{ border: ghabHairline, padding: 10, background: GH.paper }}>
                        <AdminChessboardView />
                    </div>
                </>
            )}

            {/* ── List view ── */}
            {viewMode === 'list' && (
                <>
                    {/* Filters */}
                    <div style={{ display: 'flex', flexDirection: 'column', gap: narrow ? 12 : 18, marginBottom: narrow ? 16 : 28 }}>
                        <div>
                            <div style={{ ...MONO_LABEL, marginBottom: 8 }}>Поиск</div>
                            <div style={{ position: 'relative', borderBottom: `2px solid ${GH.ink}`, paddingBottom: 8 }}>
                                <Search style={{ position: 'absolute', left: 0, top: '50%', transform: 'translateY(-80%)', width: 14, height: 14, color: GH.ink60 }} />
                                <input
                                    type="text"
                                    placeholder="Клиент, ID брони..."
                                    value={search}
                                    onChange={(e) => setSearch(e.target.value)}
                                    style={{
                                        width: '100%',
                                        paddingLeft: 24,
                                        paddingRight: 28,
                                        background: 'transparent',
                                        border: 'none',
                                        outline: 'none',
                                        fontFamily: GH_SANS,
                                        fontSize: 15,
                                        color: GH.ink,
                                    }}
                                />
                                {search && (
                                    <button
                                        onClick={() => setSearch('')}
                                        aria-label="Очистить поиск"
                                        style={{ position: 'absolute', right: 0, top: '50%', transform: 'translateY(-80%)', background: 'transparent', border: 'none', cursor: 'pointer', color: GH.ink60 }}
                                    >
                                        <X size={12} />
                                    </button>
                                )}
                            </div>
                        </div>
                        <div style={{ display: 'flex', gap: 0, border: `1px solid ${GH.ink}`, flexWrap: 'wrap', overflowX: 'auto' }}>
                            {statusOptions.map((o) => {
                                const active = filterStatus === o.value;
                                return (
                                    <button
                                        key={o.value}
                                        onClick={() => setFilterStatus(o.value)}
                                        aria-pressed={active}
                                        style={{
                                            fontFamily: GH_MONO,
                                            fontSize: 12,
                                            fontWeight: 600,
                                            letterSpacing: '0.06em',
                                            textTransform: 'uppercase',
                                            padding: narrow ? '8px 10px' : '10px 14px',
                                            background: active ? GH.ink : 'transparent',
                                            color: active ? GH.paper : GH.ink,
                                            border: 'none',
                                            borderRight: `1px solid ${GH.ink10}`,
                                            cursor: 'pointer',
                                            flex: narrow ? 1 : undefined,
                                            whiteSpace: 'nowrap',
                                        }}
                                    >
                                        {o.label}
                                    </button>
                                );
                            })}
                        </div>
                        {/* Фильтр по времени: сегодня / предстоящие / завершённые */}
                        <div style={{ display: 'flex', gap: 0, border: `1px solid ${GH.ink}`, borderTop: 'none', flexWrap: 'wrap', overflowX: 'auto' }}>
                            {([
                                { value: 'all', label: 'Все дни' },
                                { value: 'today', label: 'Сегодня' },
                                { value: 'upcoming', label: 'Предстоящие' },
                                { value: 'completed', label: 'Завершённые' },
                            ] as { value: TimeFilter; label: string }[]).map((o) => {
                                const active = timeFilter === o.value;
                                return (
                                    <button
                                        key={o.value}
                                        onClick={() => setTimeFilter(o.value)}
                                        aria-pressed={active}
                                        style={{
                                            fontFamily: GH_MONO,
                                            fontSize: 12,
                                            fontWeight: 600,
                                            letterSpacing: '0.06em',
                                            textTransform: 'uppercase',
                                            padding: narrow ? '8px 10px' : '10px 14px',
                                            background: active ? GH.ink : 'transparent',
                                            color: active ? GH.paper : GH.ink,
                                            border: 'none',
                                            borderRight: `1px solid ${GH.ink10}`,
                                            cursor: 'pointer',
                                            flex: narrow ? 1 : undefined,
                                            whiteSpace: 'nowrap',
                                        }}
                                    >
                                        {o.label}
                                    </button>
                                );
                            })}
                        </div>
                        {/* Фильтр по филиалу (владелец 06.10). Один работающий центр — фильтра нет. */}
                        {branches().length > 1 && <div data-branch-filter style={{ display: 'flex', gap: 0, border: `1px solid ${GH.ink}`, borderTop: 'none', flexWrap: 'wrap', overflowX: 'auto' }}>
                            {[{ value: 'all', label: 'Все филиалы' }, ...branches().map(l => ({ value: l.id, label: l.name }))].map((o) => {
                                const active = branchFilter === o.value;
                                return (
                                    <button
                                        key={o.value}
                                        onClick={() => setBranchFilter(o.value)}
                                        aria-pressed={active}
                                        style={{
                                            fontFamily: GH_MONO,
                                            fontSize: 12,
                                            fontWeight: 600,
                                            letterSpacing: '0.06em',
                                            textTransform: 'uppercase',
                                            padding: narrow ? '8px 10px' : '10px 14px',
                                            background: active ? GH.ink : 'transparent',
                                            color: active ? GH.paper : GH.ink,
                                            border: 'none',
                                            borderRight: `1px solid ${GH.ink10}`,
                                            cursor: 'pointer',
                                            flex: narrow ? 1 : undefined,
                                            whiteSpace: 'nowrap',
                                        }}
                                    >
                                        {o.label}
                                    </button>
                                );
                            })}
                        </div>}
                        {/* «Оплачено сегодня» (08.10). У «только просмотра» кнопки нет: сверка
                            кассы — деньги, сервер ему её не отдаёт (01.12.2026). */}
                        {!moneyHiddenList && (
                        <div data-paid-today-filter style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', border: `1px solid ${GH.ink}`, borderTop: 'none', padding: '6px 8px' }}>
                            <button
                                type="button"
                                onClick={() => setPaidTodayOnly(!paidTodayOnly)}
                                aria-pressed={paidTodayOnly}
                                style={{
                                    fontFamily: GH_MONO, fontSize: 12, fontWeight: 600, letterSpacing: '0.06em', textTransform: 'uppercase',
                                    padding: narrow ? '6px 10px' : '6px 12px',
                                    background: paidTodayOnly ? STATUS.ok.fg : 'transparent',
                                    color: paidTodayOnly ? GH.paper : STATUS.ok.fg,
                                    border: `1px solid ${STATUS.ok.fg}`, cursor: 'pointer', whiteSpace: 'nowrap',
                                }}
                            >
                                ₾ Оплачено сегодня
                            </button>
                            {paidTodayOnly && (
                                <span style={{ fontSize: 13, color: GH.ink60, lineHeight: 1.4 }}>
                                    {paidToday.loading && !paidToday.data ? 'Считаем…'
                                        : paidToday.failed ? 'Не удалось загрузить — попробуйте ещё раз'
                                        : paidToday.data ? (
                                            <>
                                                Сегодня принято <b style={{ color: GH.ink }}>{formatGel(paidToday.data.total)}</b>
                                                {' · '}на брони {formatGel(paidToday.data.toBookings)} ({paidToday.data.items.length})
                                                {paidToday.data.unallocated.length > 0 && (
                                                    <> · на баланс вперёд: {paidToday.data.unallocated.map(u => `${u.name} ${formatGel(u.amount)}`).join(', ')}</>
                                                )}
                                                {'. Полная сверка — «Касса → Итоги дня».'}
                                            </>
                                        ) : null}
                                </span>
                            )}
                        </div>
                        )}
                    </div>

                    {filteredBookings.length === 0 ? (
                        // Загрузка ≠ ошибка ≠ пусто: пока полный админский список не
                        // пришёл — силуэты, упал — полоса с «Повторить», и только
                        // после ответа — «не нашли» (иначе это был бы вывод по
                        // неполным «мои + публичные» броням из стартовой загрузки).
                        <div style={{ borderTop: `2px solid ${GH.ink}`, borderBottom: ghabHairline, padding: allListStatus !== 'ready' ? '16px 0' : '48px 24px' }}>
                            {allListStatus === 'error' ? (
                                <ErrorBar
                                    message="Не удалось загрузить брони"
                                    onRetry={onRetryAll}
                                />
                            ) : allListStatus !== 'ready' ? (
                                <SkeletonList count={4} label="Загружаем брони" />
                            ) : (
                                <EmptyState
                                    title="Броней не найдено"
                                    hint={search || filterStatus !== 'all' || timeFilter !== 'all' || branchFilter !== 'all' || paidTodayOnly
                                        ? 'Измените поиск или фильтры.'
                                        : 'Новые брони появятся здесь.'}
                                />
                            )}
                        </div>
                    ) : narrow ? (
                        /* ── Mobile card list ── */
                        <div style={{ borderTop: `2px solid ${GH.ink}` }}>
                            {visible.map((booking) => {
                                const resourceName = RESOURCES.find((r) => r.id === booking.resourceId)?.name || booking.resourceId;
                                const info = dueMap.get(booking.id);
                                const owes = !!info && info.due > 0;
                                return (
                                    <div
                                        key={booking.id}
                                        style={{
                                            padding: '14px 0 14px 10px',
                                            borderBottom: ghabHairline,
                                            display: 'flex',
                                            flexDirection: 'column',
                                            gap: 8,
                                            boxShadow: owes ? `inset 3px 0 0 ${STATUS.danger.fg}` : undefined,
                                        }}
                                    >
                                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, justifyContent: 'space-between' }}>
                                            <span className="num" style={{ fontSize: 12, color: GH.ink }}>
                                                {dateLabel(booking)} · {booking.startTime}
                                            </span>
                                            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0 }}>
                                                <StatusBadge kind="booking" status={booking.status} audience="staff" />
                                                <span className="num" style={{ fontFamily: GH_MONO, fontSize: 13, fontWeight: 600, color: GH.ink, fontVariantNumeric: 'tabular-nums' }}>
                                                    {booking.paymentMethod === 'subscription' ? 'Абонемент' : formatGel(booking.finalPrice)}
                                                </span>
                                            </div>
                                        </div>
                                        <div
                                            onClick={() => navigate(`/admin/users/${encodeURIComponent(booking.userId)}`)}
                                            style={{ cursor: 'pointer' }}
                                        >
                                            <div style={{ fontSize: 14, fontWeight: 600, color: GH.ink }}>
                                                {getUserName(booking.userId)}
                                            </div>
                                            <div style={{ fontSize: 12, color: GH.ink60, marginTop: 2 }}>
                                                {resourceName} · {branchLabel(booking.locationId)} · {(booking.duration ?? 0) / 60}ч
                                            </div>
                                        </div>
                                        <div>
                                            <DueBadge due={info?.due} paid={!!info} charged={info?.charged} price={info?.price} status={booking.status} method={booking.paymentMethod as string | undefined} />
                                            <PaidViaNote item={paidVia.get(booking.id)} />
                                            {!!rebateRow.get(booking.id) && (
                                                <div data-weekly-rebate-note style={{ fontSize: 12, color: STATUS.ok.fg, marginTop: 4, lineHeight: 1.35 }}>
                                                    {weeklyRebateNote(rebateRow.get(booking.id)!)}
                                                </div>
                                            )}
                                        </div>
                                        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                                            {rowActions(booking, true)}
                                        </div>
                                    </div>
                                );
                            })}
                        </div>
                    ) : (
                        /* ── Одна таблица с общими колонками (G7-06): строки больше не «прыгают». */
                        <div style={{ borderTop: `2px solid ${GH.ink}`, overflowX: 'auto' }}>
                            <table data-bookings-table style={{ width: '100%', minWidth: 1000, borderCollapse: 'collapse', tableLayout: 'fixed', fontSize: 14 }}>
                                <colgroup>
                                    <col style={{ width: 170 }} />
                                    <col />
                                    <col style={{ width: 150 }} />
                                    <col style={{ width: 150 }} />
                                    <col style={{ width: 150 }} />
                                    <col style={{ width: 100 }} />
                                    <col style={{ width: 240 }} />
                                </colgroup>
                                <thead>
                                    <tr style={{ borderBottom: ghabHairline }}>
                                        {['Дата · время', 'Клиент', 'Кабинет', 'Статус', 'Оплата', 'Цена', 'Действия'].map((h, i) => (
                                            <th
                                                key={h}
                                                scope="col"
                                                style={{
                                                    ...ghabMono,
                                                    color: GH.ink60,
                                                    fontWeight: 500,
                                                    padding: '8px 10px',
                                                    textAlign: i >= 5 ? 'right' : 'left',
                                                }}
                                            >
                                                {h}
                                            </th>
                                        ))}
                                    </tr>
                                </thead>
                                <tbody>
                                    {visible.map((booking) => {
                                        const resourceName = RESOURCES.find((r) => r.id === booking.resourceId)?.name || booking.resourceId;
                                        const info = dueMap.get(booking.id);
                                        const owes = !!info && info.due > 0;
                                        // Клик по строке — та же панель брони, что в шахматке
                                        // (шахматка открывается на дне брони с выделением).
                                        const open = () => onOpenInGrid(booking.id);
                                        return (
                                            <tr
                                                key={booking.id}
                                                data-due={owes ? 'danger' : info ? 'ok' : 'none'}
                                                onClick={open}
                                                title="Открыть в шахматке"
                                                style={{
                                                    borderBottom: ghabHairline,
                                                    cursor: 'pointer',
                                                    verticalAlign: 'middle',
                                                    background: owes ? STATUS.danger.bg : undefined,
                                                    boxShadow: owes ? `inset 3px 0 0 ${STATUS.danger.fg}` : undefined,
                                                }}
                                            >
                                                <td style={{ padding: '12px 10px' }}>
                                                    <div className="num" style={{ color: GH.ink }}>{dateLabel(booking)}</div>
                                                    <div className="num" style={{ fontSize: 12, color: GH.ink60, marginTop: 2 }}>
                                                        {booking.startTime} · {(booking.duration ?? 0) / 60} ч
                                                    </div>
                                                </td>
                                                <td style={{ padding: '12px 10px', overflow: 'hidden' }}>
                                                    <button
                                                        type="button"
                                                        onClick={(e) => { e.stopPropagation(); navigate(`/admin/users/${encodeURIComponent(booking.userId)}`); }}
                                                        style={{ background: 'transparent', border: 'none', padding: 0, cursor: 'pointer', textAlign: 'left', maxWidth: '100%' }}
                                                    >
                                                        <div style={{ fontWeight: 600, color: GH.ink, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                                                            {getUserName(booking.userId)}
                                                        </div>
                                                        <div style={{ fontSize: 12, color: GH.ink60, marginTop: 2, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{booking.userId}</div>
                                                    </button>
                                                    {!!rebateRow.get(booking.id) && (
                                                        <div data-weekly-rebate-note style={{ fontSize: 12, color: STATUS.ok.fg, marginTop: 4, lineHeight: 1.35 }}>
                                                            {weeklyRebateNote(rebateRow.get(booking.id)!)}
                                                        </div>
                                                    )}
                                                </td>
                                                <td style={{ padding: '12px 10px' }}>
                                                    <div style={{ color: GH.ink }}>{resourceName}</div>
                                                    <div style={{ fontSize: 12, color: GH.ink60, marginTop: 2 }}>
                                                        {LOCATIONS.find(l => l.id === booking.locationId)?.name ?? branchLabel(booking.locationId)}
                                                    </div>
                                                </td>
                                                <td style={{ padding: '12px 10px' }}>
                                                    <StatusBadge kind="booking" status={booking.status} audience="staff" />
                                                    {booking.isReRentListed && booking.status === 'confirmed' && (
                                                        <div style={{ fontSize: 12, color: STATUS.pending.fg, marginTop: 4 }}>На пересдаче</div>
                                                    )}
                                                </td>
                                                <td style={{ padding: '12px 10px' }}>
                                                    <DueBadge due={info?.due} paid={!!info} charged={info?.charged} price={info?.price} status={booking.status} method={booking.paymentMethod as string | undefined} />
                                                    <PaidViaNote item={paidVia.get(booking.id)} />
                                                </td>
                                                <td className="num" style={{ padding: '12px 10px', textAlign: 'right', fontWeight: 600, color: GH.ink }}>
                                                    {booking.paymentMethod === 'subscription' ? 'Абонемент' : formatGel(booking.finalPrice)}
                                                </td>
                                                <td style={{ padding: '12px 10px' }} onClick={(e) => e.stopPropagation()}>
                                                    <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 4, flexWrap: 'wrap' }}>
                                                        {rowActions(booking, false)}
                                                    </div>
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>
                    )}

                    <BookingsWindowBar />

                    {rest > 0 && (
                        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 12, padding: '16px 0' }}>
                            <Button variant="secondary" onClick={() => setLimit(l => l + PAGE)} data-show-more>
                                Показать ещё {Math.min(PAGE, rest)}
                            </Button>
                            <span style={{ fontSize: 14, color: GH.ink60 }}>
                                показано {visible.length} из {filteredBookings.length}
                            </span>
                        </div>
                    )}
                </>
            )}
        </div>
    );
}

// Шторка «Отклонить бронь» — вместо window.prompt + второго окна «Вы уверены?».
// Причина необязательна: пустую бэкенд заменит на «Слот недоступен».
function RejectBookingSheet({ open, busy, onClose, onSubmit }: {
    open: boolean;
    busy: boolean;
    onClose: () => void;
    onSubmit: (reason: string) => void | Promise<void>;
}) {
    const [reason, setReason] = useState('');
    useEffect(() => { if (open) setReason(''); }, [open]);
    return (
        <Sheet
            open={open}
            onClose={onClose}
            // Пока запрос идёт — шторку не закрыть (Esc/фон/свайп), иначе
            // админ не узнает, отклонилась ли бронь.
            dismissible={!busy}
            title="Отклонить бронь?"
            description="Клиент получит уведомление, деньги не списываются."
            width={460}
            footer={
                <>
                    <Button variant="danger" block loading={busy} onClick={() => onSubmit(reason)}>
                        Отклонить бронь
                    </Button>
                    <Button variant="secondary" block onClick={onClose} disabled={busy}>
                        Оставить
                    </Button>
                </>
            }
        >
            <Field
                label="Причина для клиента"
                optional
                hint="Если оставить пустым, клиент увидит «Слот недоступен»."
            >
                <TextArea
                    rows={3}
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                    placeholder="Например: кабинет на уборке"
                />
            </Field>
        </Sheet>
    );
}


/** 25.10: брони загружены окном дат (а не «5000 последних») — честно говорим,
 *  за какой период список, и даём догрузить раньше/позже на 2 месяца. */
function BookingsWindowBar() {
    const w = useUserStore(s => s.bookingsWindow);
    const ensureBookingsRange = useUserStore(s => s.ensureBookingsRange);
    const [busy, setBusy] = useState<'back' | 'ahead' | null>(null);
    if (!w) return null;
    const from = new Date(w.from + 'T00:00:00');
    const to = new Date(w.to + 'T00:00:00');
    const last = new Date(to); last.setDate(last.getDate() - 1);
    const shift = async (dir: 'back' | 'ahead') => {
        setBusy(dir);
        try {
            if (dir === 'back') { const f = new Date(from); f.setDate(f.getDate() - 60); await ensureBookingsRange(f, to); }
            else { const t = new Date(to); t.setDate(t.getDate() + 60); await ensureBookingsRange(from, t); }
        } finally { setBusy(null); }
    };
    const fmt = (d: Date) => d.toLocaleDateString('ru-RU', { day: '2-digit', month: '2-digit', year: 'numeric' });
    return (
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 12, padding: '12px 0', flexWrap: 'wrap' }}>
            <span style={{ fontSize: 14, color: GH.ink60 }}>Брони с {fmt(from)} по {fmt(last)}</span>
            <Button variant="secondary" size="compact" loading={busy === 'back'} disabled={!!busy} onClick={() => void shift('back')}>
                Показать раньше
            </Button>
            <Button variant="secondary" size="compact" loading={busy === 'ahead'} disabled={!!busy} onClick={() => void shift('ahead')}>
                Показать позже
            </Button>
        </div>
    );
}
