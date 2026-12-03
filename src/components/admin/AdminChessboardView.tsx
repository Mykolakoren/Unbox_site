import { useState, useMemo, useEffect, useRef, useCallback } from 'react';
import { useSearchParams, useNavigate } from 'react-router-dom';
import { backdateHours, isViewOnlyStaff } from '../../utils/permissions';
import { useUserStore } from '../../store/userStore';
import { useBookingStore } from '../../store/bookingStore';
import { LOCATIONS, RESOURCES, EXTRAS, availableExtrasForResource } from '../../utils/data';
import {
    format, addMinutes, setHours, setMinutes, startOfToday,
    addWeeks, subWeeks, startOfWeek, endOfWeek, eachDayOfInterval,
    isSameDay, isToday, addDays, startOfDay,
} from 'date-fns';
import { ru } from 'date-fns/locale';
import { ChevronLeft, ChevronRight, X, Check, Loader2, Search, Plus, ArrowRight, Bell, Gift, Repeat, ArrowLeftRight, Ban, AlertCircle, UserRound, CircleDashed } from 'lucide-react';
import clsx from 'clsx';
import { toast } from 'sonner';
import { bookingsApi } from '../../api/bookings';
import { isPeakTime } from '../../utils/pricing';
import type { BookingHistoryItem, Subscription } from '../../store/types';
import type { Format } from '../../types';
import { subscriptionHours } from '../../utils/paymentPriority';
import { resourceKind } from '../../utils/subscriptionHours';
import { ChessboardScroller } from '../ui/ChessboardScroller';
import { ExtendBookingModal, AddExtrasModal, MoveBookingModal, ShortenBookingModal, SplitBookingModal, splitOptions } from './BookingTodayEditModals';
import { BookingMoneyHints } from './BookingMoneyHints';
import { computeDueByBooking, dueLabel, dueMarkKind, dueHint, type DueInfo } from '../../utils/dueAmounts';
import { applyAllocation } from '../../utils/balanceAllocation';
import { useAllocationIndex } from '../../hooks/useBalanceAllocation';
import { hoursUntilBookingStart } from '../../utils/subscription';
import { AdminCancelBookingModal, seriesTailOf, type CancelScope, type RefundOption } from './AdminCancelBookingModal';
import { TrimBookingModal } from '../TrimBookingModal';
import { BookingPriceModal } from './BookingPriceModal';
import { ruCountWord, ruPlural } from '../../utils/plural';
import { RescheduleScopeChoiceModal } from '../RescheduleScopeChoiceModal';
import { WaitlistSubscribeModal } from '../ui/WaitlistSubscribeModal';
import { parseUTC, tbilisiNow } from '../../utils/dateUtils';
import { subscriptionLifecycle } from '../../utils/subscription';
// 2026-06-06 owner (Фаза 3 — см. docs/REFACTOR-BOOKINGS-UNIFICATION.md):
// TIME_SLOTS / timeToMin / parseBookingDate раньше дублировались в
// AdminChessboardView и CrmChessboardView. Теперь — общие. parseUTC
// заменяет локальный parseBookingDate (имя другое, тело идентичное).
import { TIME_SLOTS, timeToMin } from '../../utils/bookingHelpers';
import { BookingConflictDialog, type ConflictItem } from '../BookingConflictDialog';
import { StatusBadge } from '../ui/StatusBadge';
import { Sheet } from '../ui/Sheet';
import { Button } from '../ui/Button';
import { Field, TextArea } from '../ui/Field';
import { useConfirmDialog } from '../ui/ConfirmDialogProvider';
import { statusLabel } from '../../design/statuses';
import { formatGel, formatDateLabel, formatDayMonth, formatTime } from '../../utils/format';
import { BATUMI_TZ } from '../../utils/dateUtils';
import { useArchivedClients } from '../../hooks/useArchivedClients';
import { toastApiError } from '../../utils/errors';
import { themed } from '../../design/tokens';
import { isResourceOpenOn } from '../../utils/locationDates';
import { isPinnedRoom } from '../../utils/roomAccess';
import { activeLocations, hasSeveralCenters } from '../../utils/activeCenters';

const _adminMinToTime = (m: number) =>
    `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;

// TIME_SLOTS (09:00–21:30 шаг 30 мин) и timeToMin теперь из общего
// bookingHelpers — см. там же комментарий про peak_hours surcharge.

// ─── Cell types ──────────────────────────────────────────────────────────────
type CellInfo =
    | { type: 'free'; slot: string; past: boolean }
    | { type: 'booking'; slot: string; booking: BookingHistoryItem; colspan: number };

// ─── Component ───────────────────────────────────────────────────────────────
export function AdminChessboardView() {
    const { bookings, users, fetchAllBookings, cancelBooking, listForReRent, setManualPrice } = useUserStore();
    const { resources, fetchResources } = useBookingStore();
    const [searchParams, setSearchParams] = useSearchParams();
    const { confirm } = useConfirmDialog();
    // Причина отклонения срочной брони и снятия штрафа — поле в шторке
    // вместо системного prompt() (wave 1).
    const [rejectTarget, setRejectTarget] = useState<BookingHistoryItem | null>(null);
    const [rejectReason, setRejectReason] = useState('');
    const [waiveTarget, setWaiveTarget] = useState<BookingHistoryItem | null>(null);
    const [waiveReason, setWaiveReason] = useState('');
    const [waiveError, setWaiveError] = useState('');
    const [reasonSaving, setReasonSaving] = useState(false);

    const [filterLocation, setFilterLocation] = useState<string>('all');
    const [selectedDate, setSelectedDate] = useState(new Date());
    const [weekStart, setWeekStart] = useState(() => startOfWeek(new Date(), { weekStartsOn: 1 }));
    const [selectedBooking, setSelectedBooking] = useState<BookingHistoryItem | null>(null);
    const navigate = useNavigate();
    // Из панели брони — сразу в карточку клиента (владелец 06.10).
    const openClient = (userId: string | undefined | null) => {
        if (!userId) return;
        setSelectedBooking(null);
        navigate(`/admin/users/${encodeURIComponent(userId)}`);
    };
    // Правки сегодняшней брони (в т.ч. завершившейся): продление с выбором
    // времени и дозаказ допов — общие модалки со списком броней.
    const [extendModalId, setExtendModalId] = useState<string | null>(null);
    const [extrasModalId, setExtrasModalId] = useState<string | null>(null);
    // Бронь, которую делим на несколько сессий (нужны длительность и время начала).
    const [splitModalBooking, setSplitModalBooking] = useState<any>(null);
    const [moveModalBooking, setMoveModalBooking] = useState<BookingHistoryItem | null>(null);
    const [shortenModalBooking, setShortenModalBooking] = useState<BookingHistoryItem | null>(null);
    // «Вырезать часть» — любой отрезок, в т.ч. во всей серии вперёд (Валентина 24.11).
    const [trimModalBooking, setTrimModalBooking] = useState<BookingHistoryItem | null>(null);
    // Перетаскиваемая бронь (drag-and-drop переноса по сетке, десктоп).
    const [draggedBooking, setDraggedBooking] = useState<BookingHistoryItem | null>(null);
    // 15.09 (Лиза): «+Доп» был виден только на СЕГОДНЯШНИХ бронях — а допы
    // нужны и на будущих (кейс Анны Калекиной: песочница на бронь завтра).
    // Бэкенд это давно умеет: у pending-брони крон спишет итог уже с допами.
    // Прошлые не трогаем — дозаказывать допы задним числом бессмысленно.
    const bookingTodayOrFuture = (b: BookingHistoryItem | null): boolean => {
        if (!b?.date) return false;
        const raw: any = b.date;
        const day = typeof raw === 'string'
            ? raw.split('T')[0].split(' ')[0]
            : new Date(raw).toISOString().split('T')[0];
        const n = new Date();
        const today = `${n.getFullYear()}-${String(n.getMonth() + 1).padStart(2, '0')}-${String(n.getDate()).padStart(2, '0')}`;
        return day >= today;
    };

    const bookingIsToday = (b: BookingHistoryItem | null): boolean => {
        if (!b?.date) return false;
        const raw: any = b.date;
        const day = typeof raw === 'string'
            ? raw.split('T')[0].split(' ')[0]
            : new Date(raw).toISOString().split('T')[0];
        const n = new Date();
        const today = `${n.getFullYear()}-${String(n.getMonth() + 1).padStart(2, '0')}-${String(n.getDate()).padStart(2, '0')}`;
        return day === today;
    };
    // Slot-watch — admin can subscribe themselves to a slot (e.g. monitor
    // when a busy room frees up so they can offer it to a walk-in client).
    const [waitlistTarget, setWaitlistTarget] = useState<{
        resourceId: string;
        resourceName: string;
        locationName?: string | null;
        date: Date;
        startTime: string;
        endTime: string;
    } | null>(null);
    const openWaitlistFor = useCallback((b: BookingHistoryItem) => {
        if (!b.startTime || !b.duration || !b.resourceId) return;
        const res = RESOURCES.find(r => r.id === b.resourceId);
        const loc = res ? LOCATIONS.find(l => l.id === res.locationId) : null;
        const endTimeStr = _adminMinToTime(timeToMin(b.startTime) + b.duration);
        setWaitlistTarget({
            resourceId: b.resourceId,
            resourceName: res?.name || b.resourceId,
            locationName: loc?.name ?? null,
            date: parseUTC(b.date),
            startTime: b.startTime,
            endTime: endTimeStr,
        });
    }, []);
    // «Удалить» открывает окно отмены (AdminCancelBookingModal): возврат
    // 100/50/0% и — для брони из серии — явный выбор «только эту / эту и все
    // следующие». Раньше обычная бронь отменялась системным confirm() всегда
    // со 100% возвратом, а серия — отдельным окном без выбора возврата.
    const [cancelTarget, setCancelTarget] = useState<BookingHistoryItem | null>(null);
    // Правка цены — окно с полем, которое принимает «22,5» (было prompt()).
    const [priceBooking, setPriceBooking] = useState<BookingHistoryItem | null>(null);

    // Same idea for "Перенести": when the moved booking lives in a series we
    // ask whether the new time/resource should propagate to every later
    // sibling. ``Move`` collected the desired new date+time into this
    // state and the modal renders below.
    const [seriesMoveTarget, setSeriesMoveTarget] = useState<{
        booking: BookingHistoryItem;
        newDate: string;
        newStartTime: string;
        newResourceId?: string;
    } | null>(null);

    // Excel #59 — "Перенести бронь" in a client's history deep-links here with
    // ?highlight=<bookingId>. We jump the week/day to the booking's date,
    // select it (so the detail card opens), and scroll its row into view.
    // Then we strip the query param so a later reload doesn't re-trigger.
    const highlightId = searchParams.get('highlight');
    // 25.10: бронь по ссылке может быть старше загруженного окна дат — догружаем
    // её дни один раз (ref — чтобы не спрашивать сервер на каждой перерисовке).
    const ensureBookingLoaded = useUserStore(s => s.ensureBookingLoaded);
    const highlightAskedRef = useRef<string | null>(null);
    useEffect(() => {
        if (!highlightId || bookings.length === 0) return;
        const booking = bookings.find(b => b.id === highlightId);
        if (!booking) {
            if (highlightAskedRef.current !== highlightId) {
                highlightAskedRef.current = highlightId;
                void ensureBookingLoaded(highlightId);
            }
            return;
        }
        try {
            const d = parseUTC(booking.date);
            setSelectedDate(d);
            setWeekStart(startOfWeek(d, { weekStartsOn: 1 }));
            setSelectedBooking(booking);
            // Scroll the resource row into view on next paint.
            setTimeout(() => {
                const el = document.querySelector(`[data-resource-row="${booking.resourceId}"]`);
                if (el && 'scrollIntoView' in el) {
                    (el as HTMLElement).scrollIntoView({ behavior: 'smooth', block: 'center' });
                }
            }, 250);
        } finally {
            // Clean the param so refresh doesn't re-jump.
            const next = new URLSearchParams(searchParams);
            next.delete('highlight');
            setSearchParams(next, { replace: true });
        }
    }, [highlightId, bookings, searchParams, setSearchParams, ensureBookingLoaded]);

    // Admin booking state
    const [adminBookSlot, setAdminBookSlot] = useState<{ resId: string; time: string; date: Date; duration?: number } | null>(null);

    // ── Drag-to-select NEW booking slots ──
    // Multi-period selection: same resource can hold several non-contiguous
    // chunks (e.g. cab 5: 10:00-11:00 AND 15:00-16:00). Chunks computed
    // lazily from `newSlots` via `selectedNewBlocks` below.
    const [newSlots, setNewSlots] = useState<string[]>([]);
    type NewDragMode = 'new' | 'resize-start' | 'resize-end' | 'move' | null;
    const newDragModeRef = useRef<NewDragMode>(null);
    const newDragStartRef = useRef<{ resId: string; time: string } | null>(null);
    const newDragInitialBlockRef = useRef<{ resId: string; start: number; end: number } | null>(null);
    const newDragMoveOffsetRef = useRef<number>(0);
    // Snapshot at drag-start. 'new' drags add a draft chunk on top of this;
    // resize/move replace ONLY the dragged chunk in this snapshot.
    const newDragInitialSlotsRef = useRef<string[]>([]);
    const [, setNewDragTick] = useState(0);
    const forceNewDragUpdate = () => setNewDragTick(t => t + 1);

    // Полный список броней и клиентов грузим, когда уже известна роль вошедшего.
    // 02.10: при свежем входе шахматка монтировалась раньше, чем подгружался
    // currentUser — fetchAllBookings молча отказывался (роль неизвестна), и на
    // экране оставались обезличенные публичные брони «Гость · 0 ₾», а без списка
    // клиентов вместо имён шли почты. Перезапускаем, как только роль появилась.
    const viewerRole = useUserStore(s => s.currentUser?.role);
    // Окно «задним числом» (ч): админ 12, старший админ и владелец 72 — как сервер.
    const backHours = backdateHours({ role: viewerRole });
    const fetchUsersForNames = useUserStore(s => s.fetchUsers);
    useEffect(() => {
        fetchResources();
        if (!viewerRole) return;
        fetchAllBookings();
        fetchUsersForNames();
    }, [viewerRole, fetchAllBookings, fetchResources, fetchUsersForNames]);

    // 25.10: брони держатся окном дат — листнули неделю/день за край окна,
    // догружаем эти дни (раньше всё старше «5000 последних» было пустым).
    const ensureBookingsRange = useUserStore(s => s.ensureBookingsRange);
    const rangeFromMs = Math.min(weekStart.getTime(), startOfDay(selectedDate).getTime());
    const rangeToMs = Math.max(addDays(weekStart, 7).getTime(), addDays(startOfDay(selectedDate), 1).getTime());
    useEffect(() => {
        if (!viewerRole) return;
        void ensureBookingsRange(new Date(rangeFromMs), new Date(rangeToMs));
    }, [viewerRole, rangeFromMs, rangeToMs, ensureBookingsRange]);

    // ── Week days ──────────────────────────────────────────────────────────────
    const weekDays = useMemo(() =>
        eachDayOfInterval({ start: weekStart, end: endOfWeek(weekStart, { weekStartsOn: 1 }) }),
        [weekStart]
    );

    // ── Filtered resources ────────────────────────────────────────────────────
    const resourcesByFilter = useMemo(() =>
        resources.filter(r =>
            r.isActive !== false &&
            (filterLocation === 'all' || r.locationId === filterLocation)
        ),
        [resources, filterLocation]
    );

    // ── User name helper ──────────────────────────────────────────────────────
    // Брони клиента, чей аккаунт в архиве (склейка дублей), — именем из
    // архива с пометкой, а не началом почты. Только подпись: dueMap ниже
    // считается по обычному списку, у таких броней отметки оплаты нет.
    const missingUserIds = useMemo(() => {
        const known = new Set<string>();
        for (const u of users) { if (u.id) known.add(String(u.id)); if (u.email) known.add(u.email); }
        return bookings.filter(b => b.userId && !known.has(b.userId)).map(b => b.userId);
    }, [bookings, users]);
    const archivedClients = useArchivedClients(missingUserIds);

    const getUserName = (userId: string | undefined | null) => {
        if (!userId || typeof userId !== 'string') return 'Гость';
        const u = users.find(u => u.email === userId || u.id === userId);
        if (u?.name) return u.name;
        const arch = archivedClients.get(userId);
        if (arch?.name) return `${arch.name} (архив)`;
        if (userId.includes('@')) return userId.split('@')[0];
        return userId.slice(0, 10);
    };

    // «К оплате» по каждой брони из баланса клиента (вариант В, 29.09): долг —
    // на самые свежие списанные брони, плюс на балансе (недельная скидка,
    // предоплата) — на ближайшие ещё не списанные. Только отображение.
    // 03.10: поверх — раскладка ленты с сервера (applyAllocation): долг — на той
    // брони, к которой его привязала лента (бронь вне окна 5000 его не теряет и
    // не отдаёт чужим), у покрытых плюсом — чем покрыто. Нет сводки — как было.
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

    // ── Bookings on selected date ─────────────────────────────────────────────
    const bookingsOnDate = useMemo(() => {
        const dateStr = format(selectedDate, 'yyyy-MM-dd');
        return bookings.filter(b => {
            if (!b || !b.date) return false;
            try {
                const bd = parseUTC(b.date);
                if (isNaN(bd.getTime())) return false;
                return format(bd, 'yyyy-MM-dd') === dateStr &&
                    (b.status === 'confirmed' || b.status === 're-rented' || b.status === 'completed' || b.status === 'pending_approval');
            } catch {
                return false;
            }
        });
    }, [bookings, selectedDate]);

    // Переезд 21.11.2026: кабинет показываем, только если его филиал в этот день
    // работает. Закрывшийся филиал остаётся на экране, пока в нём в этот день
    // ещё стоят брони — их нужно видеть, чтобы перенести в новый центр.
    const filteredResources = useMemo(() =>
        resourcesByFilter.filter(r =>
            isResourceOpenOn(r, selectedDate) || bookingsOnDate.some(b => b.resourceId === r.id)
        ),
        [resourcesByFilter, selectedDate, bookingsOnDate]
    );

    // ── Slot map: `${resourceId}|${slot}` → {booking, isStart} ───────────────
    const slotMap = useMemo(() => {
        const map = new Map<string, { booking: BookingHistoryItem; isStart: boolean }>();
        bookingsOnDate.forEach(booking => {
            if (
                !booking.startTime ||
                typeof booking.startTime !== 'string' ||
                !booking.startTime.includes(':') ||
                !booking.duration ||
                !booking.resourceId
            ) return;
            const startMin = timeToMin(booking.startTime);
            const dur = booking.duration;
            TIME_SLOTS.forEach(slot => {
                const sMin = timeToMin(slot);
                if (sMin >= startMin && sMin < startMin + dur) {
                    map.set(`${booking.resourceId}|${slot}`, {
                        booking,
                        isStart: sMin === startMin,
                    });
                }
            });
        });
        return map;
    }, [bookingsOnDate]);

    // ── Row cells (pre-processed, handles colspan/skip) ───────────────────────
    // Use Tbilisi-aware "now" + Tbilisi-aware slot instant (Date.UTC with h-4)
    // so admins on a non-Tbilisi browser TZ see the same boundary as locals.
    // The 12h backdate window for admins is preserved.
    const rowCellsMap = useMemo(() => {
        const dateStr = format(selectedDate, 'yyyy-MM-dd');
        const [y, mo, d] = dateStr.split('-').map(Number);

        const isPast = (slot: string): boolean => {
            const [h, m] = slot.split(':').map(Number);
            // Slot instant in true UTC ms: Tbilisi h:m on (y,mo,d) = UTC (h-4):m on same date
            const slotMs = Date.UTC(y, mo - 1, d, h - 4, m, 0);
            const hoursAgo = (Date.now() - slotMs) / 3_600_000;
            // Окно «задним числом» по роли — как сервер (backdateHours).
            if (hoursAgo > 0 && hoursAgo <= backHours) return false;
            return hoursAgo > 0;
        };

        const map = new Map<string, CellInfo[]>();
        filteredResources.forEach(resource => {
            const cells: CellInfo[] = [];
            let i = 0;
            while (i < TIME_SLOTS.length) {
                const slot = TIME_SLOTS[i];
                const entry = slotMap.get(`${resource.id}|${slot}`);
                if (entry?.isStart) {
                    const colspan = Math.min(
                        Math.ceil((entry.booking.duration || 60) / 30),
                        TIME_SLOTS.length - i
                    );
                    cells.push({ type: 'booking', slot, booking: entry.booking, colspan });
                    i += colspan;
                } else {
                    cells.push({ type: 'free', slot, past: isPast(slot) });
                    i++;
                }
            }
            map.set(resource.id, cells);
        });
        return map;
    }, [filteredResources, slotMap, selectedDate, backHours]);

    // ── Drag-to-select helpers ────────────────────────────────────────────────
    const isSlotOccupied = useCallback((resId: string, time: string) => {
        // Tbilisi-aware past check — то же окно «12 ч назад», что у клеток
        // (rowCellsMap.isPast) и на сервере (_assert_start_not_past). 12.10, чат
        // админов: клетка 30 мин назад была не серой, но выделить её было нельзя —
        // здесь любое прошедшее время считалось занятым.
        const dateStr = format(selectedDate, 'yyyy-MM-dd');
        const [y, mo, d] = dateStr.split('-').map(Number);
        const [h, m] = time.split(':').map(Number);
        const hoursAgo = (Date.now() - Date.UTC(y, mo - 1, d, h - 4, m, 0)) / 3_600_000;
        if (hoursAgo > backHours) return true;
        return slotMap.has(`${resId}|${time}`);
    }, [selectedDate, slotMap, backHours]);

    const selectedNewBlocks = useMemo(() => {
        const byRes: Record<string, number[]> = {};
        for (const slot of newSlots) {
            if (!slot || typeof slot !== 'string' || !slot.includes('|')) continue;
            const [resId, timeStr] = slot.split('|');
            if (!resId || !timeStr) continue;
            const idx = TIME_SLOTS.indexOf(timeStr);
            if (idx === -1) continue;
            if (!byRes[resId]) byRes[resId] = [];
            byRes[resId].push(idx);
        }
        // Split each resource's slots into CONTIGUOUS chunks so multiple
        // periods in one cabinet render & resize independently.
        const blocks: { resId: string; start: number; end: number }[] = [];
        for (const [resId, raw] of Object.entries(byRes)) {
            const sorted = [...raw].sort((a, b) => a - b);
            let cur: number[] = [];
            for (const i of sorted) {
                if (cur.length === 0 || i === cur[cur.length - 1] + 1) cur.push(i);
                else { blocks.push({ resId, start: cur[0], end: cur[cur.length - 1] }); cur = [i]; }
            }
            if (cur.length) blocks.push({ resId, start: cur[0], end: cur[cur.length - 1] });
        }
        return blocks;
    }, [newSlots]);

    /** Find the chunk that contains a (resource, slot-idx) pair. */
    const getNewBlockAt = (resId: string, idx: number) =>
        selectedNewBlocks.find(b => b.resId === resId && idx >= b.start && idx <= b.end) ?? null;

    /** Legacy helper — first chunk in a resource. New code prefers
     *  `getNewBlockAt(resId, idx)` so resize on the second period
     *  doesn't silently delete the first. */
    const getNewBlockForResource = (resId: string) =>
        selectedNewBlocks.find(b => b.resId === resId) ?? null;

    const isNewSlotSelected = (resId: string, time: string) =>
        newSlots.includes(`${resId}|${time}`);

    /** Legacy "set per resource" helper — replaces the resource's slots.
     *  Kept for compatibility; new chip removal uses {@link removeNewBlock}. */
    const setNewSlotRange = useCallback((resId: string, times: string[]) => {
        setNewSlots(prev => {
            const other = prev.filter(s => !s.startsWith(`${resId}|`));
            return [...other, ...times.map(t => `${resId}|${t}`)];
        });
    }, []);

    /** Drop a single chunk; siblings in the same resource untouched. */
    const removeNewBlock = useCallback((block: { resId: string; start: number; end: number }) => {
        const idsToRemove = new Set<string>();
        for (let i = block.start; i <= block.end; i++) {
            idsToRemove.add(`${block.resId}|${TIME_SLOTS[i]}`);
        }
        setNewSlots(prev => prev.filter(s => !idsToRemove.has(s)));
    }, []);

    // Drag handlers
    const handleNewDragDown = (resId: string, time: string, mode: NewDragMode) => {
        if (isSlotOccupied(resId, time) && mode === 'new') return;
        const clickedIdx = TIME_SLOTS.indexOf(time);

        // If clicking on already-selected slot in 'new' mode → switch to 'move'
        // Capture the SPECIFIC chunk under the cursor, not the first chunk.
        if (mode === 'new' && isNewSlotSelected(resId, time)) {
            const block = getNewBlockAt(resId, clickedIdx);
            if (block) {
                newDragModeRef.current = 'move';
                newDragStartRef.current = { resId, time };
                newDragInitialBlockRef.current = block;
                newDragInitialSlotsRef.current = [...newSlots];
                newDragMoveOffsetRef.current = clickedIdx - block.start;
                forceNewDragUpdate();
                return;
            }
        }

        newDragModeRef.current = mode;
        newDragStartRef.current = { resId, time };
        newDragInitialSlotsRef.current = [...newSlots];
        if (mode === 'new') {
            // ADD a fresh chunk; do not wipe other chunks in this resource.
            setNewSlots(prev => {
                const slotId = `${resId}|${time}`;
                return prev.includes(slotId) ? prev : [...prev, slotId];
            });
        } else {
            const block = getNewBlockAt(resId, clickedIdx) ?? getNewBlockForResource(resId);
            if (block) newDragInitialBlockRef.current = block;
        }
        forceNewDragUpdate();
    };

    const handleNewDragEnter = useCallback((resId: string, time: string) => {
        const mode = newDragModeRef.current;
        const startSlot = newDragStartRef.current;
        const initBlock = newDragInitialBlockRef.current;
        const initialSnapshot = newDragInitialSlotsRef.current;
        if (!mode || !startSlot) return;
        const currentIdx = TIME_SLOTS.indexOf(time);
        const startIdx = TIME_SLOTS.indexOf(startSlot.time);
        if (currentIdx === -1 || startIdx === -1) return;

        if (mode === 'new') {
            if (startSlot.resId !== resId) return;
            const minIdx = Math.min(startIdx, currentIdx);
            const maxIdx = Math.max(startIdx, currentIdx);
            const draftSlots: string[] = [];
            let blocked = false;
            for (let i = minIdx; i <= maxIdx; i++) {
                if (isSlotOccupied(resId, TIME_SLOTS[i])) { blocked = true; break; }
                draftSlots.push(TIME_SLOTS[i]);
            }
            if (blocked) return;
            // Strip only the draft slots (might have been added on a prior
            // tick) from the snapshot, then re-add. Existing chunks in this
            // and other resources stay intact → multi-period works.
            const draftIds = new Set(draftSlots.map(t => `${resId}|${t}`));
            const survivors = initialSnapshot.filter(s => !draftIds.has(s));
            setNewSlots([...survivors, ...draftIds]);
        } else if (mode === 'resize-end' && initBlock) {
            if (initBlock.resId !== resId) return;
            const minIdx = initBlock.start;
            const maxIdx = Math.max(minIdx, currentIdx);
            const slots: string[] = [];
            let blocked = false;
            for (let i = minIdx; i <= maxIdx; i++) {
                if (isSlotOccupied(resId, TIME_SLOTS[i])) { blocked = true; break; }
                slots.push(TIME_SLOTS[i]);
            }
            if (blocked) return;
            // Replace ONLY the chunk being resized.
            const oldChunkIds = new Set<string>();
            for (let i = initBlock.start; i <= initBlock.end; i++) {
                oldChunkIds.add(`${resId}|${TIME_SLOTS[i]}`);
            }
            const survivors = initialSnapshot.filter(s => !oldChunkIds.has(s));
            const newIds = slots.map(t => `${resId}|${t}`);
            setNewSlots([...survivors, ...newIds]);
        } else if (mode === 'resize-start' && initBlock) {
            if (initBlock.resId !== resId) return;
            const maxIdx = initBlock.end;
            const minIdx = Math.min(maxIdx, currentIdx);
            const slots: string[] = [];
            let blocked = false;
            for (let i = minIdx; i <= maxIdx; i++) {
                if (isSlotOccupied(resId, TIME_SLOTS[i])) { blocked = true; break; }
                slots.push(TIME_SLOTS[i]);
            }
            if (blocked) return;
            const oldChunkIds = new Set<string>();
            for (let i = initBlock.start; i <= initBlock.end; i++) {
                oldChunkIds.add(`${resId}|${TIME_SLOTS[i]}`);
            }
            const survivors = initialSnapshot.filter(s => !oldChunkIds.has(s));
            const newIds = slots.map(t => `${resId}|${t}`);
            setNewSlots([...survivors, ...newIds]);
        } else if (mode === 'move' && initBlock) {
            if (initBlock.resId !== resId) return;
            const blockLen = initBlock.end - initBlock.start + 1;
            const newStart = currentIdx - newDragMoveOffsetRef.current;
            const newEnd = newStart + blockLen - 1;
            if (newStart < 0 || newEnd >= TIME_SLOTS.length) return;
            const slots: string[] = [];
            let blocked = false;
            for (let i = newStart; i <= newEnd; i++) {
                if (isSlotOccupied(resId, TIME_SLOTS[i])) { blocked = true; break; }
                slots.push(TIME_SLOTS[i]);
            }
            if (blocked) return;
            const oldChunkIds = new Set<string>();
            for (let i = initBlock.start; i <= initBlock.end; i++) {
                oldChunkIds.add(`${resId}|${TIME_SLOTS[i]}`);
            }
            const survivors = initialSnapshot.filter(s => !oldChunkIds.has(s));
            const newIds = slots.map(t => `${resId}|${t}`);
            setNewSlots([...survivors, ...newIds]);
        }
    }, [isSlotOccupied]);

    const handleNewDragUp = useCallback(() => {
        if (!newDragModeRef.current) return;
        const dragResId = newDragStartRef.current?.resId ?? null;
        newDragModeRef.current = null;
        newDragStartRef.current = null;
        newDragInitialBlockRef.current = null;
        forceNewDragUpdate();
        // Min 1h per resource: if the just-dragged resource has only 1 slot, auto-add next
        setNewSlots(prev => {
            if (!dragResId) return prev;
            const resSlots = prev.filter(s => s.startsWith(`${dragResId}|`));
            if (resSlots.length !== 1) return prev;
            const timeStr = resSlots[0]?.split('|')[1];
            if (!timeStr) return prev;
            const idx = TIME_SLOTS.indexOf(timeStr);
            if (idx >= 0 && idx + 1 < TIME_SLOTS.length && !isSlotOccupied(dragResId, TIME_SLOTS[idx + 1])) {
                return [...prev, `${dragResId}|${TIME_SLOTS[idx + 1]}`];
            }
            return prev;
        });
    }, [isSlotOccupied]);

    // Global pointer events for drag
    useEffect(() => {
        const handleMove = (e: PointerEvent) => {
            if (!newDragModeRef.current) return;
            if (e.pointerType === 'touch' || e.pointerType === 'pen') {
                const target = document.elementFromPoint(e.clientX, e.clientY);
                if (!target) return;
                const slotEl = target.closest('[data-adm-resid][data-adm-time]');
                if (slotEl) {
                    const rId = slotEl.getAttribute('data-adm-resid');
                    const tStr = slotEl.getAttribute('data-adm-time');
                    if (rId && tStr) handleNewDragEnter(rId, tStr);
                }
            }
        };
        window.addEventListener('pointerup', handleNewDragUp);
        window.addEventListener('pointermove', handleMove);
        return () => {
            window.removeEventListener('pointerup', handleNewDragUp);
            window.removeEventListener('pointermove', handleMove);
        };
    }, [handleNewDragUp, handleNewDragEnter]);

    // Clear selection when date changes
    useEffect(() => { setNewSlots([]); }, [selectedDate]);

    // ── Mobile detection ──
    const [isMobile, setIsMobile] = useState(() => typeof window !== 'undefined' && window.innerWidth < 768);
    const [mobileResIdx, setMobileResIdx] = useState(0);
    useEffect(() => {
        const check = () => setIsMobile(window.innerWidth < 768);
        window.addEventListener('resize', check);
        return () => window.removeEventListener('resize', check);
    }, []);
    const mobileRes = filteredResources[mobileResIdx] ?? filteredResources[0] ?? null;

    // ── Ширина слота (G7-admin-core-M4): на ноутбуке (< 1600 px) 36 px вместо
    // 44 px — иначе вечерние часы (19–22) уходят за край, а вечер — самое
    // загруженное время. Колонка «Продолжить» справа — только при выделении.
    const [slotW, setSlotW] = useState(() => (typeof window !== 'undefined' && window.innerWidth < 1600 ? 36 : 44));
    useEffect(() => {
        const check = () => setSlotW(window.innerWidth < 1600 ? 36 : 44);
        window.addEventListener('resize', check);
        return () => window.removeEventListener('resize', check);
    }, []);
    const hasNewSelection = selectedNewBlocks.length > 0;
    const continueColW = hasNewSelection ? 110 : 0;
    const gridWidth = 130 + TIME_SLOTS.length * slotW + continueColW;

    // Сегодня — сразу прокручиваем сетку к текущему часу (час назад слева),
    // чтобы админ видел «сейчас и дальше», а не утро. Другой день — с начала.
    const gridWrapRef = useRef<HTMLDivElement>(null);
    useEffect(() => {
        if (isMobile || highlightId) return;
        const wrap = gridWrapRef.current;
        if (!wrap) return;
        const now = tbilisiNow();
        const isTodayShown = format(selectedDate, 'yyyy-MM-dd') === now.ymd;
        const t = window.setTimeout(() => {
            const th = wrap.querySelector<HTMLElement>('th[data-slot]');
            // Ближайший горизонтально прокручиваемый предок таблицы (ChessboardScroller).
            let scroller: HTMLElement | null = th?.closest('table')?.parentElement ?? null;
            while (scroller && scroller !== wrap && !(scroller.scrollWidth > scroller.clientWidth + 1)) {
                scroller = scroller.parentElement;
            }
            if (!scroller || scroller === wrap) return;
            if (!isTodayShown) { scroller.scrollLeft = 0; return; }
            const hour = Math.max(0, now.h - 1);
            const target = wrap.querySelector<HTMLElement>(`th[data-slot="${String(hour).padStart(2, '0')}:00"]`);
            if (!target) return;
            const delta = target.getBoundingClientRect().left - scroller.getBoundingClientRect().left - 130;
            scroller.scrollLeft += delta;
        }, 50);
        return () => window.clearTimeout(t);
    }, [selectedDate, isMobile, slotW, highlightId]);

    // ── Mobile hour-pairs for 2-column grid ──
    const mobileHourPairs = useMemo(() => {
        const pairs: [string, string | null][] = [];
        for (let i = 0; i < TIME_SLOTS.length; i += 2) {
            pairs.push([TIME_SLOTS[i], TIME_SLOTS[i + 1] ?? null]);
        }
        return pairs;
    }, []);

    // ── Mobile tap handler ──
    const handleMobileTap = (resId: string, time: string, _isHourTap: boolean) => {
        if (isSlotOccupied(resId, time)) return;
        const slotIdx = TIME_SLOTS.indexOf(time);
        const block = getNewBlockForResource(resId);

        // Deselect if tapping selected slot
        if (newSlots.includes(`${resId}|${time}`)) {
            setNewSlotRange(resId, []);
            return;
        }

        if (block) {
            // Extending — always +1 slot at a time
            const newStart = Math.min(block.start, slotIdx);
            const newEnd = Math.max(block.end, slotIdx);
            const slots: string[] = [];
            for (let i = newStart; i <= newEnd; i++) {
                if (isSlotOccupied(resId, TIME_SLOTS[i])) return;
                slots.push(TIME_SLOTS[i]);
            }
            setNewSlotRange(resId, slots);
        } else {
            // First selection — ALWAYS auto-select pair (1h minimum)
            const pairStart = slotIdx % 2 === 0 ? slotIdx : slotIdx - 1;
            const pairEnd = pairStart + 1;
            if (pairEnd >= TIME_SLOTS.length) return;
            const slots: string[] = [];
            for (let i = pairStart; i <= pairEnd; i++) {
                if (isSlotOccupied(resId, TIME_SLOTS[i])) return;
                slots.push(TIME_SLOTS[i]);
            }
            setNewSlotRange(resId, slots);
        }
    };

    // Queue of chunks waiting for the booking modal. When the admin
    // selects N periods (same or different cabinet) and clicks
    // "Продолжить", we open the modal for the first chunk and on each
    // success pull the next one off this queue. Empty queue → close
    // modal & clear selection. Without this only the first chunk got
    // booked and the rest silently disappeared — admins reported this.
    const [pendingChunks, setPendingChunks] = useState<{ resId: string; time: string; duration: number }[]>([]);

    // Handle "Продолжить" — open admin booking modal with pre-filled duration
    const handleContinueNewBooking = () => {
        if (newSlots.length === 0 || selectedNewBlocks.length === 0) return;
        const queue = selectedNewBlocks.map(b => ({
            resId: b.resId,
            time: TIME_SLOTS[b.start],
            duration: (b.end - b.start + 1) * 30,
        }));
        const [first, ...rest] = queue;
        setPendingChunks(rest);
        setAdminBookSlot({ resId: first.resId, time: first.time, date: selectedDate, duration: first.duration });
    };

    /** Called from the modal's onBooked. Pops the just-booked chunk's
     *  slots out of the selection, then either advances to the next
     *  chunk in the queue or closes the modal entirely. */
    const advanceBookingQueue = () => {
        // Drop the slots that just got booked from the visual selection.
        if (adminBookSlot) {
            const idx = TIME_SLOTS.indexOf(adminBookSlot.time);
            const slotCount = Math.max(1, Math.round((adminBookSlot.duration || 60) / 30));
            const idsToRemove = new Set<string>();
            for (let i = 0; i < slotCount; i++) {
                const t = TIME_SLOTS[idx + i];
                if (t) idsToRemove.add(`${adminBookSlot.resId}|${t}`);
            }
            setNewSlots(prev => prev.filter(s => !idsToRemove.has(s)));
        }
        if (pendingChunks.length > 0) {
            const [next, ...rest] = pendingChunks;
            setPendingChunks(rest);
            setAdminBookSlot({ resId: next.resId, time: next.time, date: selectedDate, duration: next.duration });
        } else {
            setAdminBookSlot(null);
            setNewSlots([]);
        }
        fetchAllBookings();
    };

    // ── Booking block style ───────────────────────────────────────────────────
    const getBookingStyle = (b: BookingHistoryItem) => {
        // Срочная бронь, ожидающая решения админа — красная рамка-пунктир,
        // чтобы её было видно прямо на сетке без перехода в фильтр «Ожидает».
        if (b.status === 'pending_approval') return 'bg-[var(--status-danger-bg)] text-[var(--status-danger-fg)] border-[var(--status-danger-fg)] border-dashed';
        // Неоплаченная (к оплате > 0, прошедшая или будущая) — тон danger,
        // сплошная рамка (решение владельца В2: «чтобы админы были внимательнее»).
        // Сумма — только из dueMap (computeDueByBooking).
        const dueInfo = dueMap.get(b.id);
        if (dueInfo && dueInfo.due > 0 && (b.status === 'confirmed' || b.status === 'completed')) {
            // 09.10 (Егор, Кариманидзе): неоплаченная на пересдаче — красная, но
            // пунктиром + значок «⇄», иначе отметка пересдачи пряталась под красным.
            return b.isReRentListed && b.status === 'confirmed'
                ? 'bg-[var(--status-danger-bg)] text-[var(--status-danger-fg)] border-[var(--status-danger-fg)] border-2 border-dashed'
                : 'bg-[var(--status-danger-bg)] text-[var(--status-danger-fg)] border-[var(--status-danger-fg)] border-2';
        }
        if (b.status === 'completed')  return 'bg-[var(--status-muted-bg)] text-[var(--status-muted-fg)] border-[var(--status-muted-fg)]/30';
        if (b.status === 're-rented')  return 'bg-[var(--status-muted-bg)] text-[var(--status-muted-fg)] border-[var(--status-muted-fg)] border-dashed';
        if (b.isReRentListed)          return 'bg-[var(--status-pending-bg)] text-[var(--status-pending-fg)] border-[var(--status-pending-fg)] border-dashed';
        return 'bg-[var(--status-ok-bg)] text-[var(--status-ok-fg)] border-[var(--status-ok-fg)]/40';
    };

    // ── Popup status — слова только из общего словаря (src/design/statuses.ts).
    // «На пересдаче» — не статус брони, а отметка isReRentListed у подтверждённой.
    const bookingStatusBadge = (b: BookingHistoryItem) => (
        b.status === 'confirmed' && b.isReRentListed
            ? <span className="ui-badge ui-badge--pending"><Repeat size={14} aria-hidden="true" />На пересдаче</span>
            : <StatusBadge kind="booking" status={b.status} audience="staff" />
    );

    // ── Discount label — translates the rule code stored on the booking
    // into something an admin can read at a glance. Useful in the popup so
    // they don't have to remember what WEEKLY_PROGRESSIVE vs CONSECUTIVE_HOURS
    // means; date+role+state-of-week becomes obvious.
    const discountRuleLabel = (rule: string | undefined | null): string => {
        switch (rule) {
            case 'PERSONAL_DISCOUNT':     return 'Личная скидка';
            case 'WEEKLY_PROGRESSIVE':    return 'Недельная (накопленные часы)';
            case 'CONSECUTIVE_HOURS':     return 'За длительность брони';
            case 'MANUAL_OVERRIDE':       return 'Ручная корректировка';
            case 'BONUS_HOUR':            return 'Час в подарок';
            case 'BONUS_HOUR_PART':       return 'Час в подарок (часть брони)';
            case 'SUBSCRIPTION':          return 'Абонемент';
            case 'SUBSCRIPTION_DISCOUNT': return 'Скидка по абонементу';
            case 'HOT_BOOKING':           return 'Горячая бронь';
            default:                      return rule || '';
        }
    };

    // ── Actions ───────────────────────────────────────────────────────────────
    // 25.10: серия может уходить дальше окна дат (+60 дней) — хвост «эту и
    // следующие» считаем по всей серии с сервера, иначе окно показало бы меньше,
    // чем отменит сервер.
    const [cancelSeriesRows, setCancelSeriesRows] = useState<BookingHistoryItem[] | null>(null);
    const handleCancel = async (id: string) => {
        const target = selectedBooking && selectedBooking.id === id ? selectedBooking : bookings.find(b => b.id === id) || null;
        if (!target) return;
        let rows: BookingHistoryItem[] | null = null;
        if (target.recurringGroupId) {
            try { rows = await bookingsApi.getSeriesBookings(target.recurringGroupId); } catch { rows = null; }
        }
        setCancelSeriesRows(rows);
        setCancelTarget(target);
    };
    const cancelSeries = cancelTarget ? seriesTailOf(cancelTarget, cancelSeriesRows ?? bookings) : null;
    const handleCancelConfirm = async (option: RefundOption, reason: string, scope: CancelScope) => {
        const target = cancelTarget;
        if (!target) return;
        const refundPercent = option === 'full' ? 1.0 : option === 'half' ? 0.5 : 0.0;
        const pct = Math.round(refundPercent * 100);
        if (scope === 'series' && target.recurringGroupId) {
            // «Эта и все следующие»: якорь — эта бронь, ранние брони серии
            // остаются; выбранный возврат применяется к каждой отменённой.
            try {
                const res = await bookingsApi.cancelRecurringSeries(
                    target.recurringGroupId, target.id,
                    { refundPercent, reason: reason || undefined },
                );
                toast.success(`Отменено ${ruCountWord(res?.cancelled ?? 0, ['бронь', 'брони', 'броней'])} серии, возврат ${pct}%`);
            } catch (e: any) {
                const d = e?.response?.data?.detail;
                toast.error(typeof d === 'string' ? d : 'Не удалось отменить серию');
                return;
            }
        } else {
            try {
                await cancelBooking(target.id, undefined, undefined, undefined, {
                    refundPercent,
                    reason: reason || undefined,
                });
                toast.success(`Бронь отменена, возврат ${pct}%`);
            } catch {
                return; // cancelBooking уже показал ошибку
            }
        }
        setSelectedBooking(null);
        await fetchAllBookings();
    };
    // «Час в подарок» (15.09, просьба Валентины): раньше админ считал скидку
    // вручную через «Цена», а бонус клиента оставался непогашенным.
    const handleBonusHour = async (b: BookingHistoryItem) => {
        const ok = await confirm({
            title: 'Применить «час в подарок»?',
            body: 'Спишем 1 бесплатный час клиента, цена брони уменьшится на стоимость часа аренды (со скидками). Надбавку за пиковые часы (+5 ₾/ч) подарок не покрывает — как по абонементу.',
            confirmLabel: 'Применить час в подарок',
            cancelLabel: 'Не сейчас',
        });
        if (!ok) return;
        try {
            const updated = await bookingsApi.applyBonusHour(b.id);
            toast.success(`Час в подарок применён: ${formatGel(b.finalPrice)} → ${formatGel(updated.finalPrice)}`);
            setSelectedBooking(null);
            await fetchAllBookings();
        } catch (e: any) {
            toastApiError(e, 'Не удалось применить бонус-час');
        }
    };

    const handleEditPrice = (b: BookingHistoryItem) => {
        // Сохраняет через PATCH /bookings/{id}/price; для оплаченной брони
        // сервер сразу двигает разницу по балансу клиента. Окно принимает
        // запятую («22,5» раньше сохранялось как 22) и показывает эффект.
        setPriceBooking(b);
    };
    // Перевод брони с баланса на абонемент — та же правка, что в списке.
    // Показываем, когда бронь сегодня, не на абонементе, а у клиента есть
    // действующий абонемент. Деньги вернутся на баланс, спишутся часы.
    const canToSubscription = (b: BookingHistoryItem | null): boolean => {
        // Раньше кнопка показывалась ТОЛЬКО для броней «на сегодня», из-за чего
        // будущую бронь, оплаченную деньгами, перевести было нечем (кейс Валерии
        // 13.08: абонемент пополнили через 3 часа после брони). Бэкенд по дате не
        // ограничивает — проверяет только активность абонемента и покрытие.
        if (!b) return false;
        if (b.paymentMethod === 'subscription') return false;
        // Бонусная бронь: бонус-час уже потрачен, перевод стёр бы его и списал
        // ещё и часы абонемента за тот же слот (бэкенд тоже откажет).
        if (b.paymentMethod === 'bonus') return false;
        const client = users.find(u => u.email === b.userId || u.id === b.userId);
        return subscriptionLifecycle((client as any)?.subscription) === 'active';
    };
    const handleToSubscription = async (b: BookingHistoryItem) => {
        const ok = await confirm({
            title: 'Перевести бронь на абонемент?',
            body: 'Деньги вернутся на баланс клиента, а часы спишутся с абонемента.',
            confirmLabel: 'Перевести на абонемент',
            cancelLabel: 'Оставить как есть',
        });
        if (!ok) return;
        try {
            await bookingsApi.convertToSubscription(b.id);
            toast.success('Бронь переведена на абонемент');
            setSelectedBooking(null);
            await fetchAllBookings();
        } catch (e: any) {
            toastApiError(e, 'Не удалось перевести на абонемент');
        }
    };

    // Excel #67: previously this fired listForReRent and dropped the dialog
    // immediately — if the request errored or was slow, the admin saw "nothing
    // happened" with no feedback. Now we await so the toast (success or
    // failure, raised inside listForReRent) lines up with the action, and we
    // pull fresh state to keep the chessboard's own copy of the booking
    // honest.
    // «Убрать доп» (09.10, админы: «призрачный проектор»): один доп за раз.
    const handleRemoveExtra = async (b: BookingHistoryItem, extraId: string) => {
        const name = EXTRAS.find(e => e.id === extraId)?.name ?? extraId;
        const ok = await confirm({
            title: `Убрать «${name}» из брони?`,
            body: 'Если доп списали с баланса — деньги вернутся клиенту на баланс. Если его оплатили на месте — сайт подскажет вернуть деньги из кассы.',
            confirmLabel: 'Убрать доп',
            cancelLabel: 'Оставить',
            tone: 'danger',
        });
        if (!ok) return;
        try {
            const res = await bookingsApi.removeBookingExtra(b.id, extraId);
            if (res.paidOnSpot > 0) toast.warning(res.message); else toast.success(res.message);
            await fetchAllBookings();
            setSelectedBooking(res.booking ?? null);
        } catch (e: any) {
            toastApiError(e, 'Не удалось убрать доп');
        }
    };

    const handleToggleReRent = async (b: BookingHistoryItem) => {
        // Выставить на пересдачу — денежное действие (займут время → клиенту 50 %),
        // поэтому спрашиваем, как в списке броней. Снять — сразу (UX 24.10).
        if (!b.isReRentListed && !(await confirm({
            title: 'Пересдать бронь?',
            body: 'Время увидят другие. Если его займут, эту бронь отменим и вернём клиенту 50%.',
            confirmLabel: 'Пересдать',
            cancelLabel: 'Не пересдавать',
        }))) return;
        try {
            await listForReRent(b.id);
            await fetchAllBookings();
        } finally {
            setSelectedBooking(null);
        }
    };

    /** "Продлить +30 мин" — admins reported the menu disappeared. Restored
     *  here on the chessboard popup. PATCH /bookings/{id}/extend; backend
     *  checks the next slot is free and bills the delta if applicable. */
    const handleExtend = async (b: BookingHistoryItem) => {
        const ok = await confirm({
            title: 'Продлить бронь на 30 минут?',
            body: 'Следующие 30 минут в кабинете должны быть свободны.',
            confirmLabel: 'Продлить на 30 минут',
            cancelLabel: 'Не продлевать',
        });
        if (!ok) return;
        try {
            await bookingsApi.extendBooking(b.id, 30);
            toast.success('Бронь продлена на 30 минут');
            await fetchAllBookings();
            setSelectedBooking(null);
        } catch (e: any) {
            toastApiError(e, 'Не удалось продлить — возможно, следующий слот занят');
        }
    };

    /** Сократить бронь — для броней >60 мин: окно с выбором «сколько» и
     *  «с какой стороны» (раньше — два системных prompt'а). Минимум — 60 мин. */
    const handleShorten = (b: BookingHistoryItem) => {
        if ((b.duration || 60) <= 60) {
            toast.error('Бронь уже минимальная (60 мин), сократить нельзя');
            return;
        }
        setShortenModalBooking(b);
    };
    const doShorten = async (b: BookingHistoryItem, remove: number, side: 'start' | 'end') => {
        try {
            await bookingsApi.shortenBooking(b.id, { removeMinutes: remove, side });
            toast.success(`Бронь сокращена на ${remove} мин, средства возвращены`);
            await fetchAllBookings();
            setSelectedBooking(null);
        } catch (e: any) {
            toastApiError(e, 'Не удалось сократить');
            throw e;
        }
    };

    /** "Перенести" — открывает модалку выбора даты, времени И КАБИНЕТА.
     *  Бэкенд reschedule принимает new_resource_id и переносит бронь в другой
     *  кабинет (проверяет, что целевой слот свободен). Раньше кабинет сменить
     *  было нельзя — только время в рамках того же кабинета. */
    const handleMove = (b: BookingHistoryItem) => {
        setMoveModalBooking(b);
    };

    /** Drag-and-drop: бросили бронь на свободную ячейку (кабинет+время).
     *  Дата — текущий показываемый день. Бэкенд проверит, что слот свободен
     *  под всю длительность; если нет — вернёт ошибку. */
    const handleDropMove = async (targetResourceId: string, targetSlot: string) => {
        const b = draggedBooking;
        setDraggedBooking(null);
        if (!b) return;
        const newDate = format(selectedDate, 'yyyy-MM-dd');
        // Ничего не изменилось — не дёргаем бэкенд.
        if (targetResourceId === b.resourceId && targetSlot === b.startTime) return;
        try {
            await bookingsApi.rescheduleBooking(b.id, {
                newDate, newStartTime: targetSlot, newResourceId: targetResourceId,
            });
            const movedRoom = targetResourceId !== b.resourceId;
            toast.success(movedRoom ? 'Бронь перенесена в другой кабинет' : `Бронь перенесена на ${targetSlot}`);
            await fetchAllBookings();
            setSelectedBooking(null);
        } catch (e: any) {
            toastApiError(e, 'Не удалось перенести — слот занят или не помещается');
        }
    };

    /** Собственно перенос — вызывается из MoveBookingModal с выбранными
     *  датой/временем/кабинетом. Серия → отдельная модалка (this vs +будущие). */
    const doMove = async (b: BookingHistoryItem, newDate: string, newStartTime: string, newResourceId: string) => {
        if (b.recurringGroupId) {
            setSeriesMoveTarget({ booking: b, newDate, newStartTime, newResourceId });
            setSelectedBooking(null);
            setMoveModalBooking(null);
            return;
        }
        try {
            await bookingsApi.rescheduleBooking(b.id, { newDate, newStartTime, newResourceId });
            const movedRoom = newResourceId !== b.resourceId;
            toast.success(movedRoom ? 'Бронь перенесена в другой кабинет' : `Бронь перенесена на ${newDate} ${newStartTime}`);
            await fetchAllBookings();
            setSelectedBooking(null);
        } catch (e: any) {
            toastApiError(e, 'Не удалось перенести — возможно, слот занят');
        }
    };

    // ─── Render ───────────────────────────────────────────────────────────────

    const submitReject = async () => {
        const b = rejectTarget;
        if (!b) return;
        setReasonSaving(true);
        try {
            await bookingsApi.rejectBooking(b.id, rejectReason.trim() || undefined);
            toast.success('Бронь отклонена, клиент уведомлён');
            setRejectTarget(null);
            setSelectedBooking(null);
            await fetchAllBookings();
        } catch (e: any) {
            toastApiError(e, 'Не удалось отклонить бронь. Попробуйте ещё раз.');
        } finally {
            setReasonSaving(false);
        }
    };
    const submitWaive = async () => {
        const b = waiveTarget;
        if (!b) return;
        const reason = waiveReason.trim();
        if (!reason) {
            setWaiveError('Укажите причину — она попадёт в историю клиента');
            return;
        }
        setReasonSaving(true);
        try {
            const res = await bookingsApi.waiveCharge(b.id, reason);
            toast.success(
                res.scenario === 'waived_paid_refunded'
                    ? 'Штраф снят, средства возвращены'
                    : 'Штраф снят (списание не произойдёт)'
            );
            setWaiveTarget(null);
            setSelectedBooking(null);
            await fetchAllBookings();
        } catch (e: any) {
            toastApiError(e, 'Не удалось снять штраф');
        } finally {
            setReasonSaving(false);
        }
    };

    // Окна отмены и цены — одни на обе ветки: кнопки «Удалить» и «Цена» есть
    // в карточке брони и на телефоне, и на десктопе. Если смонтировать их
    // только в десктопной ветке, на экране <768px кнопки молча ничего не делают.
    const cancelAndPriceModals = (
        <>
            <AdminCancelBookingModal
                isOpen={!!cancelTarget}
                onClose={() => setCancelTarget(null)}
                onConfirm={handleCancelConfirm}
                bookingLabel={cancelTarget
                    ? `${getUserName(cancelTarget.userId)} · ${cancelTarget.startTime} · ${formatGel(cancelTarget.finalPrice)}`
                    : ''}
                series={cancelSeries}
                booking={cancelTarget}
            />
            <BookingPriceModal
                booking={priceBooking}
                onClose={() => setPriceBooking(null)}
                onSaved={async () => {
                    setSelectedBooking(null);
                    await fetchAllBookings();
                }}
            />
            <Sheet
                open={!!rejectTarget}
                onClose={() => { if (!reasonSaving) setRejectTarget(null); }}
                title="Отклонить срочную бронь?"
                description={rejectTarget ? `${getUserName(rejectTarget.userId)} · ${rejectTarget.startTime}. Клиент получит уведомление.` : undefined}
                width={440}
                footer={
                    <>
                        <Button variant="danger" block loading={reasonSaving} onClick={submitReject}>Отклонить бронь</Button>
                        <Button variant="secondary" block disabled={reasonSaving} onClick={() => setRejectTarget(null)}>Не отклонять</Button>
                    </>
                }
            >
                <Field label="Причина для клиента" optional>
                    <TextArea
                        rows={3}
                        value={rejectReason}
                        onChange={e => setRejectReason(e.target.value)}
                        placeholder="Например: кабинет на это время уже занят"
                    />
                </Field>
            </Sheet>
            <Sheet
                open={!!waiveTarget}
                onClose={() => { if (!reasonSaving) setWaiveTarget(null); }}
                title="Снять штраф?"
                description={waiveTarget?.paymentStatus === 'paid'
                    ? 'Списанные деньги вернутся на баланс клиента.'
                    : 'Списание за эту бронь не произойдёт.'}
                width={440}
                footer={
                    <>
                        <Button block loading={reasonSaving} onClick={submitWaive}>Снять штраф</Button>
                        <Button variant="secondary" block disabled={reasonSaving} onClick={() => setWaiveTarget(null)}>Оставить штраф</Button>
                    </>
                }
            >
                <Field label="Причина" error={waiveError || undefined} required>
                    <TextArea
                        rows={3}
                        value={waiveReason}
                        onChange={e => { setWaiveReason(e.target.value); if (waiveError) setWaiveError(''); }}
                        placeholder="Например: клиент заболел, предупредил заранее"
                    />
                </Field>
            </Sheet>
        </>
    );

    // ── MOBILE VIEW ──
    if (isMobile) {
        const mobileBlock = mobileRes ? getNewBlockForResource(mobileRes.id) : null;
        const mobileBlockStartTime = mobileBlock ? (TIME_SLOTS[mobileBlock.start] ?? null) : null;
        const mobileBlockEndTime = mobileBlock ? (() => {
            const endSlot = TIME_SLOTS[mobileBlock.end];
            if (!endSlot || !endSlot.includes(':')) return null;
            const [h, m] = endSlot.split(':').map(Number);
            return format(addMinutes(setMinutes(setHours(startOfToday(), h || 0), m || 0), 30), 'HH:mm');
        })() : null;
        const mobileBlockDuration = mobileBlock ? (mobileBlock.end - mobileBlock.start + 1) * 30 : 0;

        // Build slot lookup for current mobile resource
        const mobileCells = mobileRes ? (rowCellsMap.get(mobileRes.id) ?? []) : [];
        const mobileBookingBySlot = new Map<string, CellInfo>();
        const mobileConsumed = new Set<string>();
        mobileCells.forEach(cell => {
            if (cell.type === 'booking') {
                mobileBookingBySlot.set(cell.slot, cell);
                // Mark consumed slots
                const startIdx = TIME_SLOTS.indexOf(cell.slot);
                for (let i = 1; i < cell.colspan; i++) {
                    if (startIdx + i < TIME_SLOTS.length) {
                        mobileConsumed.add(TIME_SLOTS[startIdx + i]);
                    }
                }
            }
        });

        const renderMobileSlot = (slot: string | null, isHourCol: boolean) => {
            if (!slot || !mobileRes) return <div className="flex-1" />;
            if (mobileConsumed.has(slot)) return null;

            const bookingCell = mobileBookingBySlot.get(slot);
            if (bookingCell && bookingCell.type === 'booking') {
                const b = bookingCell.booking;
                const endSlotIdx = TIME_SLOTS.indexOf(slot) + bookingCell.colspan;
                const endTime = endSlotIdx < TIME_SLOTS.length ? TIME_SLOTS[endSlotIdx] : '21:00';
                return (
                    <button
                        onClick={() => setSelectedBooking(b)}
                        className={clsx(
                            'flex-1 flex items-center justify-between px-2.5 py-2 rounded-xl text-left transition-colors min-h-[48px] border',
                            getBookingStyle(b)
                        )}
                    >
                        <div className="min-w-0">
                            <div className="text-xs font-bold tabular-nums">{slot}–{endTime}</div>
                            <div className="text-xs truncate font-medium">{getUserName(b.userId)}</div>
                            {b.isReRentListed && b.status === 'confirmed' && (
                                <div className="text-xs font-semibold inline-flex items-center gap-1" data-rerent-mark>
                                    <ArrowLeftRight size={12} aria-hidden="true" /> на пересдаче
                                </div>
                            )}
                        </div>
                        <CellDueMark info={dueMap.get(b.id)} status={b.status} />
                    </button>
                );
            }

            // Free slot
            const past = (() => {
                const cell = mobileCells.find(c => c.slot === slot);
                return cell?.type === 'free' ? cell.past : false;
            })();
            const selected = isNewSlotSelected(mobileRes.id, slot);

            return (
                <button
                    onClick={() => !past && handleMobileTap(mobileRes.id, slot, isHourCol)}
                    disabled={past}
                    className={clsx(
                        'flex-1 flex items-center justify-between px-3 py-2.5 rounded-xl transition-all min-h-[48px]',
                        past
                            ? 'bg-gray-50 text-gray-300 cursor-not-allowed'
                            : selected
                                ? 'bg-unbox-green text-white shadow-sm'
                                : isPeakTime(slot)
                                    ? 'bg-amber-50 text-amber-700 border border-amber-200/60 active:scale-[0.97]'
                                    : 'bg-white text-gray-700 border border-gray-100 active:scale-[0.97]'
                    )}
                >
                    <span className={clsx('text-sm font-bold tabular-nums', selected ? 'text-white' : past ? 'text-gray-300' : 'text-gray-700')}>
                        {slot}
                    </span>
                    {selected ? (
                        <div className="w-5 h-5 rounded-full bg-white/20 flex items-center justify-center">
                            <svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6L9 17l-5-5" /></svg>
                        </div>
                    ) : !past ? (
                        <div className="w-5 h-5 rounded-full border-2 border-gray-200" />
                    ) : null}
                </button>
            );
        };

        return (
            <div className="space-y-3 pb-28">
                {/* Location filter */}
                <div className="flex gap-1.5 overflow-x-auto pb-1 scrollbar-hide">
                    {hasSeveralCenters() && [{ id: 'all', name: 'Все' } as const, ...activeLocations()].map(loc => (
                        <button
                            key={loc.id}
                            onClick={() => setFilterLocation(loc.id)}
                            className={clsx(
                                'shrink-0 px-3 py-1.5 min-h-11 rounded-lg text-xs font-medium border transition-colors',
                                filterLocation === loc.id
                                    ? 'bg-unbox-green text-white border-unbox-green'
                                    : 'bg-white text-ink-60 border-unbox-light'
                            )}
                        >
                            {loc.name}
                        </button>
                    ))}
                </div>

                {/* Week nav */}
                <div className="flex items-center gap-1">
                    <button onClick={() => setWeekStart(subWeeks(weekStart, 1))} aria-label="Предыдущая неделя" className="min-w-11 min-h-11 flex items-center justify-center rounded-lg border border-unbox-light">
                        <ChevronLeft size={16} />
                    </button>
                    <div className="flex-1 text-center text-sm font-medium">
                        {format(weekStart, 'd MMM', { locale: ru })} – {format(endOfWeek(weekStart, { weekStartsOn: 1 }), 'd MMM', { locale: ru })}
                    </div>
                    <button onClick={() => setWeekStart(addWeeks(weekStart, 1))} aria-label="Следующая неделя" className="min-w-11 min-h-11 flex items-center justify-center rounded-lg border border-unbox-light">
                        <ChevronRight size={16} />
                    </button>
                </div>

                {/* Day selector */}
                <div className="grid grid-cols-7 gap-1">
                    {weekDays.map(day => (
                        <button
                            key={day.toISOString()}
                            onClick={() => setSelectedDate(day)}
                            className={clsx(
                                'flex flex-col items-center py-2 rounded-xl text-xs transition-all',
                                isSameDay(day, selectedDate)
                                    ? 'bg-unbox-green text-white shadow-md'
                                    : isToday(day)
                                        ? 'bg-unbox-light text-unbox-green border border-unbox-green/40'
                                        : 'bg-white text-ink-60 border border-unbox-light/50'
                            )}
                        >
                            <span className="text-xs font-bold uppercase">{format(day, 'EEEEEE', { locale: ru })}</span>
                            <span className="text-sm font-bold">{format(day, 'd')}</span>
                        </button>
                    ))}
                </div>

                {/* Resource tabs */}
                <div className="flex gap-1.5 overflow-x-auto pb-1 scrollbar-hide">
                    {filteredResources.map((r, idx) => (
                        <button
                            key={r.id}
                            onClick={() => setMobileResIdx(idx)}
                            className={clsx(
                                'shrink-0 px-3 py-2 rounded-xl text-xs font-medium border transition-colors',
                                mobileResIdx === idx
                                    ? 'bg-unbox-green text-white border-unbox-green'
                                    : 'bg-white text-gray-500 border-gray-200'
                            )}
                        >
                            <div className="font-bold whitespace-nowrap">{r.name}</div>
                            <div className="text-xs whitespace-nowrap">
                                {LOCATIONS.find(l => l.id === r.locationId)?.name ?? ''}{isPinnedRoom(r) ? ' · закреплён' : ''}
                            </div>
                        </button>
                    ))}
                </div>

                {/* Selected block summary */}
                {mobileBlock && mobileRes && (
                    <div className="flex items-center justify-between bg-unbox-green/10 border border-unbox-green/20 rounded-xl px-4 py-3">
                        <div>
                            <div className="text-sm font-bold text-unbox-dark">{mobileBlockStartTime} — {mobileBlockEndTime}</div>
                            <div className="text-xs text-ink-60">{mobileBlockDuration} мин · {mobileRes.name}</div>
                        </div>
                        <button
                            onClick={() => setNewSlotRange(mobileRes.id, [])}
                            aria-label="Снять выделение"
                            className="min-w-11 min-h-11 -my-2 flex items-center justify-center rounded-lg bg-sunken text-ink"
                        >
                            <X size={14} />
                        </button>
                    </div>
                )}

                {/* 2-column time grid */}
                <div className="rounded-2xl bg-white border border-gray-100 p-2 space-y-1">
                    {mobileHourPairs.map(([left, right]) => {
                        const leftRendered = renderMobileSlot(left, true);
                        const rightRendered = right ? renderMobileSlot(right, false) : <div className="flex-1" />;
                        if (!leftRendered && !rightRendered) return null;
                        return (
                            <div key={left} className="flex gap-1.5">
                                {leftRendered || <div className="flex-1" />}
                                {rightRendered}
                            </div>
                        );
                    })}
                </div>

                {/* Bottom bar */}
                {mobileBlock && (
                    <div className="fixed bottom-0 left-0 right-0 z-50 px-3 pb-3">
                        <div
                            className="rounded-2xl p-3.5 flex items-center justify-between"
                            style={{
                                background: themed('rgba(255,255,255,0.85)', 'rgba(28,28,30,0.92)'),
                                backdropFilter: 'blur(24px)',
                                WebkitBackdropFilter: 'blur(24px)',
                                border: `1px solid ${themed('rgba(255,255,255,0.50)', 'rgba(236,236,232,0.13)')}`,
                                boxShadow: '0 -4px 20px rgba(0,0,0,0.08)',
                            }}
                        >
                            <div className="text-sm text-unbox-dark">
                                <span className="font-bold text-unbox-green">{mobileBlockDuration} мин</span> выбрано
                            </div>
                            <button
                                onClick={handleContinueNewBooking}
                                className="bg-unbox-green text-white font-medium text-sm px-5 py-2.5 rounded-xl shadow-md flex items-center gap-1.5"
                            >
                                Продолжить <ArrowRight size={14} />
                            </button>
                        </div>
                    </div>
                )}

                {/* Admin booking modal */}
                {adminBookSlot && (
                    <AdminQuickBookingModal
                        slot={adminBookSlot}
                        users={users}
                        onClose={() => {
                            // Cancel mid-queue → drop remaining chunks; selection
                            // is already shown in the chips so admin can retry
                            // without re-selecting from scratch.
                            setAdminBookSlot(null);
                            setPendingChunks([]);
                        }}
                        onBooked={advanceBookingQueue}
                    />
                )}

                {/* Booking detail popup */}
                {selectedBooking && (
                    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/40 backdrop-blur-sm p-3" onClick={() => setSelectedBooking(null)}>
                        <div className="bg-white rounded-2xl shadow-2xl w-full max-w-md p-5 max-h-[85vh] overflow-y-auto animate-in slide-in-from-bottom-4 duration-200" onClick={e => e.stopPropagation()}>
                            <div className="flex items-start justify-between mb-3">
                                <button
                                    type="button"
                                    data-open-client
                                    onClick={() => openClient(selectedBooking.userId)}
                                    title="Открыть карточку клиента"
                                    className="text-left min-h-11 -my-1 rounded-lg hover:bg-unbox-light/60"
                                >
                                    <div className="font-bold text-unbox-dark underline decoration-unbox-green/50 underline-offset-2">{getUserName(selectedBooking.userId)}</div>
                                    <div className="text-xs text-ink-60">{selectedBooking.userId}</div>
                                    <div className="text-xs text-unbox-green font-medium inline-flex items-center gap-1 mt-0.5"><UserRound size={12} aria-hidden="true" /> Карточка клиента →</div>
                                </button>
                                <button onClick={() => setSelectedBooking(null)} aria-label="Закрыть" className="min-w-11 min-h-11 -m-2 flex items-center justify-center hover:bg-unbox-light rounded-lg">
                                    <X size={16} />
                                </button>
                            </div>
                            <div className="space-y-2 text-sm mb-4">
                                <InfoRow label="Ресурс" value={resources.find(r => r.id === selectedBooking.resourceId)?.name ?? ''} />
                                <InfoRow label="Дата" value={formatDateLabel(parseUTC(selectedBooking.date), { withYear: 'auto' })} />
                                <InfoRow label="Время" value={`${selectedBooking.startTime} · ${(selectedBooking.duration ?? 0) / 60}ч`} />
                                {/* Цена + Скидка — две строки. Раньше админам приходилось
                                    лазить в /admin/bookings или гадать «почему 18 а не 20»;
                                    теперь правило и процент видно прямо в попапе. */}
                                {/* Скидка ниже нуля (ручная цена выше движка) не показывается
                                    как «база 20 − -15», а «−0%» — не показывается вовсе. */}
                                {selectedBooking.appliedRule && selectedBooking.appliedRule !== 'NONE'
                                    && selectedBooking.appliedRule !== 'SUBSCRIPTION'
                                    && (selectedBooking.discountPercent || selectedBooking.discountAmount) ? (
                                    <>
                                        <InfoRow
                                            label="Цена"
                                            value={`${formatGel(selectedBooking.finalPrice)}  (база ${formatGel(selectedBooking.basePrice ?? selectedBooking.finalPrice ?? 0)}${Math.max(0, selectedBooking.discountAmount ?? 0) > 0 ? ` − ${formatGel(Math.max(0, selectedBooking.discountAmount ?? 0), { fraction: 0 })}` : ''})`}
                                        />
                                        <InfoRow
                                            label="Скидка"
                                            value={`${discountRuleLabel(selectedBooking.appliedRule)}${(selectedBooking.discountPercent ?? 0) > 0 ? ` · −${selectedBooking.discountPercent}%` : ''}`}
                                        />
                                    </>
                                ) : (
                                    <InfoRow
                                        label="Цена"
                                        value={
                                            selectedBooking.appliedRule === 'SUBSCRIPTION'
                                                ? `${formatGel(selectedBooking.finalPrice ?? 0)}  (по абонементу)`
                                                : formatGel(selectedBooking.finalPrice ?? 0)
                                        }
                                    />
                                )}
                                <InfoRow label="Статус" value={bookingStatusBadge(selectedBooking)} />
                                {(selectedBooking.extras?.length ?? 0) > 0 && (
                                    <InfoRow
                                        label="Допы"
                                        value={
                                            <span className="inline-flex flex-wrap justify-end gap-1" data-extras-row>
                                                {(selectedBooking.extras ?? []).map((x, i) => (
                                                    <span key={`${x}-${i}`} className="inline-flex items-center gap-1 rounded-md bg-sunken px-1.5 py-0.5 text-xs">
                                                        {EXTRAS.find(e => e.id === x)?.name ?? x}
                                                        <button
                                                            type="button"
                                                            onClick={() => handleRemoveExtra(selectedBooking, x)}
                                                            aria-label={`Убрать ${EXTRAS.find(e => e.id === x)?.name ?? x}`}
                                                            title="Убрать доп"
                                                            className="min-w-6 min-h-6 inline-flex items-center justify-center rounded hover:bg-[var(--status-danger-bg)] text-[var(--status-danger-fg)]"
                                                        >
                                                            <X size={12} aria-hidden="true" />
                                                        </button>
                                                    </span>
                                                ))}
                                            </span>
                                        }
                                    />
                                )}
                                {!moneyHidden && <BookingMoneyHints booking={selectedBooking} due={dueMap.get(selectedBooking.id)} />}
                            </div>
                            {/* Pending hot-booking — Approve / Reject inline в попапе.
                                Раньше эти кнопки были только в списке /admin/bookings,
                                и админу приходилось переключаться между шахматкой и
                                списком. Теперь можно решить прямо из шахматки. */}
                            {selectedBooking.status === 'pending_approval' && (
                                <div className="space-y-1.5 mb-3">
                                    <div className="text-xs text-[var(--status-danger-fg)] font-medium">Срочная бронь — клиент ждёт решения</div>
                                    <div className="grid grid-cols-2 gap-1.5">
                                        <button
                                            onClick={async () => {
                                                try {
                                                    const res = await bookingsApi.approveBooking(selectedBooking.id);
                                                    toast.success(res.approvalNote || 'Бронь подтверждена, клиент уведомлён');
                                                    setSelectedBooking(null);
                                                    await fetchAllBookings();
                                                } catch (e: any) {
                                                    toastApiError(e, 'Не удалось подтвердить бронь. Попробуйте ещё раз.');
                                                }
                                            }}
                                            className="py-2 min-h-11 text-xs font-bold rounded-lg bg-accent text-on-accent flex items-center justify-center gap-1"
                                        >
                                            <Check size={14} aria-hidden="true" /> Подтвердить
                                        </button>
                                        <button
                                            onClick={() => { setRejectReason(''); setRejectTarget(selectedBooking); }}
                                            className="py-2 min-h-11 text-xs font-bold rounded-lg bg-[var(--status-danger-bg)] text-[var(--status-danger-fg)] flex items-center justify-center gap-1"
                                        >
                                            <X size={14} aria-hidden="true" /> Отклонить
                                        </button>
                                    </div>
                                </div>
                            )}
            {/* Правки показываем и для ЗАВЕРШИВШЕЙСЯ сегодня брони (не только
                confirmed) — раньше по прошествии времени статус становился
                'completed' и все кнопки исчезали, а админ узнавал о переработке
                пост-фактум и не мог добавить время/допы (жалоба Лизы 2026-07).
                Набор правок — тот же, что в списке /admin/bookings. */}
                            {(selectedBooking.status === 'confirmed'
                              || (selectedBooking.status === 'completed' && bookingIsToday(selectedBooking))) && (() => {
                                const bCompleted = selectedBooking.status === 'completed';
                                return (
                                <div className="space-y-1.5">
                                    <div className="grid grid-cols-2 gap-1.5">
                                        {!bCompleted && (
                                            <button onClick={() => handleMove(selectedBooking)} className="py-2 min-h-11 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink">Перенести</button>
                                        )}
                                        <button onClick={() => setExtendModalId(selectedBooking.id)} className={clsx("py-2 min-h-11 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink", bCompleted && "col-span-2")}>Продлить</button>
                                        {splitOptions(selectedBooking.duration || 0).length > 0 && (
                                            <button onClick={() => setSplitModalBooking(selectedBooking)} className="py-2 min-h-11 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink col-span-2">Разделить на сессии</button>
                                        )}
                                        {bookingTodayOrFuture(selectedBooking) && (
                                            <button onClick={() => setExtrasModalId(selectedBooking.id)} className="col-span-2 py-2 min-h-11 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink">+ Доп (кофе и т.п.)</button>
                                        )}
                                        {canToSubscription(selectedBooking) && (
                                            <button onClick={() => handleToSubscription(selectedBooking)} className="col-span-2 py-2 min-h-11 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink">На абонемент</button>
                                        )}
                                        {!bCompleted && (selectedBooking.duration || 60) > 60 && (
                                            <button onClick={() => handleShorten(selectedBooking)} className="col-span-2 py-2 min-h-11 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink">Сократить (— минут)</button>
                                        )}
                                        {!bCompleted && (selectedBooking.duration || 60) >= 120 && (
                                            <button onClick={() => setTrimModalBooking(selectedBooking)} className="col-span-2 py-2 min-h-11 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink">
                                                {selectedBooking.recurringGroupId ? 'Вырезать часть (можно во всей серии)' : 'Вырезать часть'}
                                            </button>
                                        )}
                                    </div>
                                    <div className={clsx("grid gap-1.5", bCompleted ? "grid-cols-1" : "grid-cols-3")}>
                                        <button onClick={() => handleEditPrice(selectedBooking)} className="py-2 min-h-11 text-xs font-medium rounded-lg bg-unbox-light text-unbox-dark">Цена</button>
                                        {!bCompleted && selectedBooking.paymentMethod !== 'subscription' && selectedBooking.paymentMethod !== 'bonus' && (selectedBooking.duration ?? 60) >= 60
                                            && selectedBooking.appliedRule !== 'BONUS_HOUR' && selectedBooking.appliedRule !== 'BONUS_HOUR_PART' && (
                                            <button onClick={() => handleBonusHour(selectedBooking)} className="py-2 min-h-11 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink inline-flex items-center justify-center gap-1"><Gift size={14} aria-hidden="true" /> Час в подарок</button>
                                        )}
                                        {/* 09.11: пересдача — только меньше чем за сутки */}
                                        {!bCompleted && (selectedBooking.isReRentListed || hoursUntilBookingStart(selectedBooking) < 24) && (
                                            <button onClick={() => handleToggleReRent(selectedBooking)} className="py-2 min-h-11 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink">
                                                {selectedBooking.isReRentListed ? 'Снять' : 'Пересдать'}
                                            </button>
                                        )}
                                        {!bCompleted && (
                                            <button onClick={() => handleCancel(selectedBooking.id)} className="py-2 min-h-11 text-xs font-medium rounded-lg bg-[var(--status-danger-bg)] hover:brightness-95 text-[var(--status-danger-fg)]">Удалить</button>
                                        )}
                                    </div>
                                    {/* Format change — useful when client picked the wrong rate
                                        at checkout. Only shown for cabinets that actually have a
                                        group rate (7/8 — see RESOURCES). For others the toggle
                                        would be a no-op. Для завершённых не показываем. */}
                                    {!bCompleted && (() => {
                                        // Cab 2 in One ("мини-группы" — до 4 чел) добавлен по запросу
                                        // админа: помещение хоть и небольшое, но позволяет вести группу
                                        // или семью. Кабинеты 7/8 — большие групповые залы (20 чел).
                                        const groupCapable = ['unbox_uni_room_7', 'unbox_uni_room_8', 'unbox_one_room_2', 'unbox_99_room_3', 'unbox_99_room_4'].includes(selectedBooking.resourceId || '');
                                        if (!groupCapable) return null;
                                        const target: 'individual' | 'group' =
                                            (selectedBooking.format === 'group') ? 'individual' : 'group';
                                        const targetLabel = target === 'group' ? 'Групповой' : 'Индивидуальный';
                                        return (
                                            <button
                                                onClick={async () => {
                                                    const ok = await confirm({
                                                        title: `Сменить формат на «${targetLabel}»?`,
                                                        body: 'Цена пересчитается: разницу спишем с баланса клиента или вернём на него.',
                                                        confirmLabel: `Сменить на «${targetLabel}»`,
                                                        cancelLabel: 'Оставить как есть',
                                                    });
                                                    if (!ok) return;
                                                    try {
                                                        await bookingsApi.changeFormat(selectedBooking.id, target);
                                                        toast.success(`Формат изменён на «${targetLabel}»`);
                                                        setSelectedBooking(null);
                                                        await fetchAllBookings();
                                                    } catch (e: any) {
                                                        toastApiError(e, 'Не удалось сменить формат');
                                                    }
                                                }}
                                                className="w-full py-2 min-h-11 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink flex items-center justify-center gap-1.5"
                                            >
                                                <ArrowLeftRight size={14} aria-hidden="true" /> Сменить формат на «{targetLabel}»
                                            </button>
                                        );
                                    })()}
                                    {/* Waive — only relevant while charge is still on the table.
                                        For `waived` rows the panel above already shows the reason. */}
                                    {!bCompleted && (selectedBooking.paymentStatus === 'pending' || selectedBooking.paymentStatus === 'paid') && (
                                        <button
                                            onClick={() => { setWaiveReason(''); setWaiveError(''); setWaiveTarget(selectedBooking); }}
                                            className="w-full py-2 min-h-11 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink flex items-center justify-center gap-1.5"
                                        >
                                            <Ban size={14} aria-hidden="true" /> Снять штраф (с причиной)
                                        </button>
                                    )}
                                    {!bCompleted && (
                                        <button
                                            onClick={() => { const b = selectedBooking; setSelectedBooking(null); openWaitlistFor(b); }}
                                            className="w-full py-2 min-h-11 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink flex items-center justify-center gap-1.5"
                                        >
                                            <Bell size={14} aria-hidden="true" /> Следить за слотом
                                        </button>
                                    )}
                                </div>
                                );
                            })()}
                        </div>
                    </div>
                )}
                <ExtendBookingModal
                    bookingId={extendModalId}
                    onClose={() => setExtendModalId(null)}
                    onDone={() => { fetchAllBookings(); setSelectedBooking(null); }}
                />
                <SplitBookingModal
                    bookingId={splitModalBooking?.id ?? null}
                    minutes={splitModalBooking?.duration ?? 0}
                    startTime={splitModalBooking?.startTime ?? splitModalBooking?.start_time}
                    onClose={() => setSplitModalBooking(null)}
                    onDone={() => { fetchAllBookings(); setSelectedBooking(null); }}
                />
                <AddExtrasModal
                    bookingId={extrasModalId}
                    onClose={() => setExtrasModalId(null)}
                    onDone={() => { fetchAllBookings(); setSelectedBooking(null); }}
                />
                <MoveBookingModal
                    booking={moveModalBooking}
                    onClose={() => setMoveModalBooking(null)}
                    onSubmit={(d, t, r) => moveModalBooking ? doMove(moveModalBooking, d, t, r) : undefined}
                />
                <ShortenBookingModal
                    booking={shortenModalBooking}
                    onClose={() => setShortenModalBooking(null)}
                    onSubmit={(m, sd) => shortenModalBooking ? doShorten(shortenModalBooking, m, sd) : undefined}
                />
                {trimModalBooking && (
                    <TrimBookingModal
                        booking={{
                            id: trimModalBooking.id,
                            startTime: trimModalBooking.startTime!,
                            duration: trimModalBooking.duration || 60,
                            date: trimModalBooking.date as any,
                            recurringGroupId: trimModalBooking.recurringGroupId,
                        }}
                        onClose={() => setTrimModalBooking(null)}
                        onDone={async () => { await fetchAllBookings(); setSelectedBooking(null); }}
                    />
                )}
                {cancelAndPriceModals}
            </div>
        );
    }

    // ── DESKTOP VIEW ──
    return (
        // Tighter vertical rhythm — was space-y-4 (16px); 8px keeps the
        // sections distinct without the hollow gaps between filter row,
        // day strip, and grid that the user flagged as wasted space.
        <div className="space-y-2">

            {/* ── Top row: week-nav LEFT, location filter RIGHT.
                Two formerly-separate rows (filter; day-picker+nav)
                collapsed into this one shared row so the global controls
                live in the same horizontal band. The day picker keeps
                its own row below where it can still grow to fit all
                seven days without crowding. */}
            <div className="flex items-center gap-3 flex-wrap">
                <div className="flex items-center gap-2 shrink-0">
                    <button
                        onClick={() => setWeekStart(subWeeks(weekStart, 1))}
                        aria-label="Предыдущая неделя"
                        className="p-1.5 rounded-lg border border-unbox-light hover:bg-unbox-light transition-colors"
                    >
                        <ChevronLeft size={16} />
                    </button>
                    <span className="text-sm font-medium min-w-[170px] text-center">
                        {format(weekStart, 'd MMM', { locale: ru })}
                        {' – '}
                        {format(endOfWeek(weekStart, { weekStartsOn: 1 }), 'd MMM yyyy', { locale: ru })}
                    </span>
                    <button
                        onClick={() => setWeekStart(addWeeks(weekStart, 1))}
                        aria-label="Следующая неделя"
                        className="p-1.5 rounded-lg border border-unbox-light hover:bg-unbox-light transition-colors"
                    >
                        <ChevronRight size={16} />
                    </button>
                </div>

                <div className="flex gap-1.5 flex-wrap ml-auto">
                    {hasSeveralCenters() && [{ id: 'all', name: 'Все' } as const, ...activeLocations()].map(loc => (
                        <button
                            key={loc.id}
                            onClick={() => setFilterLocation(loc.id)}
                            className={clsx(
                                'px-3 py-1.5 rounded-lg text-sm font-medium border transition-colors',
                                filterLocation === loc.id
                                    ? 'bg-unbox-green text-white border-unbox-green'
                                    : 'bg-white text-ink-60 border-unbox-light hover:bg-unbox-light/50'
                            )}
                        >
                            {loc.name}
                        </button>
                    ))}
                </div>
            </div>

            {/* Day strip on its own row so day buttons can still grow
                horizontally and stay tappable on narrower viewports. */}
            <div className="flex gap-2 overflow-x-auto pb-1">
                {weekDays.map(day => (
                    <button
                        key={day.toISOString()}
                        onClick={() => setSelectedDate(day)}
                        className={clsx(
                            'flex flex-col items-center px-4 py-2 rounded-xl text-sm border min-w-[72px] transition-colors flex-shrink-0',
                            isSameDay(day, selectedDate)
                                ? 'bg-unbox-green text-white border-unbox-green shadow-sm'
                                : isToday(day)
                                    ? 'bg-unbox-light text-unbox-green border-unbox-green/40 font-semibold'
                                    : 'bg-white text-unbox-dark border-unbox-light hover:bg-unbox-light/30'
                        )}
                    >
                        <span className="font-bold text-base leading-tight">{format(day, 'd')}</span>
                        <span className="text-xs capitalize">{format(day, 'EEE', { locale: ru })}</span>
                    </button>
                ))}
            </div>

            {/* ── Grid + панель брони справа (G7-12): панель сужает сетку, а не
                закрывает вечерние часы, как раньше плавающее окно в углу. */}
            <div className="flex gap-3 items-start">
            <div ref={gridWrapRef} className="flex-1 min-w-0">
            <ChessboardScroller minGridWidth={gridWidth} stepPx={slotW * 4}>
                <table
                    className="border-collapse text-xs"
                    // table-layout:fixed — колонки строго по colgroup (44px/слот),
                    // длинное имя клиента больше НЕ расширяет колонку часа
                    // (обрезается ellipsis). Owner 2026-07-03: разъезжающиеся
                    // столбцы сбивали при чтении диапазона времени.
                    style={{
                        tableLayout: 'fixed',
                        width: `${gridWidth}px`,
                        minWidth: `${gridWidth}px`,
                    }}
                >
                    {/* Column widths */}
                    <colgroup>
                        <col style={{ width: '130px', minWidth: '130px' }} />
                        {TIME_SLOTS.map(s => <col key={s} style={{ width: `${slotW}px`, minWidth: `${slotW}px` }} />)}
                        {hasNewSelection && <col style={{ width: '110px', minWidth: '110px' }} />}
                    </colgroup>

                    {/* Header: time labels */}
                    <thead>
                        <tr className="bg-unbox-light/40">
                            {/* Sticky first column (Excel #71) — keeps resource
                                names visible while admin scrolls time to the right. */}
                            <th className="sticky left-0 z-30 bg-unbox-light/40 p-2 text-left font-semibold text-unbox-dark border-r border-b border-unbox-light shadow-[2px_0_4px_rgba(0,0,0,0.04)]">
                                Ресурс
                            </th>
                            {TIME_SLOTS.map(slot => (
                                <th
                                    key={slot}
                                    data-slot={slot}
                                    className={clsx(
                                        "border-r border-b border-unbox-light/50 text-center py-1.5 px-0",
                                        isPeakTime(slot) && "bg-amber-50/50"
                                    )}
                                >
                                    {slot.endsWith(':00')
                                        ? <span className={clsx("font-semibold text-xs", isPeakTime(slot) ? "text-[var(--status-pending-fg)]" : "text-unbox-dark")}>{slot.slice(0, 2)}</span>
                                        : <span className="text-unbox-light/60 text-xs" aria-hidden="true">·</span>
                                    }
                                </th>
                            ))}
                            {hasNewSelection && <th className="sticky right-0 bg-unbox-light/40 border-l border-b border-unbox-light/50 z-20 w-28 p-2" />}
                        </tr>
                    </thead>

                    {/* Body: one row per resource */}
                    <tbody>
                        {filteredResources.map(resource => {
                            const cells = rowCellsMap.get(resource.id) ?? [];
                            return (
                                <tr key={resource.id} data-resource-row={resource.id} className="border-b border-unbox-light/40 group">
                                    {/* Resource label — sticky (R71) */}
                                    <td className="sticky left-0 z-10 border-r border-unbox-light p-2 bg-white group-hover:bg-unbox-light/10 transition-colors shadow-[2px_0_4px_rgba(0,0,0,0.04)]">
                                        <div className="font-semibold text-unbox-dark text-[12px] leading-tight truncate">
                                            {resource.name}
                                        </div>
                                        <div className="text-xs text-ink-60 font-normal mt-0.5">
                                            {LOCATIONS.find(l => l.id === resource.locationId)?.name ?? ''}
                                        </div>
                                        {isPinnedRoom(resource) && (
                                            <div
                                                className="text-xs text-ink-60 font-normal mt-0.5"
                                                title="Кабинет закреплён за специалистами центра: бронь здесь можно ставить только на них"
                                            >
                                                закреплён
                                            </div>
                                        )}
                                    </td>

                                    {/* Time cells */}
                                    {cells.map(cell => {
                                        if (cell.type === 'booking') {
                                            const b = cell.booking;
                                            const isSelected = selectedBooking?.id === b.id;
                                            return (
                                                <td
                                                    key={cell.slot}
                                                    colSpan={cell.colspan}
                                                    className="p-0.5 border-r border-unbox-light/40"
                                                >
                                                    <button
                                                        draggable
                                                        onDragStart={(e) => { setDraggedBooking(b); e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', b.id); }}
                                                        onDragEnd={() => setDraggedBooking(null)}
                                                        onClick={() => setSelectedBooking(isSelected ? null : b)}
                                                        className={clsx(
                                                            'relative w-full h-[38px] rounded border px-1 py-0.5 text-left overflow-hidden transition-all cursor-grab active:cursor-grabbing',
                                                            getBookingStyle(b),
                                                            isSelected
                                                                ? 'ring-2 ring-unbox-green ring-offset-1 shadow-sm'
                                                                : 'hover:brightness-95 hover:shadow-sm'
                                                        )}
                                                        title={`${getUserName(b.userId)} · ${b.startTime} (${(b.duration || 60) / 60}ч) · ${formatGel(b.finalPrice)}${dueMap.get(b.id) ? ` · ${dueLabel(dueMap.get(b.id))}` : ''}${b.isReRentListed && b.status === 'confirmed' ? ' · на пересдаче' : ''} — перетащите, чтобы перенести`}
                                                    >
                                                        <div className="font-semibold truncate text-xs leading-tight flex items-center gap-0.5">
                                                            {/* Серия — значок «повтор» (было ⭐); пересданная — тот же значок. */}
                                                            {(b.recurringGroupId || b.status === 're-rented') && (
                                                                <Repeat size={12} className="shrink-0" aria-label={b.recurringGroupId ? 'Серия' : 'Пересдана'} />
                                                            )}
                                                            {b.isReRentListed && b.status === 'confirmed' && (
                                                                <ArrowLeftRight size={12} className="shrink-0" data-rerent-mark aria-label="На пересдаче" />
                                                            )}
                                                            <span className="truncate">{getUserName(b.userId)}</span>
                                                        </div>
                                                        {/* Метки оплаты (решение владельца 09.11, одинаково с телефоном) —
                                                            на КАЖДОЙ брони, в т.ч. прошедшей. Три знака (dueMarkKind): к оплате —
                                                            красный (!), у частично покрытой — «к оплате N из M» (взять только
                                                            разницу); оплачено — зелёная ✓: уже списана, долга нет; с баланса —
                                                            пунктирный кружок: ещё не списана, баланса хватает, спишется сама.
                                                            У брони «Ждёт подтверждения» метки нет. Списанная в долг — всегда «к оплате».
                                                            30-минутная (одна клетка) — значок в углу, подпись — в aria-label/title.
                                                            Сумма — только из dueMap. */}
                                                        {cell.colspan === 1 ? (
                                                            <CellDueMark info={dueMap.get(b.id)} status={b.status} corner />
                                                        ) : (() => {
                                                            const d = dueMap.get(b.id);
                                                            const kind = dueMarkKind(d, b.status);
                                                            const wide = (cell.colspan ?? 1) >= 3;
                                                            // Слова «к оплате» / «оплачено» влезают рядом со временем только
                                                            // от 2 часов (4 клетки). В 1,5 ч — «09:00 ✓»: слово обрезалось
                                                            // («оплачеі»), подпись целиком — в title/aria-label.
                                                            const roomy = (cell.colspan ?? 1) >= 4;
                                                            const markLabel = dueHint(d);
                                                            const partial = !!d && d.due > 0 && d.due < d.price;
                                                            return (
                                                                <div className="text-xs leading-tight truncate tabular-nums flex items-center gap-1">
                                                                    {wide && <span className="font-normal">{b.startTime}</span>}
                                                                    {kind === 'owes' && d ? (
                                                                        <span className="font-semibold inline-flex items-center gap-0.5" title={markLabel} aria-label={markLabel}>
                                                                            <AlertCircle size={12} strokeWidth={2.5} className="shrink-0" aria-hidden="true" />
                                                                            {roomy && !partial ? 'к оплате ' : ''}{formatGel(d.due)}{roomy && partial ? ` из ${formatGel(d.price)}` : ''}
                                                                        </span>
                                                                    ) : kind === 'paid' ? (
                                                                        <span className="font-semibold inline-flex items-center gap-0.5 text-[var(--status-ok-fg)]" title={markLabel} aria-label={markLabel}>
                                                                            <Check size={12} strokeWidth={3} className="shrink-0" aria-hidden="true" />
                                                                            {roomy ? 'оплачено' : wide ? null : formatGel(b.finalPrice)}
                                                                        </span>
                                                                    ) : kind === 'covered' ? (
                                                                        <span className="font-semibold inline-flex items-center gap-0.5 text-[var(--status-muted-fg)]" title={markLabel} aria-label={markLabel}>
                                                                            <CircleDashed size={12} strokeWidth={2.5} className="shrink-0" aria-hidden="true" />
                                                                            {roomy ? 'с баланса' : wide ? null : formatGel(b.finalPrice)}
                                                                        </span>
                                                                    ) : (
                                                                        <span className="font-normal" title={b.paymentMethod === 'subscription' ? 'абонемент' : undefined}>
                                                                            {b.paymentMethod === 'subscription' ? (wide ? 'абонемент' : 'абон.') : formatGel(b.finalPrice)}
                                                                        </span>
                                                                    )}
                                                                </div>
                                                            );
                                                        })()}
                                                    </button>
                                                </td>
                                            );
                                        }

                                        // Free slot
                                        const slotIdx = TIME_SLOTS.indexOf(cell.slot);
                                        const newSel = isNewSlotSelected(resource.id, cell.slot);
                                        // Chunk-aware lookup: same cabinet can hold
                                        // multiple periods; use the chunk that contains
                                        // THIS slot, not the first chunk in the resource.
                                        const newBlock = newSel ? getNewBlockAt(resource.id, slotIdx) : null;
                                        const isNewStart = newBlock ? newBlock.start === slotIdx : false;
                                        const isNewEnd = newBlock ? newBlock.end === slotIdx : false;
                                        const isNewSingle = newBlock ? newBlock.start === newBlock.end : false;

                                        const ResHandle = ({ type }: { type: 'start' | 'end' }) => (
                                            <div
                                                className={`absolute top-0 bottom-0 w-3 cursor-col-resize flex items-center justify-center z-20 hover:bg-white/20 transition-colors ${type === 'start' ? 'left-0 rounded-l-md' : 'right-0 rounded-r-md'}`}
                                                onPointerDown={(e) => { e.stopPropagation(); e.preventDefault(); handleNewDragDown(resource.id, cell.slot, type === 'start' ? 'resize-start' : 'resize-end'); }}
                                            >
                                                <div className="w-1 h-3 bg-white/70 rounded-full" />
                                            </div>
                                        );

                                        return (
                                            <td
                                                key={cell.slot}
                                                className="border-r border-unbox-light/40 p-0 h-[40px]"
                                            >
                                                <div
                                                    data-adm-resid={resource.id}
                                                    data-adm-time={cell.slot}
                                                    onPointerDown={(e) => {
                                                        if (cell.past) return;
                                                        if ((e.target as HTMLElement).tagName.toLowerCase() === 'button') return;
                                                        e.preventDefault();
                                                        handleNewDragDown(resource.id, cell.slot, 'new');
                                                    }}
                                                    onPointerEnter={() => handleNewDragEnter(resource.id, cell.slot)}
                                                    onDragOver={(e) => { if (draggedBooking && !cell.past) e.preventDefault(); }}
                                                    onDrop={(e) => { e.preventDefault(); if (!cell.past) handleDropMove(resource.id, cell.slot); }}
                                                    className={clsx(
                                                        "group/cell w-full h-full flex items-center justify-center text-xs relative select-none touch-none transition-colors",
                                                        draggedBooking && !cell.past && "ring-1 ring-inset ring-unbox-green/40 bg-unbox-green/5",
                                                        cell.past
                                                            ? "bg-gray-50/60"
                                                            : newSel
                                                                ? "bg-unbox-green text-white z-10 cursor-grab shadow-sm"
                                                                : isPeakTime(cell.slot)
                                                                    ? "bg-amber-50/60 hover:bg-amber-100/50 cursor-pointer"
                                                                    : "hover:bg-unbox-green/10 cursor-pointer",
                                                        newSel && !isNewSingle && !isNewStart && "border-l border-white/20",
                                                        isNewStart && newSel && "rounded-l-lg",
                                                        isNewEnd && newSel && "rounded-r-lg"
                                                    )}
                                                >
                                                    {newSel ? (
                                                        <>
                                                            <div className="flex items-center justify-between w-full h-full px-1 relative">
                                                                {isNewStart && !isNewSingle && <ResHandle type="start" />}
                                                                {isNewStart && (
                                                                    <div className="flex flex-col items-center justify-center w-full">
                                                                        <div className="font-bold text-white text-xs">{cell.slot}</div>
                                                                    </div>
                                                                )}
                                                                {isNewEnd && !isNewSingle && <ResHandle type="end" />}
                                                            </div>
                                                            {isNewEnd && (
                                                                <button
                                                                    onPointerDown={(e) => { e.stopPropagation(); e.preventDefault(); setNewSlotRange(resource.id, []); }}
                                                                    onClick={(e) => { e.stopPropagation(); e.preventDefault(); setNewSlotRange(resource.id, []); }}
                                                                    className="absolute top-0.5 right-0.5 bg-[var(--status-danger-solid)] text-white rounded-full w-4 h-4 flex items-center justify-center shadow-md hover:brightness-90 hover:scale-110 transition-all z-50"
                                                                    title="Снять выделение"
                                                                    aria-label="Снять выделение"
                                                                >
                                                                    <svg xmlns="http://www.w3.org/2000/svg" width="8" height="8" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round"><path d="M18 6L6 18M6 6l12 12" /></svg>
                                                                </button>
                                                            )}
                                                        </>
                                                    ) : (
                                                        !cell.past && <span className="text-ink-60 opacity-0 group-hover/cell:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100 transition-opacity" aria-hidden="true">{cell.slot}</span>
                                                    )}
                                                </div>
                                            </td>
                                        );
                                    })}

                                    {/* Sticky right column — только когда что-то выделено. */}
                                    {hasNewSelection && <td className="sticky right-0 bg-white border-l border-unbox-light/40 z-10 h-[40px] p-1 shadow-[-4px_0_8px_rgba(71,109,107,0.05)]">
                                        {getNewBlockForResource(resource.id) ? (
                                            <button
                                                onClick={handleContinueNewBooking}
                                                className="flex items-center gap-1 bg-unbox-green text-white text-xs font-semibold px-2 py-1.5 rounded-lg shadow-md hover:bg-unbox-dark active:scale-95 transition-all whitespace-nowrap animate-in fade-in zoom-in-90 duration-200 h-full"
                                            >
                                                <ArrowRight size={12} className="shrink-0" />
                                                <span>Продолжить</span>
                                            </button>
                                        ) : null}
                                    </td>}
                                </tr>
                            );
                        })}

                        {filteredResources.length === 0 && (
                            <tr>
                                <td
                                    colSpan={TIME_SLOTS.length + (hasNewSelection ? 2 : 1)}
                                    className="p-10 text-center text-ink-60"
                                >
                                    Нет ресурсов для отображения
                                </td>
                            </tr>
                        )}
                    </tbody>
                </table>
            </ChessboardScroller>

            {/* ── Legend ── */}
            <div className="flex flex-wrap gap-x-5 gap-y-2 text-xs font-medium text-ink pt-2 pb-1 px-2 bg-white/60 rounded-lg backdrop-blur-sm border border-unbox-light" data-chess-legend>
                {!moneyHidden && (<>
                {/* Деньги (В2; знаки — решение владельца 03.10) — первыми: это главный вопрос у стойки. */}
                <span className="ui-badge ui-badge--danger"><AlertCircle size={14} aria-hidden="true" />(!) к оплате 36 ₾ — взять с клиента</span>
                <span className="ui-badge ui-badge--danger whitespace-normal h-auto py-1" title="Часть брони уже покрыта балансом клиента (например, скидкой за прошлую неделю) — взять только разницу"><AlertCircle size={14} aria-hidden="true" />(!) к оплате 11 ₾ из 20 — взять только разницу</span>
                <span className="ui-badge ui-badge--ok whitespace-normal h-auto py-1" title="Деньги уже списаны с баланса, долга по брони нет. Списанная в долг — всегда «к оплате»"><Check size={14} strokeWidth={3} aria-hidden="true" />оплачено — деньги уже списаны, брать ничего не нужно</span>
                <span className="ui-badge ui-badge--muted whitespace-normal h-auto py-1" title="Ещё не списано: баланса клиента хватает (скидка за прошлую неделю, предоплата), спишется само за 24 ч до начала"><CircleDashed size={14} aria-hidden="true" />с баланса — ещё не списано, баланса хватает, брать ничего не нужно</span>
                </>)}
                <LegendItem color="bg-[var(--status-ok-bg)] border-[var(--status-ok-fg)]/40" label={statusLabel('booking', 'confirmed', 'staff')} />
                <LegendItem color="bg-[var(--status-danger-bg)] border-[var(--status-danger-fg)] border-dashed" label={statusLabel('booking', 'pending_approval', 'staff')} />
                <LegendItem color="bg-[var(--status-pending-bg)] border-[var(--status-pending-fg)] border-dashed" label="На пересдаче" />
                <LegendItem color="bg-[var(--status-muted-bg)] border-[var(--status-muted-fg)] border-dashed" label={statusLabel('booking', 're-rented', 'staff')} />
                <LegendItem color="bg-[var(--status-muted-bg)] border-[var(--status-muted-fg)]/30" label={statusLabel('booking', 'completed', 'staff')} />
                <LegendItem color="bg-gray-100 border-gray-300" label="Прошедшее время" />
                <span className="flex items-center gap-1.5"><Repeat size={14} aria-hidden="true" /> серия</span>
                <span className="flex items-center gap-1.5"><AlertCircle size={14} aria-hidden="true" /> в углу короткой брони — тот же значок: восклицательный знак, галочка или пунктирный кружок</span>
            </div>
            </div>
            {/* ── Панель брони — справа от сетки, сетку не закрывает (G7-12). ── */}
            {selectedBooking && (
                <aside
                    aria-label="Бронь"
                    data-booking-panel
                    className="w-80 shrink-0 sticky top-4 max-h-[calc(100vh-2rem)] overflow-y-auto bg-white rounded-2xl border border-unbox-light/60 animate-in fade-in duration-150"
                >
                    {/* Header */}
                    <div className="px-4 py-3 flex justify-between items-start border-b border-unbox-light">
                        <button
                            type="button"
                            data-open-client
                            onClick={() => openClient(selectedBooking.userId)}
                            title="Открыть карточку клиента"
                            className="overflow-hidden text-left rounded-lg -ml-1 px-1 hover:bg-unbox-light/60"
                        >
                            <div className="font-bold text-unbox-dark text-sm leading-tight underline decoration-unbox-green/50 underline-offset-2">
                                {getUserName(selectedBooking.userId)}
                            </div>
                            <div className="text-xs text-ink-60 truncate">
                                {selectedBooking.userId}
                            </div>
                            <div className="text-xs text-unbox-green font-medium inline-flex items-center gap-1 mt-0.5">
                                <UserRound size={12} aria-hidden="true" /> Карточка клиента →
                            </div>
                        </button>
                        <button
                            onClick={() => setSelectedBooking(null)}
                            aria-label="Закрыть"
                            className="p-1 hover:bg-unbox-light rounded-lg -mt-0.5 -mr-1 flex-shrink-0"
                        >
                            <X size={15} />
                        </button>
                    </div>

                    {/* Details */}
                    <div className="p-4 space-y-2.5 text-sm">
                        <InfoRow
                            label="Ресурс"
                            value={resources.find(r => r.id === selectedBooking.resourceId)?.name ?? (selectedBooking.resourceId ?? '')}
                        />
                        <InfoRow
                            label="Дата"
                            value={formatDateLabel(parseUTC(selectedBooking.date), { withYear: 'auto' })}
                        />
                        <InfoRow
                            label="Время"
                            value={`${selectedBooking.startTime} · ${(selectedBooking.duration ?? 0) / 60}ч`}
                        />
                        {/* Цена + Скидка — мобильный попап получает ту же
                            раскладку, что и десктоп выше: если применилась
                            скидка (или peak-наценка), правило и процент
                            видны рядом с ценой, чтобы админ не гадал
                            «почему N а не 20». */}
                        {selectedBooking.appliedRule && selectedBooking.appliedRule !== 'NONE'
                            && selectedBooking.appliedRule !== 'SUBSCRIPTION'
                            && (selectedBooking.discountPercent || selectedBooking.discountAmount) ? (
                            <>
                                <InfoRow
                                    label="Цена"
                                    value={`${formatGel(selectedBooking.finalPrice)}  (база ${formatGel(selectedBooking.basePrice ?? selectedBooking.finalPrice ?? 0)}${Math.max(0, selectedBooking.discountAmount ?? 0) > 0 ? ` − ${formatGel(Math.max(0, selectedBooking.discountAmount ?? 0), { fraction: 0 })}` : ''})`}
                                />
                                <InfoRow
                                    label="Скидка"
                                    value={`${discountRuleLabel(selectedBooking.appliedRule)}${(selectedBooking.discountPercent ?? 0) > 0 ? ` · −${selectedBooking.discountPercent}%` : ''}`}
                                />
                            </>
                        ) : (
                            <InfoRow
                                label="Цена"
                                value={
                                    selectedBooking.appliedRule === 'SUBSCRIPTION'
                                        ? `${formatGel(selectedBooking.finalPrice ?? 0)}  (по абонементу)`
                                        : formatGel(selectedBooking.finalPrice ?? 0)
                                }
                            />
                        )}
                        <InfoRow
                            label="Статус"
                            value={bookingStatusBadge(selectedBooking)}
                        />
                        {(selectedBooking.extras?.length ?? 0) > 0 && (
                            <InfoRow
                                label="Допы"
                                value={
                                    <span className="inline-flex flex-wrap justify-end gap-1" data-extras-row>
                                        {(selectedBooking.extras ?? []).map((x, i) => (
                                            <span key={`${x}-${i}`} className="inline-flex items-center gap-1 rounded-md bg-sunken px-1.5 py-0.5 text-xs">
                                                {EXTRAS.find(e => e.id === x)?.name ?? x}
                                                <button
                                                    type="button"
                                                    onClick={() => handleRemoveExtra(selectedBooking, x)}
                                                    aria-label={`Убрать ${EXTRAS.find(e => e.id === x)?.name ?? x}`}
                                                    title="Убрать доп"
                                                    className="min-w-6 min-h-6 inline-flex items-center justify-center rounded hover:bg-[var(--status-danger-bg)] text-[var(--status-danger-fg)]"
                                                >
                                                    <X size={12} aria-hidden="true" />
                                                </button>
                                            </span>
                                        ))}
                                    </span>
                                }
                            />
                        )}
                        {!moneyHidden && <BookingMoneyHints booking={selectedBooking} due={dueMap.get(selectedBooking.id)} />}
                        {/* Recurring series banner — shows "Постоянная бронь · осталось N
                            сессий" plus a [Продлить] button when this booking is part
                            of a series. Future-count comes from /recurring-groups. */}
                        {selectedBooking.recurringGroupId && <RecurringSeriesInfo groupId={selectedBooking.recurringGroupId} onExtended={() => fetchAllBookings()} />}
                    </div>

                    {/* Actions */}
                    {(selectedBooking.status === 'confirmed' || selectedBooking.status === 'completed') && (() => {
                        const rawTime = (typeof selectedBooking.startTime === 'string' && selectedBooking.startTime.includes(':'))
                            ? selectedBooking.startTime
                            : '00:00';
                        const [bh, bm] = rawTime.split(':').map(Number);
                        const bookEnd = new Date(selectedBooking.date);
                        bookEnd.setHours(bh || 0, (bm || 0) + (selectedBooking.duration || 60), 0, 0);
                        // 'completed' от бэка ИЛИ время уже прошло → завершившаяся.
                        const isPastB = selectedBooking.status === 'completed' || bookEnd < new Date();

                        return isPastB ? (
                            // Завершившаяся бронь. Для СЕГОДНЯШНЕЙ админ всё ещё может
                            // добить время по факту, дозаказать допы и поправить цену
                            // (в базе статус ещё confirmed — бэкенд эти правки принимает).
                            <div className="px-3 pb-3 space-y-1.5">
                                <div className="py-1.5 text-xs font-medium text-ink-60 text-center">
                                    Время брони уже прошло
                                </div>
                                {bookingIsToday(selectedBooking) && (
                                    <div className="grid grid-cols-3 gap-1.5">
                                        <button
                                            onClick={() => setExtendModalId(selectedBooking.id)}
                                            className="py-1.5 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink transition-colors"
                                        >
                                            Продлить
                                        </button>
                                        <button
                                            onClick={() => setExtrasModalId(selectedBooking.id)}
                                            className="py-1.5 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink transition-colors"
                                        >
                                            + Доп
                                        </button>
                                        <button
                                            onClick={() => handleEditPrice(selectedBooking)}
                                            className="py-1.5 text-xs font-medium rounded-lg bg-unbox-light hover:bg-unbox-light/70 text-unbox-dark transition-colors"
                                        >
                                            Цена
                                        </button>
                                    </div>
                                )}
                                {canToSubscription(selectedBooking) && (
                                    <button
                                        onClick={() => handleToSubscription(selectedBooking)}
                                        className="w-full py-1.5 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink transition-colors"
                                    >
                                        На абонемент
                                    </button>
                                )}
                            </div>
                        ) : (
                            // Restored full action menu (Excel #28).
                            // Layout: 2 wide buttons on top (Перенести, Продлить —
                            // primary "fix the time" actions admins use most), then a
                            // 3-button row for Цена / Пересдать / Удалить.
                            <div className="px-3 pb-3 space-y-1.5">
                                <div className="grid grid-cols-2 gap-1.5">
                                    <button
                                        onClick={() => handleMove(selectedBooking)}
                                        className="py-1.5 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink transition-colors"
                                    >
                                        Перенести
                                    </button>
                                    <button
                                        onClick={() => setExtendModalId(selectedBooking.id)}
                                        className="py-1.5 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink transition-colors"
                                    >
                                        Продлить
                                    </button>
                                </div>
                                {splitOptions(selectedBooking.duration || 0).length > 0 && (
                                    <button
                                        onClick={() => setSplitModalBooking(selectedBooking)}
                                        className="w-full py-1.5 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink transition-colors"
                                    >
                                        Разделить на сессии
                                    </button>
                                )}
                                {bookingTodayOrFuture(selectedBooking) && (
                                    <button
                                        onClick={() => setExtrasModalId(selectedBooking.id)}
                                        className="w-full py-1.5 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink transition-colors"
                                    >
                                        + Доп (кофе и т.п.)
                                    </button>
                                )}
                                {canToSubscription(selectedBooking) && (
                                    <button
                                        onClick={() => handleToSubscription(selectedBooking)}
                                        className="w-full py-1.5 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink transition-colors"
                                    >
                                        На абонемент
                                    </button>
                                )}
                                <div className="grid grid-cols-3 gap-1.5">
                                    <button
                                        onClick={() => handleEditPrice(selectedBooking)}
                                        className="py-1.5 text-xs font-medium rounded-lg bg-unbox-light hover:bg-unbox-light/70 text-unbox-dark transition-colors"
                                    >
                                        Цена
                                    </button>
                                    {selectedBooking.paymentMethod !== 'subscription' && selectedBooking.paymentMethod !== 'bonus' && (selectedBooking.duration ?? 60) >= 60
                                        && selectedBooking.appliedRule !== 'BONUS_HOUR' && selectedBooking.appliedRule !== 'BONUS_HOUR_PART' && (
                                        <button
                                            onClick={() => handleBonusHour(selectedBooking)}
                                            className="py-1.5 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink transition-colors inline-flex items-center justify-center gap-1"
                                        >
                                            <Gift size={14} aria-hidden="true" /> Час в подарок
                                        </button>
                                    )}
                                    {(selectedBooking.isReRentListed || hoursUntilBookingStart(selectedBooking) < 24) && (
                                    <button
                                        onClick={() => handleToggleReRent(selectedBooking)}
                                        className="py-1.5 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink transition-colors"
                                        title={selectedBooking.isReRentListed ? 'Снять с пересдачи' : 'Пересдать: до начала меньше суток, клиенту вернём 50 %, если время займут'}
                                    >
                                        {selectedBooking.isReRentListed ? 'Снять' : 'Пересдать'}
                                    </button>
                                    )}
                                    <button
                                        onClick={() => handleCancel(selectedBooking.id)}
                                        className="py-1.5 text-xs font-medium rounded-lg bg-[var(--status-danger-bg)] hover:brightness-95 text-[var(--status-danger-fg)] transition-colors"
                                    >
                                        Удалить
                                    </button>
                                </div>
                                <button
                                    onClick={() => { const b = selectedBooking; setSelectedBooking(null); openWaitlistFor(b); }}
                                    className="w-full py-1.5 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink flex items-center justify-center gap-1.5 transition-colors"
                                >
                                    <Bell size={14} aria-hidden="true" /> Следить за слотом
                                </button>
                            </div>
                        );
                    })()}
                </aside>
            )}
            </div>

            {/* ── Admin Quick Booking Modal ──
                Uses the same queue logic as the mobile branch so multi-
                period selections (e.g. cab 5 at 10:00–11:00 AND 13:00–14:00)
                walk the modal through every chunk. Earlier desktop just
                wiped state on first onBooked, so admins reported "только
                первый слот сохранился, остальные пропали". */}
            {adminBookSlot && (
                <AdminQuickBookingModal
                    slot={adminBookSlot}
                    users={users}
                    onClose={() => {
                        // Cancelling mid-queue drops the remaining chunks but
                        // keeps the selection visible in the chips so the
                        // admin can retry without re-clicking the cells.
                        setAdminBookSlot(null);
                        setPendingChunks([]);
                    }}
                    onBooked={advanceBookingQueue}
                />
            )}

            <ExtendBookingModal
                bookingId={extendModalId}
                onClose={() => setExtendModalId(null)}
                onDone={() => { fetchAllBookings(); setSelectedBooking(null); }}
            />
            <SplitBookingModal
                bookingId={splitModalBooking?.id ?? null}
                minutes={splitModalBooking?.duration ?? 0}
                startTime={splitModalBooking?.startTime ?? splitModalBooking?.start_time}
                onClose={() => setSplitModalBooking(null)}
                onDone={() => { fetchAllBookings(); setSelectedBooking(null); }}
            />
            <AddExtrasModal
                bookingId={extrasModalId}
                onClose={() => setExtrasModalId(null)}
                onDone={() => { fetchAllBookings(); setSelectedBooking(null); }}
            />
            <MoveBookingModal
                booking={moveModalBooking}
                onClose={() => setMoveModalBooking(null)}
                onSubmit={(d, t, r) => moveModalBooking ? doMove(moveModalBooking, d, t, r) : undefined}
            />
            <ShortenBookingModal
                booking={shortenModalBooking}
                onClose={() => setShortenModalBooking(null)}
                onSubmit={(m, sd) => shortenModalBooking ? doShorten(shortenModalBooking, m, sd) : undefined}
            />
            {trimModalBooking && (
                <TrimBookingModal
                    booking={{
                        id: trimModalBooking.id,
                        startTime: trimModalBooking.startTime!,
                        duration: trimModalBooking.duration || 60,
                        date: trimModalBooking.date as any,
                        recurringGroupId: trimModalBooking.recurringGroupId,
                    }}
                    onClose={() => setTrimModalBooking(null)}
                    onDone={async () => { await fetchAllBookings(); setSelectedBooking(null); }}
                />
            )}
            {cancelAndPriceModals}

            {seriesMoveTarget && (
                <RescheduleScopeChoiceModal
                    bookingId={seriesMoveTarget.booking.id}
                    newDate={seriesMoveTarget.newDate}
                    newStartTime={seriesMoveTarget.newStartTime}
                    newResourceId={seriesMoveTarget.newResourceId}
                    onClose={() => setSeriesMoveTarget(null)}
                    onCompleted={async () => {
                        setSeriesMoveTarget(null);
                        await fetchAllBookings();
                    }}
                />
            )}

            {/* Slot-watch — opened from "Следить за слотом" in either popup. */}
            <WaitlistSubscribeModal
                isOpen={!!waitlistTarget}
                onClose={() => setWaitlistTarget(null)}
                resourceId={waitlistTarget?.resourceId ?? ''}
                resourceName={waitlistTarget?.resourceName ?? ''}
                locationName={waitlistTarget?.locationName}
                date={waitlistTarget?.date ?? new Date()}
                startTime={waitlistTarget?.startTime ?? ''}
                endTime={waitlistTarget?.endTime ?? ''}
                extraNote="Уведомим, как только в этом центре освободится любой кабинет в это же время."
            />
        </div>
    );
}

// ─── Small helpers ────────────────────────────────────────────────────────────

/** Метка оплаты в клетке шахматки (решение владельца 09.11, как DueBadge на телефоне).
 *  corner — значок в углу 30-минутной брони (одна клетка): подпись целиком — в
 *  aria-label и title. Три знака (dueMarkKind): к оплате — красный (у частично
 *  покрытой «к оплате N ₾ из M»); оплачено — зелёная ✓ (уже списана, долга нет);
 *  с баланса — пунктирный кружок (ещё не списана, баланса хватает). Записи нет
 *  или бронь «Ждёт подтверждения» — ничего. */
function CellDueMark({ info, status, corner = false }: { info: DueInfo | undefined; status?: string; corner?: boolean }) {
    const kind = dueMarkKind(info, status);
    if (!info || !kind) return null;
    const label = dueHint(info);
    const icon = kind === 'owes'
        ? <AlertCircle size={12} strokeWidth={2.5} aria-hidden="true" />
        : kind === 'covered'
            ? <CircleDashed size={12} strokeWidth={2.5} aria-hidden="true" />
            : <Check size={12} strokeWidth={3} aria-hidden="true" />;
    if (corner) {
        return (
            <span
                role="img"
                aria-label={label}
                title={label}
                className={clsx(
                    'absolute top-0 right-0 w-4 h-4 flex items-center justify-center rounded-bl',
                    kind === 'owes' && 'bg-[var(--status-danger-fg)] text-[var(--status-danger-bg)]',
                    kind === 'paid' && 'bg-[var(--status-ok-bg)] text-[var(--status-ok-fg)]',
                    kind === 'covered' && 'bg-[var(--status-muted-bg)] text-[var(--status-muted-fg)]',
                )}
            >
                {icon}
            </span>
        );
    }
    return (
        <span
            className={clsx('ui-badge shrink-0', kind === 'owes' ? 'ui-badge--danger' : kind === 'covered' ? 'ui-badge--muted' : 'ui-badge--ok')}
            title={label}
            aria-label={label}
        >
            {icon}
            <span className="num">{kind === 'owes' ? formatGel(info.due) : kind === 'covered' ? 'с баланса' : 'оплачено'}</span>
        </span>
    );
}
function LegendItem({ color, label }: { color: string; label: React.ReactNode }) {
    return (
        <div className="flex items-center gap-2">
            <span className={clsx('w-4 h-4 rounded border-2 inline-block flex-shrink-0', color)} />
            <span>{label}</span>
        </div>
    );
}

function InfoRow({ label, value }: { label: string; value: React.ReactNode }) {
    return (
        <div className="flex justify-between gap-3">
            <span className="text-ink-60 shrink-0">{label}</span>
            <span className="font-medium text-unbox-dark text-right">{value}</span>
        </div>
    );
}

/** Series detail block shown inside the booking-detail popup when the
 *  booking has a recurring_group_id. Pulls /recurring-groups, finds
 *  this group, displays "Постоянная бронь · осталось N сессий" with a
 *  [Продлить серию] button. Click prompts how many extra occurrences
 *  to add, then POSTs /bookings/recurring/{group_id}/extend. */
function RecurringSeriesInfo({ groupId, onExtended }: { groupId: string; onExtended: () => void }) {
    const [groupInfo, setGroupInfo] = useState<{ futureCount: number; totalCount: number; pattern: string } | null>(null);
    const [extending, setExtending] = useState(false);
    // Сколько повторений добавить — поле прямо в карточке вместо prompt():
    // там Enter со значением по умолчанию сразу создавал 8 броней (аудит 29.09).
    const [extendOpen, setExtendOpen] = useState(false);
    const [extendCount, setExtendCount] = useState('8');

    useEffect(() => {
        let cancelled = false;
        bookingsApi.getRecurringGroups()
            .then(groups => {
                if (cancelled) return;
                const g = groups.find(x => x.recurringGroupId === groupId);
                if (g) setGroupInfo({ futureCount: g.futureCount, totalCount: g.totalCount, pattern: g.pattern });
            })
            .catch(() => { if (!cancelled) setGroupInfo(null); });
        return () => { cancelled = true; };
    }, [groupId]);

    const handleExtend = async () => {
        const n = parseInt(extendCount, 10);
        if (!n || n < 1 || n > 52) {
            toast.error('Введите число от 1 до 52');
            return;
        }
        setExtending(true);
        try {
            const res = await bookingsApi.extendRecurringSeries(groupId, n);
            toast.success(`Серия продлена на ${ruCountWord(res.created, ['бронь', 'брони', 'броней'])}`);
            setExtendOpen(false);
            onExtended();
        } catch (e: any) {
            const detail = e?.response?.data?.detail;
            if (typeof detail === 'object' && detail?.conflicts) {
                toast.error(`Конфликт: заняты ${detail.conflicts.map((c: any) => c.date).join(', ')}`, { duration: 8000 });
            } else {
                toast.error(typeof detail === 'string' ? detail : 'Не удалось продлить серию');
            }
        } finally {
            setExtending(false);
        }
    };

    if (!groupInfo) return null;
    const patternLabel = groupInfo.pattern === 'weekly' ? 'еженедельно'
        : groupInfo.pattern === 'biweekly' ? 'раз в 2 нед.'
        : 'раз в 4 нед.';

    return (
        <div className="mt-2 pt-2 border-t border-unbox-light/50">
            <div className="flex items-center gap-1.5 mb-1.5">
                <Repeat size={14} className="text-ink-60" aria-hidden="true" />
                <span className="text-xs font-semibold text-unbox-dark">Постоянная бронь</span>
                <span className="text-xs text-ink-60">· {patternLabel}</span>
            </div>
            <div className="text-xs text-ink-60 mb-2">
                Осталось <span className="font-semibold text-unbox-dark">{groupInfo.futureCount}</span> из {ruCountWord(groupInfo.totalCount, ['сессии', 'сессий', 'сессий'])}
            </div>
            {groupInfo.futureCount <= 3 && !extendOpen && (
                <button
                    onClick={() => setExtendOpen(true)}
                    className="w-full py-1.5 text-xs font-medium rounded-lg bg-sunken hover:bg-ink-05 text-ink transition-colors"
                >
                    Продлить серию
                </button>
            )}
            {extendOpen && (
                <div className="rounded-lg border border-ink-10 bg-sunken p-2 space-y-2">
                    <label className="flex items-center gap-2 text-xs text-unbox-dark">
                        Добавить
                        <input
                            type="number"
                            min={1}
                            max={52}
                            value={extendCount}
                            onChange={e => setExtendCount(e.target.value)}
                            onKeyDown={e => { if (e.key === 'Enter') e.preventDefault(); }}
                            aria-label="Сколько броней добавить"
                            className="w-14 px-1.5 py-1 rounded border border-ink-20 bg-white text-center tabular-nums"
                        />
                        {ruPlural(parseInt(extendCount, 10) || 0, ['бронь', 'брони', 'броней'])} в серию
                    </label>
                    <div className="flex gap-2">
                        <button
                            onClick={() => setExtendOpen(false)}
                            disabled={extending}
                            className="flex-1 py-1.5 text-xs font-medium rounded-lg bg-white border border-ink-20 text-unbox-dark disabled:opacity-60"
                        >
                            Не продлевать
                        </button>
                        <button
                            onClick={handleExtend}
                            disabled={extending}
                            className="flex-1 py-1.5 text-xs font-medium rounded-lg bg-accent hover:bg-accent-hover text-on-accent disabled:opacity-60"
                        >
                            {extending ? 'Добавляем…' : 'Добавить'}
                        </button>
                    </div>
                </div>
            )}
        </div>
    );
}

// ── Admin Quick Booking Modal ───────────────────────────────────────────────
function AdminQuickBookingModal({
    slot,
    users,
    onClose,
    onBooked,
}: {
    slot: { resId: string; time: string; date: Date; duration?: number };
    users: Array<{ id: string; email: string; name: string }>;
    onClose: () => void;
    onBooked: () => void;
}) {
    const resource = RESOURCES.find(r => r.id === slot.resId);
    const [duration, setDuration] = useState(slot.duration ?? 60);
    const [saving, setSaving] = useState(false);
    const [searchQuery, setSearchQuery] = useState('');
    const [selectedUser, setSelectedUser] = useState<{ id: string; email: string; name: string } | null>(null);
    const [recurringPattern, setRecurringPattern] = useState<'' | 'weekly' | 'biweekly' | 'monthly'>('');
    const [recurringOccurrences, setRecurringOccurrences] = useState(12);
    // 2026-06-06 owner: формат и допы раньше были захардкожены
    // (`format = formats[0]`, `extras` не передавались). Теперь
    // выбор формата показывается если кабинет поддерживает >1
    // (кабинеты 7/8 — individual/group/intervision). Допы — из
    // availableExtrasForResource(resource) (кушетка, песочница,
    // проектор, кофе, флипчарт, столик — каждый для своих кабинетов).
    const [bookingFormat, setBookingFormat] = useState<string>(resource?.formats?.[0] || 'individual');
    const [extras, setExtras] = useState<string[]>([]);
    const availableExtras = availableExtrasForResource(resource);
    const [conflictState, setConflictState] = useState<null | {
        conflicts: ConflictItem[];
        resourceId: string;
        time: string;
        duration: number;
    }>(null);
    const allBookings = useUserStore(s => s.bookings);
    // Egor's request: let admins specify recurring as either "N occurrences"
    // or "until a specific date". The first is the default, the second is
    // a toggle. When in "until" mode we compute occurrences from firstDate
    // → untilDate based on the pattern interval.
    const [recurringMode, setRecurringMode] = useState<'count' | 'until'>('count');
    const [recurringUntil, setRecurringUntil] = useState<string>(
        format(addMinutes(slot.date, 90 * 24 * 60), 'yyyy-MM-dd'),
    );
    const dateStr = format(slot.date, 'yyyy-MM-dd');
    // Абонемент клиента на паузе (владелец 03.10): если бронь пойдёт его
    // часами, сервер снимет паузу. Предупреждаем админа, когда часов,
    // формата и срока хватает (бонусы тут не видны — поэтому «если»).
    const pauseHint = useMemo(() => {
        const sub = (selectedUser as { subscription?: Subscription } | null)?.subscription;
        if (!sub?.isFrozen) return null;
        const h = subscriptionHours(sub, {
            format: bookingFormat as Format, bookingDate: slot.date, bookings: [],
            resourceKind: resourceKind(slot.resId), liftPause: true,
        });
        return h.ok && h.remaining >= duration / 60 - 0.01
            ? 'Абонемент клиента на паузе — если бронь пойдёт часами абонемента, пауза снимется, неиспользованные дни паузы сохранятся.'
            : null;
    }, [selectedUser, bookingFormat, slot.date, slot.resId, duration]);

    /** Compute the actual occurrence count to send to the backend. In
     *  "count" mode it's just the input value; in "until" mode we walk
     *  the interval (7/14/30 days) from firstDate until the chosen
     *  end date and count how many occurrences fit. Inclusive on both
     *  ends so "до 31 августа" includes 31 августа if it lands on the
     *  weekday. Capped at the same max as the "count" input (52 weekly
     *  / 24 monthly) so a fat-fingered "until 2099" can't bring down
     *  the world. */
    const effectiveOccurrences = (() => {
        if (!recurringPattern) return recurringOccurrences;
        if (recurringMode === 'count') return recurringOccurrences;
        const start = slot.date;
        const end = recurringUntil ? new Date(recurringUntil + 'T23:59:59') : start;
        if (end < start) return 1;
        const stepDays = recurringPattern === 'weekly' ? 7
            : recurringPattern === 'biweekly' ? 14
            : 30;
        const diffDays = Math.floor((end.getTime() - start.getTime()) / (1000 * 60 * 60 * 24));
        const max = recurringPattern === 'monthly' ? 24 : 52;
        return Math.max(1, Math.min(max, Math.floor(diffDays / stepDays) + 1));
    })();

    const endTime = (() => {
        if (!slot?.time || typeof slot.time !== 'string' || !slot.time.includes(':')) return '';
        const [h, m] = slot.time.split(':').map(Number);
        const end = addMinutes(setMinutes(setHours(slot.date, h || 0), m || 0), duration);
        return format(end, 'HH:mm');
    })();

    const filteredUsers = searchQuery.length >= 1
        ? users.filter(u =>
            u.name?.toLowerCase().includes(searchQuery.toLowerCase()) ||
            u.email?.toLowerCase().includes(searchQuery.toLowerCase())
        ).slice(0, 8)
        : [];

    const handleBook = async (overrideResourceId?: string) => {
        if (!selectedUser) {
            toast.error('Выберите пользователя');
            return;
        }
        setSaving(true);
        const bookResId = overrideResourceId || slot.resId;
        const bookResource = RESOURCES.find(r => r.id === bookResId) || resource;
        try {
            // Если админ выбрал альтернативный кабинет (overrideResourceId)
            // — fallback на первый разрешённый формат этого кабинета,
            // чтобы не уронить запрос если original format не поддерживается
            // (например админ кликнул в группового кабинете 7, выбрал
            // 'group', а конфликт-диалог предложил кабинет 1 где только
            // 'individual').
            const effectiveFormat = (bookResource?.formats?.includes(bookingFormat as Format)
                ? bookingFormat
                : (bookResource?.formats?.[0] || 'individual')) as Format;
            // Допы — фильтр по тем что доступны в выбранном bookResource
            // (для override-кабинета может быть меньше или больше).
            const allowed = new Set(availableExtrasForResource(bookResource).map(e => e.id));
            const effectiveExtras = extras.filter(eid => allowed.has(eid));

            if (recurringPattern) {
                const result = await bookingsApi.createRecurringBooking({
                    resourceId: bookResId,
                    locationId: bookResource?.locationId || 'unbox_99',
                    startTime: slot.time,
                    duration,
                    format: effectiveFormat,
                    paymentMethod: 'balance',
                    firstDate: dateStr,
                    occurrences: effectiveOccurrences,
                    pattern: recurringPattern,
                    targetUserId: selectedUser.email,
                    extras: effectiveExtras.length ? effectiveExtras : undefined,
                } as any);
                const patternLabel = recurringPattern === 'weekly' ? 'еженедельно' : recurringPattern === 'biweekly' ? 'раз в 2 нед.' : 'раз в 4 нед.';
                toast.success(`Создано ${ruCountWord(result.created, ['бронь', 'брони', 'броней'])} (${patternLabel}) на ${formatGel(result.totalCost)}`);
            } else {
                await bookingsApi.createBooking({
                    resourceId: bookResId,
                    date: dateStr,
                    startTime: slot.time,
                    duration,
                    format: effectiveFormat,
                    extras: effectiveExtras,
                    locationId: bookResource?.locationId,
                    targetUserId: selectedUser.email,
                } as any);
                toast.success(`Бронирование создано для ${selectedUser.name}`);
            }
            onBooked();
        } catch (e: any) {
            const detail = e?.response?.data?.detail;
            const message = typeof detail === 'string'
                ? detail
                : (detail?.message || e.message || 'Ошибка бронирования');
            const hasStructuredConflicts = typeof detail === 'object' && Array.isArray(detail?.conflicts);
            const isConflict = hasStructuredConflicts
                || message.includes('Time slot is already booked')
                || message.includes('уже занято')
                || message.includes('Conflict');

            if (isConflict) {
                const conflicts: ConflictItem[] = hasStructuredConflicts
                    ? detail.conflicts.map((c: any) => ({
                        date: String(c.date || dateStr).slice(0, 10),
                        reason: c.reason || c.message || `${c.date}${c.start_time ? ' ' + c.start_time : ''} занято`,
                    }))
                    : [{ date: dateStr, reason: message }];
                setConflictState({
                    conflicts,
                    resourceId: slot.resId,
                    time: slot.time,
                    duration,
                });
            } else if (Array.isArray(detail)) {
                toast.error(detail.map((d: any) => d.msg).join(', '));
            } else {
                toast.error(message);
            }
        } finally {
            setSaving(false);
        }
    };

    return (
        <div className="fixed inset-0 z-50 flex items-end sm:items-center justify-center bg-black/40 backdrop-blur-sm p-4" onClick={onClose}>
            <div
                className="bg-white rounded-2xl shadow-2xl w-full max-w-md p-5 space-y-4 animate-in slide-in-from-bottom-4 duration-200"
                onClick={e => e.stopPropagation()}
            >
                <div className="flex items-start justify-between">
                    <div>
                        <h3 className="font-bold text-lg flex items-center gap-2">
                            <Plus size={18} className="text-unbox-green" />
                            Новое бронирование
                        </h3>
                        <p className="text-sm text-ink-60 mt-0.5">от имени пользователя</p>
                    </div>
                    <button onClick={onClose} aria-label="Закрыть" className="p-1 hover:bg-unbox-light rounded-lg">
                        <X className="w-5 h-5 text-ink-60" />
                    </button>
                </div>

                {/* User search */}
                <div>
                    <label className="text-xs font-medium text-ink-60 mb-1.5 block">Пользователь</label>
                    {selectedUser ? (
                        <div className="flex items-center justify-between bg-unbox-light/50 rounded-xl px-3 py-2.5">
                            <div>
                                <div className="font-medium text-sm">{selectedUser.name}</div>
                                <div className="text-xs text-ink-60">{selectedUser.email}</div>
                            </div>
                            <button
                                onClick={() => { setSelectedUser(null); setSearchQuery(''); }}
                                aria-label="Выбрать другого клиента"
                                className="p-1 hover:bg-white rounded-lg"
                            >
                                <X size={14} className="text-ink-60" />
                            </button>
                        </div>
                    ) : (
                        <div className="relative">
                            <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-60" />
                            <input
                                type="text"
                                value={searchQuery}
                                onChange={e => setSearchQuery(e.target.value)}
                                placeholder="Поиск по имени или email..."
                                className="w-full pl-9 pr-4 py-2.5 rounded-xl border border-unbox-light text-sm focus:outline-none focus:ring-2 focus:ring-unbox-green"
                                autoFocus
                            />
                            {filteredUsers.length > 0 && (
                                <div className="absolute top-full left-0 right-0 mt-1 bg-white rounded-xl border border-unbox-light shadow-lg max-h-48 overflow-y-auto z-10">
                                    {filteredUsers.map(u => (
                                        <button
                                            key={u.id}
                                            onClick={() => { setSelectedUser(u); setSearchQuery(''); }}
                                            className="w-full text-left px-3 py-2 hover:bg-unbox-light/30 transition-colors text-sm border-b border-unbox-light/30 last:border-0"
                                        >
                                            <div className="font-medium">{u.name}</div>
                                            <div className="text-xs text-ink-60">{u.email}</div>
                                        </button>
                                    ))}
                                </div>
                            )}
                        </div>
                    )}
                </div>

                {pauseHint && (
                    <p role="status" className="text-xs text-[var(--status-info-fg)] m-0">{pauseHint}</p>
                )}

                <div className="bg-unbox-light/50 rounded-xl p-3 space-y-1.5 text-sm">
                    <div className="flex justify-between">
                        <span className="text-ink-60">Кабинет</span>
                        <span className="font-medium">{resource?.name || slot.resId}</span>
                    </div>
                    <div className="flex justify-between">
                        <span className="text-ink-60">Дата</span>
                        <span className="font-medium">{formatDateLabel(slot.date, { withYear: 'auto' })}</span>
                    </div>
                    <div className="flex justify-between">
                        <span className="text-ink-60">Время</span>
                        <span className="font-medium">{slot.time} — {endTime}</span>
                    </div>
                </div>

                <div>
                    <label className="text-xs font-medium text-ink-60 mb-1.5 block">Длительность</label>
                    <div className="flex gap-2">
                        {[60, 90, 120, 180].map(d => (
                            <button
                                key={d}
                                onClick={() => setDuration(d)}
                                className={`flex-1 py-2 rounded-xl text-sm font-medium border transition-colors ${
                                    duration === d
                                        ? 'bg-unbox-green text-white border-unbox-green'
                                        : 'bg-white border-unbox-light text-ink-60 hover:border-unbox-green/50'
                                }`}
                            >
                                {d >= 120 ? `${d / 60}ч` : `${d}м`}
                            </button>
                        ))}
                    </div>
                </div>

                {/* Формат — показываем только если кабинет поддерживает >1.
                    Для индивидуальных (UNBOX 99 — кабинеты 1 и 2) этот
                    блок скрыт, чтобы не загромождать форму. */}
                {(resource?.formats?.length ?? 0) > 1 && (
                    <div>
                        <label className="text-xs font-medium text-ink-60 mb-1.5 block">Формат</label>
                        <div className="grid grid-cols-3 gap-1.5">
                            {(resource?.formats || []).map(f => {
                                const labels: Record<string, string> = {
                                    individual: 'Индивид.',
                                    group: 'Группа',
                                    intervision: 'Интервиз.',
                                };
                                return (
                                    <button
                                        key={f}
                                        type="button"
                                        onClick={() => setBookingFormat(f)}
                                        className={`py-2 rounded-xl text-xs font-medium border transition-colors ${
                                            bookingFormat === f
                                                ? 'bg-unbox-green text-white border-unbox-green'
                                                : 'bg-white border-unbox-light text-ink-60 hover:border-unbox-green/50'
                                        }`}
                                    >
                                        {labels[f] || f}
                                    </button>
                                );
                            })}
                        </div>
                    </div>
                )}

                {/* Допы — фильтрованы по доступным для этого кабинета.
                    Бесплатные (flipchart_free, table_free) идут без цены.
                    Платные показывают `+N₾` рядом. Пустой массив — кабинет
                    не предлагает никаких допов, блок скрывается. */}
                {availableExtras.length > 0 && (
                    <div>
                        <label className="text-xs font-medium text-ink-60 mb-1.5 block">Допы</label>
                        <div className="flex flex-wrap gap-1.5">
                            {availableExtras.map(extra => {
                                const checked = extras.includes(extra.id);
                                return (
                                    <button
                                        key={extra.id}
                                        type="button"
                                        onClick={() => setExtras(prev =>
                                            checked
                                                ? prev.filter(x => x !== extra.id)
                                                : [...prev, extra.id]
                                        )}
                                        className={`px-3 py-1.5 rounded-xl text-xs font-medium border transition-colors ${
                                            checked
                                                ? 'bg-unbox-green text-white border-unbox-green'
                                                : 'bg-white border-unbox-light text-ink-60 hover:border-unbox-green/50'
                                        }`}
                                    >
                                        {extra.name}
                                        {extra.price > 0 && <span className="ml-1">+{formatGel(extra.price)}</span>}
                                    </button>
                                );
                            })}
                        </div>
                    </div>
                )}

                {/* Recurring pattern */}
                <div className="space-y-2">
                    <label className="text-xs font-medium text-ink-60 mb-1.5 block">Повторение</label>
                    <div className="grid grid-cols-4 gap-1.5">
                        {([
                            { id: '', label: 'Разово' },
                            { id: 'weekly', label: 'Еженед.' },
                            { id: 'biweekly', label: '2 нед.' },
                            { id: 'monthly', label: '4 нед.' },
                        ] as const).map(p => (
                            <button
                                key={p.id}
                                type="button"
                                onClick={() => setRecurringPattern(p.id)}
                                className={`py-1.5 rounded-xl text-xs font-medium border transition-colors text-center ${
                                    recurringPattern === p.id
                                        ? 'bg-unbox-green text-white border-unbox-green'
                                        : 'bg-white border-unbox-light text-ink-60 hover:border-unbox-green/50'
                                }`}
                            >
                                {p.label}
                            </button>
                        ))}
                    </div>
                    {recurringPattern && (
                        <div className="space-y-2 pt-1">
                            {/* Mode toggle: by count vs until date. Both
                                eventually compute occurrences for the
                                backend; "until" walks step intervals from
                                firstDate to the picked date. */}
                            <div className="flex gap-1.5">
                                {([
                                    { id: 'count' as const, label: 'По числу' },
                                    { id: 'until' as const, label: 'До даты' },
                                ]).map(m => (
                                    <button
                                        key={m.id}
                                        type="button"
                                        onClick={() => setRecurringMode(m.id)}
                                        className={`flex-1 py-1 rounded-lg text-xs font-medium border transition-colors ${
                                            recurringMode === m.id
                                                ? 'bg-unbox-dark text-white border-unbox-dark'
                                                : 'bg-white border-unbox-light text-ink-60 hover:border-unbox-dark/50'
                                        }`}
                                    >
                                        {m.label}
                                    </button>
                                ))}
                            </div>
                            {recurringMode === 'count' ? (
                                <div className="flex items-center gap-2">
                                    <input
                                        type="number"
                                        value={recurringOccurrences}
                                        onChange={e => {
                                            const max = recurringPattern === 'monthly' ? 24 : 52;
                                            setRecurringOccurrences(Math.max(2, Math.min(max, Number(e.target.value))));
                                        }}
                                        min={2}
                                        max={recurringPattern === 'monthly' ? 24 : 52}
                                        className="w-16 px-2 py-1.5 rounded-lg border border-unbox-light text-sm text-center focus:outline-none focus:ring-2 focus:ring-unbox-green"
                                    />
                                    <span className="text-xs text-ink-60">
                                        повторений · {recurringPattern === 'monthly'
                                            ? `≈ ${Math.round(recurringOccurrences * 4 / 4.3)} мес.`
                                            : recurringPattern === 'biweekly'
                                                ? `≈ ${Math.round(recurringOccurrences / 2)} мес.`
                                                : `≈ ${Math.round(recurringOccurrences / 4.3)} мес.`}
                                    </span>
                                </div>
                            ) : (
                                <div className="flex items-center gap-2">
                                    <input
                                        type="date"
                                        value={recurringUntil}
                                        min={dateStr}
                                        onChange={e => setRecurringUntil(e.target.value)}
                                        className="px-2 py-1.5 rounded-lg border border-unbox-light text-sm focus:outline-none focus:ring-2 focus:ring-unbox-green"
                                    />
                                    <span className="text-xs text-ink-60">
                                        ≈ {ruCountWord(effectiveOccurrences, ['бронь', 'брони', 'броней'])}
                                    </span>
                                </div>
                            )}
                        </div>
                    )}
                </div>

                <button
                    onClick={() => handleBook()}
                    disabled={saving || !selectedUser}
                    className="w-full py-3 bg-unbox-green text-white font-medium rounded-xl hover:bg-unbox-dark disabled:opacity-60 transition-colors flex items-center justify-center gap-2 cursor-pointer"
                >
                    {saving ? <Loader2 className="w-4 h-4 animate-spin" /> : <Check className="w-4 h-4" />}
                    {recurringPattern ? `Создать серию · ${ruCountWord(effectiveOccurrences, ['бронь', 'брони', 'броней'])}` : 'Забронировать'}
                </button>
            </div>

            {conflictState && (
                <BookingConflictDialog
                    conflicts={conflictState.conflicts}
                    resourceId={conflictState.resourceId}
                    time={conflictState.time}
                    duration={conflictState.duration}
                    ownBookings={allBookings}
                    onClose={() => setConflictState(null)}
                    onOpenBooking={() => {
                        // Admin context: the dialog reaches this branch only if
                        // the conflict reason mentions "у вас уже есть", which
                        // shouldn't normally trigger when booking for a third
                        // party. Just close — the admin can pick the user from
                        // the bookings list manually if they want.
                        setConflictState(null);
                    }}
                    onPickCabinet={(altResourceId) => {
                        setConflictState(null);
                        handleBook(altResourceId);
                    }}
                />
            )}
        </div>
    );
}
