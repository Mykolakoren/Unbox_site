"""СТОРОЖ: напоминания о брони в Telegram, которые помогают (шаг 4 мобильной брони, 28.11).

Два новых сообщения владельцу брони (services/booking_reminders.py), оба
выключены флагами, пока владелец не утвердит тексты:
  «накануне»     — утром одно сообщение про все брони на завтра: до какого часа
                   отмена с возвратом, кнопки-ссылки «Открыть бронь» / «Перенести»;
  «перед концом» — за 5–15 минут до конца брони, если следующие 30 минут в
                   кабинете свободны: «Продлить на 30 минут».

Что ловит:
  * накануне: два сообщения одному человеку или повтор каждые 10 минут; письмо
    ночью (до 08:00 и с 21:00); письмо человеку без Telegram или из архива;
    бронь не на завтра; только что созданная бронь; после переноса напоминание
    не взвелось заново; пропал срок «до сегодня ЧЧ:ММ» или «уже закрыта»;
    сбой отправки одному помешал остальным или долбит его каждые 10 минут;
  * перед концом: предложили продлить, когда следом занято / заявка на
    подтверждении / бронь на пересдаче, после 22:00, в закрытом центре, в
    закреплённом кабинете; повтор; после продления не взвелось заново;
  * кнопки: появилась кнопка-действие (callback) вместо ссылки; адрес сайта
    вписан строкой, а не взят из settings.SITE_URL;
  * включение: шаг работает при выключенном флаге; сбой одного шага роняет
    ручку /telegram/send-reminders или соседний шаг;
  * деньги и брони: модуль пишет в бронь что-то кроме двух своих отметок;
    ради напоминаний пришлось править bookings/routes.py;
  * лист ожидания: сработавшая подписка снова пропала из «Слежу за слотами»,
    ссылка «слот освободился» ведёт в никуда.

Без сети и боевой базы: SQLite в памяти, время заморожено (пн 05.10.2026),
отправка подменена на самом объекте telegram_service.

    python3 backend/tests/guard_booking_reminders_2026_11.py
"""
import contextlib
import logging
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ENVIRONMENT", "development")

import guard_hours_pool_moves as H  # noqa: E402

_BACKEND = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
_REPO = os.path.join(_BACKEND, "..")
TODAY = datetime(2026, 10, 5)        # понедельник; «завтра» — вторник 06.10
NEW_COLUMNS = {"reminder_day_sent_for", "reminder_end_sent_for"}


def _src(*parts) -> str:
    return open(os.path.join(_REPO, *parts), encoding="utf-8").read()


def _utc(hh, mm=0, day=5):
    """Момент «день октября 2026, ЧЧ:ММ по Тбилиси» — в UTC, для H.frozen_time(at=…)."""
    return datetime(2026, 10, day, hh, mm) - timedelta(hours=4)


def _db():
    from app.models.location import Location
    s = H._db()   # Кабинет 1, Кабинет 2, Капсула 1 — все в unbox_uni
    s.add(Location(id="unbox_uni", name="Unbox Uni", address="Тбел Абусеридзе, 38"))
    s.commit()
    return s


def _person(s, name, tg="100", archived=False):
    u = H._user(s, name=name)
    u.telegram_id = tg
    u.archived_at = datetime(2026, 9, 1) if archived else None
    s.add(u)
    s.commit()
    s.refresh(u)
    return u


def _booking(s, user, *, start, day=1, minutes=60, resource="room_1", status="confirmed",
             created_at=datetime(2026, 10, 3, 6, 0), **over):
    """Бронь напрямую в базу (без денег): `day` — через сколько дней от 05.10,
    `created_at` — часами сервера (UTC), как пишет сайт."""
    from app.models.booking import Booking
    b = Booking(resource_id=resource, location_id="unbox_uni", date=TODAY + timedelta(days=day),
                start_time=start, duration=minutes, status=status, final_price=20.0,
                payment_method="balance", user_id=user.email, user_uuid=user.id,
                created_at=created_at, **over)
    s.add(b)
    s.commit()
    s.refresh(b)
    return b


@contextlib.contextmanager
def _fake_telegram(fail_chats=()):
    """Подменить отправку на самом объекте бота; на выходе вернуть как было."""
    from app.services import booking_reminders
    from app.services.telegram import telegram_service
    sent = []
    fail = set(fail_chats)

    def fake(*, chat_id, text, parse_mode=None, disable_web_page_preview=True, reply_markup=None):
        if chat_id in fail:
            return False
        sent.append({"chat_id": chat_id, "text": text, "parse_mode": parse_mode, "markup": reply_markup})
        return True

    sent_fail = fail  # тест может менять набор «недоступных» на ходу
    telegram_service._send_message = fake
    booking_reminders._retry_after.clear()
    try:
        yield sent, sent_fail
    finally:
        telegram_service.__dict__.pop("_send_message", None)
        booking_reminders._retry_after.clear()


def _buttons(markup):
    return [btn for row in markup["inline_keyboard"] for btn in row]


def _row(s, b):
    from app.models.booking import Booking
    s.expire_all()
    return s.get(Booking, b.id)


# ── Накануне ─────────────────────────────────────────────────────────────────

def test_day_one_message_per_person_and_no_repeat():
    from app.services import booking_reminders as R
    with H.frozen_time(), _fake_telegram() as (sent, _):
        s = _db()
        anna = _person(s, "Анна", tg="101")
        boris = _person(s, "Борис", tg="102")
        a1 = _booking(s, anna, start="11:00", minutes=90)
        a2 = _booking(s, anna, start="15:00", resource="cap_1")
        b1 = _booking(s, boris, start="12:00", resource="room_2")
        out = R.send_day_before(s)
        assert out["sent"] == 2 and out["bookings"] == 3, f"ждали 2 сообщения про 3 брони: {out}"
        assert sorted(m["chat_id"] for m in sent) == ["101", "102"], "одно сообщение на человека"
        assert all(m["parse_mode"] == "HTML" for m in sent)
        # Отметка — НАЧАЛО брони, а не момент отправки.
        assert _row(s, a1).reminder_day_sent_for == datetime(2026, 10, 6, 11, 0)
        assert _row(s, a2).reminder_day_sent_for == datetime(2026, 10, 6, 15, 0)
        assert _row(s, b1).reminder_day_sent_for == datetime(2026, 10, 6, 12, 0)
        sent.clear()
        again = R.send_day_before(s)
        assert again["sent"] == 0 and not sent, "повторный запуск крона через 10 минут должен молчать"


def test_day_quiet_before_8_and_from_21():
    from app.services import booking_reminders as R
    for hh, mm, expect in ((7, 59, 0), (21, 0, 0), (23, 30, 0), (20, 59, 1), (8, 0, 1)):
        with H.frozen_time(at=_utc(hh, mm)), _fake_telegram() as (sent, _):
            s = _db()
            _booking(s, _person(s, "Анна"), start="14:00")
            out = R.send_day_before(s)
            assert len(sent) == expect, f"в {hh:02d}:{mm:02d} ждали сообщений: {expect}, ушло {len(sent)}"
            assert out["quiet_hours"] is (expect == 0)


def test_day_skips_no_telegram_archived_and_wrong_day():
    from app.services import booking_reminders as R
    with H.frozen_time(), _fake_telegram() as (sent, _):
        s = _db()
        _booking(s, _person(s, "Без бота", tg=None), start="11:00")
        _booking(s, _person(s, "Архивный", tg="103", archived=True), start="12:00", resource="room_2")
        late = _person(s, "Послезавтра", tg="104")
        _booking(s, late, start="11:00", day=2)
        _booking(s, late, start="18:00", day=0)                                 # сегодня — не «завтра»
        _booking(s, _person(s, "Отменил", tg="105"), start="13:00", status="cancelled")
        _booking(s, _person(s, "Заявка", tg="106"), start="16:00", status="pending_approval")
        out = R.send_day_before(s)
        assert not sent, f"никому из них писать нельзя, а ушло: {[m['chat_id'] for m in sent]}"
        assert out["skipped_no_telegram"] == 1 and out["skipped_archived"] == 1, out


def test_day_fresh_booking_waits_three_hours():
    from app.services import booking_reminders as R
    with H.frozen_time(), _fake_telegram() as (sent, _):      # 10:00 по Тбилиси = 06:00 UTC
        s = _db()
        _booking(s, _person(s, "Анна"), start="14:00", created_at=datetime(2026, 10, 5, 5, 0))  # час назад
        out = R.send_day_before(s)
        assert not sent and out["skipped_fresh"] == 1, "только что созданную бронь не напоминаем"
    with H.frozen_time(at=_utc(12, 0)), _fake_telegram() as (sent, _):   # прошло 3 часа
        assert R.send_day_before(s)["sent"] == 1 and len(sent) == 1, "через 3 часа напоминание уходит"


def test_day_rearms_after_reschedule():
    from app.services import booking_reminders as R
    with H.frozen_time(), _fake_telegram() as (sent, _):
        s = _db()
        b = _booking(s, _person(s, "Анна"), start="11:00")
        assert R.send_day_before(s)["sent"] == 1
        # Перенос на другое время того же дня — routes.py отметку не трогает.
        b = _row(s, b)
        b.start_time = "16:00"
        s.add(b); s.commit()
        assert R.send_day_before(s)["sent"] == 1, "после переноса напоминание должно взвестись само"
        assert "16:00–17:00" in sent[-1]["text"]
        assert R.send_day_before(s)["sent"] == 0
        # Перенос на послезавтра — сегодня молчим, завтра напомним.
        b = _row(s, b)
        b.date = TODAY + timedelta(days=2)
        s.add(b); s.commit()
        assert R.send_day_before(s)["sent"] == 0
    with H.frozen_time(at=_utc(9, 0, day=6)), _fake_telegram() as (sent, _):
        assert R.send_day_before(s)["sent"] == 1 and "7 октября" in sent[-1]["text"]


def test_day_text_one_booking():
    """Тексты утверждает владелец — меняются только вместе с этим сторожем."""
    from app.services import booking_reminders as R
    with H.frozen_time(), _fake_telegram() as (sent, _):      # пн 10:00
        s = _db()
        _booking(s, _person(s, "Открыт", tg="201"), start="11:00", minutes=90)          # до начала 25 ч
        _booking(s, _person(s, "Закрыт", tg="202"), start="09:00", resource="room_2")   # до начала 23 ч
        _booking(s, _person(s, "Ровно", tg="203"), start="10:00", resource="cap_1")     # ровно 24 ч
        R.send_day_before(s)
        text = {m["chat_id"]: m["text"] for m in sent}
        assert text["201"] == (
            "📅 <b>Завтра, вт, 6 октября, 11:00–12:30</b>\n"
            "📍 Кабинет 1 · Unbox Uni\n"
            "\n"
            "Отменить с полным возвратом можно до сегодня 11:00. Позже — только «Пересдать»."
        ), text["201"]
        assert text["202"] == (
            "📅 <b>Завтра, вт, 6 октября, 09:00–10:00</b>\n"
            "📍 Кабинет 2 · Unbox Uni\n"
            "\n"
            "Отмена с возвратом уже закрыта — бронь можно пересдать."
        ), text["202"]
        assert "уже закрыта" in text["203"], "ровно за сутки крон уже списывает — срок прошёл"


def test_day_text_several_bookings():
    from app.services import booking_reminders as R
    with H.frozen_time(), _fake_telegram() as (sent, _):
        s = _db()
        anna = _person(s, "Анна", tg="201")
        _booking(s, anna, start="15:00", resource="cap_1")
        _booking(s, anna, start="09:00", resource="room_2")
        _booking(s, anna, start="11:00", minutes=90)
        closed = _person(s, "Всё закрыто", tg="202")
        _booking(s, closed, start="09:00", resource="cap_1")
        _booking(s, closed, start="09:30", minutes=30, resource="room_1")
        R.send_day_before(s)
        text = {m["chat_id"]: m["text"] for m in sent}
        assert text["201"] == (
            "📅 <b>Завтра, вт, 6 октября — 3 брони</b>\n"
            "\n"
            "• 09:00–10:00 · Кабинет 2 — отмена с возвратом уже закрыта\n"
            "• 11:00–12:30 · Кабинет 1 — отмена с возвратом до 11:00\n"
            "• 15:00–16:00 · Капсула 1 — отмена с возвратом до 15:00\n"
            "\n"
            "Позже указанного времени бронь можно только пересдать."
        ), text["201"]
        assert text["202"] == (
            "📅 <b>Завтра, вт, 6 октября — 2 брони</b>\n"
            "\n"
            "• 09:00–10:00 · Капсула 1\n"
            "• 09:30–10:00 · Кабинет 1\n"
            "\n"
            "Отмена с возвратом уже закрыта — брони можно пересдать."
        ), text["202"]


def test_day_text_helpers():
    from app.services.telegram import DayReminderItem, TelegramService as T
    assert [T._plural_bookings(n) for n in (1, 2, 4, 5, 11, 12, 21, 22, 25)] == \
        ["бронь", "брони", "брони", "броней", "броней", "броней", "бронь", "брони", "броней"]
    assert T._fmt_date_short(datetime(2026, 12, 1)) == "вт, 1 декабря"
    assert T._fmt_date(datetime(2026, 12, 1)) == "Вторник, 1 декабря", "старый формат даты не должен измениться"

    def item(i, start="11:00", room="Кабинет <1> & Ко", loc="UNBOX 99"):
        return DayReminderItem(booking_id=f"id{i}", date=datetime(2026, 12, 1), start_time=start,
                               end_time="12:00", resource_name=room, location_name=loc, refund_open=True)

    one = T.booking_day_reminder_text([item(1)])
    assert "Кабинет &lt;1&gt; &amp; Ко · UNBOX 99" in one and "<1>" not in one, "название кабинета должно экранироваться"
    # Брони в разных центрах — центр дописывается в строку; в одном — нет.
    two = T.booking_day_reminder_text([item(1, room="Кабинет 2"), item(2, room="Кабинет 2", loc="Neo School")])
    assert "Кабинет 2 · UNBOX 99 —" in two and "Кабинет 2 · Neo School —" in two
    same = T.booking_day_reminder_text([item(1, room="Кабинет 2"), item(2, room="Кабинет 3")])
    assert "UNBOX 99" not in same
    # Длинный список не раздувает сообщение.
    many = T.booking_day_reminder_text([item(i) for i in range(20)])
    assert "— 20 броней" in many and many.count("\n• ") == T.DAY_REMINDER_MAX_LINES and "… и ещё 8" in many
    assert len(many) < 3800


def test_day_buttons_are_site_links():
    from app.core.config import settings
    from app.services import booking_reminders as R
    assert settings.SITE_URL == "https://unbox.com.ge"
    with H.frozen_time(), _fake_telegram() as (sent, _):
        s = _db()
        one = _person(s, "Одна", tg="301")
        b = _booking(s, one, start="11:00")
        many = _person(s, "Много", tg="302")
        _booking(s, many, start="12:00", resource="room_2")
        _booking(s, many, start="14:00", resource="room_2")
        R.send_day_before(s)
        markup = {m["chat_id"]: m["markup"] for m in sent}
        single = _buttons(markup["301"])
        assert [x["text"] for x in single] == ["Открыть бронь", "Перенести"], single
        assert single[0]["url"] == f"{settings.SITE_URL}/m/bookings?open={b.id}"
        assert single[1]["url"] == f"{settings.SITE_URL}/m/find?reschedule={b.id}&date=2026-10-06"
        # Срок переноса и отмены с возвратом прошёл (до начала меньше суток) — кнопки
        # «Перенести» нет: она вела бы в отказ. Остаётся «Открыть бронь».
        from app.services.telegram import DayReminderItem, TelegramService
        late = DayReminderItem(booking_id="x", date=b.date, start_time="09:00", end_time="10:00",
                               resource_name="Кабинет 1", location_name=None, refund_open=False)
        assert [x["text"] for x in _buttons(TelegramService.booking_day_reminder_markup([late]))] == ["Открыть бронь"]
        several = _buttons(markup["302"])
        assert len(several) == 1 and several[0] == {"text": "Мои брони", "url": f"{settings.SITE_URL}/m/bookings"}, several
        for btn in single + several:
            assert set(btn) == {"text", "url"}, f"кнопка — только ссылка, без действия из бота: {btn}"
            assert btn["url"].startswith(settings.SITE_URL + "/")


def test_buttons_take_site_address_from_settings():
    from app.core.config import settings
    from app.services.telegram import DayReminderItem, TelegramService as T
    it = DayReminderItem(booking_id="abc", date=datetime(2026, 12, 1), start_time="11:00", end_time="12:00",
                         resource_name="Кабинет 3", location_name=None, refund_open=True)
    orig = settings.SITE_URL
    settings.SITE_URL = "https://stand.example/"
    try:
        urls = [x["url"] for m in (T.booking_day_reminder_markup([it]), T.booking_day_reminder_markup([it, it]),
                                   T.booking_end_reminder_markup("abc")) for x in _buttons(m)]
    finally:
        settings.SITE_URL = orig
    assert urls == [
        "https://stand.example/m/bookings?open=abc",
        "https://stand.example/m/find?reschedule=abc&date=2026-12-01",
        "https://stand.example/m/bookings",
        "https://stand.example/m/bookings?open=abc&do=extend",
    ], urls
    for name in ("booking_reminders.py",):
        assert "unbox.com.ge" not in _src("backend", "app", "services", name), "адрес сайта вписан строкой"
    tg = _src("backend", "app", "services", "telegram.py")
    new_part = tg[tg.index("def _site_link("):tg.index("# ─── Helpers")]
    assert "unbox.com.ge" not in new_part and "callback_data" not in new_part


def test_day_failed_send_does_not_block_others_and_cools_down():
    from app.services import booking_reminders as R
    with H.frozen_time(), _fake_telegram(fail_chats={"401"}) as (sent, fail):
        s = _db()
        blocked = _person(s, "Заблокировал бота", tg="401")
        ok = _person(s, "Обычный", tg="402")
        b_blocked = _booking(s, blocked, start="11:00")
        _booking(s, ok, start="12:00", resource="room_2")
        out = R.send_day_before(s)
        assert out["sent"] == 1 and out["failed"] == 1 and [m["chat_id"] for m in sent] == ["402"], out
        assert _row(s, b_blocked).reminder_day_sent_for is None, "отметка — только после удачной отправки"
        fail.clear()                                         # бот снова доступен
        again = R.send_day_before(s)
        assert again["sent"] == 0 and again["cooldown"] == 1, "не долбим недоступного каждые 10 минут"
    with H.frozen_time(at=_utc(11, 1)), _fake_telegram() as (sent, _):
        R._retry_after[str(blocked.id)] = datetime(2026, 10, 5, 11, 0)   # час ожидания истёк минуту назад
        assert R.send_day_before(s)["sent"] == 1 and sent[0]["chat_id"] == "401", "через час — повторная попытка"


def test_day_time_budget_defers_to_next_run():
    from app.services import booking_reminders as R
    with H.frozen_time(), _fake_telegram() as (sent, _):
        s = _db()
        b = _booking(s, _person(s, "Анна"), start="11:00")
        out = R.send_day_before(s, budget_sec=0)
        assert out["deferred"] == 1 and out["sent"] == 0 and not sent, out
        assert _row(s, b).reminder_day_sent_for is None
        assert R.send_day_before(s)["sent"] == 1, "не успели в этот запуск — уйдёт следующим"


def test_day_skips_booking_in_closed_location():
    from app.models.location import Location
    from app.services import booking_reminders as R
    with H.frozen_time(), _fake_telegram() as (sent, _):
        s = _db()
        loc = s.get(Location, "unbox_uni")
        loc.open_until = "2026-10-05"                       # завтра центр уже не работает
        s.add(loc); s.commit()
        _booking(s, _person(s, "Анна"), start="11:00")
        out = R.send_day_before(s)
        assert not sent and out["skipped_closed_location"] == 1, "по закрытому адресу не зовём"


# ── Перед концом ─────────────────────────────────────────────────────────────

def test_end_offers_extension_when_next_30_min_free():
    from app.core.config import settings
    from app.services import booking_reminders as R
    with H.frozen_time(at=_utc(10, 20)), _fake_telegram() as (sent, _):
        s = _db()
        anna = _person(s, "Анна", tg="501")
        b = _booking(s, anna, start="09:30", day=0)                                     # до 10:30
        _booking(s, _person(s, "Сосед", tg="502"), start="12:00", day=0)                # тот же кабинет, позже
        _booking(s, _person(s, "Другой кабинет", tg="503"), start="10:30", day=0, resource="room_2")
        out = R.send_before_end(s)
        assert out["sent"] == 1 and len(sent) == 1 and sent[0]["chat_id"] == "501", out
        assert sent[0]["text"] == (
            "⏳ <b>Через 10 минут бронь заканчивается</b>\n"
            "📍 Кабинет 1, до 10:30\n"
            "\n"
            "После вас кабинет свободен до 12:00. "
            "Можно продлить на 30 минут — цену покажем до подтверждения."
        ), sent[0]["text"]
        btn = _buttons(sent[0]["markup"])
        assert btn == [{"text": "Продлить на 30 минут",
                        "url": f"{settings.SITE_URL}/m/bookings?open={b.id}&do=extend"}], btn
        assert _row(s, b).reminder_end_sent_for == datetime(2026, 10, 5, 10, 30), "отметка — КОНЕЦ брони"
        sent.clear()
        assert R.send_before_end(s)["sent"] == 0 and not sent, "повтор должен молчать"


def _end_case(next_booking=None, **mine):
    """Бронь Анны до 10:30 (сейчас 10:20) + необязательная следующая в том же
    кабинете; возвращает (сколько сообщений ушло, счётчики, текст)."""
    from app.services import booking_reminders as R
    with H.frozen_time(at=_utc(10, 20)), _fake_telegram() as (sent, _):
        s = _db()
        mine.setdefault("start", "09:30")
        mine.setdefault("day", 0)
        _booking(s, _person(s, "Анна", tg="501"), **mine)
        if next_booking:
            _booking(s, _person(s, "Следующий", tg="502"), day=0, **next_booking)
        out = R.send_before_end(s)
        return len(sent), out, (sent[0]["text"] if sent else "")


def test_end_silent_when_next_slot_taken():
    n, out, _ = _end_case(next_booking=dict(start="10:30"))
    assert n == 0 and out["skipped_busy"] == 1, "следом подтверждённая бронь — продлевать некуда"
    n, out, _ = _end_case(next_booking=dict(start="10:30", status="pending_approval"))
    assert n == 0 and out["skipped_busy"] == 1, "заявка на подтверждении тоже держит время"
    n, out, _ = _end_case(next_booking=dict(start="10:30", is_re_rent_listed=True))
    assert n == 0 and out["skipped_busy"] == 1, "бронь на пересдаче свободной не считаем"
    n, out, _ = _end_case(next_booking=dict(start="10:45", minutes=30))
    assert n == 0 and out["skipped_busy"] == 1, "следующая начинается через 15 минут — 30 минут не помещаются"
    n, _, text = _end_case(next_booking=dict(start="10:30", status="cancelled"))
    assert n == 1 and "свободен до 22:00" in text, "отменённая бронь время не держит"
    n, _, text = _end_case(next_booking=dict(start="11:00"))
    assert n == 1 and "свободен до 11:00" in text, "ровно 30 минут до следующей — предлагаем"


def test_end_silent_at_closing_time_and_in_closed_location():
    from app.models.location import Location
    from app.services import booking_reminders as R
    with H.frozen_time(at=_utc(21, 50)), _fake_telegram() as (sent, _):
        s = _db()
        _booking(s, _person(s, "Анна", tg="501"), start="21:00", day=0)                 # до 22:00
        out = R.send_before_end(s)
        assert not sent and out["skipped_closing"] == 1, "после 22:00 центр закрыт — продлевать некуда"
    with H.frozen_time(at=_utc(21, 20)), _fake_telegram() as (sent, _):
        s = _db()
        _booking(s, _person(s, "Анна", tg="501"), start="20:30", day=0)                 # до 21:30
        assert R.send_before_end(s)["sent"] == 1 and "свободен до 22:00" in sent[0]["text"]
    with H.frozen_time(at=_utc(10, 20)), _fake_telegram() as (sent, _):
        s = _db()
        loc = s.get(Location, "unbox_uni")
        loc.open_until = "2026-10-04"                       # центр закрылся вчера
        s.add(loc); s.commit()
        _booking(s, _person(s, "Анна", tg="501"), start="09:30", day=0)
        out = R.send_before_end(s)
        assert not sent and out["skipped_closed_location"] == 1, "центр в этот день не работает"


def test_end_window_is_5_to_15_minutes():
    from app.services import booking_reminders as R
    # Бронь 09:30–10:30. Окно: конец в (сейчас+5, сейчас+15].
    for hh, mm, expect in ((10, 14, 0), (10, 15, 1), (10, 24, 1), (10, 25, 0), (10, 26, 0), (10, 31, 0)):
        with H.frozen_time(at=_utc(hh, mm)), _fake_telegram() as (sent, _):
            s = _db()
            _booking(s, _person(s, "Анна", tg="501"), start="09:30", day=0)
            R.send_before_end(s)
            assert len(sent) == expect, f"в {hh}:{mm:02d} ждали сообщений: {expect}, ушло {len(sent)}"
            if expect:
                assert f"Через {30 - mm} минут бронь заканчивается" in sent[0]["text"]


def test_end_rearms_after_extension():
    from app.services import booking_reminders as R
    with H.frozen_time(at=_utc(10, 20)), _fake_telegram() as (sent, _):
        s = _db()
        b = _booking(s, _person(s, "Анна", tg="501"), start="09:30", day=0)
        assert R.send_before_end(s)["sent"] == 1
        b = _row(s, b)
        b.duration = 90                                     # продлили до 11:00
        s.add(b); s.commit()
        assert R.send_before_end(s)["sent"] == 0, "до нового конца ещё 40 минут"
    with H.frozen_time(at=_utc(10, 50)), _fake_telegram() as (sent, _):
        assert R.send_before_end(s)["sent"] == 1, "после продления напоминание взводится само"
        assert "до 11:00" in sent[0]["text"]
        assert _row(s, b).reminder_end_sent_for == datetime(2026, 10, 5, 11, 0)
        assert R.send_before_end(s)["sent"] == 0


def test_end_skips_who_cannot_or_should_not_extend():
    from app.models.resource import Resource
    n, out, _ = _end_case(is_re_rent_listed=True)
    assert n == 0 and out["skipped_not_extendable"] == 1, "свою бронь выставил на пересдачу — не предлагаем"
    n, out, _ = _end_case(payment_status="waived")
    assert n == 0 and out["skipped_not_extendable"] == 1, "бронь со снятым штрафом сервер не продлит"
    n, _, _ = _end_case(status="pending_approval")
    assert n == 0, "заявку на подтверждении не продлевают"
    n, _, _ = _end_case(day=1)
    assert n == 0, "бронь не на сегодня"
    from app.services import booking_reminders as R
    with H.frozen_time(at=_utc(10, 20)), _fake_telegram() as (sent, _):
        s = _db()
        _booking(s, _person(s, "Без бота", tg=None), start="09:30", day=0)
        _booking(s, _person(s, "Архивный", tg="601", archived=True), start="09:30", day=0, resource="room_2")
        guest = _person(s, "Гость закреплённого", tg="602")
        host = _person(s, "Хозяин закреплённого", tg="603")
        room = s.get(Resource, "cap_1")
        room.allowed_user_ids = [str(host.id)]              # кабинет закреплён за хозяином
        s.add(room); s.commit()
        _booking(s, guest, start="09:30", day=0, resource="cap_1")
        out = R.send_before_end(s)
        assert not sent, [m["chat_id"] for m in sent]
        assert out["skipped_no_telegram"] == 1 and out["skipped_archived"] == 1 and out["skipped_room_reserved"] == 1, out
        _booking(s, host, start="08:30", minutes=120, day=0, resource="room_1")
        room1 = s.get(Resource, "room_1")
        room1.allowed_user_ids = [str(host.id)]
        s.add(room1); s.commit()
        R.send_before_end(s)
        assert [m["chat_id"] for m in sent] == ["603"], "хозяину закреплённого кабинета предлагать можно"


# ── Деньги и брони: модуль пишет только две свои отметки ────────────────────

def test_module_writes_only_its_two_marks():
    src = _src("backend", "app", "services", "booking_reminders.py")
    assigned = set(re.findall(r"\.([A-Za-z_]\w*)\s*=(?!=)", src))
    assert assigned == NEW_COLUMNS, f"модуль напоминаний пишет в объекты базы не только свои отметки: {assigned}"
    for word in ("setattr(", "session.delete", ".execute(", "update(", "insert(", "wallet", "subscription_pool",
                 "bonus", "settle_", "callback_data", "os.getenv", "os.environ"):
        assert word not in src, f"в модуле напоминаний не должно быть «{word}»"

    # То же по факту: после обоих шагов у броней изменились только две отметки.
    from sqlmodel import select
    from app.models.booking import Booking
    from app.models.user import User
    from app.services import booking_reminders as R

    def snapshot(s):
        s.expire_all()
        rows = {str(b.id): {c: v for c, v in b.model_dump().items() if c not in NEW_COLUMNS}
                for b in s.exec(select(Booking)).all()}
        money = {str(u.id): (u.balance, repr(u.subscription)) for u in s.exec(select(User)).all()}
        return rows, money

    with H.frozen_time(at=_utc(10, 20)), _fake_telegram() as (sent, _):
        s = _db()
        anna = _person(s, "Анна", tg="701")
        _booking(s, anna, start="09:30", day=0)
        _booking(s, anna, start="11:00", day=1)
        _booking(s, anna, start="15:00", day=1, resource="room_2")
        before = snapshot(s)
        assert R.send_before_end(s)["sent"] == 1 and R.send_day_before(s)["sent"] == 1
        assert snapshot(s) == before, "напоминания изменили в бронях или у клиента что-то кроме своих отметок"
        marks = [(b.reminder_day_sent_for, b.reminder_end_sent_for) for b in s.exec(select(Booking)).all()]
        assert sum(1 for d, e in marks if d) == 2 and sum(1 for d, e in marks if e) == 1


def test_columns_and_settings_are_off_by_default():
    from app.core.config import Settings
    from app.models.booking import Booking, BookingCreate, BookingRead
    f = Settings.model_fields
    assert f["BOOKING_REMINDER_DAY_ENABLED"].default is False, "напоминание накануне должно быть выключено по умолчанию"
    assert f["BOOKING_REMINDER_END_ENABLED"].default is False, "напоминание перед концом должно быть выключено по умолчанию"
    assert f["SITE_URL"].default == "https://unbox.com.ge"
    for col in NEW_COLUMNS:
        c = Booking.__table__.c[col]
        assert c.nullable and not c.index, f"{col}: обнуляемая, без индекса"
        assert col not in BookingCreate.model_fields and col not in BookingRead.model_fields, \
            f"{col} не должна приходить от клиента и уходить в ответ"
    init = _src("backend", "app", "db", "init_data.py")
    i = init.index('for _col in ("reminder_day_sent_for", "reminder_end_sent_for"):')
    assert "ALTER TABLE booking ADD COLUMN IF NOT EXISTS {_col} TIMESTAMP" in init[i:i + 500], \
        "новые колонки не добавляются в существующую базу при запуске"


def test_routes_py_untouched():
    """Перенос и продление сами взводят напоминания (отметка = момент брони),
    поэтому денежный файл путей брони ради них править не нужно."""
    rel = "backend/app/api/v1/bookings/routes.py"
    src = _src(*rel.split("/"))
    for word in ("reminder_day_sent_for", "reminder_end_sent_for", "booking_reminders"):
        assert word not in src, f"routes.py не должен знать про «{word}»"
    # Сравнение файла с последней фиксацией здесь было только на время работы в
    # отдельной копии: в основной routes.py меняется другими шагами (пропуск броней).


# ── Ручка крона: только при включённом флаге, каждый шаг в своём try ────────

@contextlib.contextmanager
def _endpoint(day_on, end_on):
    from app.core.config import settings
    orig = (settings.BOOKING_REMINDER_DAY_ENABLED, settings.BOOKING_REMINDER_END_ENABLED,
            settings.TELEGRAM_REMINDER_SECRET)
    settings.BOOKING_REMINDER_DAY_ENABLED, settings.BOOKING_REMINDER_END_ENABLED = day_on, end_on
    settings.TELEGRAM_REMINDER_SECRET = "guard-secret"
    try:
        yield
    finally:
        (settings.BOOKING_REMINDER_DAY_ENABLED, settings.BOOKING_REMINDER_END_ENABLED,
         settings.TELEGRAM_REMINDER_SECRET) = orig


def test_endpoint_runs_steps_only_when_enabled():
    from app.api.v1 import telegram as tgmod
    from app.services import booking_reminders as R
    calls = []
    orig = (R.send_day_before, R.send_before_end)
    R.send_day_before = lambda session, now=None, **kw: calls.append("day") or {"sent": 7}
    R.send_before_end = lambda session, now=None, **kw: calls.append("end") or {"sent": 3}
    try:
        with H.frozen_time(), _fake_telegram():
            s = _db()
            with _endpoint(False, False):
                out = tgmod.send_reminders_endpoint(secret="guard-secret", session=s)
            assert calls == [], f"при выключенных флагах новые шаги не должны вызываться: {calls}"
            assert out["day_reminders"] == {"enabled": False} and out["end_reminders"] == {"enabled": False}, out
            assert "sent" in out and "series_reminders_sent" in out, "прежние счётчики ручки на месте"
            with _endpoint(True, False):
                out = tgmod.send_reminders_endpoint(secret="guard-secret", session=s)
            assert calls == ["day"] and out["day_reminders"] == {"enabled": True, "sent": 7}, (calls, out)
            assert out["end_reminders"] == {"enabled": False}
            calls.clear()
            with _endpoint(False, True):
                out = tgmod.send_reminders_endpoint(secret="guard-secret", session=s)
            assert calls == ["end"] and out["end_reminders"] == {"enabled": True, "sent": 3}, (calls, out)
            calls.clear()
            with _endpoint(True, True):
                tgmod.send_reminders_endpoint(secret="guard-secret", session=s)
            assert calls == ["end", "day"], "«перед концом» идёт первым — у него окно 10 минут"

            # Сбой одного шага не роняет ручку и не мешает соседнему. Ручка
            # пишет сбой в журнал — на время проверки журнал глушим, чтобы
            # ожидаемая ошибка не выглядела в выводе сторожа настоящей.
            def boom(session, now=None, **kw):
                raise RuntimeError("сбой шага")
            logging.disable(logging.CRITICAL)
            R.send_before_end = boom
            calls.clear()
            with _endpoint(True, True):
                out = tgmod.send_reminders_endpoint(secret="guard-secret", session=s)
            assert out["end_reminders"] == {"enabled": True, "error": True} and calls == ["day"], (out, calls)
            R.send_before_end, R.send_day_before = (lambda session, now=None, **kw: calls.append("end") or {}), boom
            calls.clear()
            with _endpoint(True, True):
                out = tgmod.send_reminders_endpoint(secret="guard-secret", session=s)
            assert out["day_reminders"] == {"enabled": True, "error": True} and calls == ["end"], (out, calls)
    finally:
        logging.disable(logging.NOTSET)
        R.send_day_before, R.send_before_end = orig


def test_endpoint_end_to_end_with_real_steps():
    """Включённые флаги + настоящие шаги: прежнее напоминание «за 2 часа» и оба
    новых уходят одним запуском и не мешают друг другу."""
    from app.api.v1 import telegram as tgmod
    with H.frozen_time(at=_utc(10, 20)), _fake_telegram() as (sent, _):
        s = _db()
        anna = _person(s, "Анна", tg="801")
        ending = _booking(s, anna, start="09:30", day=0)                    # кончается через 10 минут
        soon = _booking(s, anna, start="12:20", day=0, resource="room_2")   # начнётся через 2 часа
        tomorrow = _booking(s, anna, start="11:00", day=1)
        with _endpoint(True, True):
            out = tgmod.send_reminders_endpoint(secret="guard-secret", session=s)
        assert out["sent"] == 1 and out["end_reminders"]["sent"] == 1 and out["day_reminders"]["sent"] == 1, out
        kinds = ["2ч" if "Через 2 часа" in m["text"] else "конец" if "заканчивается" in m["text"] else "завтра"
                 for m in sent]
        assert kinds == ["2ч", "конец", "завтра"], kinds
        assert sent[0]["markup"] is None, "прежнее напоминание «за 2 часа» — как было, без кнопок"
        assert _row(s, soon).reminder_sent_at is not None
        assert _row(s, ending).reminder_end_sent_for is not None and _row(s, tomorrow).reminder_day_sent_for is not None
        sent.clear()
        with _endpoint(True, True):
            tgmod.send_reminders_endpoint(secret="guard-secret", session=s)
        assert not sent, "второй запуск крона ничего не повторяет"


def test_endpoint_source_each_step_in_own_try():
    src = _src("backend", "app", "api", "v1", "telegram.py")
    body = src[src.index("def send_reminders_endpoint"):src.index('@router.post("/daily-summary")')]
    for flag, call in (("BOOKING_REMINDER_END_ENABLED", "send_before_end"),
                       ("BOOKING_REMINDER_DAY_ENABLED", "send_day_before")):
        m = re.search(
            rf"if getattr\(settings, \"{flag}\", False\):\s+try:\s+from app\.services import booking_reminders\s+"
            rf"\w+ = \{{\"enabled\": True, \*\*booking_reminders\.{call}\(session\)\}}\s+"
            rf"except Exception:\s+logger\.exception\([^)]*\)\s+session\.rollback\(\)",
            body)
        assert m, (f"{call}: только под флагом {flag} (через getattr — без нового config.py ручка "
                   "не должна падать), в своём try с откатом сессии")
    assert body.index("series_admin_alerts = _series_end_admin_digest") < body.index("BOOKING_REMINDER_END_ENABLED"), \
        "новые шаги — после прежних, прежние не тронуты"
    assert "os.getenv" not in body and "os.environ" not in body, "флаги — только через settings"


# ── Лист ожидания ────────────────────────────────────────────────────────────

def test_waitlist_my_returns_active_and_fulfilled_from_today():
    from sqlmodel import select
    import app.api.v1.waitlist as wl          # до заморозки: ей нужен уже загруженный модуль
    from app.models.waitlist import Waitlist
    with H.frozen_time():
        s = _db()
        me = _person(s, "Я")
        other = _person(s, "Чужой", tg="902")

        def entry(day, status, user=me, start="10:00"):
            w = Waitlist(resource_id="room_1", date=TODAY + timedelta(days=day), start_time=start,
                         end_time="11:00", status=status, user_id=user.email, user_uuid=user.id)
            s.add(w); s.commit(); s.refresh(w)
            return w.id

        keep = [entry(0, "active"), entry(0, "fulfilled", start="12:00"), entry(1, "fulfilled"), entry(3, "active")]
        entry(1, "cancelled")
        entry(-1, "fulfilled")                 # вчерашняя сработавшая — прошла
        stale = entry(-1, "active")            # вчерашняя ждущая — автоотмена
        entry(1, "fulfilled", user=other)      # чужая
        got = wl.read_my_waitlist(session=s, current_user=me, skip=0, limit=100)
        assert sorted(str(w.id) for w in got) == sorted(str(i) for i in keep), \
            f"ждали ждущие и сработавшие с сегодняшнего дня: {[(w.date, w.status) for w in got]}"
        assert {w.status for w in got} == {"active", "fulfilled"}
        assert s.get(Waitlist, stale).status == "cancelled", "прошедшая ждущая подписка автоотменяется, как раньше"
        assert len(s.exec(select(Waitlist).where(Waitlist.user_uuid == other.id)).all()) == 1


def test_waitlist_message_names_freed_time_not_subscription_window():
    """01.12.2026, ревизия шага 4. Подписка «любое время в этот день» хранится как
    09:00–22:00. Раньше в сообщении стояло окно подписки («свободно 09:00–22:00»),
    хотя освободилось полчаса; а две подписки одного человека на одно и то же время
    давали два сообщения."""
    from sqlmodel import select
    from app.models.booking import Booking
    from app.models.notification import Notification
    from app.models.waitlist import Waitlist
    from app.services.waitlist_notify import notify_waitlist_for_freed_slot
    with H.frozen_time():
        s = _db()
        me = _person(s, "Жду", tg="700")
        other = _person(s, "Тоже жду", tg="701")
        day = TODAY + timedelta(days=2)
        for user, start, end in ((me, "10:00", "11:00"), (me, "09:00", "22:00"), (other, "09:30", "12:00")):
            s.add(Waitlist(resource_id="room_1", date=day, start_time=start, end_time=end, status="active",
                           user_id=user.email, user_uuid=user.id))
        s.commit()
        freed = Booking(resource_id="room_1", location_id="unbox_uni", date=day, start_time="10:30", duration=30,
                        status="cancelled", final_price=0, payment_method="balance", user_id="x@x.ge")
        with _fake_telegram() as (sent, _):
            done = notify_waitlist_for_freed_slot(s, freed)
        notes = s.exec(select(Notification).where(Notification.type == "slot_freed")).all()
        left = s.exec(select(Waitlist).where(Waitlist.status == "active")).all()
    assert done == 3 and not left, f"все три подписки должны закрыться: {done}, осталось {len(left)}"
    mine = [m for m in sent if m["chat_id"] == "700"]
    assert len(mine) == 1, f"одному человеку про один слот ушло {len(mine)} сообщений"
    assert len(sent) == 2 and len(notes) == 2, f"сообщений {len(sent)}, уведомлений на сайте {len(notes)} — ждали по два"
    for m in sent:
        assert "10:30 — 11:00" in m["text"], f"в сообщении не то время, что освободилось: {m['text']}"
        assert "22:00" not in m["text"] and "09:00" not in m["text"] and "12:00" not in m["text"], \
            f"в сообщение попало окно подписки, а не освободившееся время: {m['text']}"
    assert all("10:30–11:00" in n.description for n in notes), [n.description for n in notes]


def test_waitlist_page_and_links_understand_fulfilled():
    """Страница «Слежу за слотами» различает статусы сама (а не считает всё
    пришедшее ждущим), а ссылка из Telegram на телефоне попадает в неё же."""
    from app.core.config import settings
    from app.services.telegram import telegram_service
    page = _src("src", "pages", "MyWaitlistPage.tsx")
    assert "entries.filter(e => e.status === 'active').length" in page, "счётчик «ждём» считает только ждущие"
    assert "entry.status === 'fulfilled'" in page and "Забронировать" in page
    assert "entry.status === 'active' && (" in page, "«перестать следить» — только у ждущих"
    slice_src = _src("src", "store", "slices", "createWaitlistSlice.ts")
    assert "getMyWaitlist()" in slice_src
    app_tsx = _src("src", "App.tsx")
    assert r"[/^\/dashboard\/waitlist\/?$/, '/m/waitlist']" in app_tsx, \
        "на телефоне /dashboard/waitlist должен уходить в /m/waitlist — туда ведёт ссылка из Telegram"
    assert '<Route path="waitlist" element={<MyWaitlistPage />} />' in app_tsx
    with _fake_telegram() as (sent, _):
        assert telegram_service.send_slot_available(
            chat_id="1", user_name="Анна", resource_name="Кабинет 3", location_name="UNBOX 99",
            date=datetime(2026, 12, 1), start_time="11:00", end_time="12:00")
        assert sent[0]["text"].endswith(f"\n{settings.SITE_URL}/dashboard/waitlist"), sent[0]["text"]
        assert "/booking" not in sent[0]["text"].replace("/dashboard", "")
    find = _src("src", "pages", "mobile", "MobileFind.tsx")
    assert "searchParams.get('reschedule')" in find and "searchParams.get('date')" in find, \
        "кнопка «Перенести» ведёт на /m/find?reschedule=…&date=… — экран должен читать оба параметра"


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                import traceback
                print(f"  ✗ {name}: {type(exc).__name__}: {str(exc)[:600]}")
                traceback.print_exc(limit=3)
    print("СТОРОЖ booking-reminders: OK" if not failures
          else f"СТОРОЖ booking-reminders: УПАЛ ({failures}) — деплой НЕ выкатывать")
    sys.exit(1 if failures else 0)
