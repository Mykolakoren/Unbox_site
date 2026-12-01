import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { MapPin } from 'lucide-react';
import { useUserStore } from '../store/userStore';
import { COLOR, FONT, RADIUS, TEXT, Z } from '../design/tokens';
import { CENTER_NOTICE_UNTIL, UNBOX_99_ADDRESS, UNBOX_99_MAP_URL } from '../utils/centerNotice';

/**
 * Обязательное сообщение о переезде (владелец 21.11.2026; текст 01.12.2026).
 *
 * С 1 декабря центр один — UNBOX 99 на Парнаваз Мепе; Палиашвили и Абусеридзе
 * закрыты («с сегодняшнего дня мы закрыли Uni», владелец 01.12). Люди
 * продолжали ставить брони в старые центры на декабрь, поэтому каждый, кто
 * открыл сайт под своим аккаунтом, один раз видит это окно и закрывает его
 * кнопкой «Понятно» — крестика и закрытия по фону нет.
 *
 * Отметка «прочитал» хранится на устройстве отдельно для каждого аккаунта.
 * Ключ отметки новый (…_2026_12): в ноябре окно говорило «переезжаем», теперь
 * «переехали, старые центры закрыты» — это увидит и тот, кто ноябрьское закрыл.
 * После SHOW_UNTIL окно больше не показывается. Гостям то же самое говорит
 * полоса над шапкой (components/public/CenterNotice.tsx).
 */
const ACK_KEY = 'unbox_move_notice_2026_12';
const SHOW_UNTIL = CENTER_NOTICE_UNTIL;
const VALENTINA_TG = 'HHValentinaHH';

function alreadySeen(userId: string): boolean {
    try {
        return localStorage.getItem(`${ACK_KEY}:${userId}`) === '1';
    } catch {
        return false; // хранилище недоступно — покажем, это не страшно
    }
}

function markSeen(userId: string): void {
    try {
        localStorage.setItem(`${ACK_KEY}:${userId}`, '1');
    } catch { /* приватный режим — окно появится снова при следующем входе */ }
}

export function MoveNotice() {
    const userId = useUserStore(s => s.currentUser?.id);
    // Кому уже закрыли окно в этой вкладке (отметка на устройстве — в alreadySeen).
    const [closedFor, setClosedFor] = useState<string | null>(null);
    const okRef = useRef<HTMLButtonElement>(null);

    const uid = userId ? String(userId) : '';
    const open = !!uid && closedFor !== uid
        && new Date().toISOString().slice(0, 10) <= SHOW_UNTIL
        && !alreadySeen(uid);

    useEffect(() => { if (open) okRef.current?.focus(); }, [open]);

    if (!open) return null;

    const close = () => { markSeen(uid); setClosedFor(uid); };

    return createPortal(
        <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="move-notice-title"
            style={{
                position: 'fixed', inset: 0, zIndex: Z.dialog, display: 'flex', alignItems: 'center',
                justifyContent: 'center', padding: 16, background: 'rgba(15,15,16,0.55)', fontFamily: FONT.sans,
            }}
        >
            <div
                style={{
                    width: '100%', maxWidth: 440, maxHeight: '90vh', overflowY: 'auto', background: COLOR.card,
                    color: COLOR.ink, borderRadius: RADIUS.sheet, padding: 24, boxShadow: '0 20px 60px rgba(0,0,0,0.25)',
                }}
            >
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 12 }}>
                    <span
                        aria-hidden="true"
                        style={{
                            width: 40, height: 40, borderRadius: 9999, display: 'inline-flex', alignItems: 'center',
                            justifyContent: 'center', background: COLOR.accentFill, color: '#fff', flexShrink: 0,
                        }}
                    >
                        <MapPin size={20} />
                    </span>
                    <h2 id="move-notice-title" style={{ fontSize: TEXT.title, fontWeight: 600, lineHeight: 1.2, margin: 0 }}>
                        Unbox переехал
                    </h2>
                </div>

                <div style={{ fontSize: TEXT.body, lineHeight: 1.5, display: 'grid', gap: 10 }}>
                    <p style={{ margin: 0 }}>
                        С <b>1 декабря</b> мы работаем в одном центре — <b>UNBOX 99</b>: Батуми, {UNBOX_99_ADDRESS}.{' '}
                        <a
                            href={UNBOX_99_MAP_URL}
                            target="_blank"
                            rel="noopener noreferrer"
                            style={{ color: COLOR.accentInk, fontWeight: 600, textDecoration: 'underline', whiteSpace: 'nowrap' }}
                        >
                            Открыть на карте
                        </a>
                    </p>
                    <p style={{ margin: 0 }}>
                        Центры на Палиашвили и на Абусеридзе закрыты, кабинеты в них больше не бронируются.
                    </p>
                    <p style={{ margin: 0 }}>
                        Осталась бронь в старом центре или есть вопрос — напишите администратору Валентине в Telegram:{' '}
                        <a
                            href={`https://t.me/${VALENTINA_TG}`}
                            target="_blank"
                            rel="noopener noreferrer"
                            style={{ color: COLOR.accentInk, fontWeight: 600, textDecoration: 'underline' }}
                        >
                            @{VALENTINA_TG}
                        </a>
                    </p>
                </div>

                <button
                    ref={okRef}
                    type="button"
                    onClick={close}
                    style={{
                        marginTop: 20, width: '100%', minHeight: 48, border: 'none', borderRadius: RADIUS.control,
                        background: COLOR.accentFill, color: '#fff', fontSize: TEXT.body, fontWeight: 600,
                        fontFamily: FONT.sans, cursor: 'pointer',
                    }}
                >
                    Понятно
                </button>
            </div>
        </div>,
        document.body,
    );
}
