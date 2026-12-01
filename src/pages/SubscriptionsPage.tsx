import { Clock, Snowflake, Percent, Check, Gift, MessageCircle, ChevronDown } from 'lucide-react';
import { GH, GH_SANS, GH_MONO } from '../hooks/useDesignFlag';
import { Link } from 'react-router-dom';
import { SUBSCRIPTION_PLANS, RESOURCES } from '../utils/data';
import { formatGel } from '../utils/format';
import { useCatalogPath, useInMobileShell } from '../utils/catalogPath';
import { useMediaQuery } from '../hooks/useMediaQuery';
import { useDocumentTitle } from '../hooks/useDocumentTitle';
import { PublicHeader } from '../components/public/PublicHeader';
import { MobilePageHeader } from '../components/ui/PageHeader';
import { useUserStore } from '../store/userStore';
import { COLOR, RADIUS, SHAPE, TEXT } from '../design/tokens';
import { formatDayMonth } from '../utils/format';
import type { Subscription } from '../store/types';
import { isResourceOpenOn } from '../utils/locationDates';

/**
 * Тарифы — /subscriptions и /m/tariffs.
 *
 * Волна 2, пакет B (G2-16, G2-10, X4-accessibility-M3, G2-02, X2-19, X3-20)
 * и решения владельца 30.09:
 *  - выгода абонемента — только ЦЕНА ЧАСА («≈ 17,5 ₾/ч вместо 20 ₾»), без
 *    процентов и зачёркнутых «полных цен». Цена часа = цена / часы из
 *    SUBSCRIPTION_PLANS (data.ts — единый источник; цены там не меняем);
 *  - «Оформить абонемент» → Telegram @UnboxCenter с готовым текстом;
 *  - «Скидки и бонусы» — только работающее: приветственный час (15 дней) и
 *    скидка за длительность 10/15/20 %. Недельная скидка убрана со страницы;
 *  - в /m своей шапки нет (MobilePageHeader), на компьютере — PublicHeader;
 *  - короткий hero, абонементы на первом экране, «Правила бронирования» —
 *    текстовой ссылкой внизу.
 */

// ── Standard Prices ──────────────────────────────────────────────────────────
// Какие кабинеты индивидуальные — из тех же данных, что и шахматка: сдаваемые
// кабинеты вместимостью меньше 20 (сейчас 1, 2, 5, 6). Раньше было «Кабинеты 1–8»,
// но 7 и 8 — групповые (35 ₾/час), а 3 и 4 нет вовсе. Кабинет 9 закрыт
// (владелец, 30.09) — isActive: false в data.ts, в список не попадает.
const INDIVIDUAL_ROOMS = RESOURCES
    .filter(r => r.type === 'cabinet' && (r.capacity ?? 0) < 20 && r.isActive !== false)
    // Переезд 21.11.2026: только центры, которые работают сегодня (UNBOX 99 — с 30.11).
    .filter(r => isResourceOpenOn(r, new Date()))
    .map(r => r.name.replace(/^Кабинет\s*/, ''));
const INDIVIDUAL_DESC = INDIVIDUAL_ROOMS.length > 0
    ? `Кабинеты ${INDIVIDUAL_ROOMS.join(', ')}`
    : 'Индивидуальные кабинеты';
// Кабинеты для групп — те, где разрешён групповой формат (с 01.12.2026 это 3 и 4
// в UNBOX 99, до 12 и до 10 человек). Раньше — «залы 7, 8 · до 20 человек».
const GROUP_ROOM_LIST = RESOURCES
    .filter(r => r.type === 'cabinet' && (r.formats ?? []).includes('group') && r.isActive !== false)
    .filter(r => isResourceOpenOn(r, new Date()));
const GROUP_ROOMS = GROUP_ROOM_LIST.map(r => r.name.replace(/^Кабинет\s*/, ''));
const GROUP_MAX = Math.max(0, ...GROUP_ROOM_LIST.map(r => r.capacity ?? 0));
const GROUP_DESC = GROUP_ROOMS.length > 0
    ? `Кабинеты ${GROUP_ROOMS.join(', ')} · до ${GROUP_MAX} человек`
    : 'Групповые кабинеты';

const STANDARD_PRICES = [
    { label: 'Кабинет', price: 20, desc: INDIVIDUAL_DESC },
    { label: 'Группа', price: 35, desc: GROUP_DESC },
];

// ── Subscription Plans ───────────────────────────────────────────────────────
// Цена, часы и срок — из SUBSCRIPTION_PLANS; здесь только тексты карточек.
type PlanCopy = {
    dataId: string;
    tagline: string;
    features: string[];
    bonuses: string[];
    badge: string | null;
    popular: boolean;
};

const PLAN_COPY: PlanCopy[] = [
    {
        dataId: 'TRIAL',
        tagline: 'Попробуйте формат Unbox',
        features: [
            'Любой индивидуальный кабинет',
        ],
        bonuses: [],
        badge: null,
        popular: false,
    },
    {
        dataId: 'WARM_START',
        tagline: 'Уверенный старт практики',
        features: [
            'Любой индивидуальный кабинет',
            'Бесплатный перенос бронирований',
        ],
        bonuses: [],
        badge: null,
        popular: false,
    },
    {
        dataId: 'REGULAR_PRACTITIONER',
        tagline: 'Для стабильной практики',
        features: [
            'Любой индивидуальный кабинет',
            'Бесплатный перенос бронирований',
            'Размещение в каталоге Unbox',
        ],
        bonuses: [
            'Заморозка абонемента — 7 дней',
            'Кофе Меама — 5 капсул',
            'Скидка на книги — 25%',
            'Массаж ШВЗ после сессий — 1 сеанс',
        ],
        badge: 'Популярный',
        popular: true,
    },
    {
        dataId: 'PRO_PLUS',
        tagline: 'Максимум для профессионалов',
        features: [
            'Любой индивидуальный кабинет',
            'Бесплатный перенос бронирований',
            'Перерывы 30 мин между сессиями бесплатно',
            'Размещение в каталоге Unbox',
        ],
        bonuses: [
            'Заморозка абонемента — 30 дней',
            'Кофе Меама — 10 капсул',
            'Съёмка рилз — 1 час в центре',
            'Скидка на книги — 50%',
            'Массаж ШВЗ — 2 сеанса или фототерапия — 1 сеанс',
        ],
        badge: 'Максимум',
        popular: false,
    },
    {
        dataId: 'GROUP_MASTER',
        tagline: 'Для тренингов и воркшопов',
        features: [
            GROUP_ROOMS.length > 0 ? `Групповые кабинеты ${GROUP_ROOMS.join(' и ')} (до ${GROUP_MAX} чел.)` : 'Групповые кабинеты',
        ],
        bonuses: [
            'Съёмка рилз — 1 час в центре',
            'Кофе Меама — 6 капсул',
            'Скидка на книги — 33%',
        ],
        badge: 'Группы',
        popular: false,
    },
];

type DataPlan = (typeof SUBSCRIPTION_PLANS)[number] & { bonusHours?: number };

/** Доп. пул тарифа — из SUBSCRIPTION_PLANS[].extraHours / extraKind (data.ts,
 *  зеркало сервера subscription_sale.PLANS), а не зашит в тексты: поменяли
 *  часы в каталоге — карточка и плашка поменялись сами. */
function planExtra(p: DataPlan): { capsuleHours: number; extraNote?: string; extraFeature?: string } {
    const h = Number((p as any).extraHours) || 0;
    const kind = (p as any).extraKind as 'capsule' | 'individual' | undefined;
    if (h <= 0) return { capsuleHours: 0 };
    if (kind === 'capsule') {
        return { capsuleHours: h, extraFeature: `${h} ${hoursWord(h)} в капсуле в любое время` };
    }
    return {
        capsuleHours: 0,
        extraNote: `+ ${h} ч в индивидуальном кабинете`,
        extraFeature: `${h} ${hoursWord(h)} в любом индивидуальном кабинете`,
    };
}

function hoursWord(n: number): string {
    const m10 = n % 10, m100 = n % 100;
    return m10 === 1 && m100 !== 11 ? 'час' : (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14) ? 'часа' : 'часов');
}

/** Часы абонемента для расчёта цены часа: основные + бонусные (у «Профи+»
 *  40 + 2 — сервер их правда начисляет, subscription_sale.py). Часы в
 *  капсуле и 4 индивидуальных часа «Группового мастера» НЕ считаем: это
 *  другой вид часа, и честнее недосчитать выгоду, чем раздуть её. */
function planHours(p: DataPlan): number {
    return (p.hours ?? 0) + (p.bonusHours ?? 0);
}

/** Цена часа абонемента, округлённая до 0,1 ₾: 350 / 20 = 17,5. */
function planHourPrice(p: DataPlan): number {
    const h = planHours(p);
    return h > 0 ? Math.round((p.price / h) * 10) / 10 : p.price;
}

/** Базовая ставка без абонемента: групповой формат — 35 ₾/ч, остальные — 20. */
function planBaseRate(p: DataPlan): number {
    return p.formats?.[0] === 'group' ? 35 : 20;
}

const PLANS = PLAN_COPY.flatMap(copy => {
    const p = SUBSCRIPTION_PLANS.find(x => x.id === copy.dataId) as DataPlan | undefined;
    if (!p) return [];
    const ex = planExtra(p);
    // Строка про доп. часы — второй пункт списка (после «кабинета»).
    const features = ex.extraFeature
        ? [copy.features[0], ex.extraFeature, ...copy.features.slice(1)]
        : copy.features;
    return [{
        ...copy,
        features,
        capsuleHours: ex.capsuleHours,
        extraNote: ex.extraNote,
        id: p.id,
        name: p.name,
        price: p.price,
        hours: p.hours,
        bonusHours: p.bonusHours ?? 0,
        durationDays: p.durationDays,
        hourPrice: planHourPrice(p),
        baseRate: planBaseRate(p),
    }];
});

/** Ссылка «Оформить» — чат администратора в Telegram с готовым текстом. */
function orderLink(planName: string): string {
    return `https://t.me/UnboxCenter?text=${encodeURIComponent(`Хочу оформить абонемент «${planName}»`)}`;
}

function daysLabel(n: number): string {
    const m10 = n % 10, m100 = n % 100;
    const w = m10 === 1 && m100 !== 11 ? 'день' : (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14) ? 'дня' : 'дней');
    return `${n} ${w}`;
}

const CONDITIONS = [
    {
        icon: Clock,
        title: 'Перенос часов',
        description: 'Неиспользованные часы переносятся на следующий абонемент при продлении в течение 7 дней.',
    },
    {
        icon: Snowflake,
        title: 'Заморозка',
        description: 'Заморозка абонемента доступна от тарифа «Регулярный практик»: 7 дней, «Профи+»: 30 дней.',
    },
    {
        icon: Percent,
        title: 'Доп. часы со скидкой',
        description: 'При превышении лимита действует ваша текущая скидка на дополнительные часы.',
    },
];

export function SubscriptionsPage() {
    return <GridHouseSubscriptions />;
}

/* ═══════════════════════════════════════════════════════════════
   Grid House — SubscriptionsPage
   ═══════════════════════════════════════════════════════════════ */

const ghsubMono: React.CSSProperties = { fontFamily: GH_MONO, fontSize: 12, letterSpacing: '0.06em', textTransform: 'uppercase' as const };
const ghsubHairline = `1px solid ${GH.ink10}`;
const sectionTitle: React.CSSProperties = { ...ghsubMono, fontWeight: 500, color: GH.label, margin: '0 0 16px' };

/* 09.11 фаза 3 — «мобильная кожа» в /m: те же блоки в языке приложения —
 * подписи Sans-капсом (.ui-overline) вместо моно в разрядку, карточки
 * card + рамка ink-10 + радиус 16, без 2 px чёрных рамок и подчёркиваний.
 * Компьютерная версия не меняется. */
const M_TITLE: React.CSSProperties = { margin: '0 4px 8px' };
const M_GROUP: React.CSSProperties = {
    gap: 1, background: COLOR.ink10, border: `1px solid ${COLOR.ink10}`,
    borderRadius: RADIUS.sheet, overflow: 'hidden',
};
const M_BOX: React.CSSProperties = {
    border: `1px solid ${COLOR.ink10}`, background: COLOR.card, borderRadius: RADIUS.sheet, padding: '14px 16px',
};
function SectionTitle({ m, id, children }: { m: boolean; id: string; children: React.ReactNode }) {
    return m
        ? <h2 id={id} className="ui-overline" style={M_TITLE}>{children}</h2>
        : <h2 id={id} style={sectionTitle}>{children}</h2>;
}

function GridHouseSubscriptions() {
    const inShell = useInMobileShell();
    const toCatalog = useCatalogPath();
    const wide = useMediaQuery('(min-width: 768px)');
    useDocumentTitle('Тарифы');
    // Гостю (без входа) currentUser нет — карточки как раньше.
    const currentSub = useUserStore(s => s.currentUser?.subscription ?? null);

    return (
        <div style={{ minHeight: inShell ? undefined : '100vh', background: GH.paper, fontFamily: GH_SANS, color: GH.ink, overflowX: 'hidden' }}>
            <PublicHeader />
            {inShell && <MobilePageHeader title="Тарифы" fallbackTo="/m/me" />}

            <div style={{ maxWidth: 1200, margin: '0 auto', padding: wide ? '40px 24px 80px' : '16px 16px 48px' }}>
                {/* Короткий hero: заголовок и одна фраза — абонементы сразу под ним. */}
                <div style={{ marginBottom: wide ? 32 : 20 }}>
                    {!inShell && (
                        <h1 style={{ fontSize: 'clamp(28px, 3.5vw, 40px)', fontWeight: 600, letterSpacing: '-0.02em', margin: '0 0 8px' }}>
                            Тарифы
                        </h1>
                    )}
                    <p style={{ fontSize: 16, color: GH.ink80, maxWidth: 620, margin: 0, lineHeight: 1.5 }}>
                        Абонемент — пакет часов, с которым час выходит дешевле.
                        Без абонемента — оплата по часам: кабинет <span className="num">{formatGel(20)}</span>,
                        группа <span className="num">{formatGel(35)}</span>.
                    </p>
                </div>

                {/* Абонементы */}
                <section aria-labelledby="subs-plans" style={{ marginBottom: 48 }}>
                    <SectionTitle m={inShell} id="subs-plans">Абонементы</SectionTitle>
                    <div style={{
                        display: 'grid',
                        gridTemplateColumns: wide ? 'repeat(auto-fit, minmax(210px, 1fr))' : 'minmax(0, 1fr)',
                        gap: 12,
                    }}>
                        {PLANS.map(plan => (
                            <PlanCard key={plan.id} plan={plan} wide={wide} current={currentSub} m={inShell} />
                        ))}
                    </div>
                    <p style={{ fontSize: 14, color: GH.ink60, margin: '12px 0 0', lineHeight: 1.5, maxWidth: 760 }}>
                        Цена часа — стоимость абонемента, делённая на его часы (у «Профи+» — 40 основных
                        и 2 бонусных). 4 индивидуальных часа «Группового мастера» идут
                        сверху и в этот расчёт не входят.
                    </p>
                </section>

                {/* Стандартные цены — одной таблицей без обрывков линий */}
                <section aria-labelledby="subs-std" style={{ marginBottom: 48 }}>
                    <SectionTitle m={inShell} id="subs-std">Без абонемента</SectionTitle>
                    <div style={{
                        display: 'grid',
                        gridTemplateColumns: wide ? `repeat(${STANDARD_PRICES.length}, minmax(0, 1fr))` : 'minmax(0, 1fr)',
                        gap: 1, background: GH.ink10, border: ghsubHairline,
                        ...(inShell ? M_GROUP : null),
                    }}>
                        {STANDARD_PRICES.map(p => (
                            <div key={p.label} style={{
                                background: inShell ? COLOR.card : GH.paper,
                                padding: wide ? '20px 16px' : '12px 16px',
                                display: wide ? 'block' : 'flex',
                                alignItems: 'baseline', justifyContent: 'space-between', gap: 12,
                            }}>
                                <div>
                                    <div style={{ fontWeight: 600, fontSize: 16 }}>{p.label}</div>
                                    <div style={{ fontSize: 14, color: GH.ink60, marginTop: 2 }}>{p.desc}</div>
                                </div>
                                <div className="num" style={{ fontSize: wide ? 28 : 20, fontWeight: 600, marginTop: wide ? 8 : 0, whiteSpace: 'nowrap' }}>
                                    {formatGel(p.price)}<span style={{ fontSize: 14, color: GH.ink60 }}>/ч</span>
                                </div>
                            </div>
                        ))}
                    </div>
                    <p style={{ fontSize: 14, color: GH.ink60, margin: '12px 0 0', lineHeight: 1.5 }}>
                        Пиковые часы <span className="num">09:00–10:00</span> и <span className="num">20:00–22:00</span> —
                        надбавка <span className="num">+5 ₾</span> за каждый час пика.
                    </p>
                </section>

                {/* Цена часа — наглядно */}
                <EffectivePriceChart m={inShell} />

                {/* Скидки и бонусы — только то, что правда работает (владелец, 30.09) */}
                <section aria-labelledby="subs-disc" style={{ marginBottom: 48 }}>
                    <SectionTitle m={inShell} id="subs-disc">Скидки и бонусы</SectionTitle>

                    <div style={{
                        display: 'grid',
                        gridTemplateColumns: wide ? 'repeat(2, minmax(0, 1fr))' : 'minmax(0, 1fr)',
                        gap: 1, background: GH.ink10, border: ghsubHairline, marginBottom: 16,
                        ...(inShell ? M_GROUP : null),
                    }}>
                        {/* Duration — one continuous booking in ONE cabin */}
                        <div style={{ padding: inShell ? 16 : 20, background: inShell ? COLOR.card : GH.paper }}>
                            <div style={{ fontWeight: 600, fontSize: 16, marginBottom: 4 }}>Скидка за длительность</div>
                            <div style={{ fontSize: 14, color: GH.ink60, marginBottom: 12 }}>
                                Непрерывная бронь в <strong style={{ color: GH.ink, fontWeight: 600 }}>одном кабинете</strong> — чем длиннее, тем дешевле час:
                            </div>
                            {[
                                ['2 часа подряд',   '10%'],
                                ['3 часа подряд',   '15%'],
                                ['5+ часов подряд', '20%'],
                            ].map(([lbl, disc], i, arr) => (
                                <div key={lbl} style={{
                                    display: 'flex', justifyContent: 'space-between', alignItems: 'center',
                                    padding: '8px 0',
                                    borderBottom: i < arr.length - 1 ? ghsubHairline : 'none',
                                }}>
                                    <span style={{ fontSize: 14, color: GH.ink80 }}>{lbl}</span>
                                    <strong className="num" style={{ fontSize: 14, fontWeight: 600 }}>−{disc}</strong>
                                </div>
                            ))}
                            <p style={{ fontSize: 14, color: GH.ink60, margin: '12px 0 0', lineHeight: 1.5 }}>
                                Разорванные или параллельные брони в разных кабинетах в эту скидку не складываются.
                            </p>
                        </div>

                        {/* Welcome bonus. X3-02 (аудит 29.09): это 1 бесплатный час
                            (Bonus type='free_hour', auth.py), а не 20 ₾ на счёт —
                            на денежный баланс он не попадает. Срок — 15 дней
                            (WELCOME_BONUS_EXPIRY_DAYS). */}
                        <div style={{ padding: inShell ? 16 : 20, background: inShell ? COLOR.card : GH.paper }}>
                            <div style={{ fontWeight: 600, fontSize: 16, marginBottom: 4 }}>Приветственный бонус</div>
                            <div style={{ fontSize: 14, color: GH.ink60, marginBottom: 12, lineHeight: 1.55 }}>
                                При регистрации мы дарим <strong style={{ color: GH.ink, fontWeight: 600 }}>1 бесплатный час</strong> аренды.
                                Им можно оплатить <strong style={{ color: GH.ink, fontWeight: 600 }}>любую</strong> бронь — индивидуальную
                                или групповую: первый час брони будет бесплатным. Если бронь длиннее —
                                остальное оплачивается как обычно. В часы пик (9:00–10:00 и 20:00–22:00) — только
                                надбавка +5 ₾/ч, как по абонементу. При действующем абонементе приветственный
                                час тратится на бронь до 1 часа.
                            </div>
                            <div style={{ display: 'flex', gap: 24, alignItems: 'baseline', flexWrap: 'wrap' }}>
                                <div>
                                    <div style={{ fontSize: 14, color: GH.ink60 }}>Подарок</div>
                                    <div className="num" style={{ fontSize: 20, fontWeight: 600 }}>1 час</div>
                                </div>
                                <div>
                                    <div style={{ fontSize: 14, color: GH.ink60 }}>Срок</div>
                                    <div className="num" style={{ fontSize: 20, fontWeight: 600 }}>15 дней</div>
                                </div>
                            </div>
                            <p style={{ fontSize: 14, color: GH.ink60, margin: '12px 0 0', lineHeight: 1.5 }}>
                                Успейте попробовать пространство в первые две недели.
                            </p>
                        </div>
                    </div>

                    {/* Priority of charges */}
                    <div style={inShell ? M_BOX : { border: ghsubHairline, padding: '14px 16px' }}>
                        <div className={inShell ? 'ui-overline' : undefined} style={inShell ? { marginBottom: 8 } : { ...ghsubMono, color: GH.label, marginBottom: 8 }}>{inShell ? 'Приоритет скидок' : 'ПРИОРИТЕТ СКИДОК'}</div>
                        <p style={{ fontSize: 14, color: GH.ink, margin: 0, lineHeight: 1.6 }}>
                            Скидки не суммируются — применяется одна, самая выгодная для вас:
                            {' '}<strong style={{ fontWeight: 600 }}>абонемент</strong> → <strong style={{ fontWeight: 600 }}>персональная</strong> → <strong style={{ fontWeight: 600 }}>за длительность</strong>.
                            Надбавка за пиковые часы (+5 ₾/ч) считается поверх итоговой цены.
                            Приветственный час списывается отдельно.
                        </p>
                    </div>

                    {/* Hot booking — approval, not a discount */}
                    <div style={inShell ? { ...M_BOX, marginTop: 12 } : { border: ghsubHairline, padding: '14px 16px', marginTop: 12 }}>
                        <div className={inShell ? 'ui-overline' : undefined} style={inShell ? { marginBottom: 8 } : { ...ghsubMono, color: GH.label, marginBottom: 8 }}>{inShell ? 'Горячая бронь' : 'ГОРЯЧАЯ БРОНЬ'}</div>
                        <p style={{ fontSize: 14, color: GH.ink, margin: 0, lineHeight: 1.6 }}>
                            Бронь менее чем за 12 часов до начала (или менее чем за 24 часа на субботу и воскресенье), а также бронь, сделанная после 21:00 на утро следующего дня (до 12:00), подтверждает администратор. После одобрения — обычная цена, без скидки и без надбавки.
                        </p>
                    </div>
                </section>

                {/* Conditions */}
                <section aria-labelledby="subs-cond" style={{ marginBottom: 40 }}>
                    <SectionTitle m={inShell} id="subs-cond">Условия абонементов</SectionTitle>
                    <div style={{
                        display: 'grid',
                        gridTemplateColumns: wide ? 'repeat(3, minmax(0, 1fr))' : 'minmax(0, 1fr)',
                        gap: 1, background: GH.ink10, border: ghsubHairline,
                        ...(inShell ? M_GROUP : null),
                    }}>
                        {CONDITIONS.map(c => (
                            <div key={c.title} style={{ padding: 20, background: GH.paper }}>
                                <div style={{ fontWeight: 600, fontSize: 16, marginBottom: 8, display: 'flex', alignItems: 'center', gap: 8 }}>
                                    <c.icon size={16} aria-hidden="true" style={{ color: GH.accent }} />
                                    {c.title}
                                </div>
                                <p style={{ fontSize: 14, color: GH.ink60, lineHeight: 1.6, margin: 0 }}>{c.description}</p>
                            </div>
                        ))}
                    </div>
                </section>

                {/* CTA */}
                <div style={{ padding: '24px 0', borderTop: ghsubHairline, display: 'flex', flexDirection: 'column', alignItems: wide ? 'center' : 'stretch', gap: 12, textAlign: wide ? 'center' : 'left' }}>
                    <p style={{ fontSize: 16, color: GH.ink80, margin: 0 }}>
                        Нужно больше часов или особый формат? Подберём условия для вашей практики.
                    </p>
                    <a
                        href="https://t.me/UnboxCenter"
                        target="_blank"
                        rel="noopener noreferrer"
                        className="ui-btn ui-btn--secondary ui-btn--touch"
                    >
                        <MessageCircle size={16} aria-hidden="true" /> Написать в Telegram
                    </a>
                    <Link
                        to={toCatalog('/booking-rules')}
                        style={{ fontSize: 14, color: GH.ink, minHeight: 44, display: 'inline-flex', alignItems: 'center', justifyContent: wide ? 'center' : 'flex-start' }}
                    >
                        <span style={inShell ? { color: COLOR.accentInk, fontWeight: 600 } : { borderBottom: `1px solid ${GH.ink20}` }}>Правила бронирования</span>&nbsp;→
                    </Link>
                </div>

                {!inShell && (
                    <footer style={{ borderTop: `2px solid ${GH.ink}`, padding: '16px 0', marginTop: 32, display: 'flex', justifyContent: 'space-between' }}>
                        <span style={{ ...ghsubMono, color: GH.label }}>UNBOX · 2026</span>
                        <span style={{ ...ghsubMono, color: GH.ink60 }}>Батуми · Грузия</span>
                    </footer>
                )}
            </div>
        </div>
    );
}

/** Активный ли у человека этот тариф (ревью клиентской части 09.11, №16). */
function isCurrentPlan(plan: { id: string; name: string }, sub: Subscription | null | undefined): boolean {
    if (!sub) return false;
    if (sub.expiryDate && new Date(sub.expiryDate).getTime() < Date.now()) return false;
    return sub.planId === plan.id || sub.name === plan.name;
}

function PlanCard({ plan, wide, current, m = false }: { plan: (typeof PLANS)[number]; wide: boolean; current?: Subscription | null; m?: boolean }) {
    const mine = isCurrentPlan(plan, current);
    const tagStyle: React.CSSProperties = m
        ? { fontSize: TEXT.caption, color: COLOR.ink80, padding: '4px 8px', background: COLOR.sunken, borderRadius: RADIUS.control }
        : tag;
    const hasList = plan.features.length > 0 || plan.bonuses.length > 0;
    return (
        <article
            aria-labelledby={`plan-${plan.id}`}
            style={m ? {
                // 09.11 фаза 3: «Популярный» — бирюзовая рамка 1.5 px, не чёрная 2 px.
                border: plan.popular ? `1px solid ${COLOR.accent}` : `1px solid ${COLOR.ink10}`,
                boxShadow: plan.popular ? `inset 0 0 0 0.5px ${COLOR.accent}` : undefined,
                background: COLOR.card,
                borderRadius: RADIUS.sheet,
                padding: 16,
                display: 'flex', flexDirection: 'column',
            } : {
                border: plan.popular ? `2px solid ${GH.ink}` : ghsubHairline,
                background: GH.paper,
                padding: wide ? 20 : 16,
                display: 'flex', flexDirection: 'column',
            }}
        >
            {m ? (
                (mine || plan.badge) && (
                    <span style={{ display: 'flex', marginBottom: 8 }}>
                        <span className={`ui-badge ui-badge--${mine ? 'ok' : 'muted'}`}>
                            {mine
                                ? `Ваш тариф${current?.expiryDate ? ` · до ${formatDayMonth(current.expiryDate)}` : ''}`
                                : plan.badge}
                        </span>
                    </span>
                )
            ) : mine ? (
                <span style={{ ...ghsubMono, color: GH.label, marginBottom: 6 }}>
                    Ваш тариф{current?.expiryDate ? ` · до ${formatDayMonth(current.expiryDate)}` : ''}
                </span>
            ) : plan.badge && (
                <span style={{ ...ghsubMono, color: plan.popular ? GH.label : GH.ink60, marginBottom: 6 }}>
                    {plan.badge}
                </span>
            )}
            <h3 id={`plan-${plan.id}`} style={{ fontWeight: 600, fontSize: 20, margin: 0 }}>{plan.name}</h3>
            <div style={{ fontSize: 14, color: GH.ink60, marginTop: 2 }}>{plan.tagline}</div>

            <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, marginTop: 12, flexWrap: 'wrap' }}>
                <span className="num" style={{ fontSize: 28, fontWeight: 600 }}>{formatGel(plan.price)}</span>
                <span style={{ fontSize: 14, color: GH.ink60 }}>на {daysLabel(plan.durationDays)}</span>
            </div>
            {/* Решение владельца 30.09: выгода — только цена часа, без процентов. */}
            <div className="num" style={{ fontSize: 14, fontWeight: 600, color: GH.label, marginTop: 4 }}>
                ≈ {formatGel(plan.hourPrice)}/ч вместо {formatGel(plan.baseRate)}
            </div>

            <div style={{ display: 'flex', gap: 6, marginTop: 12, flexWrap: 'wrap' }}>
                <span style={tagStyle}>
                    {plan.hours} ч{plan.bonusHours > 0 ? ` + ${plan.bonusHours} ч бонус` : ''}
                </span>
                {plan.capsuleHours > 0 && <span style={tagStyle}>+ {plan.capsuleHours} ч в капсуле</span>}
                {plan.extraNote && <span style={tagStyle}>{plan.extraNote}</span>}
            </div>

            {hasList && (
                <details key={String(wide)} open={wide} className="subs-details" style={{ marginTop: 12, borderTop: ghsubHairline, flex: 1 }}>
                    <summary style={{
                        listStyle: 'none', cursor: 'pointer',
                        minHeight: 44, display: wide ? 'none' : 'flex', alignItems: 'center', justifyContent: 'space-between',
                        fontSize: 14, fontWeight: 500, color: GH.ink,
                    }}>
                        Что входит
                        <ChevronDown size={16} aria-hidden="true" className="subs-chev" />
                    </summary>
                    <div style={{ paddingTop: wide ? 12 : 0, paddingBottom: 4 }}>
                        {plan.features.map(f => (
                            <div key={f} style={{ display: 'flex', gap: 8, alignItems: 'flex-start', marginBottom: 6 }}>
                                <Check size={14} aria-hidden="true" style={{ color: GH.accent, marginTop: 3, flexShrink: 0 }} />
                                <span style={{ fontSize: 14, color: GH.ink80 }}>{f}</span>
                            </div>
                        ))}
                        {plan.bonuses.length > 0 && (
                            <div style={{ marginTop: 10 }}>
                                <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 6 }}>Бонусы</div>
                                {plan.bonuses.map(b => (
                                    <div key={b} style={{ display: 'flex', gap: 8, alignItems: 'flex-start', marginBottom: 4 }}>
                                        <Gift size={14} aria-hidden="true" style={{ color: GH.accent, marginTop: 3, flexShrink: 0 }} />
                                        <span style={{ fontSize: 14, color: GH.ink80 }}>{b}</span>
                                    </div>
                                ))}
                            </div>
                        )}
                    </div>
                </details>
            )}

            {/* Решение владельца 30.09: оформление — через администратора
                в Telegram @UnboxCenter, с готовым текстом. Сервер не трогаем. */}
            <a
                href={orderLink(plan.name)}
                target="_blank"
                rel="noopener noreferrer"
                aria-label={`${mine ? 'Продлить' : 'Оформить'} абонемент «${plan.name}» в Telegram — откроется чат с администратором`}
                className={`ui-btn ui-btn--touch ui-btn--block ${plan.popular ? 'ui-btn--primary' : 'ui-btn--secondary'}`}
                style={{ marginTop: 16 }}
            >
                <MessageCircle size={16} aria-hidden="true" />
                {mine ? 'Продлить в Telegram' : 'Оформить в Telegram'}
            </a>
            <style>{`
                .subs-details > summary::-webkit-details-marker { display: none; }
                .subs-details[open] .subs-chev { transform: rotate(180deg); }
            `}</style>
        </article>
    );
}

const tag: React.CSSProperties = {
    fontSize: 12, color: GH.ink80, padding: '4px 8px', border: ghsubHairline,
};


/* ═══════════════════════════════════════════════════════════════
   Effective price chart — pricing infographic
   ═══════════════════════════════════════════════════════════════ */

/** Инфографика «цена часа» БЕРЁТ цены и часы из SUBSCRIPTION_PLANS (data.ts) —
 *  единого источника, тем же planHourPrice, что и карточки.
 *  Решение владельца 30.09: только цена часа, без процентов; недельная
 *  скидка со страницы убрана.
 *  G2-10 / X4-accessibility-M3: строка — два уровня (сверху название и цена,
 *  снизу полоса на всю ширину), чтобы на 320–390 px полосы не сжимались в
 *  квадратики и цена не обрезалась. */
const _plan = (id: string) => SUBSCRIPTION_PLANS.find(p => p.id === id) as DataPlan | undefined;
const scaleRow = (id: string, accent = false) => {
    const p = _plan(id);
    return p ? [{ name: p.name, perHour: planHourPrice(p), subtitle: `${planHours(p)} ч за ${formatGel(p.price)}`, accent }] : [];
};

const INDIVIDUAL_SCALE = [
    { name: 'Без абонемента', perHour: 20, subtitle: 'обычная ставка', accent: false },
    ...scaleRow('TRIAL'),
    ...scaleRow('WARM_START'),
    ...scaleRow('REGULAR_PRACTITIONER'),
    ...scaleRow('PRO_PLUS', true),
];

const GROUP_SCALE = [
    { name: 'Без абонемента', perHour: 35, subtitle: 'обычная ставка', accent: false },
    ...scaleRow('GROUP_MASTER', true),
];

function EffectivePriceChart({ m = false }: { m?: boolean }) {
    return (
        <section aria-labelledby="subs-chart" style={{ marginBottom: 48 }}>
            <SectionTitle m={m} id="subs-chart">Сколько стоит час</SectionTitle>
            <p style={{ fontSize: 14, color: GH.ink60, margin: '0 0 20px', maxWidth: 560, lineHeight: 1.5 }}>
                Полная полоса — обычная ставка. Чем короче полоса, тем дешевле вам обходится час.
            </p>
            <PriceScale title="Индивидуальный кабинет" baseRate={20} rows={INDIVIDUAL_SCALE} m={m} />
            <div style={{ height: 24 }} />
            <PriceScale title="Групповой формат" baseRate={35} rows={GROUP_SCALE} m={m} />
        </section>
    );
}

function PriceScale({ title, baseRate, rows, m = false }: {
    title: string;
    baseRate: number;
    rows: Array<{ name: string; perHour: number; subtitle: string; accent: boolean }>;
    m?: boolean;
}) {
    return (
        <div>
            <div style={{
                display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 12, flexWrap: 'wrap',
                marginBottom: 8, paddingBottom: 6, borderBottom: m ? 'none' : `1px solid ${GH.ink}`,
                padding: m ? '0 4px' : undefined,
            }}>
                <h3 style={{ fontSize: 16, fontWeight: 600, margin: 0 }}>{title}</h3>
                <div style={{ fontSize: 14, color: GH.ink60 }}>
                    обычно <span className="num">{formatGel(baseRate)}/ч</span>
                </div>
            </div>
            <div style={m ? { border: `1px solid ${COLOR.ink10}`, background: COLOR.card, borderRadius: RADIUS.sheet, overflow: 'hidden' } : { border: ghsubHairline }}>
                {rows.map((r, i) => {
                    const fillPct = Math.min(100, (r.perHour / baseRate) * 100);
                    return (
                        <div key={r.name} style={{
                            padding: '12px 16px',
                            borderTop: i === 0 ? 'none' : ghsubHairline,
                            background: r.accent ? `${GH.accent}0A` : 'transparent',
                        }}>
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 12 }}>
                                <div style={{ minWidth: 0 }}>
                                    <div style={{ fontWeight: 600, fontSize: 14 }}>{r.name}</div>
                                    <div style={{ fontSize: 12, color: GH.ink60, marginTop: 2 }}>{r.subtitle}</div>
                                </div>
                                <div className="num" style={{ fontSize: 16, fontWeight: 600, whiteSpace: 'nowrap' }}>
                                    {r.perHour < baseRate ? '≈ ' : ''}{formatGel(r.perHour)}<span style={{ fontSize: 12, color: GH.ink60 }}>/ч</span>
                                </div>
                            </div>
                            <div
                                aria-hidden="true"
                                style={{ position: 'relative', height: 8, background: m ? COLOR.sunken : GH.ink10, marginTop: 8, borderRadius: m ? SHAPE.pill : 0, overflow: 'hidden' }}
                            >
                                <div style={{
                                    position: 'absolute', left: 0, top: 0, bottom: 0,
                                    width: `${fillPct}%`,
                                    // 09.11 фаза 3: в /m полосы не чёрные (в тёмной теме — белые пятна).
                                    background: r.accent ? GH.accent : (fillPct >= 100 ? GH.ink30 : (m ? COLOR.ink40 : GH.ink)),
                                }} />
                            </div>
                        </div>
                    );
                })}
            </div>
        </div>
    );
}
