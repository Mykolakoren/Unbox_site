import type { AdminTask } from '../../../api/adminTasks';

/**
 * Recurrence is encoded as a magic label `regular:<period>` on the task's
 * `labels[]` array. This avoids a backend schema migration — the existing
 * AdminTask model already carries free-form labels.
 *
 * Когда повторяющуюся задачу закрывают, следующую заводит СЕРВЕР
 * (services/task_notify.spawn_next) — с сайта, с телефона и из бота одинаково.
 * Экраны её не создают: иначе задач стало бы две. Закрытая остаётся в «Готово».
 *
 * Periods supported: daily / weekly / biweekly / monthly. Anything else
 * is treated as no-recurrence.
 */
export type Recurrence = 'daily' | 'weekly' | 'biweekly' | 'monthly';

const PREFIX = 'regular:';

export function getRecurrence(task: Pick<AdminTask, 'labels'>): Recurrence | null {
    const labels = task.labels || [];
    for (const l of labels) {
        if (typeof l === 'string' && l.startsWith(PREFIX)) {
            const v = l.slice(PREFIX.length);
            if (v === 'daily' || v === 'weekly' || v === 'biweekly' || v === 'monthly') return v;
        }
    }
    return null;
}

export function withRecurrence(labels: string[] | undefined, recurrence: Recurrence | null): string[] {
    const cleaned = (labels || []).filter(l => !(typeof l === 'string' && l.startsWith(PREFIX)));
    return recurrence ? [...cleaned, `${PREFIX}${recurrence}`] : cleaned;
}

export function recurrenceLabel(r: Recurrence): string {
    return r === 'daily' ? 'Ежедневно'
        : r === 'weekly' ? 'Еженедельно'
        : r === 'biweekly' ? 'Раз в 2 недели'
        : 'Ежемесячно';
}
