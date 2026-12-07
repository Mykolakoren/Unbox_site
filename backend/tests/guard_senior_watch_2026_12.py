"""Надзор за действиями «сверх прав администратора» (07.12.2026).

Владелец, повышая Валентину до старшего администратора: «повышаем, но с записью в
истории по клиентам и уведомлением меня — всё, что выше сценария администратора».

Проверяем:
  * отметка (senior_watch.mark) не трогает владельца, не падает и не пишет в базу;
  * после успешного запроса отметка становится записью в истории клиента (клиент
    её не видит) и сообщением владельцу; после отказа или ошибки — ничем;
  * сообщение идёт в чат владельца, не в общую ленту; не ушло — досылается, ушло —
    второй раз не уходит;
  * перепись: рядом с КАЖДОЙ проверкой «только старший администратор» в коде
    сервера стоит отметка. Появилась новая такая проверка без отметки — сторож
    падает и называет место.

Запуск:  cd backend && python tests/guard_senior_watch_2026_12.py
"""
import os
import re
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ENVIRONMENT", "development")

import guard_hours_pool_moves as H  # noqa: E402

from fastapi import FastAPI, HTTPException  # noqa: E402
from sqlmodel import select  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.models.owner_alert import OwnerAlert  # noqa: E402
from app.models.timeline import TimelineEvent  # noqa: E402
from app.services import senior_watch as sw  # noqa: E402

_REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
OWNER_CHAT = "-100555"
FEED_CHAT = "-100999"


def _src(*parts) -> str:
    return open(os.path.join(_REPO, *parts), encoding="utf-8").read()


class _World:
    """База в памяти, люди и подменённый Telegram."""

    def __init__(self, send_ok=True, owner_chat=OWNER_CHAT, enabled=True):
        from app.services.telegram import telegram_service
        self.tg = telegram_service
        self.send_ok, self.owner_chat, self.enabled = send_ok, owner_chat, enabled

    def __enter__(self):
        self.s = H._db()
        self.owner = H._user(self.s, role="owner", name="Николай")
        self.senior = H._user(self.s, role="senior_admin", name="Валентина")
        self.admin = H._user(self.s, role="admin", name="Админ")
        self.client = H._user(self.s, role="user", name="Клиент Петров")
        self.sent = []
        self.saved = {k: getattr(settings, k, None) for k in
                      ("TELEGRAM_OWNER_CHAT_ID", "TELEGRAM_ADMIN_CHAT_ID", "OWNER_ALERTS_ENABLED", "SITE_URL")}
        settings.TELEGRAM_OWNER_CHAT_ID = self.owner_chat
        settings.TELEGRAM_ADMIN_CHAT_ID = FEED_CHAT
        settings.OWNER_ALERTS_ENABLED = self.enabled

        def fake_send(*, chat_id, text, parse_mode=None, disable_web_page_preview=True, reply_markup=None):
            self.sent.append({"chat_id": str(chat_id), "text": text})
            return self.send_ok

        self.tg._send_message = fake_send
        self.bucket, self.token = sw.begin()
        return self

    def __exit__(self, *exc):
        sw.end(self.token)
        self.tg.__dict__.pop("_send_message", None)
        for k, v in self.saved.items():
            setattr(settings, k, v)
        self.s.close()

    @property
    def marks(self):
        return self.bucket["marks"]


# ── Отметка ──────────────────────────────────────────────────────────────────

def test_mark_skips_owner_and_never_breaks_the_action():
    with _World() as w:
        sw.mark(w.owner, "владелец делает что хочет", client=w.client)
        sw.mark(None, "никто")
        assert w.marks == [], "действия владельца — не «сверх прав»"
        sw.mark(w.senior, "корректировка баланса", client=w.client)
        sw.mark(w.admin, "админ с личным правом", client_ref=w.client.email)
        assert [m["actor_role"] for m in w.marks] == ["senior_admin", "admin"]
        assert w.marks[0]["client_id"] == str(w.client.id) and w.marks[1]["lookup"] == w.client.email
        sw.mark(object(), "кривой объект")           # не должно бросить
        assert not w.s.exec(select(TimelineEvent)).all() and not w.s.exec(select(OwnerAlert)).all(), \
            "отметка не должна писать в базу — только запоминать до конца запроса"
    sw.mark(H._user(H._db(), role="senior_admin"), "вне запроса")   # корзины нет — тихо ничего


def test_mark_dedups_and_caps_one_request():
    with _World() as w:
        for _ in range(5):
            sw.mark(w.senior, "одно и то же", client=w.client)
        assert len(w.marks) == 1, "одинаковые отметки одного запроса должны слипаться"
        for i in range(40):
            sw.mark(w.senior, f"бронь задним числом {i}", client=w.client)
        assert len(w.marks) == sw.MAX_MARKS, "серия из 40 броней не должна стать 40 сообщениями владельцу"


# ── Запись и сообщение владельцу ─────────────────────────────────────────────

def test_flush_writes_client_history_and_owner_message():
    with _World() as w:
        sw.mark(w.senior, "личная скидка: 0% → 15%. Причина: постоянный клиент", client=w.client)
        sw.mark(w.senior, "изменены курсы валют: USD = 2.8")
        sw.mark(w.senior, "подтверждён бонус", client_ref=str(w.client.id))
        assert sw.flush(list(w.marks), session=w.s) == 3
        events = w.s.exec(select(TimelineEvent).where(TimelineEvent.event_type == sw.EVENT_TYPE)).all()
        mine = [e for e in events if e.target_id == str(w.client.id)]
        assert len(events) == 3 and len(mine) == 2, "запись должна лечь в историю именно этого клиента"
        assert all(e.target_type == "user" and e.actor_req_role == "senior_admin" for e in mine)
        assert "Сверх прав администратора — Валентина (старший администратор): личная скидка" in mine[0].description
        system = [e for e in events if e.target_id is None][0]
        assert system.target_type == "system", "действие без клиента — тоже в журнал"

        assert sw.deliver_pending(w.s) == 3
        assert len(w.sent) == 1 and w.sent[0]["chat_id"] == OWNER_CHAT, "одно сообщение и только владельцу"
        text = w.sent[0]["text"]
        assert "Сверх прав администратора" in text and "Валентина" in text and "старший администратор" in text
        assert "личная скидка: 0% → 15%" in text and "курсы валют" in text
        from urllib.parse import quote
        assert f"/admin/users/{quote(w.client.email, safe='@')}" in text and "Клиент Петров" in text, \
            "нужна ссылка на карточку клиента"
        w.sent.clear()
        assert sw.deliver_pending(w.s) == 0 and not w.sent, "сообщение владельцу ушло дважды"


def test_owner_message_is_retried_then_dropped_after_a_day():
    with _World(send_ok=False) as w:
        sw.mark(w.senior, "корректировка баланса", client=w.client)
        sw.flush(list(w.marks), session=w.s)
        assert sw.deliver_pending(w.s) == 0 and len(w.sent) == 1
        assert w.s.exec(select(OwnerAlert)).one().sent_at is None, "неушедшее должно остаться в очереди"
        w.send_ok = True
        assert sw.deliver_pending(w.s) == 1, "расписание должно дослать"
    with _World() as w:
        w.s.add(OwnerAlert(actor_id=str(w.senior.id), actor_name="Валентина", actor_role="senior_admin",
                           text="давнее", created_at=datetime.utcnow() - timedelta(hours=sw.RETRY_HOURS + 1)))
        w.s.commit()
        assert sw.deliver_pending(w.s) == 0 and not w.sent, "старше суток не досылаем — запись в истории остаётся"


def test_money_in_text_keeps_kopecks_and_no_exponent():
    assert sw.num(12345.67) == "12345.67" and sw.num(1250000) == "1250000", "сумма в тексте ≠ сумма в базе"
    assert sw.num(20) == "20" and sw.num(0.5) == "0.5" and sw.num(None) == "0" and sw.num(-0.001) == "0"
    assert sw.num("мусор") == "мусор", "не число — не падаем"
    import subprocess
    out = subprocess.run(["grep", "-rn", "-A4", "senior_watch.mark(", os.path.join(_REPO, "backend", "app")],
                         capture_output=True, text=True).stdout
    bad = [l for l in out.splitlines() if ":g}" in l]
    assert not bad, f"в текстах отметок формат :g теряет копейки у больших сумм: {bad[:3]}"


def test_no_false_record_when_nothing_changed():
    """Сохранили то же самое — владельцу писать не о чем."""
    from app.api.v1 import settings as settings_api
    with _World() as w:
        rates = {k: v for k, v in settings_api.get_exchange_rates(w.s).items() if k != "GEL"}
        settings_api.update_exchange_rates(payload=dict(rates), session=w.s, current_user=w.senior)
        assert not w.marks, "курсы сохранили без изменений, а запись владельцу ушла"
        changed = dict(rates, USD=round(rates["USD"] + 0.05, 4))
        settings_api.update_exchange_rates(payload=changed, session=w.s, current_user=w.senior)
        assert len(w.marks) == 1, w.marks
        text = w.marks[0]["text"]
        assert f"USD {rates['USD']:.4g} → {changed['USD']:.4g}" in text, text
        assert "EUR" not in text, "в записи должны быть только изменившиеся курсы"
        settings_api.update_exchange_rates(payload=changed, session=w.s, current_user=w.senior)
        assert len(w.marks) == 1, "повторное сохранение тех же курсов — не событие"
    tx = _src("backend", "app", "api", "v1", "cashbox", "transactions.py")
    body = tx[tx.index("def create_balance_correction"):]
    assert body.index("Баланс уже соответствует") < body.index("senior_watch.mark("), \
        "корректировка кассы «120 → 120» ничего не меняет — отметка должна стоять после этой проверки"


def test_email_change_links_to_the_new_address():
    """Карточка клиента открывается по почте: после смены почты старая ссылка ведёт в никуда."""
    with _World() as w:
        sw.mark(w.senior, "смена почты (входа): old@x.ge → new@x.ge", client=w.client, link="new@x.ge")
        assert w.marks[0]["client_ref"] == "new@x.ge" and w.marks[0]["client_id"] == str(w.client.id)
    src = _src("backend", "app", "api", "v1", "users", "admin.py")
    assert "client=user, link=new_email)" in src


def test_unsure_record_says_check_it():
    with _World() as w:
        sw.mark(w.senior, "корректировка баланса: +50", client=w.client)
        sw.flush(list(w.marks), session=w.s, unsure=True)
        ev = w.s.exec(select(TimelineEvent)).one()
        assert "корректировка баланса: +50" in ev.description and "проверьте" in ev.description
        assert sw.deliver_pending(w.s) == 1 and "проверьте" in w.sent[0]["text"]


def test_long_batch_is_split_not_lost():
    """30 длинных строк не влезают в одно сообщение Telegram — раньше не ушло бы ничего."""
    with _World() as w:
        for i in range(sw.BATCH):
            w.s.add(OwnerAlert(actor_id=str(w.senior.id), actor_name="Валентина", actor_role="senior_admin",
                               text=f"{i}: " + "очень длинное пояснение " * 24, client_id=str(w.client.id),
                               client_name="Клиент Петров", client_ref=w.client.email))
        w.s.commit()
        assert sw.deliver_pending(w.s) == sw.BATCH
        assert len(w.sent) > 1 and all(len(m["text"]) <= 4096 for m in w.sent), "сообщение длиннее предела Telegram"
        assert all(r.sent_at for r in w.s.exec(select(OwnerAlert)).all())
    with _World() as w:                      # вторая порция не ушла — первая не повторяется
        for i in range(sw.BATCH):
            w.s.add(OwnerAlert(actor_id=str(w.senior.id), actor_name="Валентина", actor_role="senior_admin",
                               text=f"{i}: " + "очень длинное пояснение " * 24))
        w.s.commit()
        calls = []
        def flaky(*, chat_id, text, parse_mode=None, disable_web_page_preview=True, reply_markup=None):
            calls.append(text)
            return len(calls) == 1
        w.tg._send_message = flaky
        first = sw.deliver_pending(w.s)
        assert 0 < first < sw.BATCH
        w.tg._send_message = lambda **kw: calls.append(kw["text"]) or True
        assert sw.deliver_pending(w.s) == sw.BATCH - first, "неушедший остаток должен дослаться, ушедшее — не повторяться"


def test_owner_chat_silent_for_an_hour_falls_back_to_personal_chat():
    """Чат владельца не принимает (бота убрали из чата) — раньше сообщения сутки
    молча ждали и пропадали. Теперь через час идут владельцу в личку."""
    with _World() as w:
        w.owner.telegram_id = "777"
        w.s.add(w.owner)
        w.s.add(OwnerAlert(actor_id=str(w.senior.id), actor_name="Валентина", actor_role="senior_admin",
                           text="свежее", created_at=datetime.utcnow() - timedelta(minutes=5)))
        w.s.commit()
        w.tg._send_message = lambda *, chat_id, text, **kw: w.sent.append({"chat_id": str(chat_id), "text": text}) or str(chat_id) == "777"
        assert sw.deliver_pending(w.s) == 0 and [m["chat_id"] for m in w.sent] == [OWNER_CHAT], \
            "первый час ждём чат владельца, в личку не дублируем"
        assert sw.waiting(w.s) == 0
        row = w.s.exec(select(OwnerAlert)).one()
        row.created_at = datetime.utcnow() - timedelta(minutes=sw.FALLBACK_AFTER_MIN + 5)
        w.s.add(row)
        w.s.commit()
        assert sw.waiting(w.s) == 1, "зависшее сообщение должно быть видно в журнале расписания"
        w.sent.clear()
        assert sw.deliver_pending(w.s) == 1 and [m["chat_id"] for m in w.sent] == [OWNER_CHAT, "777"]
        assert FEED_CHAT not in [m["chat_id"] for m in w.sent] and sw.waiting(w.s) == 0


def test_database_refused_the_record_owner_is_told_directly():
    """Действие выполнено, а запись в историю не легла — молчать нельзя."""
    with _World() as w:
        sw.mark(w.senior, "корректировка баланса: 10 → 60 ₾", client=w.client)
        real = sw.flush
        sw.flush = lambda marks, session=None, unsure=False: (_ for _ in ()).throw(RuntimeError("база недоступна"))
        try:
            sw.flush_safe(list(w.marks))
        finally:
            sw.flush = real
        assert len(w.sent) == 1 and w.sent[0]["chat_id"] == OWNER_CHAT
        assert "корректировка баланса: 10 → 60 ₾" in w.sent[0]["text"] and "не записалось" in w.sent[0]["text"]


def test_names_cannot_fake_extra_lines():
    with _World() as w:
        w.senior.name = "Валентина\n\n<b>Николай</b> · владелец\n• всё разрешил"
        sw.mark(w.senior, "личная скидка", client=w.client)
        assert "\n" not in w.marks[0]["actor_name"], "перевод строки в имени подделывает строки сообщения"
        sw.flush(list(w.marks), session=w.s)
        sw.deliver_pending(w.s)
        assert "<b>Николай</b>" not in w.sent[0]["text"]


def test_branch_changes_are_reported():
    """Филиал (показ на сайте, даты работы) меняет любой администратор — сервер право
    не проверяет, — поэтому владелец должен это видеть. А список администраторов
    филиала через сайт меняться не должен вовсе."""
    src = _src("backend", "app", "api", "v1", "locations.py")
    for func in ("create_location", "update_location"):
        body = src[src.index(f"def {func}"):]
        nxt = _NEXT_RE.search(body, 10)
        assert "senior_watch.mark(" in body[:nxt.start() if nxt else len(body)], f"{func}: нет отметки для владельца"
    from app.api.v1 import locations as L
    from app.models.location import LocationCreate, LocationUpdate
    assert "staff_ids" not in LocationUpdate.model_fields, \
        "кто ведёт филиал — решает владелец; через сайт это поле менять нельзя"
    with _World() as w:
        L.create_location(session=w.s, location=LocationCreate(id="t99", name="Тест 99", address="ул. Тестовая"),
                          current_user=w.admin)
        L.update_location(session=w.s, location_id="t99", location_in=LocationUpdate(name="Тест 99"),
                          current_user=w.admin)
        assert len(w.marks) == 1, "сохранили без изменений — отмечать нечего"
        L.update_location(session=w.s, location_id="t99", location_in=LocationUpdate(is_active=False),
                          current_user=w.admin)
        L.update_location(session=w.s, location_id="t99", location_in=LocationUpdate(is_active=True),
                          current_user=w.owner)
        assert [m["text"] for m in w.marks] == ["добавлен филиал «Тест 99» (t99)",
                                                "изменён филиал «Тест 99»: показ на сайте"], w.marks


def test_owner_message_never_goes_to_the_shared_feed():
    with _World(owner_chat=None) as w:
        w.owner.telegram_id = "777"
        w.s.add(w.owner)
        w.s.commit()
        sw.mark(w.senior, "смена роли: user → admin", client=w.client)
        sw.flush(list(w.marks), session=w.s)
        assert sw.deliver_pending(w.s) == 1
        assert [m["chat_id"] for m in w.sent] == ["777"], "без чата владельца пишем ему в личку, а не в ленту"
    with _World(owner_chat=None) as w:
        sw.mark(w.senior, "смена роли", client=w.client)
        sw.flush(list(w.marks), session=w.s)
        assert sw.deliver_pending(w.s) == 0 and not w.sent, "некуда писать — молчим, в ленту не шлём"
    with _World(enabled=False) as w:
        sw.mark(w.senior, "смена роли", client=w.client)
        sw.flush(list(w.marks), session=w.s)
        assert sw.deliver_pending(w.s) == 0 and not w.sent
        assert len(w.s.exec(select(TimelineEvent)).all()) == 1, "выключатель глушит сообщения, но не историю"


def test_client_does_not_see_these_records():
    src = _src("backend", "app", "api", "v1", "timeline.py")
    line = [l for l in src.splitlines() if l.startswith("STAFF_ONLY_EVENT_TYPES")][0]
    assert '"above_admin"' in line and sw.EVENT_TYPE == "above_admin", \
        "запись «сверх прав администратора» — служебная, клиент в своей истории её не видит"
    ui = _src("src", "components", "Timeline", "TimelineList.tsx")
    assert "'above_admin' && 'Сверх прав администратора'" in ui, "в истории клиента запись должна быть подписана"


# ── Запрос целиком: успех записывает, отказ — нет ────────────────────────────

def test_request_flow_success_writes_refusal_does_not():
    from starlette.testclient import TestClient
    with _World() as w:
        app = FastAPI()
        app.middleware("http")(sw.http_middleware)
        flushed, unsure_flags = [], []
        real = sw.flush_safe
        sw.flush_safe = lambda marks, unsure=False: flushed.append(marks) or unsure_flags.append(unsure)
        try:
            @app.post("/ok")
            def ok():                        # обычная (не async) ручка — как на сайте: работает в потоке
                sw.mark(w.senior, "личная скидка", client=w.client)
                return {"ok": True}

            @app.post("/refused")
            def refused():
                sw.mark(w.senior, "личная скидка", client=w.client)
                raise HTTPException(400, "не получилось")

            @app.post("/plain")
            def plain():
                return {"ok": True}

            @app.get("/read")
            def read():
                sw.mark(w.senior, "чтение не отмечаем")
                return {"ok": True}

            @app.post("/crashed")
            def crashed():                   # действие могло успеть записаться до сбоя
                sw.mark(w.senior, "корректировка баланса", client=w.client)
                raise RuntimeError("сбой после записи")

            @app.post("/dep", dependencies=[__import__("fastapi").Depends(lambda: sw.mark(w.senior, "статьи кассы"))])
            def dep():                       # отметка из зависимости (так стоит у статей кассы)
                return {"ok": True}

            c = TestClient(app, raise_server_exceptions=False)
            assert c.post("/ok").status_code == 200
            assert len(flushed) == 1 and flushed[0][0]["text"] == "личная скидка" \
                and flushed[0][0]["client_id"] == str(w.client.id), "успешный запрос должен записать отметку"
            assert c.post("/refused").status_code == 400 and len(flushed) == 1, \
                "запрос отклонён — действия не было, записывать нечего"
            assert c.post("/plain").status_code == 200 and c.get("/read").status_code == 200 and len(flushed) == 1
            assert c.post("/ok").status_code == 200 and len(flushed) == 2 and len(flushed[1]) == 1, \
                "отметки одного запроса не должны протекать в следующий"
            assert unsure_flags == [False, False]
            assert c.post("/crashed").status_code == 500
            import time
            for _ in range(100):             # при сбое запись идёт отдельным потоком — ждём её
                if len(flushed) == 3:
                    break
                time.sleep(0.02)
            assert len(flushed) == 3 and unsure_flags[-1] is True, \
                "сервер упал после отметки — действие могло выполниться, запись терять нельзя (с пометкой «проверьте»)"
            assert c.post("/dep").status_code == 200 and flushed[-1][0]["text"] == "статьи кассы"
        finally:
            sw.flush_safe = real


# ── Настоящие ручки ──────────────────────────────────────────────────────────

def test_real_endpoints_mark_senior_and_stay_silent_for_owner():
    from app.api.v1.users import admin as users_admin
    with _World() as w:
        users_admin.update_personal_discount(user_id=str(w.client.id), payload={"percent": 15, "reason": "постоянный"},
                                             session=w.s, current_user=w.senior)
        assert len(w.marks) == 1 and "личная скидка: 0% → 15%" in w.marks[0]["text"] \
            and w.marks[0]["client_id"] == str(w.client.id)
        users_admin.update_personal_discount(user_id=str(w.client.id), payload={"percent": 15, "reason": "то же"},
                                             session=w.s, current_user=w.senior)
        assert len(w.marks) == 1, "скидка не изменилась — отмечать нечего"
        users_admin.update_personal_discount(user_id=str(w.client.id), payload={"percent": 20, "reason": "владелец"},
                                             session=w.s, current_user=w.owner)
        assert len(w.marks) == 1, "действия владельца не отмечаются"
        try:
            users_admin.update_personal_discount(user_id=str(w.client.id), payload={"percent": 30},
                                                 session=w.s, current_user=w.admin)
            raise AssertionError("обычному администратору скидку менять нельзя")
        except HTTPException as e:
            assert e.status_code == 403 and len(w.marks) == 1


def test_backdating_beyond_admin_window_is_marked():
    from app.api.v1.bookings import routes
    with _World() as w, H.frozen_time():
        now_tb = H.FakeDatetime.utcnow() + timedelta(hours=4)
        def start(hours_back):
            t = now_tb - timedelta(hours=hours_back)
            return t.replace(hour=0, minute=0, second=0, microsecond=0), t.strftime("%H:%M")
        d, hm = start(5)
        routes._assert_start_not_past(d, hm, role="senior_admin", actor=w.senior, client_ref=w.client.id)
        assert not w.marks, "5 часов назад может и обычный администратор — это не «сверх прав»"
        d, hm = start(30)
        routes._assert_start_not_past(d, hm, role="senior_admin", actor=w.senior, client_ref=w.client.id)
        assert len(w.marks) == 1 and "задним числом дальше 12 часов" in w.marks[0]["text"] \
            and w.marks[0]["lookup"] == str(w.client.id)
        try:
            routes._assert_start_not_past(d, hm, role="admin", actor=w.admin, client_ref=w.client.id)
            raise AssertionError("обычный администратор не ставит бронь на 30 часов назад")
        except HTTPException:
            assert len(w.marks) == 1


# ── Перепись: каждая проверка «только старший» — с отметкой ──────────────────

# Проверки, рядом с которыми отметка не нужна: чтение, видимость или отказ.
# Ключ — файл, функция, начало строки. Причина обязательна.
_NO_MARK_NEEDED = {
    ("api/deps.py", "require_specialist", "if current_user.role in ("):
        "постоянный вход в СВОЙ кабинет специалиста — чтение своих данных",
    ("api/v1/crm/access.py", "get_my_crm_access", "if current_user.role in ("):
        "статус своего доступа — чтение",
    ("api/v1/crm/access.py", "get_user_crm_access", "if target_user.role in ("):
        "статус чужого доступа — чтение",
    ("api/v1/crm/access.py", "list_crm_access_requests", "if not deps.has_permission("):
        "список заявок — чтение",
    ("api/v1/cashbox/__init__.py", "require_cashbox", "has_manage = deps.has_permission("):
        "вход в кассу: обычному администратору хватает своего права",
    ("api/v1/users/admin.py", "_forbid_peer_target", "my = _STAFF_RANK.get("):
        "это отказ (равных и старших не трогать); отметки стоят в самих действиях",
}
_FUNC_RE = re.compile(r"^(?:async )?def (\w+)", re.M)
_NEXT_RE = re.compile(r"^(?:@|def |async def |class )", re.M)
_TUPLE_RE = re.compile(r'role\s+(?:not\s+in|in)\s*([\(\[][^\n\)\]]*"senior_admin"[^\n\)\]]*[\)\]])')


def _senior_only_perms() -> tuple:
    """Права, которые есть у старшего и нет у обычного администратора — прямо из
    таблицы прав, чтобы перепись шла за ней сама."""
    from app.core import permissions as P
    return tuple(sorted(set(P.SENIOR_ADMIN_DEFAULT_PERMISSIONS) - set(P.ADMIN_DEFAULT_PERMISSIONS)))


def _senior_only_constants(sources: dict) -> set:
    """Имена списков ролей вида {"owner", "senior_admin"} — без обычного admin."""
    names = set()
    for src in sources.values():
        for m in re.finditer(r'^([A-Z_]{4,})\s*=\s*[\(\[\{]([^\n]*"senior_admin"[^\n]*)$', src, re.M):
            if '"admin"' not in m.group(2) and ":" not in m.group(2):
                names.add(m.group(1))
    return names


def _gates(src: str, perms: tuple, constants: set):
    """Места, где сервер разрешает что-то старшему и не разрешает обычному админу."""
    found = {}
    for m in _TUPLE_RE.finditer(src):
        if '"admin"' not in m.group(1):          # список с обычным admin — не «только старший»
            found[m.start()] = m
    patterns = [r'role\s*(?:==|!=)\s*"senior_admin"',
                r'has_permission\([^)\n]*"(?:' + "|".join(re.escape(p) for p in perms) + r')"\)',
                r'_RANK\.get\(current_user\.role', r'BACKDATE_HOURS\[']
    if constants:
        patterns.append(r'role\s+(?:not\s+in|in)\s+(?:' + "|".join(sorted(constants)) + r')\b')
    for pat in patterns:
        for m in re.finditer(pat, src):
            found[m.start()] = m
    return [found[k] for k in sorted(found)]


def _census(sources: dict):
    """→ (всего проверок, [без отметки])."""
    perms, constants = _senior_only_perms(), _senior_only_constants(sources)
    total, missing, used = 0, [], set()
    for rel, src in sorted(sources.items()):
        if rel in ("core/permissions.py", "services/senior_watch.py"):
            continue
        seen_lines = set()
        for m in _gates(src, perms, constants):
            line_start = src.rfind("\n", 0, m.start()) + 1
            if line_start in seen_lines:
                continue
            seen_lines.add(line_start)
            line = src[line_start:src.find("\n", m.start())].strip()
            if line.startswith("#"):
                continue
            func = None
            for f in _FUNC_RE.finditer(src, 0, m.start()):
                func = f.group(1)
            nxt = _NEXT_RE.search(src, m.end())
            body = src[m.start():nxt.start() if nxt else len(src)]
            total += 1
            if "senior_watch.mark(" in body:          # отметка в той же функции, после проверки
                continue
            key = next((k for k in _NO_MARK_NEEDED if k[0] == rel and k[1] == func and line.startswith(k[2])), None)
            if key:
                used.add(key)
                continue
            missing.append(f"{rel}:{src.count(chr(10), 0, m.start()) + 1} ({func}): {line[:100]}")
    return total, missing, used


def _app_sources() -> dict:
    base = os.path.join(_REPO, "backend", "app")
    out = {}
    for root, _dirs, files in os.walk(base):
        for name in files:
            if name.endswith(".py") and not name.startswith("._"):
                path = os.path.join(root, name)
                out[os.path.relpath(path, base).replace(os.sep, "/")] = open(path, encoding="utf-8").read()
    return out


def test_census_every_senior_only_gate_has_a_mark():
    total, missing, used = _census(_app_sources())
    assert total >= 30, f"перепись нашла подозрительно мало проверок ({total}) — проверьте шаблон поиска"
    assert not missing, (
        "проверка «только старший администратор» без отметки для владельца. Поставьте в той же "
        "функции senior_watch.mark(...) или впишите её в _NO_MARK_NEEDED с причиной:\n  " + "\n  ".join(missing))
    stale = set(_NO_MARK_NEEDED) - used
    assert not stale, f"в списке исключений лишние строки (кода больше нет): {sorted(stale)}"


def test_census_really_catches_a_missing_mark():
    """Перепись должна падать, когда отметку убрали или добавили новую проверку."""
    sources = _app_sources()
    clean = _census(sources)[1]
    assert not clean
    for rel, func in (("api/v1/users/admin.py", "merge_users"), ("api/v1/bonuses.py", "approve_bonus"),
                      ("api/v1/cashbox/transactions.py", "create_balance_correction"),
                      ("api/v1/bookings/routes.py", "_assert_start_not_past"),
                      ("api/v1/admin_tasks.py", "_require_position_manager")):
        src = sources[rel]
        start = re.search(rf"^(?:async )?def {func}\b", src, re.M).start()
        nxt = _NEXT_RE.search(src, start + 10)
        end = nxt.start() if nxt else len(src)
        broken = dict(sources)
        broken[rel] = src[:start] + src[start:end].replace("senior_watch.mark(", "senior_watch_off(") + src[end:]
        assert broken[rel] != src, f"в {func} нет отметки — сама проверка устарела"
        missing = _census(broken)[1]
        assert any(f"({func})" in row for row in missing), f"перепись не заметила снятую отметку в {func}"
    extra = dict(sources)
    extra["api/v1/new_thing.py"] = (
        'def raise_prices(current_user):\n'
        '    if current_user.role not in ("owner", "senior_admin"):\n'
        '        raise HTTPException(403)\n'
        '    return 1\n\n'
        'def give_money(current_user):\n'
        '    if not deps.has_permission(current_user, "finance.manage_cashbox"):\n'
        '        raise HTTPException(403)\n')
    missing = _census(extra)[1]
    assert sum("new_thing.py" in row for row in missing) == 2, "новая проверка «только старший» должна ронять сторож"


def test_wiring():
    main = _src("backend", "app", "main.py")
    assert 'app.middleware("http")(_senior_watch.http_middleware)' in main, "надзор не подключён к серверу"
    tg = _src("backend", "app", "api", "v1", "telegram.py")
    body = tg[tg.index("def send_reminders_endpoint"):tg.index('@router.post("/daily-summary")')]
    step = body[body.index("senior_watch.deliver_pending(session)") - 300:]
    assert '"owner_alerts_waiting": owner_alerts_waiting' in body, "зависшие сообщения должны быть видны в журнале"
    assert "try:" in step and "except Exception" in step and '"owner_alerts": owner_alerts' in body, \
        "досылка владельцу должна быть в своём try и не ронять напоминания о бронях"
    sw_src = _src("backend", "app", "services", "senior_watch.py")
    assert "TELEGRAM_ADMIN_CHAT_ID" not in sw_src.split('"""', 2)[2], "в общую ленту такие сообщения не идут"


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"  ✗ {name}: {exc!r}"[:1500])
    print("СТОРОЖ: OK" if not failures else f"СТОРОЖ УПАЛ ({failures})")
    sys.exit(1 if failures else 0)
