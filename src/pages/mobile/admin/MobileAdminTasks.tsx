import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Plus, Search, AlertTriangle, Clock, User as UserIcon, ChevronDown, Circle, CircleDot, CircleCheck, Repeat, Trash2, Briefcase, Send, X } from 'lucide-react';
import { toast } from 'sonner';
import { adminTasksApi, type AdminTask, type AdminTaskComment, type StaffPosition } from '../../../api/adminTasks';
import { useUserStore } from '../../../store/userStore';
import type { User } from '../../../store/types';
import { isViewOnlyStaff } from '../../../utils/permissions';
import { SwipeRow } from '../SwipeRow';
import { getRecurrence, withRecurrence, recurrenceLabel, type Recurrence } from './taskRecurrence';
import { Sheet } from '../../../components/ui/Sheet';
import { Button } from '../../../components/ui/Button';
import { Chip, Segmented } from '../../../components/ui/Chip';
import { Field, Input, Select, TextArea } from '../../../components/ui/Field';
import { EmptyState } from '../../../components/ui/EmptyState';
import { ErrorBar } from '../../../components/ui/ErrorBar';
import { SkeletonList } from '../../../components/ui/Skeleton';
import { useConfirmDialog } from '../../../components/ui/ConfirmDialogProvider';
import { COLOR, STATUS, Z } from '../../../design/tokens';
import { formatDateLabel, formatDayMonth, formatTime } from '../../../utils/format';
import { MobilePageHeader } from '../../../components/ui/PageHeader';

type FilterTab = 'mine' | 'team' | 'free' | 'overdue' | 'all';
type StatusFilter = 'open' | 'all' | 'done';
type TaskStatus = AdminTask['status'];
type TaskPriority = AdminTask['priority'];

const ADMIN_ROLES = new Set(['owner', 'senior_admin', 'admin']);
/** Кому можно ставить задачи: действующие сотрудники. Администратор «только
 *  просмотр» задач не видит (решение 01.12) — в списках его нет. */
const isAssignableUser = (u: Pick<User, 'role' | 'isAdmin' | 'viewOnlyFrom'>) =>
    !!(u.isAdmin || (u.role && ADMIN_ROLES.has(u.role))) && !isViewOnlyStaff(u);

/** Роль по-русски — в выборе исполнителя был сырой код («senior_admin»). */
const ROLE_LABEL: Record<string, string> = {
    admin: 'Админ',
    senior_admin: 'Старший админ',
    owner: 'Владелец',
    specialist: 'Специалист',
    user: 'Клиент',
};

const PRIORITY_OPTIONS: { value: TaskPriority; label: string }[] = [
    { value: 'LOW', label: 'Низкий' },
    { value: 'MEDIUM', label: 'Средний' },
    { value: 'HIGH', label: 'Срочный' },
];

const RECURRENCE_OPTIONS: Array<[Recurrence | null, string]> = [
    [null, 'Разовая'],
    ['daily', 'Ежедневно'],
    ['weekly', 'Еженедельно'],
    ['biweekly', 'Раз в 2 недели'],
    ['monthly', 'Ежемесячно'],
];

/**
 * Mobile admin — task board (vertical list, not Kanban).
 *
 * Trello-style columns are hostile on phones; iOS Trello itself shows ONE
 * list at a time. We mirror that: filter chips at top behave like columns,
 * the page below is a clean vertical list. Status changes are tap-on-badge
 * or swipe — no drag-between-columns.
 *
 * Scopes:
 *   - "Мои"          — current user is assignee
 *   - "Команда"      — anything assigned to *anyone* (admin overview)
 *   - "Свободные"    — ни исполнителя, ни должности: бот спросил в рабочем
 *                      чате «кто возьмёт?» (вкладка видна, пока такие есть)
 *   - "Просроченные" — has deadline + open + deadline < now
 *   - "Все"          — no filter (admin sees everything)
 *
 * Status filter is secondary (chip row): default "Открытые" hides DONE so
 * the list doesn't fill up with closed work; switch to "Все" or "Сделано"
 * when you want history.
 *
 * Wave 1: шторки задачи и создания — на общем Sheet (кнопка «Создать задачу»
 * в подвале всегда видна); удаление — окном подтверждения, не confirm();
 * обращение «вы»; эмодзи (🎉 🔁 ⚠ ✓) → значки Lucide; токены вместо hex.
 */
export function MobileAdminTasks() {
    const { currentUser, users, fetchUsers } = useUserStore();
    const [tasks, setTasks] = useState<AdminTask[]>([]);
    const [loading, setLoading] = useState(true);
    const [failed, setFailed] = useState(false);
    const [tab, setTabRaw] = useState<FilterTab>('mine');
    // Ревью 09.11 (№18): у руководителя своих задач нет — открываем «Команду», а не
    // пустой экран «У вас нет открытых задач». Выбрал вкладку сам — не трогаем.
    const tabTouched = useRef(false);
    const setTab = (t: FilterTab) => { tabTouched.current = true; setTabRaw(t); };
    const [statusFilter, setStatusFilter] = useState<StatusFilter>('open');
    const [query, setQuery] = useState('');
    const [openTask, setOpenTask] = useState<AdminTask | null>(null);
    const [creating, setCreating] = useState(false);
    // 07.12: должности — ответственным у задачи может быть не человек, а должность.
    const [positions, setPositions] = useState<StaffPosition[]>([]);
    const [searchParams, setSearchParams] = useSearchParams();

    useEffect(() => {
        if (!users || users.length === 0) fetchUsers().catch(() => {});
        adminTasksApi.listPositions().then(setPositions).catch(() => {});
        reload();
    }, []);

    const myPositionIds = useMemo(
        () => new Set(positions.filter(p => !!currentUser?.id && p.holderIds.includes(currentUser.id)).map(p => p.id)),
        [positions, currentUser?.id],
    );
    /** «Моя»: я исполнитель — или задача на моей должности и её ещё никто не взял. */
    const isMine = useCallback(
        (t: AdminTask) => t.assigneeId
            ? t.assigneeId === currentUser?.id
            : (!!t.positionId && myPositionIds.has(t.positionId)),
        [currentUser?.id, myPositionIds],
    );
    const hasOwner = (t: AdminTask) => !!t.assigneeId || !!t.positionId;

    // Кнопка «Открыть на сайте» в боте ведёт на ?task=<id> — открываем эту задачу.
    useEffect(() => {
        const id = searchParams.get('task');
        // Список не загрузился — ссылку не теряем: после «Повторить» задача откроется.
        if (!id || loading || failed) return;
        const found = tasks.find(t => t.id === id);
        if (found) setOpenTask(found);
        else toast.info('Этой задачи уже нет — возможно, её удалили');
        const next = new URLSearchParams(searchParams);
        next.delete('task');
        setSearchParams(next, { replace: true });
    }, [loading, failed, tasks, searchParams]);

    async function reload() {
        setLoading(true);
        try {
            const list = await adminTasksApi.list();
            setTasks(list);
            setFailed(false);
        } catch {
            setFailed(true);
        } finally {
            setLoading(false);
        }
    }

    const userById = useMemo(() => {
        const m = new Map<string, string>();
        for (const u of users || []) m.set(u.id, u.name || u.email);
        return m;
    }, [users]);

    const overdueCount = useMemo(() => tasks.filter(isOverdue).length, [tasks]);
    const myCount = useMemo(
        () => tasks.filter(t => isMine(t) && t.status !== 'DONE').length,
        [tasks, isMine],
    );
    useEffect(() => {
        if (loading || tabTouched.current || tab !== 'mine') return;
        if (myCount > 0) return;
        if (tasks.some(t => hasOwner(t) && t.status !== 'DONE')) setTabRaw('team');
        else if (tasks.some(t => !hasOwner(t) && t.status !== 'DONE')) setTabRaw('free');
    }, [loading, myCount, tasks, tab]);
    // Числа на вкладках — с учётом «Открытые / Все / Сделано» (раньше «Команда · 7»
    // считала и выполненные, а в списке было 5 открытых).
    const byStatus = useMemo(() => tasks.filter(t =>
        statusFilter === 'open' ? t.status !== 'DONE' : statusFilter === 'done' ? t.status === 'DONE' : true,
    ), [tasks, statusFilter]);

    const filtered = useMemo(() => {
        let list = tasks;

        // Scope filter
        if (tab === 'mine') list = list.filter(isMine);
        else if (tab === 'team') list = list.filter(hasOwner);
        else if (tab === 'free') list = list.filter(t => !hasOwner(t));
        else if (tab === 'overdue') list = list.filter(isOverdue);
        // 'all' — no scope filter

        // Status filter
        if (statusFilter === 'open') list = list.filter(t => t.status !== 'DONE');
        else if (statusFilter === 'done') list = list.filter(t => t.status === 'DONE');

        // Search
        const q = query.trim().toLowerCase();
        if (q) list = list.filter(t =>
            t.title?.toLowerCase().includes(q)
            || t.description?.toLowerCase().includes(q)
            || t.assigneeName?.toLowerCase().includes(q)
            || t.positionName?.toLowerCase().includes(q)
            || (t.number != null && `№${t.number}`.includes(q))
        );

        // Порядок как на компьютере: просроченное, потом срочное, дальше по сроку.
        const rank = (t: AdminTask) => t.status === 'DONE' ? 4
            : isOverdue(t) ? 0 : t.priority === 'HIGH' ? 1 : t.priority === 'MEDIUM' ? 2 : 3;
        return [...list].sort((a, b) => {
            const ao = rank(a);
            const bo = rank(b);
            if (ao !== bo) return ao - bo;
            const ad = a.deadline ? new Date(a.deadline).getTime() : Infinity;
            const bd = b.deadline ? new Date(b.deadline).getTime() : Infinity;
            if (ad !== bd) return ad - bd;
            if (a.sortOrder !== b.sortOrder) return (a.sortOrder ?? 0) - (b.sortOrder ?? 0);
            return new Date(b.createdAt).getTime() - new Date(a.createdAt).getTime();
        });
    }, [tasks, tab, statusFilter, query, isMine]);

    /** Cycle through statuses: TODO → IN_PROGRESS → DONE → TODO.
     *  When a recurring task transitions into DONE, spawn the next iteration
     *  with a shifted deadline. The completed instance stays as a record. */
    async function advanceStatus(t: AdminTask) {
        const next = t.status === 'TODO' ? 'IN_PROGRESS' : t.status === 'IN_PROGRESS' ? 'DONE' : 'TODO';
        try {
            const updated = await adminTasksApi.update(t.id, { status: next });
            setTasks(prev => prev.map(x => x.id === t.id ? updated : x));
            if (next === 'DONE') {
                await afterRecurringDone(t);
            }
            toast.success(
                next === 'DONE' ? 'Задача выполнена'
                : next === 'IN_PROGRESS' ? 'Задача взята в работу'
                : 'Задача снова открыта',
            );
        } catch {
            toast.error('Не удалось обновить задачу. Попробуйте ещё раз');
        }
    }

    /** 07.12: следующую повторяющуюся задачу заводит сервер (и с телефона, и с
     *  компьютера, и из бота) — здесь только подтягиваем её в список. Раньше её
     *  заводил сам телефон, и с компьютера повтор обрывался. */
    async function afterRecurringDone(t: AdminTask) {
        if (!getRecurrence(t)) return;
        try {
            setTasks(await adminTasksApi.list());
            toast.info('Следующая такая задача уже в списке', { duration: 3500 });
        } catch { /* список обновится при следующем открытии */ }
    }

    const emptyTitle = query
        ? 'Ничего не нашлось'
        : tab === 'mine' ? 'У вас нет открытых задач'
        : tab === 'overdue' ? 'Просроченных задач нет'
        : tab === 'free' ? 'Свободных задач нет'
        : 'Задач пока нет';
    const emptyHint = query
        ? 'Попробуйте другой запрос.'
        : tab === 'overdue' ? undefined
        : 'Создайте задачу кнопкой «Новая задача».';

    const teamOpenCount = byStatus.filter(hasOwner).length;
    const freeCount = byStatus.filter(t => !hasOwner(t)).length;
    return (
        <>
            <div style={{ paddingBottom: 'calc(24px + env(safe-area-inset-bottom, 0px))', display: 'flex', flexDirection: 'column', gap: 12 }}>
                {/* 09.11 фаза 3: «Новая задача» — главная кнопка в шапке (раньше бирюзовая
                    полоса во всю ширину висела над меню).
                    Шаг 5 (30.11): «Задачи» — больше не вкладка, а экран под «Ещё»: шапка
                    внутреннего экрана со «←» (без истории — назад на «Ещё»). */}
                <MobilePageHeader
                    variant="bar"
                    fallbackTo="/m/admin/more"
                    title="Задачи"
                    subtitle={<span className="num-inline">
                        На вас: {myCount} {overdueCount > 0 && (
                            <span style={{ color: 'var(--status-danger-fg)', fontWeight: 600 }}>· просрочено: {overdueCount}</span>
                        )}
                    </span>}
                    action={
                        <Button icon={<Plus size={18} aria-hidden="true" />} onClick={() => setCreating(true)}>
                            Задача
                        </Button>
                    }
                />

                {/* Search */}
                <div style={{ padding: '0 16px' }}>
                    <div style={{
                        display: 'flex',
                        alignItems: 'center',
                        background: 'var(--color-sunken)',
                        borderRadius: 8,
                        padding: '0 12px',
                        minHeight: 44,
                        gap: 8,
                    }}>
                        <Search size={16} color={COLOR.ink60} aria-hidden="true" />
                        <input
                            value={query}
                            onChange={e => setQuery(e.target.value)}
                            aria-label="Поиск задачи"
                            placeholder="Заголовок, исполнитель…"
                            style={{
                                flex: 1,
                                background: 'transparent',
                                border: 'none',
                                outline: 'none',
                                fontSize: 16,
                                fontFamily: 'inherit',
                                minWidth: 0,
                                color: 'var(--color-ink)',
                            }}
                        />
                    </div>
                </div>

                {/* Scope chips */}
                <div style={{ padding: '0 16px' }}>
                    <div role="group" aria-label="Чьи задачи" className="ui-chip-row ui-chip-row--scroll" style={{ paddingBottom: 4 }}>
                        {([
                            ['mine', 'Мои', byStatus.filter(isMine).length],
                            ['team', 'Команда', byStatus.filter(hasOwner).length],
                            ['free', 'Свободные', freeCount],
                            ['overdue', 'Просроченные', byStatus.filter(isOverdue).length],
                            ['all', 'Все', byStatus.length],
                        ] as Array<[FilterTab, string, number]>).filter(([id, , count]) => id !== 'free' || count > 0 || tab === 'free').map(([id, label, count]) => {
                            const active = tab === id;
                            const urgent = id === 'overdue' && count > 0 && !active;
                            return (
                                <Chip
                                    key={id}
                                    selected={active}
                                    onClick={() => setTab(id)}
                                    style={{ flexShrink: 0, color: urgent ? 'var(--status-danger-fg)' : undefined }}
                                >
                                    {label} · {count}
                                </Chip>
                            );
                        })}
                    </div>
                </div>

                {/* Status sub-filter */}
                <div style={{ padding: '0 16px' }}>
                    <Segmented<StatusFilter>
                        aria-label="Статус задач"
                        options={[
                            { value: 'open', label: 'Открытые' },
                            { value: 'all', label: 'Все' },
                            { value: 'done', label: 'Сделано' },
                        ]}
                        value={statusFilter}
                        onChange={setStatusFilter}
                    />
                </div>

                {failed && !loading && (
                    <div style={{ padding: '0 16px' }}>
                        <ErrorBar message="Не удалось загрузить задачи" onRetry={reload} />
                    </div>
                )}

                {loading && tasks.length === 0 && (
                    <div style={{ padding: '0 16px' }}>
                        <SkeletonList count={4} label="Загружаем задачи" cardHeight={72} />
                    </div>
                )}

                {!loading && !failed && filtered.length === 0 && (
                    <div style={{ padding: '0 16px' }}>
                        {/* 09.11 фаза 3 (№25): пустой экран — со спокойной картинкой и вторым
                            действием «Показать задачи команды», если у команды они есть. */}
                        <EmptyState
                            illustration={query ? undefined : 'plant'}
                            compact={!!query}
                            title={emptyTitle}
                            hint={emptyHint}
                            secondaryAction={!query && tab === 'mine' && teamOpenCount > 0
                                ? { label: `Показать задачи команды · ${teamOpenCount}`, onClick: () => setTab('team') }
                                : !query && tab === 'mine' && freeCount > 0
                                    ? { label: `Показать свободные задачи · ${freeCount}`, onClick: () => setTab('free') }
                                    : undefined}
                        />
                    </div>
                )}

                <div style={{ padding: '0 16px', display: 'flex', flexDirection: 'column', gap: 6 }}>
                    {filtered.map(t => (
                        <SwipeRow
                            key={t.id}
                            primary={{
                                label: t.status === 'DONE' ? 'Вернуть' : 'Готово',
                                color: t.status === 'DONE' ? STATUS.muted.fg : STATUS.ok.fg,
                                onAction: () => {
                                    if (t.status === 'DONE') {
                                        adminTasksApi.update(t.id, { status: 'TODO' })
                                            .then(updated => setTasks(prev => prev.map(x => x.id === t.id ? updated : x)))
                                            .catch(() => toast.error('Не удалось вернуть задачу. Попробуйте ещё раз'));
                                    } else {
                                        adminTasksApi.update(t.id, { status: 'DONE' })
                                            .then(async updated => {
                                                setTasks(prev => prev.map(x => x.id === t.id ? updated : x));
                                                toast.success('Задача выполнена');
                                                await afterRecurringDone(t);
                                            })
                                            .catch(() => toast.error('Не удалось закрыть задачу. Попробуйте ещё раз'));
                                    }
                                },
                            }}
                            secondary={{
                                label: 'Открыть',
                                color: STATUS.muted.fg,
                                onAction: () => setOpenTask(t),
                            }}
                        >
                            <TaskRow
                                task={t}
                                assigneeName={t.assigneeId ? (userById.get(t.assigneeId) || t.assigneeName) : undefined}
                                onTap={() => setOpenTask(t)}
                                onAdvanceStatus={() => advanceStatus(t)}
                            />
                        </SwipeRow>
                    ))}
                </div>
            </div>

            {openTask && (
                <TaskDetailSheet
                    task={openTask}
                    assigneeName={openTask.assigneeId ? (userById.get(openTask.assigneeId) || openTask.assigneeName) : undefined}
                    onClose={() => setOpenTask(null)}
                    onChange={updated => {
                        setTasks(prev => prev.map(x => x.id === updated.id ? updated : x));
                        setOpenTask(updated);
                    }}
                    onDelete={id => setTasks(prev => prev.filter(x => x.id !== id))}
                    positions={positions}
                    onRecurringDone={afterRecurringDone}
                />
            )}

            {creating && (
                <CreateTaskSheet
                    positions={positions}
                    onClose={() => setCreating(false)}
                    onCreated={t => {
                        // Сервер мог вернуть уже открытую такую же повторяющуюся задачу
                        // (её «следующую» он только что завёл сам) — вторую строку не добавляем.
                        const existed = tasks.some(x => x.id === t.id);
                        setTasks(prev => existed ? prev.map(x => x.id === t.id ? t : x) : [t, ...prev]);
                        if (existed) toast.info(`Такая повторяющаяся задача уже открыта${t.number != null ? ` (№${t.number})` : ''} — вторую не заводили`);
                        else toast.success('Задача создана');
                        setCreating(false);
                    }}
                />
            )}
        </>
    );
}

/** One row in the task list. Title + assignee + due + priority/status badges. */
function TaskRow({ task: t, assigneeName, onTap, onAdvanceStatus }: {
    task: AdminTask;
    assigneeName?: string;
    onTap: () => void;
    onAdvanceStatus: () => void;
}) {
    const overdue = isOverdue(t);
    const due = t.deadline ? new Date(t.deadline) : null;
    const dueLabel = due ? humanizeDeadline(due) : null;
    const recurrence = getRecurrence(t);
    const StatusIcon = statusIcon(t.status);

    return (
        <div
            onClick={onTap}
            onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onTap(); } }}
            style={{
                // 09.11 фаза 3: просрочка — красной полосой слева (как долг в бронях),
                // а не красной рамкой вокруг всей карточки.
                position: 'relative',
                background: 'var(--color-card)',
                border: '1px solid var(--color-ink-10)',
                borderRadius: 16,
                padding: overdue ? '12px 16px 12px 20px' : '12px 16px',
                opacity: t.status === 'DONE' ? 0.7 : 1,
                cursor: 'pointer',
            }}
            role="button"
            tabIndex={0}
        >
            {overdue && <span className="ui-row__stripe ui-row__stripe--danger" aria-hidden="true" />}
            {/* Title row */}
            <div style={{ display: 'flex', alignItems: 'flex-start', gap: 8 }}>
                <div style={{
                    fontSize: 16, fontWeight: 600, lineHeight: 1.35, flex: 1,
                    textDecoration: t.status === 'DONE' ? 'line-through' : 'none',
                }}>
                    {t.priority === 'HIGH' && (
                        <span style={{ color: 'var(--status-danger-fg)', marginRight: 6, whiteSpace: 'nowrap', fontSize: 12, fontWeight: 600 }}>
                            <AlertTriangle size={14} aria-hidden="true" style={{ display: 'inline-block', marginRight: 2, verticalAlign: '-2px' }} />срочно
                        </span>
                    )}
                    {t.title}
                </div>
                {/* Tap-to-cycle status badge. Зона нажатия 44 px, пилюля — внутри. */}
                <button
                    onClick={(e) => { e.stopPropagation(); onAdvanceStatus(); }}
                    aria-label={`Статус: ${statusLabel(t.status)}. Нажмите, чтобы сменить`}
                    style={{
                        background: 'transparent', border: 'none', padding: 0,
                        minWidth: 44, minHeight: 44, margin: '-12px -8px -12px 0',
                        display: 'flex', alignItems: 'center', justifyContent: 'flex-end',
                        cursor: 'pointer', flexShrink: 0, fontFamily: 'inherit',
                    }}
                >
                    <span style={statusPill(t.status)}>
                        <StatusIcon size={12} aria-hidden="true" /> {statusLabel(t.status)}
                    </span>
                </button>
            </div>
            {/* Meta row */}
            <div style={{ display: 'flex', gap: 10, fontSize: 14, color: 'var(--color-ink-60)', marginTop: 8, flexWrap: 'wrap' }}>
                {t.number != null && <span className="num-inline">№{t.number}</span>}
                {t.positionName && (
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                        <Briefcase size={12} aria-hidden="true" /> {t.positionName}
                    </span>
                )}
                {assigneeName && (
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                        <UserIcon size={12} aria-hidden="true" /> {assigneeName}
                    </span>
                )}
                {dueLabel && (
                    <span style={{
                        display: 'inline-flex', alignItems: 'center', gap: 4,
                        color: overdue ? 'var(--status-danger-fg)' : 'var(--color-ink-60)',
                        fontWeight: overdue ? 600 : 500,
                    }}>
                        <Clock size={12} aria-hidden="true" /> {dueLabel}
                    </span>
                )}
                {overdue && t.status !== 'DONE' && (
                    <span style={{
                        display: 'inline-flex', alignItems: 'center', gap: 4,
                        color: 'var(--status-danger-fg)', fontWeight: 600,
                    }}>
                        <AlertTriangle size={12} aria-hidden="true" /> просрочена
                    </span>
                )}
                {recurrence && (
                    <span style={{
                        display: 'inline-flex', alignItems: 'center', gap: 4,
                        background: 'var(--color-sunken)', color: 'var(--color-ink-80)',
                        fontWeight: 600, padding: '2px 6px', borderRadius: 8,
                    }}>
                        <Repeat size={12} aria-hidden="true" /> {recurrenceLabel(recurrence)}
                    </span>
                )}
            </div>
        </div>
    );
}

/** Bottom-sheet showing the full task with edit + delete. */
function TaskDetailSheet({ task, assigneeName, onClose, onChange, onDelete, positions, onRecurringDone }: {
    task: AdminTask;
    assigneeName?: string;
    onClose: () => void;
    onChange: (t: AdminTask) => void;
    onDelete: (id: string) => void;
    positions: StaffPosition[];
    onRecurringDone: (t: AdminTask) => void;
}) {
    const { users } = useUserStore();
    const [busy, setBusy] = useState(false);
    const [pickAssignee, setPickAssignee] = useState(false);
    const [pickPosition, setPickPosition] = useState(false);
    const [pickParticipant, setPickParticipant] = useState(false);
    const { confirm } = useConfirmDialog();

    // 07.12: комментарии — и на телефоне. Сюда же попадают ответы на сообщения
    // бота о задаче, поэтому без этого блока переписка была видна только в Telegram.
    const [comments, setComments] = useState<AdminTaskComment[] | null>(null);
    const [commentsFailed, setCommentsFailed] = useState(false);
    const [commentsTry, setCommentsTry] = useState(0);
    const [newComment, setNewComment] = useState('');
    const [sending, setSending] = useState(false);
    useEffect(() => {
        let alive = true;
        setCommentsFailed(false);
        adminTasksApi.listComments(task.id)
            .then(list => { if (alive) setComments(list); })
            // Сбой загрузки — не «комментариев пока нет»: показываем ошибку и «Повторить».
            .catch(() => { if (alive) setCommentsFailed(true); });
        return () => { alive = false; };
    }, [task.id, commentsTry]);
    const sendComment = async () => {
        const text = newComment.trim();
        if (!text || sending) return;
        setSending(true);
        try {
            const created = await adminTasksApi.addComment(task.id, text);
            setComments(prev => [created, ...(prev || [])]);
            setNewComment('');
        } catch { toast.error('Не удалось отправить комментарий. Попробуйте ещё раз'); } finally { setSending(false); }
    };

    const assignable = useMemo(
        () => (users || []).filter(isAssignableUser).sort((a, b) => (a.name || '').localeCompare(b.name || '', 'ru')),
        [users],
    );
    const holderNames = (p: StaffPosition) => p.holderIds
        .map(id => (users || []).find(u => u.id === id)?.name)
        .filter(Boolean)
        .join(', ');

    const setStatus = async (status: TaskStatus) => {
        setBusy(true);
        try {
            const updated = await adminTasksApi.update(task.id, { status });
            onChange(updated);
            if (status === 'DONE' && task.status !== 'DONE') onRecurringDone(task);
        } catch { toast.error('Не удалось сменить статус. Попробуйте ещё раз'); } finally { setBusy(false); }
    };
    const setPriority = async (priority: TaskPriority) => {
        setBusy(true);
        try {
            const updated = await adminTasksApi.update(task.id, { priority });
            onChange(updated);
        } catch { toast.error('Не удалось сменить приоритет. Попробуйте ещё раз'); } finally { setBusy(false); }
    };
    const setAssignee = async (uid: string | null, name: string | null) => {
        setBusy(true);
        try {
            // null — снять исполнителя (раньше «Не назначен» до сервера не доходил).
            const updated = await adminTasksApi.update(task.id, { assigneeId: uid, assigneeName: name });
            onChange(updated);
            setPickAssignee(false);
        } catch { toast.error('Не удалось назначить исполнителя. Попробуйте ещё раз'); } finally { setBusy(false); }
    };
    const setPosition = async (positionId: string | null) => {
        setBusy(true);
        try {
            const updated = await adminTasksApi.update(task.id, { positionId });
            onChange(updated);
            setPickPosition(false);
        } catch { toast.error('Не удалось поменять должность. Попробуйте ещё раз'); } finally { setBusy(false); }
    };
    const setParticipants = async (next: { id: string; name: string }[]) => {
        setBusy(true);
        try {
            const updated = await adminTasksApi.update(task.id, { participants: next });
            onChange(updated);
            setPickParticipant(false);
        } catch { toast.error('Не удалось поменять участников. Попробуйте ещё раз'); } finally { setBusy(false); }
    };
    const setRecurrenceVal = async (rec: Recurrence | null) => {
        setBusy(true);
        try {
            const labels = withRecurrence(task.labels, rec);
            const updated = await adminTasksApi.update(task.id, { labels });
            onChange(updated);
        } catch { toast.error('Не удалось сохранить повтор. Попробуйте ещё раз'); } finally { setBusy(false); }
    };
    const setDeadline = async (day: string | null) => {
        setBusy(true);
        try {
            const deadline = day ? endOfDayIso(day) : null;
            const updated = await adminTasksApi.update(task.id, { deadline });
            onChange(updated);
        } catch { toast.error('Не удалось поменять срок. Попробуйте ещё раз'); } finally { setBusy(false); }
    };
    const currentRecurrence = getRecurrence(task);
    const remove = async () => {
        const ok = await confirm({
            title: 'Удалить задачу?',
            body: `«${task.title}» удалится у всей команды. Вернуть её не получится.`,
            confirmLabel: 'Удалить задачу',
            cancelLabel: 'Оставить',
            tone: 'danger',
        });
        if (!ok) return;
        setBusy(true);
        try {
            await adminTasksApi.delete(task.id);
            onDelete(task.id);
            onClose();
            toast.success('Задача удалена');
        } catch { toast.error('Не удалось удалить задачу. Попробуйте ещё раз'); } finally { setBusy(false); }
    };

    if (pickAssignee) {
        // Выбор исполнителя — шаг внутри шторки: «Закрыть» возвращает к задаче.
        return (
            <Sheet open onClose={() => setPickAssignee(false)} title="Кому назначить">
                <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                    <button
                        onClick={() => setAssignee(null, null)}
                        disabled={busy}
                        aria-pressed={!task.assigneeId}
                        style={pickerListItem(!task.assigneeId)}
                    >
                        Не назначен
                    </button>
                    {assignable.map(u => (
                            <button
                                key={u.id}
                                onClick={() => setAssignee(u.id, u.name || u.email)}
                                disabled={busy}
                                aria-pressed={task.assigneeId === u.id}
                                style={pickerListItem(task.assigneeId === u.id)}
                            >
                                <span>{u.name || u.email}</span>
                                {u.role && <span style={{ fontSize: 12, fontWeight: 400 }}>{ROLE_LABEL[u.role] ?? 'Другая роль'}</span>}
                            </button>
                        ))}
                </div>
            </Sheet>
        );
    }

    if (pickPosition) {
        return (
            <Sheet open onClose={() => setPickPosition(false)} title="Должность">
                <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                    <button
                        onClick={() => setPosition(null)}
                        disabled={busy}
                        aria-pressed={!task.positionId}
                        style={pickerListItem(!task.positionId)}
                    >
                        Без должности
                    </button>
                    {positions.map(p => (
                        <button
                            key={p.id}
                            onClick={() => setPosition(p.id)}
                            disabled={busy}
                            aria-pressed={task.positionId === p.id}
                            style={pickerListItem(task.positionId === p.id)}
                        >
                            <span>{p.title}</span>
                            <span style={{ fontSize: 12, fontWeight: 400 }}>{holderNames(p) || 'пока никого'}</span>
                        </button>
                    ))}
                </div>
                {positions.length === 0 && (
                    <div style={{ fontSize: 14, color: 'var(--color-ink-60)', marginTop: 12, lineHeight: 1.45 }}>
                        Должностей пока нет. Их заводит владелец или старший администратор на компьютере:
                        «Задачи» → «Должности».
                    </div>
                )}
            </Sheet>
        );
    }

    if (pickParticipant) {
        const taken = new Set((task.participants || []).map(x => x.id));
        const free = assignable.filter(u => !taken.has(u.id));
        return (
            <Sheet open onClose={() => setPickParticipant(false)} title="Добавить участника">
                <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                    {free.map(u => (
                        <button
                            key={u.id}
                            onClick={() => setParticipants([...(task.participants || []), { id: u.id, name: u.name || u.email }])}
                            disabled={busy}
                            style={pickerListItem(false)}
                        >
                            <span>{u.name || u.email}</span>
                            {u.role && <span style={{ fontSize: 12, fontWeight: 400 }}>{ROLE_LABEL[u.role] ?? 'Другая роль'}</span>}
                        </button>
                    ))}
                </div>
                {free.length === 0 && (
                    <div style={{ fontSize: 14, color: 'var(--color-ink-60)' }}>Все сотрудники уже в задаче.</div>
                )}
            </Sheet>
        );
    }

    return (
        <Sheet open onClose={onClose} title={task.title}>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                {task.number != null && (
                    <div className="num-inline" style={{ fontSize: 12, color: 'var(--color-ink-60)', marginBottom: -8 }}>
                        Задача №{task.number}
                    </div>
                )}
                {task.description && (
                    <div style={{ fontSize: 14, color: 'var(--color-ink-80)', whiteSpace: 'pre-wrap', lineHeight: 1.45 }}>
                        {task.description}
                    </div>
                )}

                {/* Status row */}
                <div>
                    <div style={fieldLabel}>Статус</div>
                    <Segmented<TaskStatus>
                        aria-label="Статус"
                        options={(['TODO', 'IN_PROGRESS', 'DONE'] as const).map(s => ({ value: s, label: statusLabel(s), disabled: busy }))}
                        value={task.status}
                        onChange={s => { if (s !== task.status) setStatus(s); }}
                    />
                </div>

                {/* Priority row */}
                <div>
                    <div style={fieldLabel}>Приоритет</div>
                    <Segmented<TaskPriority>
                        aria-label="Приоритет"
                        options={PRIORITY_OPTIONS.map(o => ({ ...o, disabled: busy }))}
                        value={task.priority}
                        onChange={p => { if (p !== task.priority) setPriority(p); }}
                    />
                </div>

                {/* Должность: задачу получают все, кто её сейчас занимает. */}
                <div>
                    <div style={fieldLabel}>Должность</div>
                    <button onClick={() => setPickPosition(true)} aria-label={`Должность: ${task.positionName || 'без должности'}. Изменить`} style={pickerButton}>
                        <span>{task.positionName || 'Без должности'}</span>
                        <ChevronDown size={16} color={COLOR.ink60} aria-hidden="true" />
                    </button>
                    {task.positionName && (
                        <div style={{ fontSize: 12, color: 'var(--color-ink-60)', marginTop: 6, lineHeight: 1.4 }}>
                            {task.assigneeId
                                ? `Задачу ведёт ${assigneeName || 'исполнитель'}. Снимете исполнителя — она вернётся всем, кто на этой должности.`
                                : 'Задачу видят все, кто сейчас на этой должности. Кто возьмёт её в работу — станет исполнителем.'}
                        </div>
                    )}
                </div>

                {/* Assignee */}
                <div>
                    <div style={fieldLabel}>Исполнитель</div>
                    <button onClick={() => setPickAssignee(true)} aria-label={`Исполнитель: ${assigneeName || 'не назначен'}. Изменить`} style={pickerButton}>
                        <span>{assigneeName || (task.positionName ? 'Пока никто не взял' : 'Не назначен')}</span>
                        <ChevronDown size={16} color={COLOR.ink60} aria-hidden="true" />
                    </button>
                </div>

                {/* Участники: им бот пишет о ходе задачи. */}
                <div>
                    <div style={fieldLabel}>Участники</div>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                        {(task.participants || []).map(person => (
                            <div key={person.id} style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, minHeight: 44 }}>
                                <span style={{ fontSize: 16 }}>{person.name}</span>
                                <Button
                                    variant="quiet"
                                    size="sm"
                                    disabled={busy}
                                    icon={<X size={16} aria-hidden="true" />}
                                    aria-label={`Убрать участника ${person.name}`}
                                    onClick={() => setParticipants((task.participants || []).filter(x => x.id !== person.id))}
                                >
                                    Убрать
                                </Button>
                            </div>
                        ))}
                    </div>
                    <Button variant="secondary" size="touch" disabled={busy} icon={<Plus size={16} aria-hidden="true" />} onClick={() => setPickParticipant(true)}>
                        Добавить участника
                    </Button>
                    <div style={{ fontSize: 12, color: 'var(--color-ink-60)', marginTop: 6, lineHeight: 1.4 }}>
                        Участникам бот пишет о ходе задачи: взяли в работу, закрыли, оставили комментарий.
                    </div>
                </div>

                {/* Recurrence */}
                <div>
                    <div style={fieldLabel}>Повтор</div>
                    <div role="group" aria-label="Повтор" style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                        {RECURRENCE_OPTIONS.map(([rec, label]) => (
                            <Chip
                                key={String(rec)}
                                selected={currentRecurrence === rec}
                                disabled={busy}
                                onClick={() => setRecurrenceVal(rec)}
                            >
                                {label}
                            </Chip>
                        ))}
                    </div>
                    {currentRecurrence && (
                        <div style={{ fontSize: 12, color: 'var(--color-ink-60)', marginTop: 6 }}>
                            Когда отметите задачу сделанной, следующая создастся сама — с тем же ответственным и сдвинутым сроком.
                        </div>
                    )}
                </div>

                {/* Срок — можно поменять с телефона (ревью 09.11, №19). */}
                <div>
                    <div style={fieldLabel}>Срок</div>
                    {task.deadline && (
                        <div style={{ fontSize: 14, color: isOverdue(task) ? 'var(--status-danger-fg)' : 'var(--color-ink)', fontWeight: 600, marginBottom: 6 }}>
                            {formatDateLabel(new Date(task.deadline), { capitalize: true })}
                            {isOverdue(task) && <span style={{ marginLeft: 8 }}>· просрочена</span>}
                        </div>
                    )}
                    <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                        <input
                            type="date"
                            aria-label={task.deadline ? 'Перенести срок' : 'Поставить срок'}
                            value={task.deadline ? localDayKey(new Date(task.deadline)) : ''}
                            disabled={busy}
                            onChange={e => { if (e.target.value) setDeadline(e.target.value); }}
                            style={dateInputStyle}
                        />
                        {task.deadline && (
                            <Button variant="secondary" size="touch" disabled={busy} onClick={() => setDeadline(null)}>
                                Без срока
                            </Button>
                        )}
                    </div>
                </div>

                <div style={{ fontSize: 12, color: 'var(--color-ink-60)' }}>
                    Создал: {task.createdByName} · {formatDayMonth(new Date(task.createdAt))}, {formatTime(new Date(task.createdAt))}
                    {task.status === 'DONE' && task.completedByName && <><br />Закрыл(а): {task.completedByName}</>}
                </div>

                {/* Delete */}
                <Button
                    variant="quiet"
                    disabled={busy}
                    icon={<Trash2 size={16} aria-hidden="true" />}
                    onClick={remove}
                    style={{ color: 'var(--status-danger-fg)', alignSelf: 'flex-start', paddingLeft: 0 }}
                >
                    Удалить задачу
                </Button>

                {/* Комментарии */}
                <div style={{ borderTop: '1px solid var(--color-ink-08)', paddingTop: 12 }}>
                    <div style={fieldLabel}>Комментарии</div>
                    <div style={{ display: 'flex', gap: 8, alignItems: 'flex-end' }}>
                        <TextArea
                            value={newComment}
                            onChange={e => setNewComment(e.target.value)}
                            aria-label="Комментарий"
                            placeholder="Написать комментарий"
                            rows={2}
                            style={{ flex: 1 }}
                        />
                        <Button
                            size="touch"
                            loading={sending}
                            disabled={!newComment.trim()}
                            icon={<Send size={16} aria-hidden="true" />}
                            aria-label="Отправить комментарий"
                            onClick={sendComment}
                        />
                    </div>
                    <div style={{ marginTop: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
                        {commentsFailed && (
                            <ErrorBar message="Не удалось загрузить комментарии" onRetry={() => setCommentsTry(n => n + 1)} />
                        )}
                        {comments === null && !commentsFailed && <SkeletonList count={2} label="Загружаем комментарии" cardHeight={48} />}
                        {comments !== null && !commentsFailed && comments.length === 0 && (
                            <div style={{ fontSize: 14, color: 'var(--color-ink-60)', lineHeight: 1.45 }}>
                                Комментариев пока нет. Ответ на сообщение бота о задаче тоже появится здесь.
                            </div>
                        )}
                        {(comments || []).map(c => (
                            <div key={c.id} style={{ background: 'var(--color-sunken)', borderRadius: 8, padding: '8px 12px' }}>
                                <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: 12, color: 'var(--color-ink-60)' }}>
                                    <span style={{ fontWeight: 600, color: 'var(--color-ink)' }}>{c.authorName}</span>
                                    <span className="num-inline">{formatDayMonth(new Date(c.createdAt))}, {formatTime(new Date(c.createdAt))}</span>
                                </div>
                                <div style={{ fontSize: 14, whiteSpace: 'pre-wrap', lineHeight: 1.45, marginTop: 2 }}>{c.text}</div>
                            </div>
                        ))}
                    </div>
                </div>

                <div style={{ fontSize: 12, color: 'var(--color-ink-60)' }}>
                    Чек-листы и файлы удобнее вести на компьютере.
                </div>
            </div>
        </Sheet>
    );
}

/** Compact create-task form. Title + assignee + deadline chip + priority. */
function CreateTaskSheet({ onClose, onCreated, positions }: {
    onClose: () => void;
    onCreated: (t: AdminTask) => void;
    positions: StaffPosition[];
}) {
    const { users, currentUser } = useUserStore();
    const [title, setTitle] = useState('');
    const [description, setDescription] = useState('');
    // «Кому»: id человека, «pos:<id>» — должность, '' — никому.
    const [target, setTarget] = useState<string>(currentUser?.id ?? '');
    const positionId = target.startsWith('pos:') ? target.slice(4) : null;
    const assigneeId = target && !positionId ? target : null;
    const [deadlinePreset, setDeadlinePreset] = useState<'today' | 'tomorrow' | 'week' | 'none' | 'custom'>('none');
    const [customDay, setCustomDay] = useState('');
    const [priority, setPriority] = useState<TaskPriority>('MEDIUM');
    const [recurrence, setRecurrence] = useState<Recurrence | null>(null);
    const [busy, setBusy] = useState(false);
    // Фокус сразу в поле заголовка (шторка сама ставит фокус на себя).
    const titleRef = useRef<HTMLInputElement>(null);

    const deadline = useMemo(() => {
        if (deadlinePreset === 'none') return null;
        if (deadlinePreset === 'custom') return customDay ? new Date(endOfDayIso(customDay)) : null;
        const d = new Date();
        d.setHours(23, 59, 0, 0);
        if (deadlinePreset === 'tomorrow') d.setDate(d.getDate() + 1);
        if (deadlinePreset === 'week') d.setDate(d.getDate() + 7);
        return d;
    }, [deadlinePreset, customDay]);

    const submit = async () => {
        if (!title.trim()) {
            toast.error('Введите заголовок задачи');
            return;
        }
        setBusy(true);
        try {
            const assignee = assigneeId ? (users || []).find(u => u.id === assigneeId) : null;
            // Backend's AdminTaskCreate has stricter defaults than the
            // optional-everywhere frontend payload — empty arrays for
            // participants/labels/checklist/attachments and an empty string
            // (not undefined) for description when not set. Sending undefined
            // makes the snake_case transformer drop the key entirely; the
            // backend Pydantic model handles that fine for non-required
            // fields, but we send explicit defaults to make the payload
            // deterministic and easier to debug.
            const created = await adminTasksApi.create({
                title: title.trim(),
                description: description.trim(),
                priority,
                status: 'TODO',
                assigneeId: assigneeId ?? undefined,
                assigneeName: assignee?.name ?? assignee?.email ?? undefined,
                positionId: positionId ?? undefined,
                deadline: deadline ? deadline.toISOString() : undefined,
                labels: recurrence ? withRecurrence([], recurrence) : [],
                participants: [],
                checklist: [],
                attachments: [],
                sortOrder: 0,
            });
            onCreated(created);
        } catch (e: any) {
            // Surface validation errors verbatim — Pydantic 422 returns an
            // array of issues; default toast was eating those and showing
            // a generic message that hid the real problem.
            const detail = e?.response?.data?.detail;
            const msg = typeof detail === 'string'
                ? detail
                : Array.isArray(detail)
                    ? detail.map((d: any) => `${(d.loc || []).slice(-1).join('')}: ${d.msg}`).join('; ')
                    : 'Не удалось создать задачу. Попробуйте ещё раз';
            toast.error(msg, { duration: 7000 });
            console.error('[task create]', e?.response?.data ?? e);
        } finally { setBusy(false); }
    };

    // Tasks are admin-team workflow only — assignee picker shows just admins,
    // owners, and senior admins. Specialists/clients aren't task targets here.
    const sortedUsers = useMemo(() => {
        return [...(users || [])]
            .filter(isAssignableUser)
            .sort((a, b) => (a.name || '').localeCompare(b.name || '', 'ru'));
    }, [users]);

    return (
        <Sheet
            open
            onClose={onClose}
            title="Новая задача"
            initialFocus={titleRef}
            footer={
                <Button block loading={busy} disabled={!title.trim()} onClick={submit}>
                    Создать задачу
                </Button>
            }
        >
            <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                <Field label="Заголовок">
                    <Input
                        ref={titleRef}
                        value={title}
                        onChange={e => setTitle(e.target.value)}
                        placeholder="Что нужно сделать?"
                    />
                </Field>

                <Field label="Описание" optional>
                    <TextArea
                        value={description}
                        onChange={e => setDescription(e.target.value)}
                        placeholder="Детали"
                        rows={3}
                    />
                </Field>

                <Field
                    label="Кому"
                    hint={positionId
                        ? 'Задачу получат все, кто сейчас на этой должности. Сменится человек — задача останется.'
                        : !target ? 'Без исполнителя задача уйдёт в рабочий чат: «кто возьмёт?»' : undefined}
                >
                    <Select value={target} onChange={e => setTarget(e.target.value)}>
                        <option value="">Не назначать</option>
                        {positions.length > 0 && (
                            <optgroup label="Должность">
                                {positions.map(p => <option key={p.id} value={`pos:${p.id}`}>{p.title}</option>)}
                            </optgroup>
                        )}
                        <optgroup label="Человек">
                            {sortedUsers.map(u => (
                                <option key={u.id} value={u.id}>
                                    {u.name || u.email}
                                    {u.id === currentUser?.id ? ' (мне)' : ''}
                                </option>
                            ))}
                        </optgroup>
                    </Select>
                </Field>

                <div>
                    <div style={fieldLabel}>Срок</div>
                    <div role="group" aria-label="Срок" style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                        {([
                            ['none', 'Без срока'],
                            ['today', 'Сегодня'],
                            ['tomorrow', 'Завтра'],
                            ['week', 'Через неделю'],
                            ['custom', 'Дата…'],
                        ] as Array<['today' | 'tomorrow' | 'week' | 'none' | 'custom', string]>).map(([id, label]) => (
                            <Chip
                                key={id}
                                selected={deadlinePreset === id}
                                onClick={() => setDeadlinePreset(id)}
                            >
                                {label}
                            </Chip>
                        ))}
                    </div>
                    {deadlinePreset === 'custom' && (
                        <input
                            type="date"
                            aria-label="Дата срока"
                            value={customDay}
                            min={localDayKey(new Date())}
                            onChange={e => setCustomDay(e.target.value)}
                            style={{ ...dateInputStyle, marginTop: 8, width: '100%' }}
                        />
                    )}
                </div>

                <div>
                    <div style={fieldLabel}>Приоритет</div>
                    <Segmented<TaskPriority>
                        aria-label="Приоритет"
                        options={PRIORITY_OPTIONS}
                        value={priority}
                        onChange={setPriority}
                    />
                </div>

                {/* Recurrence — turns the task into a "regular" one. When the
                    new task is marked DONE, the next occurrence is auto-created. */}
                <div>
                    <div style={fieldLabel}>Повтор</div>
                    <div role="group" aria-label="Повтор" style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                        {RECURRENCE_OPTIONS.map(([rec, label]) => (
                            <Chip
                                key={String(rec)}
                                selected={recurrence === rec}
                                onClick={() => setRecurrence(rec)}
                            >
                                {label}
                            </Chip>
                        ))}
                    </div>
                    {recurrence && (
                        <div style={{ fontSize: 12, color: 'var(--color-ink-60)', marginTop: 6, lineHeight: 1.4 }}>
                            Когда отметите эту задачу сделанной, следующая создастся сама.
                            Срок сдвинется: {recurrenceLabel(recurrence).toLowerCase()}.
                        </div>
                    )}
                </div>
            </div>
        </Sheet>
    );
}

// ─── helpers ──────────────────────────────────────────────────────
/** «2026-11-12» — день по часам телефона (срок задачи — локальный конец дня). */
function localDayKey(d: Date): string {
    const p = (n: number) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/** Конец выбранного дня (23:59 по часам телефона) — как у «Сегодня / Завтра». */
function endOfDayIso(day: string): string {
    const [y, m, d] = day.split('-').map(Number);
    return new Date(y, m - 1, d, 23, 59, 0, 0).toISOString();
}

const dateInputStyle: React.CSSProperties = {
    flex: 1, minHeight: 44, padding: '0 12px', borderRadius: 8,
    border: '1px solid var(--color-ink-20)', background: 'var(--color-card)',
    fontSize: 16, fontFamily: 'inherit', color: 'var(--color-ink)',
};

function isOverdue(t: AdminTask): boolean {
    if (t.status === 'DONE') return false;
    if (!t.deadline) return false;
    return new Date(t.deadline).getTime() < Date.now();
}

/** Статусы задач — свой набор (не брони и не сессии), поэтому здесь, а не
 *  в src/design/statuses.ts. */
function statusLabel(s: string): string {
    return s === 'TODO' ? 'Открыта' : s === 'IN_PROGRESS' ? 'В работе' : 'Сделано';
}
function statusIcon(s: string) {
    return s === 'TODO' ? Circle : s === 'IN_PROGRESS' ? CircleDot : CircleCheck;
}

function humanizeDeadline(d: Date): string {
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    const tomorrow = new Date(today.getTime() + 86400000);
    const dDay = new Date(d);
    dDay.setHours(0, 0, 0, 0);
    const ms = dDay.getTime() - today.getTime();
    if (ms < 0) return `до ${formatDayMonth(d)}`;
    if (dDay.getTime() === today.getTime()) return 'до сегодня';
    if (dDay.getTime() === tomorrow.getTime()) return 'до завтра';
    if (ms < 7 * 86400000) return `до ${formatDateLabel(d)}`;
    return `до ${formatDayMonth(d)}`;
}

/** Строка-кнопка «открыть выбор» в карточке задачи (должность, исполнитель). */
const pickerButton: React.CSSProperties = {
    width: '100%',
    minHeight: 44,
    background: 'var(--color-card)',
    border: '1px solid var(--color-ink-20)',
    borderRadius: 8,
    padding: '10px 12px',
    fontSize: 16,
    fontFamily: 'inherit',
    color: 'var(--color-ink)',
    cursor: 'pointer',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
};

const fieldLabel: React.CSSProperties = {
    fontSize: 14, fontWeight: 600,
    color: 'var(--color-ink)',
    marginBottom: 8,
};

function statusPill(s: string): React.CSSProperties {
    const map: Record<string, { bg: string; fg: string }> = {
        TODO: { bg: 'var(--status-muted-bg)', fg: 'var(--status-muted-fg)' },
        // «В работе» — info (идёт), а не янтарь: янтарь в системе значит «ждём» (09.11 фаза 3).
        IN_PROGRESS: { bg: 'var(--status-info-bg)', fg: 'var(--status-info-fg)' },
        DONE: { bg: 'var(--status-ok-bg)', fg: 'var(--status-ok-fg)' },
    };
    const c = map[s] || map.TODO;
    return {
        background: c.bg,
        color: c.fg,
        borderRadius: 8,
        padding: '4px 8px',
        fontSize: 12,
        fontWeight: 600,
        whiteSpace: 'nowrap',
        display: 'inline-flex',
        alignItems: 'center',
        gap: 4,
    };
}

function pickerListItem(active: boolean): React.CSSProperties {
    return {
        background: active ? 'var(--color-accent-soft)' : 'var(--color-card)',
        color: 'var(--color-ink)',
        border: active ? '1px solid var(--color-accent)' : '1px solid var(--color-ink-10)',
        borderRadius: 8,
        padding: '12px 14px',
        minHeight: 48,
        fontSize: 16,
        fontWeight: active ? 600 : 500,
        cursor: 'pointer',
        fontFamily: 'inherit',
        textAlign: 'left',
        display: 'flex',
        justifyContent: 'space-between',
        alignItems: 'center',
        gap: 10,
    };
}
