"""СТОРОЖ: три удобства телефона — и на компьютере (владелец 01.12.2026: «да, переноси
первые три на компьютер»).

Что не должно сломаться:
  A  «Пропустить неделю / отпуск» на компьютере — то же окно, что на телефоне
     (одна отмена на сервере, одно итоговое сообщение), из вкладки серий и из
     управления каждой серией; в окно попадают только свои брони;
  B  «Продлить серию» на компьютере показывает цену до подтверждения — в обоих
     местах (управление серией и карточка брони). Расчёт — зеркало сервера:
     отсчёт и шаг по всем броням серии, включая отменённые; «до даты»; бонусная
     серия продлевается «как решит сервер»;
  C  «Как войти» в карточке брони и на главной личного кабинета — шаги из данных
     центра; кодов дверей и пароля Wi-Fi в коде сайта нет НИГДЕ (раньше они стояли
     в карточке брони на компьютере, видные любому в коде страницы).

    python3 backend/tests/guard_desktop_port_2026_12.py
"""
import json
import os
import pathlib
import re
import subprocess
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")


def _read(rel: str) -> str:
    return open(os.path.join(ROOT, rel), encoding="utf-8").read()


def _code(rel: str) -> str:
    src = _read(rel)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", src)


def _node(script: str):
    r = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert r.returncode == 0, f"node: {r.stderr[-500:]}"
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_a_skip_on_desktop():
    page = _code("src/pages/MyBookingsPage.tsx")
    assert "import { SkipSheet } from './mobile/SkipSheet';" in page, "на компьютере своё окно пропуска вместо общего"
    assert "<SkipSheet" in page and "bookings={myBookings}" in page and "canCancelLate={isBookingAdmin(currentUser)}" in page
    assert "(b.userId === currentUser.email || (b as { userUuid?: string }).userUuid === currentUser.id)" in page, \
        "в окно пропуска попадут чужие брони"
    assert "Пропустить неделю / отпуск" in page and "onClick={() => openSkip(null)}" in page
    assert "return next ? () => openSkip(next) : undefined;" in page and "Пропустить…" in page, \
        "у серии нет кнопки «Пропустить…» (или она есть и у серии без будущих броней — окно открылось бы пустым)"
    assert "cancelBooking(" not in page[page.index("const skipSheet = ("):page.index("const skipSheet = (") + 600]


def test_a_b_specialist_page_too():
    """Специалиста сайт ведёт не в «Мои брони», а в «Бронирования» кабинета специалиста —
    там своя вкладка «Серии». Без неё перенос на компьютер мимо главных пользователей серий."""
    crm = _code("src/pages/crm/CrmBookings.tsx")
    assert "import { SkipSheet } from '../mobile/SkipSheet';" in crm and "<SkipSheet" in crm and "bookings={myBookings}" in crm
    assert "onClick={() => openSkip(null)}" in crm and "onClick={() => openSkip(g.recurringGroupId)}" in crm
    assert "useSeriesExtendQuote(quoteReq)" in crm and "<SeriesQuoteLine quote={quote}" in crm, \
        "в «Бронированиях» специалиста продление серии снова без цены"
    shared = _code("src/components/SeriesQuoteLine.tsx")
    assert "Спишется не сейчас, а за сутки до каждой брони." in shared and "сумму покажем сразу после продления" in shared


def test_b_price_before_extending():
    page = _code("src/pages/MyBookingsPage.tsx")
    assert page.count("useSeriesExtendQuote(") >= 2, "цена продления посчитана не в обоих местах"
    assert page.count("<SeriesQuoteLine ") == 2


def test_b_extend_request_mirrors_server():
    out = _node("""
import { seriesExtendRequest } from './src/utils/seriesExtendQuote.ts';
const b = (id, date, status = 'confirmed', extra = {}) => ({ id, date: date + 'T00:00:00', startTime: '17:00', duration: 60,
  resourceId: 'unbox_99_room_3', status, format: 'individual', paymentMethod: 'balance', recurringGroupId: 'g', ...extra });
const weekly = [b('1','2026-12-01'), b('2','2026-12-08'), b('3','2026-12-15','cancelled'), b('4','2026-12-22','cancelled')];
console.log(JSON.stringify({
  // хвост серии пропущен — продление считается от последней даты серии (22.12), как на сервере
  skipped: seriesExtendRequest(weekly, 'g', { count: 4 }, () => 'unbox_99'),
  biweekly: seriesExtendRequest([b('1','2026-12-01'), b('2','2026-12-15')], 'g', { count: 2 }).pattern,
  gap10: seriesExtendRequest([b('1','2026-12-01'), b('2','2026-12-11')], 'g', { count: 1 }).pattern,
  gap20: seriesExtendRequest([b('1','2026-12-01'), b('2','2026-12-21')], 'g', { count: 1 }).pattern,
  until: seriesExtendRequest(weekly, 'g', { pattern: 'weekly', untilDate: '2027-01-19' }).occurrences,
  untilNone: seriesExtendRequest(weekly, 'g', { untilDate: '2026-12-25' }),
  bonus: seriesExtendRequest([b('1','2026-12-01', 'confirmed', { paymentMethod: 'bonus' })], 'g', { count: 1 }).paymentMethod,
  other: seriesExtendRequest(weekly, 'нет', { count: 1 }),
  zero: seriesExtendRequest(weekly, 'g', { count: 0 }),
}));
""")
    s = out["skipped"]
    assert s["firstDate"] == "2026-12-29" and s["pattern"] == "weekly" and s["occurrences"] == 4, \
        f"после пропуска хвоста примерка считает не от последней даты серии: {s}"
    assert s["locationId"] == "unbox_99" and s["startTime"] == "17:00"
    assert out["biweekly"] == "biweekly" and out["gap10"] == "biweekly" and out["gap20"] == "monthly", \
        f"пороги шага разошлись с сервером (<=8 неделя, <=16 две, иначе четыре): {out}"
    assert out["until"] == 4, f"«до даты» 19.01 от 22.12 — это 29.12, 05.01, 12.01, 19.01: {out['until']}"
    assert out["untilNone"] is None and out["other"] is None and out["zero"] is None
    assert out["bonus"] == "balance", "бонусную серию сервер продлевает «как решит сам» — примерка должна так же"
    server = _read("backend/app/api/v1/bookings/routes.py")
    ext = server[server.index("def extend_recurring_series("):server.index("# Build new dates")]
    assert "step_days = 7 if delta_days <= 8 else (14 if delta_days <= 16 else 28)" in ext, \
        "сервер стал считать шаг серии иначе — примерку на компьютере нужно привести к нему"


def test_c_how_to_enter_and_no_secrets_anywhere():
    page = _code("src/pages/MyBookingsPage.tsx")
    assert "const entry = bookingEntry(booking);" in page and "Как войти" in page and "entry.map(line =>" in page
    dash = _code("src/pages/DashboardOverview.tsx")
    assert "nextLoc!.entry!.map(line =>" in dash, "на главной личного кабинета нет «Как войти»"
    leaks = []
    for path in list(pathlib.Path(ROOT, "src").rglob("*.ts*")) + [pathlib.Path(ROOT, "index.html")]:
        text = path.read_text(encoding="utf-8", errors="ignore")
        # пароль Wi-Fi был «unboxyourself»; адрес страницы Facebook «UnboxYourself1» — не он
        if re.search(r"\b\d{4}#|unboxyourself(?!1)", text, re.I):
            leaks.append(str(path.relative_to(ROOT)))
    assert not leaks, f"в коде сайта снова код двери или пароль Wi-Fi — их видит любой в коде страницы: {leaks}"


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except AssertionError as exc:
                failures += 1
                print(f"  ✗ {name}: {exc}"[:700])
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"  ✗ {name}: {exc!r}"[:700])
    print("СТОРОЖ desktop-port: OK" if not failures else f"СТОРОЖ desktop-port УПАЛ ({failures}) — деплой НЕ выкатывать")
    sys.exit(1 if failures else 0)
