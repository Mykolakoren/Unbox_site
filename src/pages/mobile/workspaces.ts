import type { User } from '../../store/types';
import { canUseMobileAdmin, canUsePsyCrm } from './crmAccess';
import { isViewOnlyStaff, VIEW_ONLY_HOME_MOBILE } from '../../utils/permissions';

/**
 * Три раздела мобильной версии и кому какой открыт (шаг 5 плана мобильной
 * брони, 30.11). Один список и одна функция на все три оболочки — из них
 * WorkspaceSwitcher.tsx строит шторку «Куда перейти».
 *
 * Названия — только эти три. Не «CRM» и не «Кабинет»: «кабинет» в Unbox —
 * ещё и помещение, которое бронируют.
 */
export type Workspace = 'cabinet' | 'crm' | 'admin';

export interface WorkspaceInfo {
    id: Workspace;
    label: string;
    hint: string;
    to: string;
}

export const WORKSPACES: readonly WorkspaceInfo[] = [
    { id: 'cabinet', label: 'Мой кабинет', hint: 'Брони кабинетов, абонемент, баланс', to: '/m' },
    { id: 'crm', label: 'Psy-CRM', hint: 'Клиенты, сессии, заметки', to: '/m/crm/today' },
    { id: 'admin', label: 'Админка', hint: 'Брони, касса, клиенты', to: '/m/admin/dashboard' },
];

/** Разделы, открытые человеку. «Мой кабинет» есть у всех; Psy-CRM и админка —
 *  по тем же правилам, по которым пускают сами оболочки (crmAccess.ts). */
export function workspacesFor(user: User | null | undefined): WorkspaceInfo[] {
    const list = WORKSPACES.filter(w => {
        if (w.id === 'crm') return canUsePsyCrm(user);
        if (w.id === 'admin') return canUseMobileAdmin(user);
        return true;
    });
    // «Только просмотр» (01.12.2026): из админки открыто одно расписание броней —
    // пункт так и называется и ведёт сразу туда.
    if (!isViewOnlyStaff(user)) return list;
    return list.map(w => (w.id === 'admin' ? { ...w, hint: 'Расписание броней — только просмотр', to: VIEW_ONLY_HOME_MOBILE } : w));
}

/** Есть ли у человека куда переключаться. Обычному клиенту (один раздел)
 *  полосу с переключателем в личном кабинете не показываем. */
export function hasSeveralWorkspaces(user: User | null | undefined): boolean {
    return workspacesFor(user).length > 1;
}
