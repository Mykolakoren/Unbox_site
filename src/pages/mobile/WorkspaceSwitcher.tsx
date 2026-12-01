import { useState, type CSSProperties, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { Check, ChevronDown } from 'lucide-react';
import type { User } from '../../store/types';
import { COLOR, RADIUS, TEXT, themed } from '../../design/tokens';
import { Sheet } from '../../components/ui/Sheet';
import { ListGroup, ListRow } from '../../components/ui/ListRow';
import { WORKSPACES, workspacesFor, type Workspace } from './workspaces';

/**
 * Переключатель разделов — ОДИН на три мобильные оболочки (шаг 5 плана
 * мобильной брони, 30.11): «Мой кабинет» (/m), «Psy-CRM» (/m/crm) и
 * «Админка» (/m/admin).
 *
 * Раньше у каждой оболочки был свой: в Psy-CRM — шторка на ListRow, в
 * админке — на самодельных кнопках, в личном кабинете — никакого (дорога в
 * CRM и админку была только через «Я»). И проверки «админ ли» расходились.
 * Теперь везде одно и то же место — слева вверху, кнопка «<раздел> ▾» 44 px,
 * шторка «Куда перейти» с одним списком разделов и одним правилом доступа
 * (workspacesFor из workspaces.ts → canUsePsyCrm / canUseMobileAdmin).
 */

/** Пункт внутри раздела, который добавляет сама оболочка («Анкета»,
 *  «Часы приёма», «Календарь и счета» у Psy-CRM). */
export interface WorkspaceExtraItem {
    key: string;
    label: string;
    hint?: string;
    /** Адрес внутри приложения… */
    to?: string;
    /** …или своё действие (открыть шторку). */
    onClick?: () => void;
    /** Человек сейчас на этом экране. */
    current?: boolean;
}

/** Цвет значков и текста на полосе: для колокольчика, который оболочка
 *  ставит справа. В тёмной теме полоса — цвета страницы, текст — чернила. */
export const WORKSPACE_BAR_INK = themed(COLOR.onPanel, COLOR.ink);

/**
 * Полоса раздела: слева «<раздел> ▾», справа — что передала оболочка
 * (колокольчик). Заливает зону «чёлки»: отступ safe-area-inset-top стоит
 * ЗДЕСЬ, поэтому у оболочки над полосой своего быть не должно (иначе двойной).
 * В standalone-режиме iOS контент начинается под чёлкой (скрин владельца
 * 31.08); в обычном браузере env() = 0.
 * В тёмной теме полоса — цвет страницы с линией снизу: бирюзовая плита на
 * тёмной бумаге висела светлой полосой (09.11 фаза 3).
 */
const barStyle: CSSProperties = {
    background: themed('var(--color-panel)', 'var(--color-paper)'),
    color: WORKSPACE_BAR_INK,
    borderBottom: themed('none', `1px solid ${COLOR.ink10}`),
    padding: 'calc(6px + env(safe-area-inset-top, 0px)) 12px 6px',
    display: 'flex',
    alignItems: 'center',
    gap: 10,
};

/** Подписанная кнопка 44 px, а не стрелка «←» (X2-07): стрелка — только «назад». */
const buttonStyle: CSSProperties = {
    background: 'none',
    border: 'none',
    borderRadius: RADIUS.control,
    minHeight: 44, minWidth: 44,
    padding: '0 8px',
    display: 'flex', alignItems: 'center', gap: 6,
    cursor: 'pointer',
    color: 'inherit',
    fontFamily: 'inherit',
    fontSize: TEXT.body,
    fontWeight: 600,
};

export interface WorkspaceBarProps {
    /** В каком разделе стоит оболочка. */
    current: Workspace;
    /** null — пользователь ещё грузится: название раздела без шторки. */
    user: User | null | undefined;
    /** Пункты этого раздела под списком разделов. */
    extraItems?: WorkspaceExtraItem[];
    /** «Вы вошли как …» под заголовком шторки (в админке — чья это смена). */
    showSignedInAs?: boolean;
    /** Справа на полосе (колокольчик). */
    right?: ReactNode;
}

export function WorkspaceBar({ current, user, extraItems = [], showSignedInAs = false, right }: WorkspaceBarProps) {
    const [open, setOpen] = useState(false);
    const navigate = useNavigate();
    const label = WORKSPACES.find(w => w.id === current)?.label ?? '';
    const go = (to: string) => { setOpen(false); navigate(to); };
    const userName = user ? (user.name || user.email || '') : '';

    return (
        <div data-workspace-bar={current} style={barStyle}>
            {user ? (
                <button
                    type="button"
                    onClick={() => setOpen(true)}
                    aria-haspopup="dialog"
                    aria-expanded={open}
                    aria-label={`${label} — перейти в другой раздел`}
                    data-tour="workspace-switcher"
                    className="press"
                    style={buttonStyle}
                >
                    {label}
                    <ChevronDown size={16} aria-hidden="true" />
                </button>
            ) : (
                <span style={{ ...buttonStyle, cursor: 'default' }}>{label}</span>
            )}
            <div style={{ flex: 1 }} />
            {right}

            <Sheet
                open={open}
                onClose={() => setOpen(false)}
                title="Куда перейти"
                description={showSignedInAs && userName ? `Вы вошли как ${userName}` : undefined}
            >
                <nav aria-label="Разделы">
                    {/* Три раздела — одним списком и одним правилом доступа для всех оболочек.
                        Текущий — aria-current + галочка. */}
                    <ListGroup bare>
                        {workspacesFor(user).map(w => (
                            <ListRow
                                key={w.id}
                                onClick={() => go(w.to)}
                                aria-current={w.id === current ? 'true' : undefined}
                                title={w.label}
                                subtitle={w.hint}
                                trail={w.id === current ? <CurrentMark /> : undefined}
                                chevron={false}
                            />
                        ))}
                    </ListGroup>
                    {extraItems.length > 0 && (
                        <ListGroup bare title={`В разделе «${label}»`} titleAs="h3">
                            {extraItems.map(it => (
                                <ListRow
                                    key={it.key}
                                    onClick={() => {
                                        if (it.to) { go(it.to); return; }
                                        setOpen(false);
                                        it.onClick?.();
                                    }}
                                    aria-current={it.current ? 'page' : undefined}
                                    title={it.label}
                                    subtitle={it.hint}
                                    trail={it.current ? <CurrentMark /> : undefined}
                                    chevron={false}
                                />
                            ))}
                        </ListGroup>
                    )}
                </nav>
            </Sheet>
        </div>
    );
}

/** Галочка «вы здесь» — бирюзой, вместе с aria-current на строке. */
function CurrentMark() {
    return <Check size={18} aria-hidden="true" style={{ color: COLOR.accent, display: 'block' }} />;
}
