"""СТОРОЖ: за бронь в закрытом центре сайт не списывает (01.12.2026).

Центр на Абусеридзе Unbox не сдаёт с 1 декабря, а брони на сайте остались: 246
броней у 14 человек. Крон «списать за сутки до начала» про закрытие не знал и
1 декабря списал 211 ₾ у пяти человек за кабинеты, которые Unbox уже не сдаёт.
Решение владельца 01.12: пауза списаний по центру и возврат списанного.

Что не должно сломаться:
  A  бронь в центре, закрытом на её дату, крон не списывает — ни деньги, ни часы
     абонемента; она остаётся «ожидает списания»;
  B  брони в работающем центре и брони за дни, когда центр ещё работал, списываются
     как раньше;
  C  бронь перенесли в работающий центр — она списывается как обычная (пауза —
     не «бесплатно навсегда»);
  D  уже списанное возвращается ровно один раз, бронь снова «ожидает списания»
     (а не «списание снято»: ту потом не перенести); баланс и лента сходятся;
     чужие случаи (абонемент, работающий центр, нет строки в ленте) — отказ;
  E  само списание «по расписанию» тоже знает про паузу; крон сообщает, сколько
     броней она держит; ночной ревизор не зовёт их «откатал бесплатно».

Без сети и боевой базы: SQLite в памяти, замороженное время.

    python3 backend/tests/guard_closed_center_no_charge_2026_12.py
"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ENVIRONMENT", "development")

import guard_hours_pool_moves as H  # noqa: E402

NOW_UTC = datetime(2026, 12, 1, 6, 0, 0)          # вт 1 декабря, 10:00 по Батуми
ROOT = os.path.join(os.path.dirname(__file__), "..", "app")


def _world():
    from app.models.location import Location
    from app.models.resource import Resource
    s = H._db()                                    # room_1, room_2 — в unbox_uni
    s.add(Location(id="unbox_uni", name="Unbox Uni", address="—", open_until="2026-11-30"))
    s.add(Location(id="unbox_99", name="UNBOX 99", address="—", open_from="2026-11-30"))
    s.add(Resource(id="n99_2", name="Кабинет 2", type="cabinet", location_id="unbox_99",
                   hourly_rate=20.0, capacity=4, area=10, formats=["individual"]))
    s.commit()
    return s


def _booking(s, user, *, room, day, start="15:00", method="balance", status="pending", **over):
    from app.models.booking import Booking
    loc = "unbox_99" if room.startswith("n99") else "unbox_uni"
    b = Booking(resource_id=room, location_id=loc, date=day, start_time=start, duration=60, status="confirmed",
                final_price=20.0, base_price=20.0, payment_method=method, payment_status=status,
                user_id=user.email, user_uuid=user.id, format="individual", **over)
    s.add(b)
    s.commit()
    s.refresh(b)
    return b


def _ledger(s, user) -> float:
    import sqlalchemy as sa
    return round(float(s.exec(sa.text("select coalesce(sum(delta), 0) from balance_ledger where user_id = :u")
                              .bindparams(u=str(user.id))).first()[0]), 2)


def _reload(s, obj):
    s.expire_all()
    return s.get(type(obj), obj.id)


def test_a_b_closed_center_is_not_charged_open_is():
    from app.api.v1 import billing
    from app.services.billing_defer import find_due_pending
    with H.frozen_time(at=NOW_UTC):
        s = _world()
        u = H._user(s, balance=500.0, name="Клиент")
        closed = _booking(s, u, room="room_1", day=datetime(2026, 12, 1))           # центр закрыт с 01.12
        tomorrow_closed = _booking(s, u, room="room_2", day=datetime(2026, 12, 2), start="09:00")
        open_now = _booking(s, u, room="n99_2", day=datetime(2026, 12, 1))          # работающий центр
        last_day = _booking(s, u, room="room_1", day=datetime(2026, 11, 30))        # центр в тот день работал
        due = {str(b.id) for b in find_due_pending(s, lookahead_hours=24.0)}
        assert str(closed.id) not in due and str(tomorrow_closed.id) not in due, \
            "бронь в закрытом центре снова попала в списание"
        assert str(open_now.id) in due and str(last_day.id) in due, \
            "пауза задела бронь в работающем центре или за день, когда центр ещё работал"
        billing._sweep_due_bookings(s)
        closed, open_now, last_day = _reload(s, closed), _reload(s, open_now), _reload(s, last_day)
        user = _reload(s, u)
    assert closed.payment_status == "pending" and closed.charged_at is None, \
        f"за бронь в закрытом центре списали: {closed.payment_status}"
    assert open_now.payment_status == "paid" and last_day.payment_status == "paid", \
        f"обычные брони не списались: {open_now.payment_status}, {last_day.payment_status}"
    assert round(user.balance, 2) == 460.0, f"баланс {user.balance}: должны уйти только две брони по 20 ₾"


def test_a_subscription_hours_are_not_taken_either():
    from app.api.v1 import billing
    with H.frozen_time(at=NOW_UTC):
        s = _world()
        sub = {"plan": "regular", "name": "Регулярный практик", "hours_total": 20, "hours_left": 7.0,
               "remaining_hours": 7.0, "expires_at": "2026-12-25T00:00:00", "status": "active"}
        u = H._user(s, sub=sub, balance=0.0, name="С абонементом")
        b = _booking(s, u, room="room_1", day=datetime(2026, 12, 1), method="subscription")
        before = dict(_reload(s, u).subscription or {})
        billing._sweep_due_bookings(s)
        after = dict(_reload(s, u).subscription or {})
        b = _reload(s, b)
    assert b.payment_status == "pending" and before == after, \
        f"с абонемента сняли часы за бронь в закрытом центре: было {before}, стало {after}"


def test_c_moved_booking_is_charged_normally():
    from app.api.v1 import billing
    with H.frozen_time(at=NOW_UTC):
        s = _world()
        u = H._user(s, balance=500.0, name="Переехал")
        b = _booking(s, u, room="room_1", day=datetime(2026, 12, 1))
        billing._sweep_due_bookings(s)
        assert _reload(s, b).payment_status == "pending"
        b = _reload(s, b)
        b.resource_id, b.location_id = "n99_2", "unbox_99"       # администратор перенёс в UNBOX 99
        s.add(b)
        s.commit()
        billing._sweep_due_bookings(s)
        b, user = _reload(s, b), _reload(s, u)
    assert b.payment_status == "paid" and round(user.balance, 2) == 480.0, \
        f"перенесённая в работающий центр бронь осталась бесплатной: {b.payment_status}, баланс {user.balance}"


def _charged_before_pause(s, user, *, method="balance", **over):
    """Как было на рабочем сайте утром 01.12: центр уже закрыт, а крон ещё списывал."""
    from app.models.location import Location
    from app.services.billing_defer import settle_pending_charge
    loc = s.get(Location, "unbox_uni")
    loc.open_until = None
    s.add(loc); s.commit()
    b = _booking(s, user, room="room_1", day=datetime(2026, 12, 1), method=method, **over)
    ok, why = settle_pending_charge(s, b, respect_window=True)
    s.commit()
    assert ok, f"учебное списание не прошло ({why}) — проверять нечего"
    loc = s.get(Location, "unbox_uni")
    loc.open_until = "2026-11-30"
    s.add(loc); s.commit()
    return _reload(s, b)


def test_d_already_charged_is_returned_exactly_once():
    """Возврат — не «снять списание» (waive: такую бронь потом не перенести, а при ручной
    правке она осталась бы бесплатной), а откат в состояние до крона: «ожидает списания»."""
    import sqlalchemy as sa
    from app.api.v1 import billing
    from app.services.billing_defer import undo_closed_center_charge
    note = "Центр на Абусеридзе закрыт с 01.12.2026 — списание возвращено"
    with H.frozen_time(at=NOW_UTC):
        s = _world()
        u = H._user(s, balance=10.0, name="Списали зря")          # после списания 20 ₾ баланс −10
        owner = H._user(s, role="owner", balance=0.0, name="Владелец")
        b = _charged_before_pause(s, u)
        assert round(_reload(s, u).balance, 2) == -10.0 and b.payment_status == "paid"

        # _reload отдаёт ОДИН И ТОТ ЖЕ объект сессии — значения снимаем сразу числами,
        # иначе поздние шаги перепишут то, что проверяем про ранние.
        def snap():
            bb, uu = _reload(s, b), _reload(s, u)
            return (bb.payment_status, bb.charged_at, bb.charge_amount, round(float(uu.balance), 2))

        res = undo_closed_center_charge(s, b, owner, note=note)
        s.commit()
        after_undo = snap()
        again = undo_closed_center_charge(s, _reload(s, b), owner, note=note)
        s.commit()
        after_again = snap()
        ledger = _ledger(s, u)
        rows = s.exec(sa.text("select delta, reason, description from balance_ledger where ref_id = :b order by created_at")
                      .bindparams(b=str(b.id))).all()
        # крон после возврата бронь не трогает (центр закрыт)…
        out = billing._sweep_due_bookings(s)
        after_cron = snap()
        # …а перенесённую в работающий центр списывает как обычную — не «бесплатно навсегда»
        moved = _reload(s, b)
        moved.resource_id, moved.location_id = "n99_2", "unbox_99"
        s.add(moved); s.commit()
        billing._sweep_due_bookings(s)
        after_move = snap()
    assert res == {"undone": True, "reason": "undone", "money": 20.0}, res
    assert after_undo == ("pending", None, None, 10.0), \
        f"списанное не вернулось или бронь не стала «ожидает списания»: {after_undo}"
    assert not again["undone"] and again["reason"] == "not_paid" and after_again == after_undo, \
        f"повтор вернул деньги второй раз: {again}, {after_again}"
    assert ledger == 0.0, f"лента не сходится после возврата: {ledger} (−20 и +20 должны дать 0)"
    assert [(round(float(r[0]), 2), r[1]) for r in rows] == [(-20.0, "booking_charge"), (20.0, "booking_charge_revert")], rows
    assert rows[1][2] == note, f"в ленте клиента не тот текст: {rows[1][2]}"
    assert after_cron == after_undo and out.get("paused_closed_center") == 1, \
        f"крон снова списал возвращённую бронь закрытого центра или не показал паузу: {after_cron}, {out}"
    assert after_move[0] == "paid" and after_move[3] == -10.0, \
        f"после переноса в работающий центр бронь не списалась: {after_move}"


def test_d_refuses_what_it_must_not_touch():
    from app.models.location import Location
    from app.services.billing_defer import undo_closed_center_charge
    import sqlalchemy as sa
    with H.frozen_time(at=NOW_UTC):
        s = _world()
        owner = H._user(s, role="owner", balance=0.0, name="Владелец")
        u = H._user(s, balance=100.0, name="Клиент")
        # бронь ещё не списана
        fresh = _booking(s, u, room="room_1", day=datetime(2026, 12, 1))
        assert undo_closed_center_charge(s, fresh, owner, note="x")["reason"] == "not_paid"
        # центр в день брони работал — это обычная оплаченная бронь, не наш случай
        paid_open = _booking(s, u, room="n99_2", day=datetime(2026, 12, 1), status="paid", charge_amount=20.0)
        assert undo_closed_center_charge(s, paid_open, owner, note="x")["reason"] == "center_open"
        # оплата не с баланса (часы абонемента) — не трогаем
        sub_paid = _booking(s, u, room="room_2", day=datetime(2026, 12, 1), method="subscription",
                            status="paid", charge_amount=0.0, hours_deducted=1.0)
        assert undo_closed_center_charge(s, sub_paid, owner, note="x")["reason"] == "method"
        # «оплачена», а в ленте списания нет — возвращать нечего (деньги из воздуха)
        ghost = _booking(s, u, room="room_2", day=datetime(2026, 12, 2), status="paid", charge_amount=20.0)
        assert undo_closed_center_charge(s, ghost, owner, note="x")["reason"] == "ledger_mismatch"
        # без записанной суммы списания — тоже нет
        blank = _booking(s, u, room="room_1", day=datetime(2026, 12, 3), status="paid")
        assert undo_closed_center_charge(s, blank, owner, note="x")["reason"] == "nothing_charged"
        s.rollback()
        user = _reload(s, u)
        refunds = s.exec(sa.text("select count(*) from balance_ledger where reason = 'booking_charge_revert'")).first()[0]
    assert round(user.balance, 2) == 100.0 and refunds == 0, f"отказной случай всё же вернул деньги: {user.balance}, строк {refunds}"


def test_e_settle_itself_respects_the_pause():
    from app.services.billing_defer import settle_pending_charge
    with H.frozen_time(at=NOW_UTC):
        s = _world()
        u = H._user(s, balance=500.0, name="Клиент")
        b = _booking(s, u, room="room_1", day=datetime(2026, 12, 1))
        ok, why = settle_pending_charge(s, b, respect_window=True)
        s.rollback()
        user = _reload(s, u)
    assert not ok and why == "center_closed" and round(user.balance, 2) == 500.0, \
        f"списание «по расписанию» обошло паузу закрытого центра: {ok}, {why}, баланс {user.balance}"


def test_f_charge_message_only_near_credit_limit():
    """Владелец 03.12.2026: «про списание тоже убираем». Обычное списание клиенту
    не пишется (оно приходило перед каждой бронью); предупреждение о кредитном
    лимите — пишется: по нему клиенту нужно пополнить баланс."""
    from app.api.v1 import billing
    from app.services.telegram import telegram_service
    sent = []
    orig = telegram_service.__dict__.get("_send_message")
    telegram_service._send_message = lambda **kw: sent.append(kw) or True
    try:
        with H.frozen_time(at=NOW_UTC):
            s = _world()
            calm = H._user(s, balance=500.0, name="Спокойный")
            calm.telegram_id = "801"
            near = H._user(s, balance=-70.0, name="У лимита")
            near.telegram_id, near.credit_limit = "802", 100.0
            s.add(calm); s.add(near); s.commit()
            _booking(s, calm, room="n99_2", day=datetime(2026, 12, 1))
            _booking(s, near, room="n99_2", day=datetime(2026, 12, 1), start="17:00")
            billing._sweep_due_bookings(s)
    finally:
        if orig is None:
            telegram_service.__dict__.pop("_send_message", None)
        else:
            telegram_service._send_message = orig
    to = [str(m.get("chat_id")) for m in sent]
    assert "801" not in to, "обычное «Списание за бронь» снова уходит клиенту перед каждой бронью"
    near_msgs = [m for m in sent if str(m.get("chat_id")) == "802"]
    assert near_msgs and "кредитн" in near_msgs[0]["text"], f"предупреждение о кредитном лимите не ушло: {sent}"


def test_source_pause_lives_in_due_selection():
    src = open(os.path.join(ROOT, "services", "billing_defer.py"), encoding="utf-8").read()
    fn = src[src.index("def find_due_pending("):src.index("CREDIT_TOPUP_WARNING_RATIO")]
    assert "if closure_reason(session, b.resource_id, b.date) is not None:" in fn and "continue" in fn, \
        "крон снова берёт в списание брони закрытого центра"
    assert fn.index("closure_reason(session, b.resource_id, b.date)") < fn.index("out.append(b)")
    sweep = open(os.path.join(ROOT, "api", "v1", "billing.py"), encoding="utf-8").read()
    assert "due = find_due_pending(session, lookahead_hours=24.0, paused=paused)" in sweep, \
        "крон выбирает брони к списанию другим путём — паузу закрытого центра он обойдёт"
    assert '"paused_closed_center": paused_count,' in sweep, \
        "крон не сообщает, сколько броней держит пауза — опечатка в дате закрытия центра тихо остановит списания"
    audit = open(os.path.join(ROOT, "..", "scripts", "money_audit.py"), encoding="utf-8").read()
    stale = audit[audit.index('key="stale_pending"'):audit.index('key="rebate_on_unpaid"')]
    assert "l.open_until IS NOT NULL" in stale and "b.date::date > left(l.open_until::text, 10)::date" in stale, \
        "ночной ревизор снова будет каждый день звать брони закрытого центра «клиент откатал бесплатно»"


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
                import traceback
                print(f"  ✗ {name}: {exc!r}"[:600])
                traceback.print_exc(limit=4)
    print("СТОРОЖ closed-center-no-charge: OK" if not failures
          else f"СТОРОЖ closed-center-no-charge УПАЛ ({failures}) — деплой НЕ выкатывать")
    sys.exit(1 if failures else 0)
