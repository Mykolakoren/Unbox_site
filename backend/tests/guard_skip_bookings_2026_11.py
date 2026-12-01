"""СТОРОЖ skip-bookings — «Пропустить неделю / отпуск» (30.11.2026, шаг 3 плана мобильной брони).

Решение владельца (28.11): пропуск идёт по ТЕМ ЖЕ правилам возврата, что обычная
отмена, без новых льгот. Поэтому POST /bookings/skip своей денежной логики не имеет:
каждая бронь отменяется обычной cancel_booking, а отличие одно — клиенту и в чат
админов уходит по одному итоговому сообщению вместо N.

Что ловит (поведение, SQLite в памяти, замороженное время):
  * пропуск пачкой оставляет баланс, часы абонемента и брони РОВНО в том же
    состоянии, что отмена тех же броней по одной — в том числе пересчёт соседней
    брони со скидкой «часы подряд» и возврат уже списанных денег;
  * бронь меньше чем за сутки, чужая и уже отменённая не трогаются и
    возвращаются в `skipped` с причиной, остальные при этом отменяются;
  * сообщений ровно два (клиенту и админам), сколько бы броней ни пропустили;
  * причина отмены читается человеком и не может выглядеть как пересдача;
  * «тихий» режим нельзя включить снаружи (нет параметра в ручке отмены), и он
    всегда снимается после пачки.

    python3 backend/tests/guard_skip_bookings_2026_11.py
"""
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ENVIRONMENT", "development")

import guard_hours_pool_moves as H  # noqa: E402

ROUTES = os.path.join(os.path.dirname(__file__), "..", "app", "api", "v1", "bookings", "routes.py")

# Брони создаются в пн 05.10 10:00 по Тбилиси (время сторожей по умолчанию), а
# пропускают их на 20 часов позже — вт 06.10 06:00. Так у клиента есть настоящая
# подтверждённая бронь меньше чем за сутки (а не срочная заявка, которую можно снять).
from datetime import datetime as _dt  # noqa: E402
CREATED_UTC = _dt(2026, 10, 5, 6, 0, 0)
LATER_UTC = _dt(2026, 10, 6, 2, 0, 0)


def _world():
    """Клиент с пятью бронями (две соседние — со скидкой «часы подряд», одна — на
    завтра 15:00), админ со своей уже оплаченной бронью и чужой человек."""
    # Явное время создания: тест вызывает _world() уже внутри «позднего» времени.
    with H.frozen_time(at=CREATED_UTC):
        s = H._db()
        u = H._user(s, role="specialist", balance=500.0, name="Клиент")
        other = H._user(s, role="specialist", balance=500.0, name="Чужой")
        adm = H._user(s, role="senior_admin", balance=500.0, name="Админ")
        ids = {
            "chain_a": H._create(s, u, u, days=3, start="10:00"),
            "chain_b": H._create(s, u, u, days=3, start="11:00"),
            "far": H._create(s, u, u, days=10, start="14:00", resource="room_2"),
            "late": H._create(s, u, u, days=1, start="15:00"),      # при пропуске до неё 9 часов
            "stays": H._create(s, u, u, days=17, start="14:00", resource="room_2"),
            "foreign": H._create(s, other, other, days=4, start="12:00"),
            # до начала 23 часа — списана сразу; при пропуске до неё 3 часа (админу свою можно)
            "adm_paid": H._create(s, adm, adm, days=1, start="09:00", resource="room_2"),
        }
        return s, {"u": u, "other": other, "adm": adm}, {k: str(b.id) for k, b in ids.items()}


def _cancel_one(s, user, booking_id):
    from fastapi import BackgroundTasks
    from app.api.v1.bookings import routes
    return H._call(routes.cancel_booking, booking_id=booking_id, background_tasks=BackgroundTasks(),
                   session=s, current_user=user, refund_percent=1.0, reason=None)


def _skip(s, user, booking_ids, note=None):
    from fastapi import BackgroundTasks
    from app.api.v1.bookings import routes
    return routes.skip_bookings(payload=routes.SkipRequest(booking_ids=booking_ids, note=note),
                                background_tasks=BackgroundTasks(), session=s, current_user=user)


class _Telegram:
    """Подмена транспорта бота на время проверки: считаем сообщения, в сеть не ходим."""

    def __enter__(self):
        from app.core import config
        from app.services.telegram import telegram_service
        self.svc, self.cfg = telegram_service, config.settings
        self.orig_send, self.orig_chat, self.orig_enabled = self.svc._send_message, self.cfg.TELEGRAM_ADMIN_CHAT_ID, self.svc.enabled
        self.sent = []

        def fake(*, chat_id, text, parse_mode=None, disable_web_page_preview=True, reply_markup=None):
            self.sent.append((str(chat_id), text))
            return True
        self.svc._send_message = fake
        self.svc.enabled = True
        self.cfg.TELEGRAM_ADMIN_CHAT_ID = "-100777"
        return self

    def __exit__(self, *exc):
        self.svc._send_message = self.orig_send
        self.svc.enabled = self.orig_enabled
        self.cfg.TELEGRAM_ADMIN_CHAT_ID = self.orig_chat


def test_skip_leaves_money_exactly_like_one_by_one_cancel():
    with H.frozen_time(at=LATER_UTC), _Telegram():
        s1, users1, ids1 = _world()
        for key in ("chain_a", "far", "late"):
            _cancel_one(s1, users1["u"], ids1[key])
        _cancel_one(s1, users1["adm"], ids1["adm_paid"])
        one_by_one = H._fp(s1, users1)

        s2, users2, ids2 = _world()
        _skip(s2, users2["u"], [ids2["chain_a"], ids2["far"], ids2["late"]])
        _skip(s2, users2["adm"], [ids2["adm_paid"]])
        batch = H._fp(s2, users2)

    assert one_by_one == batch, "пропуск пачкой оставил деньги/часы/брони не так, как отмена по одной"
    rows = {(r[0], r[1], r[3]): r for r in batch["u"]["bookings"]}
    assert rows[("10-08", "10:00", "room_1")][4] == "cancelled" and rows[("10-15", "14:00", "room_2")][4] == "cancelled"
    assert rows[("10-08", "11:00", "room_1")][4] == "confirmed", "пропуск задел бронь, которую не выбирали"
    assert rows[("10-06", "15:00", "room_1")][4] == "confirmed", "бронь меньше чем за сутки отменилась"
    adm_row = batch["adm"]["bookings"][0]
    assert adm_row[6] == "paid" or adm_row[8], f"бронь админа должна быть уже списана к моменту пропуска: {adm_row}"
    assert adm_row[4] == "cancelled" and batch["adm"]["balance"] == 500.0, \
        f"уже списанные деньги не вернулись при пропуске: баланс {batch['adm']['balance']}"


def test_skip_reports_what_it_could_not_cancel():
    with H.frozen_time(at=LATER_UTC), _Telegram():
        s, users, ids = _world()
        _cancel_one(s, users["u"], ids["stays"])                    # уже отменена заранее
        res = _skip(s, users["u"], [ids["far"], ids["late"], ids["foreign"], ids["stays"], "мусор", ids["far"]], note="отпуск")
        from uuid import UUID
        from app.models.booking import Booking
        foreign = s.get(Booking, UUID(ids["foreign"]))
        far = s.get(Booking, UUID(ids["far"]))
    assert [c["id"] for c in res["cancelled"]] == [ids["far"]], res
    reasons = {x["id"]: x["reason"] for x in res["skipped"]}
    assert "24" in reasons[ids["late"]], f"не объяснили, почему бронь меньше чем за сутки осталась: {reasons}"
    assert reasons[ids["foreign"]] == "Это не ваша бронь" and foreign.status == "confirmed", "пропуск отменил чужую бронь"
    assert reasons[ids["stays"]] == "Уже отменена" and reasons["мусор"] == "Бронь не найдена"
    assert far.cancellation_reason == "Пропуск: отпуск" and far.cancelled_by == users["u"].email
    assert all(not k.startswith("_") for row in res["cancelled"] + res["skipped"] for k in row), "в ответ утекли служебные поля"


def test_one_summary_message_instead_of_many():
    with H.frozen_time(at=LATER_UTC):
        s, users, ids = _world()
        u = users["u"]
        u.telegram_id = "555"
        s.add(u); s.commit()
        with _Telegram() as tg:
            _skip(s, u, [ids["chain_a"], ids["chain_b"], ids["far"], ids["late"]])
        batch_msgs = list(tg.sent)

        s1, users1, ids1 = _world()
        u1 = users1["u"]
        u1.telegram_id = "555"
        s1.add(u1); s1.commit()
        with _Telegram() as tg1:
            for key in ("chain_a", "chain_b", "far"):
                _cancel_one(s1, u1, ids1[key])
        single_msgs = list(tg1.sent)

    assert len(single_msgs) == 6, f"обычная отмена шлёт по два сообщения на бронь, а не {len(single_msgs)}"
    assert len(batch_msgs) == 2, f"пропуск трёх броней должен дать два сообщения, а не {len(batch_msgs)}"
    to_client = [t for c, t in batch_msgs if c == "555"]
    to_admins = [t for c, t in batch_msgs if c == "-100777"]
    assert len(to_client) == 1 and len(to_admins) == 1
    assert "Вы пропустили 3 брони" in to_client[0] and "Не удалось отменить: 1" in to_client[0], to_client[0]
    assert "пропуск 3 брони" in to_admins[0] and "08.10 10:00" in to_admins[0], to_admins[0]


def test_reason_cannot_look_like_rerent():
    with H.frozen_time(at=LATER_UTC), _Telegram():
        s, users, ids = _world()
        _skip(s, users["u"], [ids["far"]], note="пересдача кому-нибудь")
        from uuid import UUID
        from app.models.booking import Booking
        far = s.get(Booking, UUID(ids["far"]))
    assert far.cancellation_reason == "Пропуск по просьбе клиента", \
        f"в причину пропуска попало слово, которое экран читает как пересдачу (возврат 50 %): {far.cancellation_reason}"


def _refund_rows(engine, user_id) -> list:
    import sqlalchemy as sa
    from sqlmodel import Session
    with Session(engine) as c:
        return c.exec(sa.text(
            "select delta from balance_ledger where user_id = :u and reason = 'booking_refund'"
        ).bindparams(u=str(user_id))).all()


def _balance_and_ledger(engine, user_id) -> tuple:
    import sqlalchemy as sa
    from sqlmodel import Session
    from app.models.user import User
    with Session(engine) as c:
        total = c.exec(sa.text("select coalesce(sum(delta), 0) from balance_ledger where user_id = :u")
                       .bindparams(u=str(user_id))).first()[0]
        return round(float(c.get(User, user_id).balance), 2), round(float(total), 2)


def test_double_request_does_not_refund_twice():
    """01.12.2026, ревизия шага 3. Двойное нажатие или повтор после обрыва связи:
    второй запрос прочитал брони ДО того, как первый их отменил. Раньше он, дождавшись
    замка, видел старый статус и возвращал деньги второй раз (лента +25 дважды)."""
    from uuid import UUID
    from sqlmodel import Session
    from app.api.v1.bookings import routes
    from app.models.booking import Booking
    from app.models.user import User

    # 1) пропуск пачкой: «первый запрос» вклинивается сразу после чтения броней вторым
    with H.frozen_time(at=LATER_UTC), _Telegram():
        s, users, ids = _world()
        engine, adm_id, bid = s.get_bind(), users["adm"].id, ids["adm_paid"]
        ledger_start = _balance_and_ledger(engine, adm_id)[1]
        # Стенд выдаёт 500 ₾ без строки в ленте, поэтому лента = «минус списание»,
        # а после ОДНОГО возврата обязана вернуться ровно в ноль.
        assert ledger_start < 0, "бронь админа должна быть уже списана — иначе проверять нечего"
        sB = Session(engine)
        userB = sB.get(User, adm_id)
        orig, fired = routes._check_ownership, []

        def racing(booking, user):
            if not fired:
                fired.append(1)                      # второй запрос уже держит бронь в своей сессии
                sA = Session(engine)
                _cancel_one(sA, sA.get(User, adm_id), bid)
                sA.close()
            return orig(booking, user)

        routes._check_ownership = racing
        try:
            res = _skip(sB, userB, [bid])
        finally:
            routes._check_ownership = orig
        rows = _refund_rows(engine, adm_id)
        balance, ledger = _balance_and_ledger(engine, adm_id)
    assert fired, "проверка не сработала: «первый запрос» не вклинился"
    assert len(rows) == 1, f"возврат за одну бронь записан {len(rows)} раз(а) — двойной возврат при повторе пропуска"
    assert balance == 500.0 and ledger == 0.0, f"после двойного запроса баланс {balance}, лента {ledger} (должно быть 500 и 0)"
    assert not res["cancelled"] and res["skipped"][0]["reason"] == "Уже отменена", res

    # 2) обычная отмена: бронь уже лежит в сессии вызывающего (так делает пропуск)
    with H.frozen_time(at=LATER_UTC), _Telegram():
        s, users, ids = _world()
        engine, adm_id, bid = s.get_bind(), users["adm"].id, ids["adm_paid"]
        sB = Session(engine)
        userB = sB.get(User, adm_id)
        assert sB.get(Booking, UUID(bid)).status == "confirmed"
        sA = Session(engine)
        _cancel_one(sA, sA.get(User, adm_id), bid)
        sA.close()
        _cancel_one(sB, userB, bid)
        rows = _refund_rows(engine, adm_id)
        balance, ledger = _balance_and_ledger(engine, adm_id)
    assert len(rows) == 1 and balance == 500.0 and ledger == 0.0, \
        f"отмена с бронью, уже прочитанной в сессию, вернула деньги {len(rows)} раз(а): баланс {balance}, лента {ledger}"

    src = open(ROUTES, encoding="utf-8").read()
    cancel = src[src.index("def cancel_booking("):src.index("is_owner = _check_ownership(booking, current_user)")]
    assert "with_for_update()" in cancel and "populate_existing=True" in cancel, \
        "отмена читает бронь под замком без populate_existing — уже прочитанная бронь останется со старым статусом"
    body = src[src.index("def skip_bookings("):src.index("def _notify_bookings_skipped(")]
    loop = body[body.index("for info in todo:"):]
    assert loop.index("session.expire_all()") < loop.index("cancel_booking("), \
        "пропуск не сбрасывает прочитанные брони перед отменой — двойной запрос вернёт деньги дважды"


def test_past_bookings_and_crashes_are_reported_not_hidden():
    """Прошедшую бронь пропуск не трогает никому (даже старшему админу — для этого
    есть обычная отмена), а сбой на одной брони не обрывает остальные."""
    from uuid import UUID
    from app.api.v1.bookings import routes
    from app.models.booking import Booking
    with H.frozen_time(at=_dt(2026, 10, 6, 12, 0, 0)), _Telegram():   # вт 16:00 — бронь админа 09:00 уже прошла
        s, users, ids = _world()
        res = _skip(s, users["adm"], [ids["adm_paid"]])
        assert not res["cancelled"] and res["skipped"][0]["reason"] == "Бронь уже прошла", res
        assert s.get(Booking, UUID(ids["adm_paid"])).status != "cancelled", "пропуск отменил уже прошедшую бронь"

    with H.frozen_time(at=LATER_UTC):
        s, users, ids = _world()
        u = users["u"]
        u.telegram_id = "555"
        s.add(u); s.commit()
        orig, calls = routes.cancel_booking, []

        def flaky(**kw):
            calls.append(kw["booking_id"])
            if kw["booking_id"] == ids["chain_a"]:
                raise RuntimeError("база моргнула")
            return orig(**kw)

        routes.cancel_booking = flaky
        try:
            with _Telegram() as tg:
                res = _skip(s, u, [ids["chain_a"], ids["far"]])
        finally:
            routes.cancel_booking = orig
        far = s.get(Booking, UUID(ids["far"]))
        chain_a = s.get(Booking, UUID(ids["chain_a"]))
    assert [c["id"] for c in res["cancelled"]] == [ids["far"]] and far.status == "cancelled", \
        f"сбой на одной брони оборвал остальные: {res}"
    assert chain_a.status == "confirmed" and "попробуйте" in res["skipped"][0]["reason"], res
    assert len(tg.sent) == 2, f"итоговое сообщение после частичного сбоя не ушло: {len(tg.sent)}"


def test_limits_and_quiet_mode_is_internal():
    from fastapi import HTTPException
    with H.frozen_time(at=LATER_UTC), _Telegram():
        s, users, ids = _world()
        for bad in ([], [str(i) for i in range(61)]):
            try:
                _skip(s, users["u"], bad)
                raise AssertionError("пустой или слишком длинный список прошёл")
            except HTTPException as e:
                assert e.status_code == 400
        from app.api.v1.bookings import routes
        _skip(s, users["u"], [ids["far"]])
        assert routes._QUIET_CANCEL.get() is False, "тихий режим остался включённым после пачки — следующие отмены без сообщений"
    src = open(ROUTES, encoding="utf-8").read()
    sig = src[src.index("def cancel_booking("):src.index(") -> Any:", src.index("def cancel_booking("))]
    assert "quiet" not in sig.lower(), "у ручки отмены появился параметр тишины — им можно отменять брони без сообщения админам"
    body = src[src.index("def skip_bookings("):src.index("def _notify_bookings_skipped(")]
    assert "cancel_booking(" in body and "_refund_booking_to_owner" not in body and "wallet." not in body, \
        "пропуск завёл собственную денежную логику вместо обычной отмены"
    assert re.search(r"finally:\s*\n\s*_QUIET_CANCEL\.reset\(token\)", body), "тихий режим не снимается в finally"
    assert "if not _check_ownership(b, current_user):" in body, "пропуском можно отменить чужую бронь"
    cancel = src[src.index("def cancel_booking("):src.index("def skip_bookings(")]
    assert cancel.index("if _QUIET_CANCEL.get():") > cancel.index("event_type=\"booking_cancelled\""), \
        "тихий выход стоит раньше записи в историю — пропуск не оставит следа"
    assert cancel.index("if _QUIET_CANCEL.get():") > cancel.index("notify_waitlist_for_freed_slot(session, booking)"), \
        "тихий выход стоит раньше листа ожидания — освободившееся время никому не предложат"


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except AssertionError as exc:
                failures += 1
                print(f"  ✗ {name}: {exc}"[:600])
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"  ✗ {name}: {exc!r}"[:600])
    print("СТОРОЖ skip-bookings: OK" if not failures else f"СТОРОЖ skip-bookings УПАЛ ({failures}) — деплой НЕ выкатывать")
    sys.exit(1 if failures else 0)
