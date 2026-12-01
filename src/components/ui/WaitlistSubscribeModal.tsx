import { useMemo, useState, type ReactNode } from 'react';
import { MapPin, Clock } from 'lucide-react';
import { toast } from 'sonner';
import { format } from 'date-fns';
import { waitlistApi } from '../../api/waitlist';
import { formatDateLabel, formatTimeRange } from '../../utils/format';
import { Sheet } from './Sheet';
import { Button } from './Button';
import { Chip } from './Chip';
import { useUserStore } from '../../store/userStore';
import { toastApiError } from '../../utils/errors';

interface Props {
    isOpen: boolean;
    onClose: () => void;
    resourceId: string;
    resourceName: string;
    locationName?: string | null;
    date: Date;
    startTime: string;     // "HH:mm"
    endTime: string;       // "HH:mm"
    /** Optional sub-line shown in italics under the body — caller can
     *  explain that we'll alert about ANY cabinet at this branch. */
    extraNote?: ReactNode;
    /** Fired after the POST resolves successfully. Useful for the parent
     *  to refresh the user's subscription list, etc. */
    onSubscribed?: () => void;
}

/** Окно «Время занято — сообщить, когда освободится?» (шахматки мастера
 *  брони, /dashboard/bookings, CRM, админки). Тап по занятому слоту →
 *  окно с данными слота, «Уведомить меня» → POST /waitlist/.
 *
 *  Wave 1: на общей шторке Sheet (снизу на телефоне, по центру на
 *  компьютере, Esc, фокус внутри, кнопки всегда видны), токены вместо
 *  оранжевого/серого, обращение на «вы». Пока идёт запрос — окно не
 *  закрывается и кнопки заблокированы.
 *
 *  Шаг 4 плана мобильной брони (30.11): «с допуском» — человек может расширить
 *  ожидание на час в обе стороны или на весь день (сервер и так сообщает о любом
 *  пересечении с этим отрезком); честная строка «уведомление время не держит»;
 *  если Telegram не привязан — говорим, где уведомление всё-таки появится. */

type Reach = 'exact' | 'around' | 'day';
const DAY_OPEN = 9 * 60;
const DAY_CLOSE = 22 * 60;
const toMin = (hhmm: string) => { const [h, m] = hhmm.split(':').map(Number); return (h || 0) * 60 + (m || 0); };
const toHHMM = (min: number) => `${String(Math.floor(min / 60)).padStart(2, '0')}:${String(min % 60).padStart(2, '0')}`;

/** Отрезок ожидания под выбранный допуск (в пределах рабочего дня 9:00–22:00).
 *  Допуск только расширяет: если само время раньше 9:00 или позже 22:00, отрезок
 *  не должен оказаться уже него (ревизия 01.12). */
function waitlistWindow(startTime: string, endTime: string, reach: Reach): { start: string; end: string } {
    const s0 = toMin(startTime);
    const e0 = toMin(endTime);
    if (reach === 'day') return { start: toHHMM(Math.min(s0, DAY_OPEN)), end: toHHMM(Math.max(e0, DAY_CLOSE)) };
    if (reach === 'around') {
        return {
            start: toHHMM(Math.min(s0, Math.max(DAY_OPEN, s0 - 60))),
            end: toHHMM(Math.max(e0, Math.min(DAY_CLOSE, e0 + 60))),
        };
    }
    return { start: startTime, end: endTime };
}

export function WaitlistSubscribeModal({
    isOpen, onClose,
    resourceId, resourceName, locationName,
    date, startTime, endTime,
    extraNote, onSubscribed,
}: Props) {
    const [submitting, setSubmitting] = useState(false);
    const [reach, setReach] = useState<Reach>('exact');
    // Окно на шахматках смонтировано всегда: без сброса выбранное «любое время в
    // этот день» залипало бы на следующий слот (ревизия 01.12). Сбрасываем при
    // каждом открытии — прямо в отрисовке, без эффекта.
    const [wasOpen, setWasOpen] = useState(isOpen);
    if (wasOpen !== isOpen) {
        setWasOpen(isOpen);
        if (isOpen) setReach('exact');
    }
    const win = useMemo(() => waitlistWindow(startTime, endTime, reach), [startTime, endTime, reach]);
    // Привязан ли бот: telegramId — числовой номер чата (как в профиле).
    const telegramId = useUserStore(s => s.currentUser?.telegramId);
    const hasTelegram = !!telegramId && /^\d+$/.test(String(telegramId));

    const submit = async () => {
        if (submitting) return;
        setSubmitting(true);
        try {
            await waitlistApi.addToWaitlist({
                resourceId,
                date: format(date, "yyyy-MM-dd'T'00:00:00"),
                startTime: win.start,
                endTime: win.end,
            });
            toast.success('Подписка оформлена. Сообщим, как только освободится.');
            onSubscribed?.();
            onClose();
        } catch (err: any) {
            toastApiError(err, 'Не удалось подписаться. Попробуйте ещё раз.');
        } finally {
            setSubmitting(false);
        }
    };

    return (
        <Sheet
            open={isOpen}
            onClose={onClose}
            dismissible={!submitting}
            width={400}
            title="Сообщить, когда освободится?"
            description={hasTelegram
                ? 'Пришлём сообщение в Telegram, как только этот или другой кабинет в этом центре освободится в выбранное время.'
                : 'Как только этот или другой кабинет в этом центре освободится в выбранное время, появится уведомление на сайте (колокольчик).'}
            footer={
                <>
                    <Button block loading={submitting} onClick={() => { void submit(); }}>
                        {submitting ? 'Подписываем…' : 'Уведомить меня'}
                    </Button>
                    <Button variant="secondary" block onClick={onClose} disabled={submitting}>
                        Не нужно
                    </Button>
                </>
            }
        >
            <div className="space-y-2 text-small">
                <div className="flex items-start gap-2">
                    <MapPin size={16} className="text-ink-60 shrink-0 mt-0.5" aria-hidden="true" />
                    <div className="min-w-0">
                        <div className="font-semibold text-ink truncate">{resourceName}</div>
                        {locationName && <div className="text-caption text-ink-60">{locationName}</div>}
                    </div>
                </div>
                <div className="flex items-center gap-2">
                    <Clock size={16} className="text-ink-60 shrink-0" aria-hidden="true" />
                    <div className="text-ink">
                        <span className="font-semibold">{formatDateLabel(date, { capitalize: true })}</span>
                        <span className="text-ink-60">, </span>
                        <span className="num font-semibold">{formatTimeRange(win.start, win.end)}</span>
                    </div>
                </div>
            </div>

            <div className="mt-4">
                <div className="text-caption text-ink-60 mb-2">Какое время подойдёт</div>
                <div className="ui-chip-row" role="group" aria-label="Какое время подойдёт">
                    {([['exact', 'Только это время'], ['around', 'На час раньше или позже'], ['day', 'Любое время в этот день']] as Array<[Reach, string]>).map(([id, label]) => (
                        <Chip key={id} selected={reach === id} disabled={submitting} onClick={() => setReach(id)}>{label}</Chip>
                    ))}
                </div>
            </div>

            <p className="mt-3 text-small text-ink-60 leading-snug">
                Мы только сообщим: кабинет за вами не закрепляется — он достанется тому, кто забронирует первым.
                {!hasTelegram && ' Чтобы узнать сразу, привяжите Telegram в профиле.'}
            </p>

            {/* Пояснение вызывающего экрана написано про «это же время» — при
                расширенном допуске оно спорило бы с выбранным чипом. */}
            {extraNote && reach === 'exact' && (
                <div className="mt-3 text-caption text-ink-80 bg-sunken rounded-lg px-3 py-2 leading-snug">
                    {extraNote}
                </div>
            )}
        </Sheet>
    );
}
