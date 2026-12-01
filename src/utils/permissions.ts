import type { User } from '../store/types';

const PSY_CRM_PERMISSIONS = ['psy_crm.access', 'psy_crm.clients', 'psy_crm.sessions', 'psy_crm.finances'];
export const ADMIN_ROLES = ['owner', 'senior_admin', 'admin'];

// Default permissions granted automatically by role
const ADMIN_DEFAULT_PERMISSIONS: string[] = [
    'admin.access', 'admin.dashboard',
    'crm.view_clients', 'crm.create_client', 'crm.edit_client', 'crm.manage_status',
    'bookings.view_all', 'bookings.cancel_any', 'bookings.reschedule_any', 'bookings.manage_rerent',
    'subscriptions.manage', 'subscriptions.request_discount',
    'finance.topup_balance', 'finance.set_credit_limit', 'finance.view_reports',
    'content.edit_locations', 'content.edit_rooms', 'content.set_hours',
    'specialists.verify',
];

const SENIOR_ADMIN_EXTRA_PERMISSIONS: string[] = [
    'bookings.override_24h',
    'subscriptions.set_discount',
    'finance.manage_cashbox',
    'content.add_locations', 'content.add_rooms', 'content.edit_pricing',
    'bonuses.grant',
    'admin.assign_roles', 'admin.accept_requests',
];

const SENIOR_ADMIN_DEFAULT_PERMISSIONS = [...ADMIN_DEFAULT_PERMISSIONS, ...SENIOR_ADMIN_EXTRA_PERMISSIONS];

/**
 * Check if user has a specific granular permission.
 * Owner auto-has ALL permissions.
 * Senior_admin auto-has admin defaults + senior extras.
 * Admin auto-has admin defaults.
 * Specialists auto-have all psy_crm.* permissions.
 */
export function hasPermission(user: User | null | undefined, permission: string): boolean {
    if (!user) return false;
    // Owner has all permissions
    if (user.role === 'owner') return true;
    // Senior admin defaults
    if (user.role === 'senior_admin' && SENIOR_ADMIN_DEFAULT_PERMISSIONS.includes(permission)) return true;
    // Admin defaults
    if (user.role === 'admin' && ADMIN_DEFAULT_PERMISSIONS.includes(permission)) return true;
    // Specialist auto-has psy_crm.*
    if (PSY_CRM_PERMISSIONS.includes(permission) && user.role === 'specialist') return true;
    // Explicit permissions in user record (overrides/extras)
    return (user.permissions ?? []).includes(permission);
}

/** Роли, которым сервер разрешает бронировать кабинеты — тот же список, что
 *  в backend deps.require_can_book. Всем остальным (новый аккаунт = role
 *  'user') создание брони отвечает 403 «подайте анкету на /become-specialist»,
 *  поэтому экраны брони заранее показывают им анкету вместо кнопок. */
const CAN_BOOK_ROLES = ['specialist', 'owner', 'senior_admin', 'admin'];

export function canBookCabinets(user: Pick<User, 'role'> | null | undefined): boolean {
    if (!user) return false;
    return CAN_BOOK_ROLES.includes((user.role || '').toLowerCase());
}

/** Раздел «Финансы» / касса (волна 4, доработка): право управлять кассой или
 *  смотреть отчёты. Раньше проверка жила только в AdminLayout и прятала пункт
 *  меню — теперь ею же закрыты сама страница, вкладка «Касса» и кнопки
 *  пополнения на телефоне. Логику не менять без решения владельца. */
export function userCanAccessFinance(user: User | null | undefined): boolean {
    if (isViewOnlyStaff(user)) return false;
    return hasPermission(user, 'finance.manage_cashbox')
        || hasPermission(user, 'finance.view_reports');
}

/** «Права доступа» — только владелец и старший админ (как было в AdminLayout). */
export function userCanAccessRights(user: Pick<User, 'role' | 'viewOnlyFrom'> | null | undefined): boolean {
    if (isViewOnlyStaff(user)) return false;
    return user?.role === 'owner' || user?.role === 'senior_admin';
}

/**
 * Администратор «только просмотр» (User.viewOnlyFrom, дата уже наступила).
 *
 * Решение владельца 01.12.2026: такому администратору оставлено расписание
 * броней и его личное; касса, клиенты, отчёты и остальные разделы закрыты.
 * Решает сервер (services/staff_scope.py: read_refusal / write_refusal) — он
 * просто не отдаёт закрытое. Здесь — чтобы меню не показывало разделы,
 * которые откроются ошибкой. Зеркало серверного is_view_only: владельца не
 * касается; дату, которую не разобрать, считаем уже наступившей.
 */
export function isViewOnlyStaff(
    user: Pick<User, 'role' | 'viewOnlyFrom'> | null | undefined,
    now: number = Date.now(),
): boolean {
    if (!user || (user.role !== 'admin' && user.role !== 'senior_admin')) return false;
    const from = (user.viewOnlyFrom || '').trim().slice(0, 10);
    if (!from) return false;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(from)) return true;
    // «Сегодня» — по Батуми (UTC+4), как на сервере.
    return new Date(now + 4 * 3600 * 1000).toISOString().slice(0, 10) >= from;
}

/** Разделы админки, открытые администратору «только просмотр»: расписание
 *  броней и личное (абонемент, бонусы, профиль). Всё остальное уводит сюда. */
export const VIEW_ONLY_HOME = '/admin/bookings';
export const VIEW_ONLY_HOME_MOBILE = '/m/admin/bookings';

/** Сколько часов назад можно ставить начало брони — как на сервере
 *  (bookings/routes.py → BACKDATE_HOURS, владелец 12.10): админ 12 ч, старший
 *  админ и владелец 72 ч (3 суток), остальные — 0. */
export function backdateHours(user: { role?: string | null } | null | undefined): number {
    const role = (user?.role || '').toLowerCase();
    if (role === 'owner' || role === 'senior_admin') return 72;
    if (role === 'admin') return 12;
    return 0;
}
