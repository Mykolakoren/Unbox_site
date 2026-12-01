"""СТОРОЖ mobile-step3 — «жизнь с серией» на телефоне (30.11.2026, шаг 3 плана мобильной брони).

Серверная половина («пропуск = обычная отмена, одно сообщение») — в
guard_skip_bookings_2026_11.py. Здесь — экраны. Только чтение исходников.

Что ловит:
  Пропуск   — окно «Пропустить» шлёт на сервер один запрос, а не N отмен (иначе N
              сообщений бота); до нажатия честно сказано, что будет с оплатой, и это
              считает то же зеркало возврата, что остальные подписи; бронь меньше чем
              за сутки по времени Батуми выбрать нельзя; в список попадают только
              свои брони.
  Сегодня   — «Моя неделя» показывает все серии; «Как обычно» и «Повторить из
              последних» считаются по ПРОШЕДШИМ броням (сервер отдаёт их со статусом
              completed — раньше экран их отбрасывал, и строки не появлялись никогда).
  Продление — цена продления серии видна до подтверждения (примерка сервера).
  Оформление — «повторять каждую неделю» — видимый переключатель.
  Ссылка    — /m/bookings?open=<id> открывает только свою бронь; &do=extend
              спрашивает подтверждение, а не продлевает молча.

    python3 backend/tests/guard_mobile_step3_series_2026_11.py
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).parent.parent.parent
M = "src/pages/mobile/"


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _code(rel: str) -> str:
    src = _read(rel)
    src = re.sub(r"\{/\*.*?\*/\}", "", src, flags=re.S)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)(^|[^:'\"`\\])//.*$", r"\1", src)


def _block(src: str, start: str, end: str) -> str:
    i = src.find(start)
    assert i != -1, f"не нашли «{start}»"
    j = src.find(end, i)
    assert j != -1, f"не нашли конец блока после «{start}»"
    return src[i:j]


# ── Пропуск ─────────────────────────────────────────────────────────────

def test_skip_is_one_request_with_honest_preview():
    sheet = _code(M + "SkipSheet.tsx")
    assert "bookingsApi.skipBookings(chosen.map(r => r.b.id))" in sheet, "пропуск ушёл не одним запросом"
    assert "cancelBooking(" not in sheet and "cancelRecurringSeries(" not in sheet, \
        "окно пропуска само отменяет брони по одной — человек получит N сообщений бота"
    api = _code("src/api/bookings.ts")
    assert "api.post('/bookings/skip', { booking_ids: bookingIds, note })" in api
    assert "skipPreview(b, canCancelLate)" in sheet and "skipTotalText(chosen.map(r => r.preview))" in sheet, \
        "до нажатия не сказано, что будет с оплатой"
    assert "disabled={busy || !preview.allowed}" in sheet and "selected={preview.allowed && picked.has(b.id)}" in sheet, \
        "бронь, которую отменить нельзя, можно отметить"
    assert "isLiveBooking(b)" in sheet and "hoursUntilBookingStart(x.b) > 0" in sheet, \
        "в пропуск попали прошедшие или отменённые брони (считать — по времени Батуми, как сервер)"
    # Ревизия 01.12: список, обновившийся сам, не должен переставлять галочки, поставленные
    # руками; а то, в чём сервер отказал, остаётся без галочки и с причиной.
    assert "if (!open || !touched.current || manual.current) return;" in sheet, \
        "после частичного отказа окно само отмечает брони заново — человек отменит то, чего не видит"
    assert "setPicked(prev => new Set([...prev].filter(id => !refused.has(id))));" in sheet
    assert 'data-skip-failed={fail ? \'1\' : undefined}' in sheet and "scrollIntoView({ block: 'nearest' })" in sheet, \
        "причина отказа сервера может остаться за экраном"
    assert "Ничего не менять" not in sheet, "вторая кнопка в подвале съедает место у списка броней на маленьком телефоне"
    assert "setFailed(res.skipped.map(" in sheet, "причины, по которым бронь не отменилась, человеку не показаны"
    assert "dismissible={!busy}" in sheet, "шторку пропуска можно закрыть посреди запроса"
    # «Пропустить» — это отмена, а не пауза: так сказано в описании, на кнопке и после.
    assert "Выбранные брони отменятся." in sheet and "`Отменить ${chosen.length} " in sheet and 'variant="danger"' in sheet, \
        "окно пропуска снова не говорит прямо, что брони отменятся"
    assert "`Отменено ${done} " in sheet and "Пропущено" not in sheet
    # Разовые брони заранее не отмечаем — отменить их «за компанию» легко не глядя.
    assert "const inSeries = allowed.filter(r => isSeriesBooking(r.b));" in sheet \
        and "(inSeries.length > 0 ? inSeries : allowed)" in sheet, "разовые брони снова отмечены заранее вместе с сериями"
    assert "o.appliedRule !== 'CONSECUTIVE_HOURS'" in sheet, "про скидку «часы подряд» предупреждаем там, где её нет"


def test_skip_preview_mirrors_refund_rules():
    rt = _code(M + "refundText.ts")
    fn = _block(rt, "export function skipPreview(", "\nexport function skipTotalText(")
    assert "refundParts(b, 1)" in fn, "предпросмотр пропуска считает возврат не тем же зеркалом, что остальные подписи"
    assert "hoursUntilBookingStart(b) < 24 && b.status !== 'pending_approval'" in fn, \
        "«меньше суток» считается не по времени Батуми или не пускает снять заявку"
    assert "if (late && !canCancelLate)" in fn and "Можно пересдать" in fn
    assert "Часы абонемента не спишутся" in fn and "Оплата ещё не списана — и не спишется" in fn
    # Ревизия удобства 30.11: «пересдать» поясняем, а «не спишем 20 ₾» читали как скидку.
    assert "предложить это время другим" in fn and "Не спишем ${" not in fn
    assert "₾" not in fn.replace("formatGel", ""), "сумма в предпросмотре собрана руками"


def test_skip_only_own_bookings_and_closes_stale_sheet():
    sheet = _code(M + "BookingDetailSheet.tsx")
    assert 'label="Пропустить…"' in sheet
    assert "bookings={bookings.filter(b => !!currentUser && (b.userId === currentUser.email || (b as { userUuid?: string }).userUuid === currentUser.id))}" in sheet, \
        "в окно пропуска из шторки брони попали чужие брони (публичные копии занятости)"
    assert "if (cancelledIds.includes(booking.id)) anchorSkipped.current = true;" in sheet \
        and "if (anchorSkipped.current) onClose();" in sheet, "после пропуска открытой брони шторка показывает её старые данные"
    series = _block(_read(M + "BookingDetailSheet.tsx"), 'title="Серия"', "/* Confirm cancel mode */")
    assert series.index('label="Пропустить…"') < series.index("{!lateForClient && ("), \
        "«Пропустить» спрятано вместе с отменой серии — а пропустить следующие недели можно и когда эта бронь уже завтра"
    today = _code(M + "MobileToday.tsx")
    assert "bookings={myBookings}" in today and "canCancelLate={isBookingAdmin(currentUser)}" in today


# ── Сегодня ─────────────────────────────────────────────────────────────

def test_usual_slot_reads_past_bookings():
    today = _code(M + "MobileToday.tsx")
    past = _block(today, "const myPast = useMemo(", "}, [bookings, currentUser]);")
    assert "b.status === 'completed' || b.status === 'confirmed'" in past, \
        "прошедшие брони (сервер отдаёт их как completed) снова отброшены — «Как обычно» не появится"
    regular = _block(_read(M + "MobileToday.tsx"), "const regularSlot = useMemo(", "/** Last 5 distinct")
    assert "const recent = myPast" in regular and "}, [myPast, sortedFuture, now]);" in regular
    last5 = _block(today, "const lastFive = useMemo(", "}, [myPast, now]);")
    assert "const past = myPast" in last5, "«Повторить из последних» снова считается по будущим броням"
    # Ревизия 01.12: после исправления список впервые появится у людей — и почти весь
    # состоял бы из кабинетов в закрытых центрах (касание → «повторить не получится»).
    assert "locationClosedReason(room.locationId, repeatTargetDate(x.b))" in last5, \
        "«Повторить из последних» предлагает кабинеты в закрытом центре — меню из тупиков"
    assert "for (const winner of candidates) {" in regular and "if (alreadyBooked) continue;" in regular, \
        "«Как обычно» смотрит только на самый свежий слот: если он в закрытом центре, строка пропадает совсем"
    # «Живые» брони (карточка встречи, «Дальше») по-прежнему без прошедших и отменённых.
    assert "&& isLiveBooking(b)" in _block(today, "const myBookings = useMemo(", "}, [bookings, currentUser]);")


def test_my_week_lists_all_series():
    today = _code(M + "MobileToday.tsx")
    block = _block(today, "const mySeries = useMemo(", "}, [sortedFuture, now]);")
    assert "out.push({" in block and "ending: last.dt.getTime() <= limit && !dismissed.has(gid)," in block, \
        "«Моя неделя» снова показывает только серии, которые заканчиваются"
    ret = today[today.index("\n    return ("):]
    assert "<>Постоянные брони</>" in ret and "Пропустить / отпуск" in ret
    assert ret.index('aria-label="Как обычно"') < ret.index("<>Постоянные брони</>") < ret.index("<>Дальше</>")
    # Блок не повторяет «Дальше»: показан при двух сериях и больше или когда серия кончается;
    # у человека с одной серией остаётся ссылка на пропуск.
    assert "(mySeries.length >= 2 || mySeries.some(x => x.ending)) ? (" in ret and "Пропустить неделю или отпуск" in ret
    assert "SERIES_ON[sr.nextAt.getDay()]" in ret and "'раз в 2 недели'" in today, "серия раз в две недели выглядит как еженедельная"
    assert "mySeries.slice(0, SERIES_ROWS)" in ret and "mySeries.length > SERIES_ROWS" in ret, \
        "у человека с пятью сериями «Сегодня» превращается в длинный список"
    assert "setOpenAtSeries(true); setOpenBooking(sr.next);" in ret


# ── Продление и оформление ──────────────────────────────────────────────

def test_series_extension_shows_price_first():
    sheet = _code(M + "BookingDetailSheet.tsx")
    eff = _block(sheet, "const extendN = parseInt(extendCount, 10);", "}, [extendOpen, extendN,")
    assert "bookingsApi.quoteRecurringBooking({" in eff and "occurrences: extendN," in eff, \
        "цена продления серии снова видна только после продления"
    assert "recurringGroupId === groupId && !!b.userId)" in eff, "примерка продления считается по чужим (публичным) броням"
    # Ревизия 01.12: зеркало сервера (extend_recurring_series). Шаг и точка отсчёта — по ВСЕМ
    # броням серии, включая отменённые (иначе после пропуска хвоста примерка считала с другой
    # недели); пороги шага — те же, что на сервере; «бонусом» серию сервер не продлевает.
    assert "b.status === 'confirmed' && !!b.userId" not in eff, "примерка снова берёт только подтверждённые брони серии"
    assert "firstDate: fmtDate(addDays(tail.at, stepDays), 'yyyy-MM-dd')," in eff, \
        "первая дата примерки считается не от последней брони серии (включая отменённые)"
    assert "gapDays <= 8 ? 'weekly' as const : gapDays <= 16 ? 'biweekly' as const : 'monthly' as const" in eff, \
        "пороги шага серии в примерке разошлись с сервером (<=8 → неделя, <=16 → две, иначе четыре)"
    assert "paymentMethod: pay === 'bonus' ? 'balance' : pay," in eff
    assert "targetUserId: ownerUuid" in eff, "админ, продлевая чужую серию, видит цену для себя, а не для хозяина серии"
    routes = _read("backend/app/api/v1/bookings/routes.py")
    ext = _block(routes, "def extend_recurring_series(", "# Build new dates")
    assert "step_days = 7 if delta_days <= 8 else (14 if delta_days <= 16 else 28)" in ext \
        and "dates_sorted = sorted([b.date for b in existing])" in ext, \
        "сервер стал считать шаг серии иначе — примерку на экране нужно привести к нему"
    assert "Спишется не сейчас, а за сутки до каждой брони." in sheet
    assert "сумму покажем сразу после продления" in sheet, "при сбое примерки человек остаётся без объяснения"


def test_checkout_weekly_is_a_visible_switch():
    co = _code(M + "MobileCheckout.tsx")
    assert 'label="Повторять бронь"' in co and "on={recurPattern !== 'once'}" in co
    assert "onChange={() => setRecurPattern(recurPattern === 'once' ? 'weekly' : 'once')}" in co
    assert 'label="Повторять"' not in co, "«Повторять» снова свёрнутая строка"
    assert "useState(4)" in co, "число повторов по умолчанию снова не 4"


# ── Ссылка из бота ──────────────────────────────────────────────────────

def test_open_link_only_own_booking_and_asks_before_extending():
    mb = _code(M + "MobileMyBookings.tsx")
    eff = _block(mb, "const openParam = searchParams.get('open');", "}, [openParam, loaded, bookings, currentUser, searchParams, setSearchParams]);")
    assert "b.userId === currentUser.email || (b as any).userUuid === currentUser.id" in eff, \
        "по ссылке ?open= открывается чужая бронь"
    assert "if (!openParam || !loaded || !currentUser) return;" in eff, "ссылка срабатывает до загрузки броней — «не найдена» для живой брони"
    assert "next.delete('open');" in eff and "next.delete('do');" in eff and "replace: true" in eff
    sheet = _code(M + "BookingDetailSheet.tsx")
    auto = _block(sheet, "const askedExtend = useRef(false);", "async function doExtend()")
    assert "if (isActive && booking.status === 'confirmed') void askExtend();" in auto, \
        "ссылка «продлить» продлевает без вопроса или не для идущей брони"
    assert "doExtend()" not in auto, "по ссылке бота бронь продлевается без подтверждения — это деньги"


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except AssertionError as exc:
                failures += 1
                print(f"  ✗ {name}: {exc}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"  ✗ {name}: {exc!r}")
    print("СТОРОЖ mobile-step3: OK" if not failures else f"СТОРОЖ mobile-step3 УПАЛ ({failures}) — деплой НЕ выкатывать")
    sys.exit(1 if failures else 0)
