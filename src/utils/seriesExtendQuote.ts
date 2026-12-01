import { addDays, format as fmtDate } from 'date-fns';
import type { BookingHistoryItem } from '../store/types';

/**
 * Примерка «Продлить серию» на компьютере (владелец 01.12.2026: перенести с
 * телефона цену до подтверждения). Зеркало сервера extend_recurring_series:
 *  • точка отсчёта и шаг — по ВСЕМ броням серии, включая отменённые и
 *    прошедшие (после пропуска хвоста серии продление считается от последней
 *    даты серии, а не от последней живой брони);
 *  • шаг без явного выбора: ≤ 8 дней — неделя, ≤ 16 — две, иначе четыре;
 *  • «до даты» — даты от последней + шаг, не позже указанной, не больше 52;
 *  • образец (кабинет, время, длительность, формат) — последняя неотменённая;
 *  • «бонусом» серию сервер не продлевает — решает сам (бонус → абонемент → баланс).
 * Телефон считает то же в BookingDetailSheet.tsx.
 */
export type SeriesPattern = 'weekly' | 'biweekly' | 'monthly';

export interface SeriesQuoteRequest {
    resourceId: string;
    locationId: string;
    startTime: string;
    duration: number;
    format: string;
    paymentMethod: string;
    firstDate: string;
    occurrences: number;
    pattern: SeriesPattern;
}

const STEP: Record<SeriesPattern, number> = { weekly: 7, biweekly: 14, monthly: 28 };

function dayOf(b: BookingHistoryItem): Date | null {
    const raw = String(b.date ?? '').slice(0, 10);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(raw)) return null;
    const [y, m, d] = raw.split('-').map(Number);
    return new Date(y, m - 1, d);
}

/** Что спросить у сервера; null — посчитать нельзя (нет броней серии, пустой ввод). */
export function seriesExtendRequest(
    bookings: BookingHistoryItem[],
    groupId: string,
    opts: { pattern?: SeriesPattern | null; count?: number | null; untilDate?: string | null },
    /** Центр кабинета (RESOURCES в utils/data.ts) — параметром, чтобы расчёт не тянул весь каталог. */
    locationOf: (resourceId: string) => string | undefined = () => undefined,
): SeriesQuoteRequest | null {
    const all = bookings
        .filter(b => (b as { recurringGroupId?: string }).recurringGroupId === groupId)
        .map(b => ({ b, day: dayOf(b) }))
        .filter((x): x is { b: BookingHistoryItem; day: Date } => !!x.day)
        .sort((a, z) => a.day.getTime() - z.day.getTime());
    const tail = all[all.length - 1];
    if (!tail) return null;
    const last = [...all].reverse().find(x => x.b.status === 'confirmed' || x.b.status === 'completed') ?? tail;
    let pattern = opts.pattern ?? null;
    if (!pattern) {
        const prev = all[all.length - 2];
        const gap = prev ? Math.round((tail.day.getTime() - prev.day.getTime()) / 86400000) : 7;
        pattern = gap <= 8 ? 'weekly' : gap <= 16 ? 'biweekly' : 'monthly';
    }
    const step = STEP[pattern];
    const first = addDays(tail.day, step);
    let occurrences = 0;
    if (opts.untilDate) {
        const until = new Date(`${opts.untilDate.slice(0, 10)}T00:00:00`);
        for (let d = first; d.getTime() <= until.getTime() && occurrences < 52; d = addDays(d, step)) occurrences++;
    } else {
        occurrences = Math.floor(Number(opts.count) || 0);
    }
    if (occurrences < 1 || occurrences > 52) return null;
    const pay = String(last.b.paymentMethod ?? 'balance');
    return {
        resourceId: String(last.b.resourceId),
        locationId: String(locationOf(String(last.b.resourceId)) ?? (last.b as { locationId?: string }).locationId ?? ''),
        startTime: String(last.b.startTime),
        duration: last.b.duration ?? 60,
        format: String(last.b.format ?? 'individual'),
        paymentMethod: pay === 'bonus' ? 'balance' : pay,
        firstDate: fmtDate(first, 'yyyy-MM-dd'),
        occurrences,
        pattern,
    };
}

/** «2 ч бонусов + 3 ч абонемента + 60 ₾ с баланса» — то же, что на телефоне. */
export function seriesQuoteText(
    q: { totalMoney: number; totalHours: number; totalBonusHours?: number },
    fmtHours: (h: number) => string,
    formatGel: (v: number) => string,
): string {
    const bonus = q.totalBonusHours ?? 0;
    return [
        bonus > 0 ? `${fmtHours(bonus)} бонусов` : null,
        q.totalHours > 0 ? `${fmtHours(q.totalHours)} абонемента` : null,
        q.totalMoney > 0 || (q.totalHours <= 0 && bonus <= 0) ? `${formatGel(q.totalMoney)} с баланса` : null,
    ].filter(Boolean).join(' + ');
}
