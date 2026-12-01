import { useEffect, useState } from 'react';
import { bookingsApi } from '../api/bookings';
import { GH } from '../hooks/useDesignFlag';
import { RESOURCES } from '../utils/data';
import { formatGel } from '../utils/format';
import { fmtHours } from '../utils/paymentPriority';
import { ruCountWord } from '../utils/plural';
import { seriesQuoteText, type SeriesQuoteRequest } from '../utils/seriesExtendQuote';

// ─── Примерка цены продления серии (перенесено с телефона, владелец 01.12.2026) ───
// Общая для «Моих броней» и «Бронирований» кабинета специалиста на компьютере.
// Сервер считает, чем и сколько спишется за добавленные брони (бонус → абонемент →
// баланс). Свободность дат примерка не проверяет — занятые даты назовёт само продление.
export type QuoteState = { state: 'idle' | 'loading' | 'ready' | 'failed'; text: string };
export const roomLocation = (id: string) => RESOURCES.find(r => r.id === id)?.locationId;
export function useSeriesExtendQuote(req: SeriesQuoteRequest | null): QuoteState {
    const [q, setQ] = useState<QuoteState>({ state: 'idle', text: '' });
    const key = req ? JSON.stringify(req) : '';
    useEffect(() => {
        if (!req) { setQ({ state: 'idle', text: '' }); return; }
        let cancelled = false;
        setQ(prev => ({ state: 'loading', text: prev.text }));
        const t = setTimeout(() => {
            bookingsApi.quoteRecurringBooking(req)
                .then(r => { if (!cancelled) setQ({ state: 'ready', text: seriesQuoteText(r, fmtHours, v => formatGel(v)) }); })
                .catch(() => { if (!cancelled) setQ({ state: 'failed', text: '' }); });
        }, 350);
        return () => { cancelled = true; clearTimeout(t); };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [key]);
    return q;
}

export function SeriesQuoteLine({ quote, count }: { quote: QuoteState; count: number }) {
    if (quote.state === 'idle') return null;
    return (
        <p aria-live="polite" style={{ margin: 0, fontSize: 14, lineHeight: 1.45, color: GH.ink80 }}>
            {quote.state === 'loading' && 'Считаем стоимость…'}
            {quote.state === 'ready' && quote.text && (
                <>
                    За {ruCountWord(count, ['бронь', 'брони', 'броней'])}: <b className="num">{quote.text}</b>.{' '}
                    Спишется не сейчас, а за сутки до каждой брони.
                </>
            )}
            {quote.state === 'failed' && 'Не удалось посчитать заранее — сумму покажем сразу после продления.'}
        </p>
    );
}

