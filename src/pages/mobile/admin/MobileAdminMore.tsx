import {
    BookOpen, CheckSquare, Contact, DoorOpen, Inbox, KeyRound, ShieldCheck, Users as UsersIcon,
} from 'lucide-react';
import { useUserStore } from '../../../store/userStore';
import { userCanAccessRights } from '../../../utils/permissions';
import { MobilePageHeader } from '../../../components/ui/PageHeader';
import { ListGroup, ListIcon, ListRow } from '../../../components/ui/ListRow';
import { Counter } from '../../../components/ui/Counter';
import { useAdminRequests } from './adminOutlet';

/**
 * «Ещё» — пятая вкладка мобильной админки (/m/admin/more), шаг 5 плана
 * мобильной брони, 30.11.
 *
 * Один дом для всего, что не влезло в нижнее меню. Раньше эти экраны были
 * раскиданы по трём местам: «Задачи» и «Заявки» — вкладками (40 и 103
 * открытия за 14 дней против 2240 у «Сегодня»), «CRM клиентов» и «Права
 * доступа» — в шторке «Админка ▾», остальное — списком внизу «Сегодня».
 *
 * Число на строке «Заявки» — то же, что на вкладке «Ещё»: его считает
 * оболочка (MobileAdminLayout) и отдаёт через useAdminRequests, второго
 * запроса к серверу нет.
 */
export function MobileAdminMore() {
    const currentUser = useUserStore(s => s.currentUser);
    const requests = useAdminRequests() ?? 0;
    // «Права доступа» — владельцу и старшему админу, как на компьютере.
    const canRights = userCanAccessRights(currentUser);

    return (
        <div style={{ paddingTop: 8, paddingBottom: 24 }}>
            <MobilePageHeader variant="large" title="Ещё" />
            <nav aria-label="Остальные разделы админки" style={{ padding: '0 16px' }}>
                <ListGroup>
                    <ListRow
                        to="/m/admin/inbox"
                        lead={<ListIcon><Inbox size={20} /></ListIcon>}
                        title="Заявки"
                        subtitle="Срочные брони и анкеты специалистов"
                        trail={requests > 0
                            ? <Counter value={requests} label={`Ждут решения: ${requests}`} />
                            : undefined}
                    />
                    <ListRow
                        to="/m/admin/tasks"
                        lead={<ListIcon><CheckSquare size={20} /></ListIcon>}
                        title="Задачи"
                        subtitle="Ваши, команды и просроченные"
                    />
                    <ListRow
                        to="/m/admin/crm"
                        lead={<ListIcon><Contact size={20} /></ListIcon>}
                        title="CRM клиентов"
                        subtitle="Спящие клиенты, воронка"
                    />
                    <ListRow
                        to="/m/admin/cabinets"
                        lead={<ListIcon><DoorOpen size={20} /></ListIcon>}
                        title="Кабинеты"
                        subtitle="Включить, закрыть, лист ожидания"
                    />
                    <ListRow
                        to="/m/admin/specialists"
                        lead={<ListIcon><ShieldCheck size={20} /></ListIcon>}
                        title="Специалисты"
                        subtitle="Анкеты на проверке"
                    />
                    <ListRow
                        to="/m/admin/team"
                        lead={<ListIcon><UsersIcon size={20} /></ListIcon>}
                        title="Команда"
                        subtitle="Кого показывать на сайте"
                    />
                    <ListRow
                        to="/m/admin/kb"
                        lead={<ListIcon><BookOpen size={20} /></ListIcon>}
                        title="База знаний"
                        subtitle="Тарифы, правила, чек-листы"
                    />
                    {canRights && (
                        <ListRow
                            to="/m/admin/access-rights"
                            lead={<ListIcon><KeyRound size={20} /></ListIcon>}
                            title="Права доступа"
                            subtitle="Что может каждый сотрудник"
                        />
                    )}
                </ListGroup>
            </nav>
        </div>
    );
}
