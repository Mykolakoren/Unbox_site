import type { User } from '../../store/types';
import { ADMIN_ROLES, hasPermission } from '../../utils/permissions';

/**
 * Кому открыта Psy-CRM (волна 2, X2-ia-navigation-M3).
 *
 * То же правило, что на сервере (backend deps.require_specialist):
 * роли specialist / owner / senior_admin — всегда; остальным — только с
 * правом psy_crm.access. Раньше телефон пускал в CRM любого админа
 * (role 'admin' или legacy isAdmin), а сервер отвечал ему 403 — человек
 * видел пустую «Сегодня» и не понимал, что сломалось.
 */
const PSY_CRM_ROLES = ['specialist', 'owner', 'senior_admin'];

export function canUsePsyCrm(user: User | null | undefined): boolean {
    if (!user) return false;
    if (PSY_CRM_ROLES.includes((user.role || '').toLowerCase())) return true;
    return hasPermission(user, 'psy_crm.access');
}

/** Админ для правил брони — как на сервере (core/permissions.ADMIN_ROLES):
 *  owner / senior_admin / admin. Им можно отменять и переносить бронь
 *  меньше чем за 24 часа; клиенту и специалисту — нет. */
export function isBookingAdmin(user: Pick<User, 'role'> | null | undefined): boolean {
    return !!user && ADMIN_ROLES.includes((user.role || '').toLowerCase());
}

/**
 * Кому открыта мобильная админка /m/admin (шаг 5 плана мобильной брони, 30.11).
 *
 * ОДНО правило входа на всё: оболочка админки, переключатель разделов
 * (WorkspaceSwitcher) и уход из Psy-CRM. Раньше оболочка пускала по роли
 * ИЛИ по устаревшему флагу isAdmin, а пункт «Админка» в меню Psy-CRM
 * смотрел только на роль — человек с флагом видел админку, но не видел
 * дороги в неё. Правила брони (отмена меньше чем за 24 часа и т. п.)
 * по-прежнему спрашивают isBookingAdmin: флаг на них не влияет.
 */
export function canUseMobileAdmin(user: Pick<User, 'role' | 'isAdmin'> | null | undefined): boolean {
    return isBookingAdmin(user) || !!user?.isAdmin;
}
