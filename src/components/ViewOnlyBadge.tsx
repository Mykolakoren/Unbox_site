import { useLocation } from 'react-router-dom';
import { Eye } from 'lucide-react';
import { useUserStore } from '../store/userStore';
import { FONT, Z } from '../design/tokens';
import { isViewOnlyStaff } from '../utils/permissions';

/**
 * Плашка «Только просмотр» в админке (владелец 21.11.2026).
 *
 * После переезда администратор на сайте один. Тем, кому оставлен только
 * просмотр (User.viewOnlyFrom), сервер отклоняет любые изменения, кроме своих
 * броней и профиля (services/staff_scope.py). Без плашки человек узнавал бы об
 * этом только по ошибке после нажатия кнопки.
 * С 01.12.2026 им открыто только расписание броней (см. isViewOnlyStaff).
 */
export function ViewOnlyBadge() {
    const user = useUserStore(s => s.currentUser);
    const { pathname } = useLocation();
    const inAdmin = pathname.startsWith('/admin') || pathname.startsWith('/m/admin');
    if (!inAdmin || !isViewOnlyStaff(user)) return null;
    return (
        <div
            role="status"
            className="fixed left-3 bottom-24 md:bottom-3 max-w-[calc(100%-24px)] pointer-events-none"
            style={{ zIndex: Z.toast, fontFamily: FONT.sans }}
        >
            <div
                className="flex items-center gap-2 rounded-full px-3 py-1.5 text-xs font-medium shadow-md"
                style={{ background: '#FFEDD5', color: '#7C2D12' }}
            >
                <Eye size={14} aria-hidden="true" />
                <span>Только просмотр: видно расписание броней, менять можно свои брони и профиль</span>
            </div>
        </div>
    );
}
