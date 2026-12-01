import { useOutletContext } from 'react-router-dom';

/**
 * Что оболочка мобильной админки (MobileAdminLayout) знает и передаёт экранам
 * (шаг 5 плана мобильной брони, 30.11).
 */

/** Четыре главные вкладки нижнего меню. Всё остальное в /m/admin живёт под
 *  пятой — «Ещё» (/m/admin/more): на таких экранах подсвечена она. */
export const ADMIN_MAIN_TABS = [
    '/m/admin/dashboard',
    '/m/admin/bookings',
    '/m/admin/users',
    '/m/admin/finance',
] as const;

/** Дом экранов, которые не влезли в нижнее меню: сюда ведёт их стрелка «←»,
 *  если истории нет (открыли по ссылке из Telegram). */
export const ADMIN_MORE_PATH = '/m/admin/more';

/** Что MobileAdminLayout передаёт экранам через <Outlet context>. */
export interface MobileAdminOutletContext {
    /** Сколько заявок ждёт решения (срочные брони + анкеты на проверке).
     *  null — ещё не посчитали. Считает оболочка, один раз на всех. */
    requests: number | null;
}

/** Число заявок, ждущих решения, — то же, что на вкладке «Ещё». Экран не
 *  спрашивает сервер сам: оболочка уже посчитала (и пересчитывает по событию
 *  ADMIN_REQUESTS_CHANGED). Вне оболочки админки — null. */
export function useAdminRequests(): number | null {
    const ctx = useOutletContext<MobileAdminOutletContext | null | undefined>();
    return ctx?.requests ?? null;
}
