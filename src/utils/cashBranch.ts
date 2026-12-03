import { LOCATIONS, RESOURCES } from './data';

/**
 * Филиал кассы по брони (волна 4, доработка 01.10).
 *
 * Приход «Принять оплату» должен попасть в остаток своего филиала. Если
 * филиал не указан, деньги в кассе есть, а в остатке ни Uni, ни One их нет.
 * Поэтому и телефон (TopupSheet), и компьютер (AddFundsModal) подставляют
 * филиал по кабинету брони — одной функцией.
 */

/** Касса, в которую пишутся новые операции. С 01.12.2026 касса одна — UNBOX 99
 *  (владелец 03.12: «1 делай»; остатки One и Uni перенесены в неё переводом).
 *  Название совпадает с тем, под которым сервер считает списания за брони UNBOX 99. */
export const CASH_BRANCHES = ['UNBOX 99'] as const;

/** Касса по умолчанию в окнах новых операций и смен. */
export const DEFAULT_CASH_BRANCH: string = CASH_BRANCHES[0];

/** Все кассы, что есть в истории, — для фильтров журнала и отчётов: старые операции
 *  подписаны «Unbox One» / «Unbox Uni» и должны находиться. */
export const CASH_BRANCHES_HISTORY = ['UNBOX 99', 'Unbox One', 'Unbox Uni'] as const;

/** Короткая подпись кассы для узких мест. */
export const CASH_BRANCH_SHORT: Record<string, string> = { 'UNBOX 99': '99', 'Unbox One': 'One', 'Unbox Uni': 'Uni' };

/** Название локации брони по кабинету: «Unbox One» / «Unbox Uni» / «Neo School». */
export function branchOfBooking(b: { resourceId?: string | null }): string | undefined {
    const locId = RESOURCES.find(r => r.id === b.resourceId)?.locationId;
    return LOCATIONS.find(l => l.id === locId)?.name;
}

/** Филиал КАССЫ по брони. Касса одна — деньги по любой брони (и по старой,
 *  в закрытом центре) принимает она. Если касс снова станет несколько — по
 *  кабинету брони, а не нашли — undefined: пусть админ выберет сам. */
export function cashBranchOfBooking(b: { resourceId?: string | null }): string | undefined {
    if (CASH_BRANCHES.length === 1) return CASH_BRANCHES[0];
    const name = branchOfBooking(b);
    return name && (CASH_BRANCHES as readonly string[]).includes(name) ? name : undefined;
}

/** Брони, которых не было и не будет: по ним филиал клиента не угадываем. */
const NOT_HELD = new Set(['cancelled', 'rescheduled', 're-rented']);

/** Ключ «дата время» для сравнения: yyyy-MM-dd HH:mm (дата бывает строкой и Date). */
function whenKey(b: { date?: string | Date | null; startTime?: string | null }): string {
    const d = b.date as unknown;
    let day = '';
    if (typeof d === 'string') day = d.slice(0, 10);
    else if (d instanceof Date && Number.isFinite(d.getTime())) {
        const p = (n: number) => String(n).padStart(2, '0');
        day = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
    }
    return `${day} ${b.startTime || ''}`;
}

/**
 * Филиал КАССЫ по последней брони клиента — для пополнения из карточки
 * клиента на компьютере (доработка 01.10). Последняя — по дате и времени
 * брони, без отменённых и перенесённых. Её кабинет не Uni/One или броней
 * нет — undefined: окно потребует выбрать филиал вручную.
 */
export function cashBranchOfLastBooking(
    bookings: ReadonlyArray<{ resourceId?: string | null; date?: string | Date | null; startTime?: string | null; status?: string | null }>,
): string | undefined {
    let last: (typeof bookings)[number] | undefined;
    let lastKey = '';
    for (const b of bookings || []) {
        if (b.status && NOT_HELD.has(b.status)) continue;
        const key = whenKey(b);
        if (!last || key > lastKey) { last = b; lastKey = key; }
    }
    return last ? cashBranchOfBooking(last) : undefined;
}
