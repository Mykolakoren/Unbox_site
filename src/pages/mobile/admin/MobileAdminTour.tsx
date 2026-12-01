import { Compass, BarChart3, CalendarDays, Wallet, Users, MoreHorizontal, CheckCircle2 } from 'lucide-react';
import { OnboardingTour, type Step } from '../OnboardingTour';

// v2 (шаг 5 плана мобильной брони, 30.11): вкладок пять, «Заявки» и «Задачи»
// переехали в «Ещё», переключатель разделов общий — тур покажется ещё раз.
export const ADMIN_TOUR_PREFIX = 'unbox.mobile.admin.tour.v2.';

/**
 * /m/admin onboarding tour — walks new admins through the mobile-admin
 * workspace, one step per bottom tab. Same runner as the cabinet tour,
 * separate storage key so the admin and cabinet "seen" flags are independent.
 *
 * Wave 1 (аудит G9-23): тексты переписаны под то, что реально есть на
 * телефоне. Раньше тур обещал «выручку и новых юзеров» на дашборде,
 * «назначить специалистом» в юзерах и подтверждение для всех операций,
 * пропускал вкладку «Брони» и вёл к «Кабинетам», которых нет в меню.
 * Счётчик «1 из 6» при 7 полосках убран — положение показывают полоски.
 *
 * Шаг 5 (30.11): вкладки Сегодня · Брони · Клиенты · Касса · Ещё. Цель шага —
 * метка data-tour на самой вкладке, а не a[href=…]: ссылка с тем же адресом
 * есть и на экранах («На подтверждении → Заявки», строки «Ещё»), и подсветка
 * могла сесть на неё. Последний шаг показывает переключатель разделов.
 */
const TAB_CASH = '[data-tour="tab-admin-cash"]';

function adminSteps(canCash: boolean): Step[] {
    const steps: Step[] = [
        {
            icon: Compass,
            title: 'Админка на телефоне',
            pill: 'Знакомство',
            body: (
                <>
                    Здесь — <b>ежедневная работа администратора</b>: брони на сегодня,
                    клиенты, {canCash ? 'касса, ' : ''}заявки и задачи. Внизу
                    теперь {canCash ? 'пять вкладок' : 'четыре вкладки'} — за полминуты
                    покажем, что где.
                </>
            ),
        },
        {
            icon: BarChart3,
            title: 'Сегодня',
            pill: 'Сегодня',
            targetSelector: '[data-tour="tab-admin-today"]',
            body: (
                <>
                    <b>Кто придёт и кто должен</b>: сверху «Взять сегодня» — сколько и
                    с кого, ниже брони дня. Неоплаченные выделены красным «к оплате».
                    «Должны» — список с кнопкой <b>«Принять оплату»</b>.
                </>
            ),
        },
        {
            icon: CalendarDays,
            title: 'Брони',
            pill: 'Брони',
            targetSelector: '[data-tour="tab-admin-bookings"]',
            body: (
                <>
                    Все брони по дням с поиском по имени и кабинету. Нажмите на бронь —
                    её можно <b>перенести, продлить, поменять цену или отменить</b> с
                    выбором возврата. Кнопка «+» — новая бронь за клиента.
                </>
            ),
        },
        {
            icon: Users,
            title: 'Клиенты',
            pill: 'Люди',
            targetSelector: '[data-tour="tab-admin-clients"]',
            body: canCash ? (
                <>
                    <b>Клиенты</b> — поиск, баланс и кнопка «＋₾», чтобы пополнить баланс
                    прямо с телефона. Нажмите на клиента — откроется его карточка с
                    бронями и историей баланса.
                </>
            ) : (
                <>
                    <b>Клиенты</b> — поиск по имени, почте и телефону, баланс каждого.
                    Нажмите на клиента — откроется его карточка с бронями и историей
                    баланса.
                </>
            ),
        },
        {
            icon: Wallet,
            title: 'Касса',
            pill: 'Касса',
            targetSelector: TAB_CASH,
            body: (
                <>
                    Сколько сейчас в кассе, итоги за день, неделю или месяц. Кнопка «+» —
                    новая операция, ошибку можно «Вернуть» 5 секунд. Ниже —
                    <b> «Закрыть смену»</b>.
                </>
            ),
        },
        {
            icon: MoreHorizontal,
            title: 'Ещё',
            pill: 'Остальное',
            targetSelector: '[data-tour="tab-admin-more"]',
            body: (
                <>
                    <b>Заявки, задачи и остальное — во вкладке «Ещё»</b>: кабинеты,
                    специалисты, команда, база знаний и CRM клиентов. Число на вкладке —
                    сколько заявок ждёт вашего решения: срочные брони и анкеты
                    специалистов.
                </>
            ),
        },
        {
            icon: CheckCircle2,
            title: 'Готово',
            pill: 'Всё',
            targetSelector: '[data-tour="workspace-switcher"]',
            body: (
                <>
                    Кнопка <b>«Админка»</b> слева вверху — переключатель разделов: «Мой
                    кабинет» с вашими бронями и, если вы ведёте клиентов, Psy-CRM. Отмена
                    брони, выключение кабинета и скрытие анкеты спрашивают подтверждение.
                    Цены и анкеты удобнее менять на компьютере.
                </>
            ),
        },
    ];
    // canCash = false — вкладки «Касса» в меню нет, шаг про неё пропускаем.
    return canCash ? steps : steps.filter(s => s.targetSelector !== TAB_CASH);
}

export function MobileAdminTour({ onClose, canCash = true }: { onClose: () => void; canCash?: boolean }) {
    return (
        <OnboardingTour
            onClose={onClose}
            steps={adminSteps(canCash)}
            storagePrefix={ADMIN_TOUR_PREFIX}
        />
    );
}
