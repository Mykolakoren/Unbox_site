import { useEffect, useMemo, useRef, useState } from 'react';
import { addDays, format as fmtDate } from 'date-fns';
import { toast } from 'sonner';
import { bookingsApi } from '../../api/bookings';
import type { BookingHistoryItem } from '../../store/types';
import { COLOR, STATUS, TEXT } from '../../design/tokens';
import { formatDateLabel, formatGel } from '../../utils/format';
import { ruPlural } from '../../utils/plural';
import { toastApiError } from '../../utils/errors';
import { Sheet } from '../../components/ui/Sheet';
import { Button } from '../../components/ui/Button';
import { Field, Input } from '../../components/ui/Field';
import { ChoiceCard, ChoiceGroup } from '../../components/ui/ChoiceCard';
import { Chip } from '../../components/ui/Chip';
import { Switch } from '../../components/ui/Switch';
import { bookingPlace, bookingStartDate, bookingTimeRange, isLiveBooking } from './bookingView';
import { skipPreview, skipTotalText, type SkipPreview } from './refundText';
import { hoursUntilBookingStart } from '../../utils/subscription';

/* «Пропустить» — неделю серии или отпуск (шаг 3 плана мобильной брони, 30.11).
 *
 * Зачем: за 90 дней люди 271 раз отменяли отдельные брони внутри серии по одной,
 * а «отпуск» клиента админы снимали вручную. Здесь это одно действие: период →
 * список броней с тем, что будет с оплатой, → «Пропустить».
 *
 * Правила — обычной отмены (решение владельца 28.11, без новых льгот): бронь
 * меньше чем за сутки отменить нельзя — она в списке серая и с причиной.
 * «Пропустить» — НЕ пауза: бронь отменяется и сама не вернётся. Это сказано в
 * описании, на кнопке («Отменить N броней») и в сообщении после (ревизия
 * удобства 30.11: «пропустить» читали как «поставить на паузу»). Сервер
 * (POST /bookings/skip) отменяет каждую бронь той же функцией, что одиночная
 * отмена, и присылает одно итоговое сообщение вместо N. */

const WEEKDAY_SERIES = ['по воскресеньям', 'по понедельникам', 'по вторникам', 'по средам', 'по четвергам', 'по пятницам', 'по субботам'];

const isSeriesBooking = (b: BookingHistoryItem) => !!(b as { recurringGroupId?: string }).recurringGroupId;

function dayKey(b: BookingHistoryItem): string {
    const d = b.date instanceof Date ? b.date : new Date(b.date as unknown as string);
    return isNaN(d.getTime()) ? '' : fmtDate(d, 'yyyy-MM-dd');
}

export function SkipSheet({ open, onClose, bookings, anchor = null, canCancelLate = false, onDone }: {
    open: boolean;
    onClose: () => void;
    /** Все свои брони (экран передаёт как есть — лишнее отберём сами). */
    bookings: BookingHistoryItem[];
    /** Открыли из брони: по умолчанию пропускаем только её. */
    anchor?: BookingHistoryItem | null;
    /** Админ свою бронь отменяет и меньше чем за сутки (как на сервере). */
    canCancelLate?: boolean;
    /** После ответа сервера: какие брони отменены и всё ли прошло. */
    onDone?: (result: { cancelledIds: string[]; allDone: boolean }) => void | Promise<void>;
}) {
    const todayKey = fmtDate(new Date(), 'yyyy-MM-dd');
    const anchorDay = anchor ? dayKey(anchor) : '';
    const groupId = (anchor as { recurringGroupId?: string } | null)?.recurringGroupId ?? null;

    const [from, setFrom] = useState(anchorDay || todayKey);
    const [to, setTo] = useState(anchorDay || fmtDate(addDays(new Date(), 6), 'yyyy-MM-dd'));
    // Из брони серии по умолчанию показываем только её серию; для отпуска выключают.
    const [onlySeries, setOnlySeries] = useState(!!groupId);
    const [picked, setPicked] = useState<Set<string>>(() => new Set(anchor ? [anchor.id] : []));
    const [busy, setBusy] = useState(false);
    const [failed, setFailed] = useState<Array<{ id: string; reason: string }>>([]);

    // true — период меняли руками (или шторка открыта без брони-якоря): тогда
    // отмечаем всё, что попало в период.
    const touched = useRef(!anchor);
    // true — галочки ставили руками. Тогда список, обновившийся сам (после
    // частичного отказа сервера или фоновой подгрузки), выбор не трогает: иначе
    // человек нажал бы «Отменить N броней» с отметками, которых уже не видит.
    // Смена периода снова отмечает всё — она сбрасывает этот флаг.
    const manual = useRef(false);
    const listRef = useRef<HTMLDivElement>(null);
    // Шторку открывают заново с другой бронью — начинаем с чистого листа.
    const openedFor = useRef<string | null>(null);
    useEffect(() => {
        if (!open) { openedFor.current = null; return; }
        const key = anchor?.id ?? 'period';
        if (openedFor.current === key) return;
        openedFor.current = key;
        setFrom(anchorDay || todayKey);
        setTo(anchorDay || fmtDate(addDays(new Date(), 6), 'yyyy-MM-dd'));
        setOnlySeries(!!groupId);
        setPicked(new Set(anchor ? [anchor.id] : []));
        setFailed([]);
        touched.current = !anchor;   // без брони-якоря сразу отмечаем весь период
        manual.current = false;
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [open, anchor?.id]);

    const rows = useMemo(() => {
        const lo = from <= to ? from : to;
        const hi = from <= to ? to : from;
        return bookings
            .filter(b => isLiveBooking(b) && !!b.startTime)
            .filter(b => { const k = dayKey(b); return k !== '' && k >= lo && k <= hi; })
            .filter(b => !onlySeries || !groupId || (b as { recurringGroupId?: string }).recurringGroupId === groupId)
            .map(b => ({ b, start: bookingStartDate(b), preview: skipPreview(b, canCancelLate) }))
            // «Ещё не началась» — по времени Батуми, как считает сервер: по часам
            // телефона в другом поясе начавшаяся бронь выглядела бы будущей.
            .filter((x): x is { b: BookingHistoryItem; start: Date; preview: SkipPreview } => !!x.start && hoursUntilBookingStart(x.b) > 0)
            .sort((a, z) => a.start.getTime() - z.start.getTime());
    }, [bookings, from, to, onlySeries, groupId, canCancelLate]);

    // Человек сменил период или область — отмечаем всё, что можно пропустить.
    // Первое открытие из брони оставляет отмеченной только её.
    const rangeKey = `${from}|${to}|${onlySeries}`;
    useEffect(() => {
        if (!open || !touched.current || manual.current) return;
        // Разовые брони заранее не отмечаем: в «пропуск недели» их легко отменить
        // не глядя. Если серий в периоде нет вовсе — отмечаем всё (отпуск).
        const allowed = rows.filter(r => r.preview.allowed);
        const inSeries = allowed.filter(r => isSeriesBooking(r.b));
        setPicked(new Set((inSeries.length > 0 ? inSeries : allowed).map(r => r.b.id)));
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [rangeKey, open, rows.length]);

    const chosen = rows.filter(r => picked.has(r.b.id) && r.preview.allowed);
    const blocked = rows.filter(r => !r.preview.allowed).length;

    // Соседняя бронь, которая останется: с неё снимется скидка «часы подряд» (так
    // же, как при обычной отмене одной из двух броней встык). Говорим об этом,
    // только если скидка на ней действительно стоит, — иначе пугали бы зря.
    const neighbourNote = useMemo(() => {
        const ids = new Set(chosen.map(r => r.b.id));
        for (const r of chosen) {
            const end = r.start.getTime() + (r.b.duration ?? 60) * 60000;
            const stays = bookings.find(o => {
                if (ids.has(o.id) || !isLiveBooking(o) || o.resourceId !== r.b.resourceId) return false;
                if (o.appliedRule !== 'CONSECUTIVE_HOURS') return false;
                const s0 = bookingStartDate(o);
                if (!s0) return false;
                const e0 = s0.getTime() + (o.duration ?? 60) * 60000;
                return e0 === r.start.getTime() || s0.getTime() === end;
            });
            if (stays) {
                const s0 = bookingStartDate(stays)!;
                const base = Number(stays.basePrice) || 0;
                const now0 = Number(stays.finalPrice) || 0;
                const grow = base > now0 + 0.01 ? ` — будет примерно ${formatGel(base)} вместо ${formatGel(now0)}` : '';
                return `Бронь ${formatDateLabel(s0)} в ${stays.startTime} останется одна: скидка за часы подряд с неё снимется${grow}.`;
            }
        }
        return null;
    }, [chosen, bookings]);

    const change = (fn: () => void) => { touched.current = true; manual.current = false; setFailed([]); fn(); };
    const toggle = (id: string) => {
        manual.current = true;
        setPicked(prev => {
            const next = new Set(prev);
            if (next.has(id)) next.delete(id); else next.add(id);
            return next;
        });
    };

    // Сервер отказал по части броней — причина написана в самой карточке;
    // подводим к первой такой, в длинном списке она может быть за экраном.
    useEffect(() => {
        if (failed.length === 0) return;
        listRef.current?.querySelector('[data-skip-failed="1"]')?.scrollIntoView({ block: 'nearest' });
    }, [failed]);

    async function submit() {
        if (busy || chosen.length === 0) return;
        setBusy(true);
        try {
            const res = await bookingsApi.skipBookings(chosen.map(r => r.b.id));
            const done = res.cancelled.length;
            // Брони уже отменены на сервере: если обновление экрана споткнётся,
            // это не повод писать «не удалось пропустить».
            const refresh = async (allDone: boolean) => {
                try { await onDone?.({ cancelledIds: res.cancelled.map(x => x.id), allDone }); } catch { /* список обновится при следующем открытии */ }
            };
            if (res.skipped.length > 0) {
                // Что не отменилось — остаётся в шторке с причиной сервера и без
                // галочки: повторить можно, но только отметив бронь заново.
                const refused = new Set(res.skipped.map(x => x.id));
                manual.current = true;
                setPicked(prev => new Set([...prev].filter(id => !refused.has(id))));
                setFailed(res.skipped.map(x => ({ id: x.id, reason: x.reason })));
                toast.warning(done > 0
                    ? `Отменено ${done} ${ruPlural(done, ['бронь', 'брони', 'броней'])}, не удалось — ${res.skipped.length}`
                    : 'Ни одну бронь отменить не удалось');
                await refresh(false);
                return;
            }
            const doneIds = new Set(res.cancelled.map(x => x.id));
            toast.success(`Отменено ${done} ${ruPlural(done, ['бронь', 'брони', 'броней'])}. ${skipTotalText(chosen.filter(r => doneIds.has(r.b.id)).map(r => r.preview))}`);
            await refresh(true);
            onClose();
        } catch (e) {
            toastApiError(e, 'Не удалось пропустить брони');
        } finally {
            setBusy(false);
        }
    }

    const seriesLabel = anchor && groupId
        ? `Только эта серия (${WEEKDAY_SERIES[(bookingStartDate(anchor) ?? new Date()).getDay()]} в ${anchor.startTime})`
        : '';
    // Быстрые периоды: от первого дня на неделю, две или месяц.
    const setSpan = (days: number) => change(() => setTo(fmtDate(addDays(new Date(from + 'T00:00:00'), days - 1), 'yyyy-MM-dd')));
    const spanDays = Math.round((new Date(to + 'T00:00:00').getTime() - new Date(from + 'T00:00:00').getTime()) / 86400000) + 1;
    const allowedIds = rows.filter(r => r.preview.allowed).map(r => r.b.id);

    return (
        <Sheet
            open={open}
            onClose={onClose}
            dismissible={!busy}
            layer="dialog"
            width={460}
            title="Пропустить брони"
            description="Выбранные брони отменятся. Серия останется."
            footer={
                <>
                    {/* Область для диктора есть всегда (иначе появившийся текст не
                        зачитывается); пустая места не занимает. Второй кнопки
                        «Ничего не менять» нет: закрыть — крестик или свайп, а на
                        маленьком телефоне она съедала место у списка броней. */}
                    <div aria-live="polite" style={{ fontSize: TEXT.small, lineHeight: 1.4, color: COLOR.ink80, marginBottom: chosen.length > 0 ? 0 : -8 }}>
                        {chosen.length > 0 && skipTotalText(chosen.map(r => r.preview))}
                    </div>
                    <Button block variant="danger" loading={busy} disabled={busy || chosen.length === 0}
                            onClick={() => { void submit(); }}>
                        {chosen.length === 0
                            ? 'Выберите брони'
                            : `Отменить ${chosen.length} ${ruPlural(chosen.length, ['бронь', 'брони', 'броней'])}`}
                    </Button>
                </>
            }
        >
            <div ref={listRef} style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1fr)', gap: 8 }}>
                    <Field label="С какого дня">
                        <Input kind="date" value={from} min={todayKey} disabled={busy}
                               onChange={e => { const v = e.target.value; if (v) change(() => { setFrom(v); if (v > to) setTo(v); }); }} />
                    </Field>
                    <Field label="По какой день">
                        <Input kind="date" value={to} min={from} disabled={busy}
                               onChange={e => { const v = e.target.value; if (v) change(() => { setTo(v); if (v < from) setFrom(v); }); }} />
                    </Field>
                </div>

                <div className="ui-chip-row" role="group" aria-label="Период">
                    {([[7, 'Неделя'], [14, '2 недели'], [30, 'Месяц']] as Array<[number, string]>).map(([days, label]) => (
                        <Chip key={days} selected={spanDays === days} disabled={busy} onClick={() => setSpan(days)}>{label}</Chip>
                    ))}
                </div>

                {/* Переключатель серии нужен, только когда период шире одного дня:
                    в один день серии и так одна бронь. */}
                {groupId && spanDays > 1 && (
                    <div style={{ display: 'flex', alignItems: 'center', gap: 12, minHeight: 44 }}>
                        <span style={{ flex: 1, minWidth: 0, fontSize: TEXT.small, lineHeight: 1.35 }}>
                            {seriesLabel}
                            <span style={{ display: 'block', color: COLOR.ink60 }}>Выключите, чтобы увидеть и другие брони этих дней</span>
                        </span>
                        <Switch on={onlySeries} disabled={busy} label={seriesLabel}
                                onChange={() => change(() => setOnlySeries(v => !v))} />
                    </div>
                )}

                {allowedIds.length > 1 && (
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, fontSize: TEXT.small }}>
                        <span style={{ color: COLOR.ink60 }}>Отмечено {chosen.length} из {allowedIds.length}</span>
                        <button type="button" disabled={busy}
                                onClick={() => { manual.current = true; setFailed([]); setPicked(new Set(chosen.length === allowedIds.length ? [] : allowedIds)); }}
                                style={{ background: 'none', border: 'none', padding: '0 4px', minHeight: 44, fontFamily: 'inherit', fontSize: TEXT.small, fontWeight: 600, color: COLOR.accentInk, cursor: 'pointer' }}>
                            {chosen.length === allowedIds.length ? 'Снять все' : 'Отметить все'}
                        </button>
                    </div>
                )}

                {rows.length === 0 ? (
                    <p style={{ margin: 0, fontSize: TEXT.small, color: COLOR.ink60 }}>
                        В эти дни у вас нет броней. Выберите другой период.
                    </p>
                ) : (
                    <ChoiceGroup label="Какие брони пропустить" columns={1}>
                        {rows.map(({ b, start, preview }) => {
                            const fail = failed.find(f => f.id === b.id);
                            return (
                                <ChoiceCard
                                    key={b.id}
                                    selected={preview.allowed && picked.has(b.id)}
                                    disabled={busy || !preview.allowed}
                                    onClick={() => { setFailed([]); toggle(b.id); }}
                                    title={<><span>{formatDateLabel(start)}</span>{' · '}<span className="num">{bookingTimeRange(b, start)}</span></>}
                                    data-skip-failed={fail ? '1' : undefined}
                                    description={
                                        <>
                                            {/* У выключенной карточки общий стиль делает текст
                                                бледнее ink60 — серое на сером. Здесь бронь
                                                «нельзя отменить», но прочитать её нужно. */}
                                            <span style={preview.allowed ? undefined : { color: COLOR.ink60 }}>
                                                {bookingPlace(b).title}{isSeriesBooking(b) ? '' : ' · разовая'}
                                            </span>
                                            <br />
                                            <span style={{ color: fail ? STATUS.danger.fg : preview.allowed ? COLOR.ink80 : COLOR.ink60 }}>
                                                {fail ? fail.reason : preview.text}
                                            </span>
                                        </>
                                    }
                                    style={preview.allowed ? { alignItems: 'flex-start' } : { alignItems: 'flex-start', color: COLOR.ink60 }}
                                />
                            );
                        })}
                    </ChoiceGroup>
                )}

                {neighbourNote && chosen.length > 0 && (
                    <p style={{ margin: 0, fontSize: TEXT.small, color: COLOR.ink80, lineHeight: 1.45 }}>{neighbourNote}</p>
                )}
                {blocked > 0 && (
                    <p style={{ margin: 0, fontSize: TEXT.small, color: COLOR.ink60, lineHeight: 1.45 }}>
                        Серые брони отменить нельзя — их можно пересдать в «Моих бронях».
                    </p>
                )}
                {rows.length > 0 && (
                    <p style={{ margin: 0, fontSize: TEXT.small, color: COLOR.ink60, lineHeight: 1.45 }}>
                        Конец серии не сдвинется. Вернуть отменённую бронь можно, только забронировав это время заново.
                    </p>
                )}
            </div>
        </Sheet>
    );
}
