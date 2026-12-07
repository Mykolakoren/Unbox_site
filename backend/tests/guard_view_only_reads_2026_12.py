"""СТОРОЖ: администратор «только просмотр» читает только расписание броней (01.12.2026).

Решение владельца 01.12 (центр на Абусеридзе закрыт, администратор один — Валентина):
«доступы другим админам — только на просмотр и только информации о бронях,
финансы скрываем от них и всё остальное тоже». С 21.11 таким администраторам
сервер запрещал МЕНЯТЬ; читать они могли всё — кассу, отчёты, балансы клиентов.

Что не должно сломаться:
  A  каждый читающий адрес сервера либо открыт такому администратору, либо закрыт —
     и это записано явно. Новый адрес по умолчанию закрыт, а сторож упадёт, пока
     его не внесут в один из двух списков осознанно;
  B  открыто: расписание (брони, блокировки, кабинеты), список людей и своё личное;
     закрыто: касса, отчёты, аналитика, чужие балансы и бонусы, задачи, заявки;
  C  владелец, действующие администраторы, клиенты и специалисты проверку не замечают;
  D  список людей приходит без денег, скидок, абонементов и контактов — только имя;
     свою карточку человек видит целиком;
  E  проверка стоит на входе всего API; её собственный сбой не роняет сайт;
  F  через настоящий сервер: касса — отказ, брони — открыты, люди — без денег.

Без сети и боевой базы: SQLite в памяти.

    python3 backend/tests/guard_view_only_reads_2026_12.py
"""
import os
import re
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ENVIRONMENT", "development")

import guard_staff_scope_2026_11 as S  # noqa: E402 — тот же учебный мир (Валентина, Лиза, Егор…)

AFTER = date(2026, 12, 1)
BEFORE = date(2026, 11, 25)

# Читающие адреса, ЗАКРЫТЫЕ администратору «только просмотр». Шаблоны — как в
# маршрутах сервера. Всё, чего нет ни здесь, ни в списке открытого
# (services/staff_scope.py), сторож считает нерешённым и падает.
CLOSED = {
    "/admin/tasks/", "/admin/tasks/{task_id}", "/admin/tasks/{task_id}/comments",
    "/admin/tasks/positions",   # 07.12: должности — часть задач, они закрыты
    "/analytics/history", "/analytics/owner",
    "/balance-allocation/paid-today", "/balance-allocation/paid-via", "/balance-allocation/summary",
    "/bonuses/", "/bonuses/pending-count",
    "/bookings/limit-forecast", "/bookings/{booking_id}/weekly-estimate",
    "/cashbox/analytics", "/cashbox/balance", "/cashbox/categories", "/cashbox/client-total-paid/{user_id}",
    "/cashbox/day-summary", "/cashbox/reconciliation.xlsx", "/cashbox/shifts", "/cashbox/shifts/open/current",
    "/cashbox/shifts/pending-close", "/cashbox/shifts/preview", "/cashbox/summary", "/cashbox/transactions",
    "/cashbox/weekly-rebates", "/cashbox/weekly-rebates/recent",
    "/crm/access-requests", "/crm/access-status/{user_id}",
    "/posts/admin",
    "/specialists/admin/all", "/specialists/{specialist_id}/appointments",
    "/team/all", "/timeline/",
    "/users/{user_id}/balance-allocation", "/users/{user_id}/balance-ledger",
    "/waitlist/admin/all",
}


def _get_routes() -> list[str]:
    from app.core.config import settings
    from app.main import app
    out = set()
    for r in app.routes:
        if "GET" in (getattr(r, "methods", None) or set()):
            p = r.path
            if p.startswith(settings.API_V1_STR):
                p = p[len(settings.API_V1_STR):]
            out.add(p or "/")
    return sorted(out)


def _sample(template: str) -> str:
    """Адрес по шаблону маршрута: вместо {параметра} — правдоподобное значение."""
    return re.sub(r"\{[^}]+\}", "3f2b8c1e-aaaa-4bbb-8ccc-000000000001", template)


def _user(role="admin", vo="2026-12-01"):
    from uuid import uuid4
    from app.models.user import User
    return User(id=uuid4(), email=f"{role}@x.ge", name=role, role=role, hashed_password="x", view_only_from=vo)


def test_a_every_read_address_is_decided():
    from app.services.staff_scope import view_only_may_read
    routes = _get_routes()
    assert len(routes) > 60, f"маршруты сервера не прочитались: {len(routes)}"
    undecided, both = [], []
    for t in routes:
        is_open = view_only_may_read(_sample(t))
        if is_open and t in CLOSED:
            both.append(t)
        if not is_open and t not in CLOSED:
            undecided.append(t)
    assert not both, f"адрес и открыт, и записан закрытым: {both}"
    assert not undecided, (
        "новый читающий адрес не решён для администратора «только просмотр» (сейчас он закрыт). "
        f"Внесите его в открытые (services/staff_scope.py) или в CLOSED этого сторожа: {undecided}")
    gone = sorted(t for t in CLOSED if t not in routes)
    assert not gone, f"в CLOSED остались адреса, которых на сервере больше нет: {gone}"


def test_b_schedule_open_money_closed():
    from app.services.staff_scope import VIEW_ONLY_READ_TEXT, read_refusal
    liza = _user()
    for path in ("/bookings/", "/bookings", "/bookings/me", "/bookings/public", "/bookings/pending-approval",
                 "/bookings/recurring-groups", "/maintenance-blocks/", "/resources/", "/locations/unbox_99",
                 "/users/", "/users/me", "/users/me/balance-ledger", "/bonuses/my", "/notifications/unread-count",
                 "/crm/clients", "/crm/sessions", "/crm/my-access", "/specialists/", "/specialists/me",
                 "/waitlist/my", "/auth/telegram/callback"):
        assert read_refusal(liza, path, AFTER) is None, f"закрыто то, что должно быть открыто: {path}"
    for path in ("/cashbox/balance", "/cashbox/transactions", "/cashbox/day-summary", "/analytics/owner",
                 "/balance-allocation/summary", "/bonuses/", "/admin/tasks/", "/timeline/", "/team/all",
                 "/users/3f2b8c1e-aaaa-4bbb-8ccc-000000000001/balance-ledger", "/waitlist/admin/all",
                 "/crm/access-requests", "/crm/access-status/3f2b8c1e-aaaa-4bbb-8ccc-000000000001",
                 "/specialists/admin/all", "/posts/admin", "/bookings/limit-forecast",
                 "/bookings/3f2b8c1e-aaaa-4bbb-8ccc-000000000001/weekly-estimate",
                 "/specialists/3f2b8c1e-aaaa-4bbb-8ccc-000000000001/appointments", "/что-то-новое"):
        assert read_refusal(liza, path, AFTER) == VIEW_ONLY_READ_TEXT, f"открыто то, что должно быть закрыто: {path}"
    # до своей даты — как обычный администратор
    assert read_refusal(liza, "/cashbox/balance", BEFORE) is None


def test_c_everyone_else_does_not_notice():
    from app.services.staff_scope import read_refusal
    for who in (_user("owner"), _user("admin", None), _user("senior_admin", None),
                _user("specialist"), _user("user"), None):
        for path in ("/cashbox/balance", "/analytics/owner", "/users/", "/timeline/", "/что-то-новое"):
            assert read_refusal(who, path, AFTER) is None, f"проверка чтения задела {getattr(who, 'role', 'гостя')}: {path}"


def test_d_people_list_without_money():
    from app.services.staff_scope import mask_user_for_view_only
    liza = _user()
    row = {"id": "c1", "email": "k@x.ge", "name": "Клиент", "role": "user", "phone": "+995 555", "balance": 240.5,
           "credit_limit": 100.0, "subscription": {"plan": "pro"}, "personal_discount_percent": 25,
           "pricing_system": "personal", "telegram_id": "777", "comment_history": [{"t": "заметка"}],
           "discount_history": [{"p": 25}], "additional_contacts": [{"type": "wa"}], "crm_data": {"a": 1},
           "permissions": ["finance.view_reports"], "tags": ["vip"], "google_id": "g", "avatar_url": "/a.png"}
    out = mask_user_for_view_only(row, liza)
    assert (out["name"], out["role"], out["avatar_url"]) == ("Клиент", "user", "/a.png"), \
        "у брони пропало имя — расписание без имён бесполезно"
    from app.services.staff_scope import view_only_alias
    assert out["email"] == view_only_alias("c1") and "k@x.ge" not in str(out), \
        "почта клиента (это контакт) уходит администратору «только просмотр»"
    assert out["balance"] == 0 and out["credit_limit"] == 0 and out["subscription"] is None, "деньги клиента видны"
    assert out["personal_discount_percent"] == 0 and out["pricing_system"] == "standard", "скидка клиента видна"
    assert out["phone"] is None and out["telegram_id"] is None and out["additional_contacts"] == [], "контакты клиента видны"
    assert out["comment_history"] == [] and out["discount_history"] == [] and out["crm_data"] == {}
    assert row["balance"] == 240.5, "маскировка испортила исходные данные"
    mine = dict(row, id=str(liza.id))
    assert mask_user_for_view_only(mine, liza) == mine, "свою карточку человек должен видеть целиком"
    # каждое денежное и контактное поле модели решено: появится новое — сторож напомнит
    from app.models.user import UserBase
    from app.services.staff_scope import _VIEW_ONLY_USER_BLANKS
    seen = {"email", "name", "role", "is_admin", "avatar_url", "archived_at", "archived_by_id",  # email → псевдоним
            "telegram_link_token", "telegram_link_token_expires_at"}
    undecided = sorted(f for f in UserBase.model_fields if f not in _VIEW_ONLY_USER_BLANKS and f not in seen)
    assert not undecided, f"новое поле человека не решено для «только просмотр» (показывать или скрывать): {undecided}"


def test_e_gate_covers_whole_api_and_fails_open():
    root = os.path.join(os.path.dirname(__file__), "..", "app")
    guard = open(os.path.join(root, "api", "staff_guard.py"), encoding="utf-8").read()
    fn = guard[guard.index("def enforce_staff_scope("):]
    assert "reason = read_refusal(reader, path, session=session)" in fn, "турникет не проверяет чтение"
    read = fn[fn.index("if request.method in SAFE_METHODS:"):fn.index("user = session.get(User, user_id)")]
    assert re.search(r"try:\s+reader = session\.get\(User, user_id\)\s+except Exception:\s+logger\.exception\([^)]*\)\s+return", read), \
        "сбой базы в проверке чтения уронит ВСЕ запросы вошедших людей — при такой ошибке запрос надо пропускать"
    assert read.index("reason = read_refusal(") > read.index("except Exception:") \
        and read.index("raise HTTPException(status_code=403") > read.index("reason = read_refusal("), \
        "само правило стоит внутри «пропустить при ошибке» — опечатка в нём молча откроет всё администратору «только просмотр»"
    main = open(os.path.join(root, "main.py"), encoding="utf-8").read()
    assert "dependencies=[_Depends(enforce_staff_scope)]" in main, "турникет снят со входа API"
    users = open(os.path.join(root, "api", "v1", "users", "admin.py"), encoding="utf-8").read()
    lst = users[users.index("def read_users("):users.index("# ── Archive / Unarchive")]
    assert "if is_view_only(current_user):" in lst and "mask_user_for_view_only(" in lst, \
        "список людей уходит администратору «только просмотр» с деньгами"


def test_f_through_real_server():
    from fastapi.testclient import TestClient
    from sqlmodel import Session
    from app.core import security
    from app.db.session import get_session
    from app.main import app
    from app.models.user import User
    import app.services.staff_scope as scope
    eng = S._engine()
    with Session(eng) as s:
        S._fill(s)
        client = s.get(User, S.CLIENT)
        client.balance, client.phone, client.personal_discount_percent = 312.0, "+995 555 00", 25
        s.add(client)
        from datetime import datetime as _dt
        from uuid import uuid4
        from app.models.booking import Booking
        from app.models.specialist import Specialist
        common = dict(resource_id="n99_2", location_id="unbox_99", duration=60, status="confirmed", format="individual")
        s.add(Booking(id=uuid4(), date=_dt(2026, 12, 20), start_time="10:00", user_id="Клиент@x.ge", user_uuid=S.CLIENT,
                      final_price=15.0, base_price=20.0, discount_percent=25, discount_amount=5.0, applied_rule="PERSONAL",
                      payment_method="subscription", hours_deducted=1.0, charge_amount=15.0, payment_status="paid",
                      cancellation_reason="секрет", waiver_reason="секрет", **common))
        s.add(Booking(id=uuid4(), date=_dt(2026, 12, 21), start_time="12:00", user_id="Елизавета@x.ge", user_uuid=S.LIZA,
                      final_price=18.0, base_price=20.0, discount_percent=10, payment_method="balance", **common))
        spec_mine, spec_other = uuid4(), uuid4()
        s.add(Specialist(id=spec_mine, user_id=S.LIZA, first_name="Елизавета", last_name="С."))
        s.add(Specialist(id=spec_other, user_id=S.SPEC, first_name="Другой", last_name="С."))
        s.commit()

    def _sess():
        with Session(eng) as s:
            yield s
    app.dependency_overrides[get_session] = _sess
    real_today = scope.today_tbilisi
    scope.today_tbilisi = lambda: AFTER          # проверка не зависит от календаря
    try:
        c = TestClient(app)
        head = lambda uid: {"Authorization": f"Bearer {security.create_access_token(uid)}"}  # noqa: E731
        liza, valya, owner, plain = head(S.LIZA), head(S.VALYA), head(S.OWNER), head(S.CLIENT)
        # касса и отчёты — отказ с понятным текстом
        for path in ("/cashbox/balance", "/cashbox/transactions", "/analytics/owner", "/timeline/",
                     f"/users/{S.CLIENT}/balance-ledger", "/bonuses/"):
            r = c.get("/api/v1" + path, headers=liza)
            assert r.status_code == 403 and "только к расписанию броней" in r.json()["detail"], (path, r.status_code, r.text[:160])
        # расписание — открыто
        rows_full = c.get("/api/v1/bookings/", headers=valya).json()
        r = c.get("/api/v1/bookings/", headers=liza)
        assert r.status_code == 200 and len(r.json()) == len(rows_full) >= 2, (r.status_code, r.text[:200])
        assert c.get("/api/v1/resources/", headers=liza).status_code == 200
        assert c.get("/api/v1/users/me", headers=liza).status_code == 200
        # люди — без денег и контактов, но с именем
        people = {p["id"]: p for p in c.get("/api/v1/users/", headers=liza).json()}
        k = people[str(S.CLIENT)]
        assert k["name"] == "Клиент" and k["balance"] == 0 and k["phone"] is None and k["personal_discount_percent"] == 0, k
        assert "x.ge" not in k["email"], f"почта клиента видна: {k['email']}"
        # брони — без денег клиента, и почта в них заменена ТЕМ ЖЕ псевдонимом, что в списке людей
        mine_before = [b for b in rows_full if b["user_uuid"] == str(S.CLIENT)]
        assert mine_before and mine_before[0]["discount_percent"] == 25 and mine_before[0]["payment_method"] == "subscription", \
            "учебная бронь клиента должна быть со скидкой и по абонементу — иначе проверять нечего"
        seen = [b for b in r.json() if b["user_uuid"] == str(S.CLIENT)]
        assert seen, "бронь клиента пропала из расписания"
        for b in seen:
            assert b["user_id"] == k["email"], "бронь и человек больше не склеиваются — у брони пропадёт имя"
            assert b["discount_percent"] == 0 and b["discount_amount"] == 0 and b["applied_rule"] is None, f"скидка клиента видна: {b}"
            assert b["payment_method"] == "balance" and b["hours_deducted"] is None and b["charge_amount"] is None, f"видно, чем платит клиент: {b}"
            assert b["cancellation_reason"] is None and b["waiver_reason"] is None
            assert b["final_price"] == 20, f"цена должна быть по прейскуранту (20 ₾/ч), без скидки клиента: {b}"
            assert b["resource_id"] and b["start_time"] and b["status"], "из брони пропало само расписание"
        own = [b for b in r.json() if b["user_uuid"] == str(S.LIZA)]
        assert own and own[0]["user_id"] == "Елизавета@x.ge" and own[0]["discount_percent"] == 10, f"своя бронь испорчена маской: {own}"
        # «примерка» цены за чужого человека и недельная оценка — тоже деньги клиента
        q = c.post("/api/v1/bookings/recurring/quote", headers=liza, json={"target_user_id": str(S.CLIENT), "resource_id": "n99_2"})
        assert q.status_code == 403 and "расписанию броней" in q.text, (q.status_code, q.text[:160])
        q = c.post("/api/v1/bookings/recurring/quote", headers=liza, json={"resource_id": "n99_2"})
        assert not (q.status_code == 403 and "расписанию броней" in q.text), "свою примерку закрыли зря"
        assert c.get(f"/api/v1/bookings/{seen[0]['id']}/weekly-estimate", headers=liza).status_code == 403
        # свои записи к специалисту открыты, чужие — нет
        assert c.get(f"/api/v1/specialists/{spec_mine}/appointments", headers=liza).status_code == 200
        r2 = c.get(f"/api/v1/specialists/{spec_other}/appointments", headers=liza)
        assert r2.status_code == 403 and "расписанию броней" in r2.text, (r2.status_code, r2.text[:120])
        # действующий администратор и владелец видят всё как раньше
        full = {p["id"]: p for p in c.get("/api/v1/users/", headers=valya).json()}[str(S.CLIENT)]
        assert full["balance"] == 312.0 and full["phone"] == "+995 555 00" and full["personal_discount_percent"] == 25, full
        for h in (valya, owner):
            r = c.get("/api/v1/cashbox/balance", headers=h)
            assert not (r.status_code == 403 and "расписанию броней" in r.text), "проверка чтения задела действующего администратора"
        # клиента и гостя проверка не касается
        assert c.get("/api/v1/users/me", headers=plain).status_code == 200
        assert c.get("/api/v1/locations/").status_code == 200
        # кривой токен не роняет чтение — им займётся обычная проверка входа
        assert c.get("/api/v1/locations/", headers={"Authorization": "Bearer not-a-token"}).status_code == 200
    finally:
        scope.today_tbilisi = real_today
        app.dependency_overrides.pop(get_session, None)


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except AssertionError as exc:
                failures += 1
                print(f"  ✗ {name}: {exc}"[:900])
            except Exception as exc:  # noqa: BLE001
                failures += 1
                import traceback
                print(f"  ✗ {name}: {exc!r}"[:600])
                traceback.print_exc(limit=4)
    print("СТОРОЖ view-only-reads: OK" if not failures else f"СТОРОЖ view-only-reads УПАЛ ({failures}) — деплой НЕ выкатывать")
    sys.exit(1 if failures else 0)
