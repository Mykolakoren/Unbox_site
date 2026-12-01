import { MapPin } from 'lucide-react';
import { COLOR, FONT, TEXT } from '../../design/tokens';
import { CENTER_NOTICE_UNTIL, UNBOX_99_ADDRESS, UNBOX_99_MAP_URL } from '../../utils/centerNotice';

/**
 * Объявление на открытых страницах сайта (владелец 01.12.2026): с 1 декабря
 * центр на Абусеридзе закрыт, основной и единственный центр — UNBOX 99.
 *
 * Узкая полоса над шапкой: видна гостю и вошедшему, не закрывает экран и не
 * требует нажатий. Стоит НАД липкой шапкой и уезжает при прокрутке — высоту
 * шапки (от неё считаются липкие колонки страниц) не меняет. После
 * CENTER_NOTICE_UNTIL пропадает сама: новость перестаёт быть новостью.
 * Вошедшим то же самое один раз показывает окно MoveNotice.
 */
export function CenterNotice() {
    if (new Date().toISOString().slice(0, 10) > CENTER_NOTICE_UNTIL) return null;
    return (
        <aside
            aria-label="Объявление"
            style={{
                background: COLOR.panel, color: COLOR.onPanel, fontFamily: FONT.sans, fontSize: TEXT.small,
                lineHeight: 1.4, padding: '10px clamp(16px, 4vw, 32px)',
            }}
        >
            <div style={{ maxWidth: 1280, margin: '0 auto', display: 'flex', alignItems: 'center', gap: '6px 16px', flexWrap: 'wrap' }}>
                <span style={{ flex: '1 1 260px', minWidth: 0 }}>
                    С&nbsp;1&nbsp;декабря Unbox работает в&nbsp;одном центре&nbsp;— <b style={{ fontWeight: 600 }}>UNBOX&nbsp;99</b>:
                    {' '}Батуми, {UNBOX_99_ADDRESS}. Центр на&nbsp;Абусеридзе закрыт.
                </span>
                <a
                    href={UNBOX_99_MAP_URL}
                    target="_blank"
                    rel="noopener noreferrer"
                    style={{
                        display: 'inline-flex', alignItems: 'center', gap: 6, minHeight: 32, color: 'inherit',
                        fontWeight: 600, textDecoration: 'underline', textUnderlineOffset: 3, whiteSpace: 'nowrap',
                    }}
                >
                    <MapPin size={16} aria-hidden="true" /> Как найти
                </a>
            </div>
        </aside>
    );
}
