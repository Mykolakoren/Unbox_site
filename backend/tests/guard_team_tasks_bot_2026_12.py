"""СТОРОЖ: задачи команды в Telegram и должности (07.12.2026).

Владелец 07.12: «чтобы в бот приходил прогресс», «ответственным должна быть
скорее должность: будет новый админ — подключили и работаем», «в общем чате
сообщения о задачах должны выделяться».

Что ловит:
  * должности: задача на должности не дошла тем, кто должность занимает; новый
    человек на должности не получил её задач; ушедший остался исполнителем;
    должность с открытыми задачами дала себя удалить; на должность попал клиент
    или администратор «только просмотр»;
  * события: человеку не пришло «назначена вам» / «готово» / комментарий; автор
    действия получил сообщение о собственном действии; один человек получил два
    сообщения об одном событии; задача без исполнителя или срочная не попала в
    рабочий чат; что-то ушло в ленту бота вместо рабочего чата;
  * вид в рабочем чате: пропали заголовок прописными, цитата, метка #задачи;
  * первая строка любого сообщения о задаче содержит «Задача №N» — иначе ответ
    на сообщение перестанет становиться комментарием;
  * бот: кнопки «Взять в работу / Готово / Вернуть» не меняют задачу; кнопка
    длиннее 64 байт; задачу двигает посторонний, клиент или администратор
    «только просмотр»; /task не понял «срочно» и срок или принял за срок обычное
    слово; ответ на чужое сообщение стал комментарием;
  * повтор: закрыли повторяющуюся задачу с компьютера или из бота — следующая не
    появилась; появились две (сервер + старая версия сайта в телефоне);
  * расписание: утренняя сводка ушла дважды, ночью, человеку без задач; итоги
    недели ушли не в понедельник или дважды; сбой сводки уронил ручку
    /telegram/send-reminders;
  * выключатель TASKS_BOT_ENABLED=false: бот всё равно что-то отправил;
  * подключение: из telegram.py пропали вызовы кнопок, команд и ответов.

Без сети и боевой базы: SQLite в памяти, время заморожено (пн 05.10.2026,
10:00 по Батуми), отправка подменена, настоящий requests.post запрещён.

    python3 backend/tests/guard_team_tasks_bot_2026_12.py
"""
import contextlib
import os
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ENVIRONMENT", "development")

import guard_hours_pool_moves as H  # noqa: E402

from fastapi import BackgroundTasks, HTTPException  # noqa: E402
from sqlmodel import select  # noqa: E402

from app.api.v1 import admin_tasks as api  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.models.admin_task import (  # noqa: E402
    AdminTask, AdminTaskComment, AdminTaskCommentCreate, AdminTaskCreate, AdminTaskNotifyLog,
    AdminTaskUpdate, StaffPosition, StaffPositionCreate, StaffPositionUpdate,
)
from app.services import task_bot, task_notify as tn  # noqa: E402

_BACKEND = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
_REPO = os.path.join(_BACKEND, "..")
TEAM_CHAT = "-100777"     # рабочий чат команды
FEED_CHAT = "-100999"     # лента бота — задачам туда нельзя
BOT_TOKEN = "424242:TEST-NOT-A-REAL-TOKEN"   # настоящий токен в проверках не участвует
BOT = {"is_bot": True, "username": "Unbox_Booking_G_Bot", "id": 424242}
OTHER_GROUP = -100123     # бот состоит и в других группах — задачам там не место


def _src(*parts) -> str:
    return open(os.path.join(_REPO, *parts), encoding="utf-8").read()


def _utc(hh, mm=0, day=5):
    """Момент «день октября 2026, ЧЧ:ММ по Батуми» в UTC — для H.frozen_time(at=…)."""
    return datetime(2026, 10, day, hh, mm) - timedelta(hours=4)


def _end_of(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 23, 59, 59) - timedelta(hours=4)


@contextlib.contextmanager
def _world(reaction_ok=True, enabled=True, team_chat=TEAM_CHAT):
    """Команда, время и подменённый Telegram. Возвращает объект с базой, людьми,
    списком отправленного (sent) и вызовов бота (calls)."""
    import requests
    from app.services.telegram import telegram_service

    s = H._db()

    def person(name, role="admin", tg=None, view_only=None, archived=False):
        u = H._user(s, role=role, name=name)
        u.telegram_id = tg
        u.view_only_from = view_only
        u.archived_at = datetime(2026, 9, 1) if archived else None
        s.add(u)
        s.commit()
        s.refresh(u)
        return u

    class W:
        pass

    w = W()
    w.s = s
    w.owner = person("Николай", "owner", "1")
    w.valya = person("Валентина", "admin", "2")
    w.ira = person("Ирина", "senior_admin", "3")
    w.liza = person("Лиза", "admin", "4", view_only="2026-09-01")      # «только просмотр»
    w.egor = person("Егор", "admin", "5", archived=True)                # в архиве
    w.client = person("Клиент", "specialist", "6")
    w.newbie = person("Новый админ", "admin", None)                     # Telegram не подключён
    w.sent, w.calls = [], []

    def fake_send(*, chat_id, text, parse_mode=None, disable_web_page_preview=True, reply_markup=None):
        w.sent.append({"chat_id": str(chat_id), "text": text, "markup": reply_markup, "parse_mode": parse_mode})
        return True

    def fake_tg(method, payload):
        w.calls.append((method, payload))
        if method == "setMessageReaction" and not reaction_ok:
            return {"ok": False}
        return {"ok": True}

    def no_network(*a, **kw):
        raise AssertionError("сторож: настоящий запрос в Telegram запрещён")

    saved = {k: getattr(settings, k, None) for k in (
        "TELEGRAM_TASKS_CHAT_ID", "TELEGRAM_ADMIN_CHAT_ID", "TELEGRAM_ARCHIVE_CHAT_IDS",
        "TASKS_BOT_ENABLED", "TELEGRAM_BOT_USERNAME", "TELEGRAM_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET",
        "SITE_URL")}
    settings.TELEGRAM_TASKS_CHAT_ID = team_chat
    settings.TELEGRAM_ADMIN_CHAT_ID = FEED_CHAT
    settings.TELEGRAM_ARCHIVE_CHAT_IDS = None
    settings.TASKS_BOT_ENABLED = enabled
    settings.TELEGRAM_BOT_USERNAME = BOT["username"]
    settings.TELEGRAM_BOT_TOKEN = BOT_TOKEN
    real_post, real_tg = requests.post, task_bot._tg
    telegram_service._send_message = fake_send
    task_bot._tg = fake_tg
    requests.post = no_network
    try:
        with H.frozen_time():
            yield w
    finally:
        requests.post = real_post
        task_bot._tg = real_tg
        telegram_service.__dict__.pop("_send_message", None)
        for k, v in saved.items():
            setattr(settings, k, v)
        s.close()


def _run(bg: BackgroundTasks) -> None:
    for t in bg.tasks:
        t.func(*t.args, **t.kwargs)


def _create(w, actor, **fields) -> AdminTask:
    bg = BackgroundTasks()
    task = api.create_task(AdminTaskCreate(**fields), bg, session=w.s, current_user=actor)
    _run(bg)
    return task


def _update(w, actor, task, **fields) -> AdminTask:
    bg = BackgroundTasks()
    out = api.update_task(task.id, AdminTaskUpdate(**fields), bg, session=w.s, current_user=actor)
    _run(bg)
    return out


def _position(w, title="Администратор", holders=()) -> StaffPosition:
    bg = BackgroundTasks()
    pos = api.create_position(StaffPositionCreate(title=title, holder_ids=[str(u.id) for u in holders]),
                              bg, session=w.s, current_user=w.owner)
    _run(bg)
    return pos


def _to(w, who) -> list:
    chat = who if isinstance(who, str) else str(who.telegram_id)
    return [m for m in w.sent if m["chat_id"] == chat]


def _first_line(msg) -> str:
    return msg["text"].split("\n", 1)[0]


def _callbacks(markup) -> list:
    return [b["callback_data"] for row in (markup or {}).get("inline_keyboard", []) for b in row if "callback_data" in b]


def _press(w, who, data, chat_id=None, chat_type="private", message_id=10):
    task_bot.handle_callback(w.s, {
        "id": "cb1", "data": data, "from": {"id": int(who.telegram_id)},
        "message": {"message_id": message_id,
                    "chat": {"id": chat_id if chat_id is not None else int(who.telegram_id), "type": chat_type}},
    })


def _alerts(w) -> list:
    return [p.get("text", "") for m, p in w.calls if m == "answerCallbackQuery" and p.get("show_alert")]


# ── Должности ────────────────────────────────────────────────────────────────

def test_position_task_reaches_every_holder_but_not_the_author():
    with _world() as w:
        pos = _position(w, holders=[w.valya, w.ira])
        w.sent.clear()
        task = _create(w, w.ira, title="Заказать воду", position_id=pos.id)
        assert task.position_name == "Администратор" and task.number == 1
        assert len(_to(w, w.valya)) == 1, "задача на должности не дошла тому, кто её занимает"
        assert not _to(w, w.ira), "автор получил сообщение о собственной задаче"
        assert not _to(w, TEAM_CHAT), "обычная задача с ответственным не должна шуметь в рабочем чате"
        msg = _to(w, w.valya)[0]
        assert "Задача №1" in _first_line(msg) and "Администратор" in msg["text"]
        assert set(_callbacks(msg["markup"])) == {"tk:t:1", "tk:d:1"}


def test_new_holder_inherits_position_tasks_and_is_told():
    with _world() as w:
        pos = _position(w, holders=[w.valya])
        _create(w, w.owner, title="Полить цветы", position_id=pos.id)
        w.newbie.telegram_id = "7"
        w.s.add(w.newbie)
        w.s.commit()
        w.sent.clear()
        bg = BackgroundTasks()
        api.update_position(pos.id, StaffPositionUpdate(holder_ids=[str(w.valya.id), str(w.newbie.id)]),
                            bg, session=w.s, current_user=w.owner)
        _run(bg)
        hello = _to(w, "7")
        assert len(hello) == 1 and "Администратор" in hello[0]["text"] and "открыто: 1" in hello[0]["text"], \
            "новому человеку на должности бот не сказал, что его ждут задачи"
        assert not _to(w, w.valya), "прежнему администратору сообщение о новичке не нужно"
        mine = api.list_tasks(session=w.s, current_user=w.newbie, status=None, assignee_id=None,
                              priority=None, mine=True)
        assert [t.title for t in mine] == ["Полить цветы"], "задачи должности не видны новому человеку в «Моих»"
        w.sent.clear()
        _create(w, w.owner, title="Купить бумагу", position_id=pos.id)
        assert len(_to(w, "7")) == 1 and len(_to(w, w.valya)) == 1


def test_leaving_holder_returns_tasks_to_position():
    with _world() as w:
        pos = _position(w, holders=[w.valya])
        task = _create(w, w.owner, title="Починить замок", position_id=pos.id)
        _update(w, w.valya, task, status="IN_PROGRESS")
        w.s.refresh(task)
        assert task.assignee_id == str(w.valya.id), "взяла в работу — должна стать исполнителем"
        bg = BackgroundTasks()
        api.update_position(pos.id, StaffPositionUpdate(holder_ids=[str(w.ira.id)]),
                            bg, session=w.s, current_user=w.owner)
        w.s.refresh(task)
        assert task.assignee_id is None and task.status == "TODO" and task.position_id == pos.id, \
            "человек ушёл с должности, а её задача осталась на нём"
        assert [u.id for u in tn.responsible(w.s, task)] == [w.ira.id]


def test_position_rules():
    with _world() as w:
        pos = _position(w, holders=[w.valya])
        _create(w, w.owner, title="Открытая", position_id=pos.id)
        for bad in (w.client, w.liza, w.egor):
            try:
                api.update_position(pos.id, StaffPositionUpdate(holder_ids=[str(bad.id)]),
                                    BackgroundTasks(), session=w.s, current_user=w.owner)
                raise AssertionError(f"на должность попал {bad.name}")
            except HTTPException as e:
                assert e.status_code == 400
        try:
            api.delete_position(pos.id, session=w.s, current_user=w.owner)
            raise AssertionError("должность с открытыми задачами удалилась")
        except HTTPException as e:
            assert e.status_code == 409
        try:
            api.create_position(StaffPositionCreate(title="Клинер"), BackgroundTasks(),
                                session=w.s, current_user=w.valya)
            raise AssertionError("обычный администратор создал должность")
        except HTTPException as e:
            assert e.status_code == 403
        # переименование доходит до задач
        api.update_position(pos.id, StaffPositionUpdate(title="Администратор центра"),
                            BackgroundTasks(), session=w.s, current_user=w.owner)
        assert w.s.exec(select(AdminTask)).first().position_name == "Администратор центра"


def test_seed_position_from_open_center_staff():
    from app.models.location import Location
    with _world() as w:
        w.s.add(Location(id="unbox_99", name="UNBOX 99", address="Парнаваз Мепе, 99",
                         staff_ids=[str(w.valya.id), str(w.liza.id)]))
        w.s.add(Location(id="old", name="Unbox Uni", address="Абусеридзе", open_until="2026-09-30",
                         staff_ids=[str(w.ira.id)]))
        w.s.commit()
        made = tn.seed_positions(w.s)
        titles = ["Старший администратор", "Администратор", "Каталог специалистов"]
        assert [p.title for p in made] == titles == [p.title for p in tn.positions(w.s)], \
            "владелец 07.12: Валя — старший администратор, будут помощники, каталог специалистов — отдельно"
        assert made[0].holder_ids == [str(w.valya.id)] and made[1].holder_ids == [str(w.valya.id)], \
            "администраторские должности собираются из действующих администраторов работающего центра"
        assert made[2].holder_ids == [], "на «Каталог специалистов» человека вписывает владелец"
        assert tn.seed_positions(w.s) == [] and len(tn.positions(w.s)) == 3, "должности завелись второй раз"


# ── События ──────────────────────────────────────────────────────────────────

def test_unassigned_and_urgent_go_to_team_chat_never_to_feed():
    with _world() as w:
        _create(w, w.valya, title="Кто-нибудь, купите лампочки")
        post = _to(w, TEAM_CHAT)
        assert len(post) == 1, "задача без исполнителя не попала в рабочий чат"
        text = post[0]["text"]
        assert _first_line(post[0]).startswith("📌 <b>ЗАДАЧА №1</b>") and "кто возьмёт" in text
        assert "<blockquote>" in text and text.rstrip().endswith(tn.TEAM_TAG), \
            "сообщение в рабочем чате потеряло свой вид (цитата, метка #задачи)"
        assert "tk:t:1" in _callbacks(post[0]["markup"])
        w.sent.clear()
        _create(w, w.owner, title="Течёт кран", priority="HIGH", assignee_id=str(w.valya.id))
        assert len(_to(w, w.valya)) == 1
        assert len(_to(w, TEAM_CHAT)) == 1 and "СРОЧНО" in _first_line(_to(w, TEAM_CHAT)[0])
        assert not _to(w, FEED_CHAT), "задачи ушли в ленту бота"


def test_team_chat_falls_back_to_archive_chat_not_feed():
    with _world(team_chat=None) as w:
        _create(w, w.valya, title="Без чата")
        assert not w.sent, "рабочий чат не задан — писать некуда, и уж точно не в ленту"
        settings.TELEGRAM_ARCHIVE_CHAT_IDS = "-100555, -100556"
        _create(w, w.valya, title="В рабочий чат из архива")
        assert [m["chat_id"] for m in w.sent] == ["-100555"]


def test_progress_reaches_author_once_per_event():
    with _world() as w:
        task = _create(w, w.owner, title="Отчёт за ноябрь", assignee_id=str(w.valya.id),
                       participants=[{"id": str(w.ira.id), "name": "Ирина"}])
        assert len(_to(w, w.valya)) == 1 and len(_to(w, w.ira)) == 1 and not _to(w, w.owner)
        w.sent.clear()
        _update(w, w.valya, task, status="IN_PROGRESS")
        assert len(_to(w, w.owner)) == 1 and "в работе — Валентина" in _first_line(_to(w, w.owner)[0])
        assert len(_to(w, w.ira)) == 1 and not _to(w, w.valya)
        w.sent.clear()
        _update(w, w.valya, task, status="DONE")
        w.s.refresh(task)
        assert task.completed_at is not None and task.completed_by_name == "Валентина"
        assert len(_to(w, w.owner)) == 1 and "готово — Валентина" in _first_line(_to(w, w.owner)[0])
        done = _to(w, TEAM_CHAT)
        assert len(done) == 1 and "СДЕЛАНО" in _first_line(done[0]) and "Валентина" in done[0]["text"]
        assert _callbacks(_to(w, w.owner)[0]["markup"]) == ["tk:r:1"]
        w.sent.clear()
        _update(w, w.owner, task, status="TODO")
        w.s.refresh(task)
        assert task.completed_at is None
        assert len(_to(w, w.valya)) == 1 and "возвращена в работу" in _first_line(_to(w, w.valya)[0])


def test_reassign_deadline_urgent_and_one_message_per_person():
    with _world() as w:
        task = _create(w, w.owner, title="Позвонить мастеру", assignee_id=str(w.valya.id))
        w.sent.clear()
        # одно сохранение меняет сразу исполнителя, срок и срочность — Ирине одно сообщение
        _update(w, w.owner, task, assignee_id=str(w.ira.id), priority="HIGH",
                deadline=_end_of(date(2026, 10, 9)))
        assert len(_to(w, w.ira)) == 1 and "назначена вам" in _first_line(_to(w, w.ira)[0])
        assert "срок до пт, 9 октября" in _to(w, w.ira)[0]["text"]
        gone = _to(w, w.valya)
        assert len(gone) == 1 and "больше не на вас" in _first_line(gone[0]) and gone[0]["markup"] is None
        assert len(_to(w, TEAM_CHAT)) == 1, "задача стала срочной — рабочий чат должен узнать"
        w.sent.clear()
        _update(w, w.owner, task, deadline=_end_of(date(2026, 10, 12)))
        assert len(_to(w, w.ira)) == 1 and "срок изменён" in _first_line(_to(w, w.ira)[0])
        w.sent.clear()
        _update(w, w.owner, task, title="Позвонить мастеру по замкам", description="номер в чате")
        assert not w.sent, "правка названия и описания — не повод писать людям"


def test_comment_goes_to_watchers_and_every_message_names_the_task():
    with _world() as w:
        task = _create(w, w.owner, title="Договор с клинингом", assignee_id=str(w.valya.id))
        w.sent.clear()
        bg = BackgroundTasks()
        api.add_comment(task.id, AdminTaskCommentCreate(text="Счёт <отправила> & жду"), bg,
                        session=w.s, current_user=w.valya)
        _run(bg)
        got = _to(w, w.owner)
        assert len(got) == 1 and not _to(w, w.valya)
        assert "Счёт &lt;отправила&gt; &amp; жду" in got[0]["text"], "текст комментария должен экранироваться"
        # Каждое сообщение о задаче начинается с «Задача №N» — на этом держится ответ-комментарий.
        _update(w, w.owner, task, status="DONE")
        for m in w.sent:
            assert task_bot.TASK_REF_RE.search(_first_line(m)), f"нет «Задача №N» в первой строке: {m['text'][:60]}"


def test_bot_never_writes_to_view_only_archived_or_clients():
    with _world() as w:
        pos = _position(w, holders=[w.valya])
        # в базе могли остаться старые участники — «только просмотр», архив, клиент
        pos.holder_ids = [str(u.id) for u in (w.valya, w.liza, w.egor, w.client)]
        w.s.add(pos)
        w.s.commit()
        w.sent.clear()
        _create(w, w.owner, title="Только своим", position_id=pos.id,
                participants=[{"id": str(w.liza.id), "name": "Лиза"}, {"id": str(w.client.id), "name": "Клиент"}])
        assert {m["chat_id"] for m in w.sent} == {"2"}, [m["chat_id"] for m in w.sent]


def test_unreachable_assignee_is_announced_in_team_chat():
    with _world() as w:
        _create(w, w.owner, title="Для новичка", assignee_id=str(w.newbie.id))
        assert len(_to(w, TEAM_CHAT)) == 1 and "Новый админ" in _to(w, TEAM_CHAT)[0]["text"], \
            "у исполнителя нет Telegram — задача должна прозвучать хотя бы в рабочем чате"


def test_switch_off_silences_everything():
    with _world(enabled=False) as w:
        task = _create(w, w.owner, title="Тихая", assignee_id=str(w.valya.id), priority="HIGH")
        _update(w, w.valya, task, status="DONE")
        assert tn.run_scheduled(w.s) == {"enabled": False, "digests": 0, "weekly": 0, "due": 0}
        _press(w, w.valya, "tk:r:1")
        w.s.refresh(task)
        assert not w.sent and task.status == "DONE", "бот выключен, а задачи всё равно двигает или пишет"
        assert task_bot.handle_reply(w.s, {"text": "ответ", "reply_to_message": {"from": BOT, "text": "📌 Задача №1"},
                                          "from": {"id": 2}, "chat": {"id": 2}}) is False


# ── Бот: кнопки ──────────────────────────────────────────────────────────────

def test_buttons_take_done_reopen():
    with _world() as w:
        pos = _position(w, holders=[w.valya, w.ira])
        task = _create(w, w.owner, title="Разобрать склад", position_id=pos.id)
        w.sent.clear()
        _press(w, w.valya, "tk:t:1")
        w.s.refresh(task)
        assert (task.status, task.assignee_id) == ("IN_PROGRESS", str(w.valya.id))
        edits = [p for m, p in w.calls if m == "editMessageText"]
        assert len(edits) == 1 and "в работе — Валентина" in edits[0]["text"]
        assert _callbacks(edits[0]["reply_markup"]) == ["tk:d:1"], "после «взять» остаётся только «Готово»"
        assert len(_to(w, w.owner)) == 1 and not _to(w, w.valya)
        w.sent.clear()
        _press(w, w.valya, "tk:d:1")
        w.s.refresh(task)
        assert task.status == "DONE" and task.completed_by_name == "Валентина"
        assert len(_to(w, w.owner)) == 1 and len(_to(w, TEAM_CHAT)) == 1
        _press(w, w.owner, "tk:r:1")
        w.s.refresh(task)
        assert task.status == "TODO" and task.completed_at is None


def test_button_in_team_chat_updates_card_without_second_post():
    with _world() as w:
        task = _create(w, w.valya, title="Кто возьмёт?")
        w.sent.clear()
        _press(w, w.ira, "tk:d:1", chat_id=int(TEAM_CHAT), chat_type="supergroup")
        w.s.refresh(task)
        assert task.status == "DONE"
        edit = [p for m, p in w.calls if m == "editMessageText"][0]
        assert "ГОТОВО — ИРИНА" in edit["text"] and "<blockquote>" in edit["text"] and tn.TEAM_TAG in edit["text"]
        assert not _to(w, TEAM_CHAT), "карточка в рабочем чате уже обновилась — второе сообщение лишнее"
        assert len(_to(w, w.valya)) == 1


def test_buttons_refuse_strangers_view_only_and_clients():
    with _world() as w:
        task = _create(w, w.owner, title="Не для всех", assignee_id=str(w.valya.id))
        for who in (w.liza, w.client, w.egor):
            w.calls.clear()
            _press(w, who, "tk:d:1", chat_id=int(TEAM_CHAT), chat_type="supergroup")
            w.s.refresh(task)
            assert task.status == "TODO", f"{who.name} закрыл задачу кнопкой"
            assert _alerts(w), "отказ должен быть виден человеку"
        w.calls.clear()
        task_bot.handle_callback(w.s, {"id": "cb", "data": "tk:d:1", "from": {"id": 424242},
                                       "message": {"message_id": 1, "chat": {"id": int(TEAM_CHAT), "type": "supergroup"}}})
        w.s.refresh(task)
        assert task.status == "TODO" and _alerts(w), "неподключённый участник чата закрыл задачу"
        w.calls.clear()
        _press(w, w.valya, "tk:d:999")
        assert _alerts(w), "кнопка под удалённой задачей должна объяснить, что задачи нет"


def test_callback_data_fits_telegram_limit():
    with _world() as w:
        pos = _position(w, holders=[w.valya])
        task = _create(w, w.owner, title="Длина кнопок")
        task.number = 987654
        w.s.add(task)
        w.s.commit()
        datas = _callbacks(tn.markup(task)) + _callbacks(task_bot._assign_markup(w.s, task, w.owner, False))
        assert any(d.startswith("tk:a:987654:p:") for d in datas) and any(":u:" in d for d in datas)
        for d in datas:
            assert len(d.encode()) <= 64, f"кнопка длиннее 64 байт: {d}"
        task.status = "DONE"
        assert all(len(d.encode()) <= 64 for d in _callbacks(tn.markup(task)))
        assert pos.id in "".join(datas)


# ── Бот: команды и ответы ────────────────────────────────────────────────────

def test_parse_task_text():
    mon = date(2026, 10, 5)
    P = task_bot.parse_task_text
    assert P("Купить лампу в кабинет 3 до пятницы", mon) == ("Купить лампу в кабинет 3", "MEDIUM", date(2026, 10, 9))
    assert P("срочно: течёт кран", mon) == ("течёт кран", "HIGH", None)
    assert P("Заказать воду завтра срочно", mon) == ("Заказать воду", "HIGH", date(2026, 10, 6))
    assert P("Оплатить интернет до 15.10", mon) == ("Оплатить интернет", "MEDIUM", date(2026, 10, 15))
    assert P("Продлить домен до 03.01", mon)[2] == date(2027, 1, 3), "прошедшая дата без года — следующий год"
    assert P("Сдать отчёт к понедельнику", mon)[2] == mon, "сегодня понедельник — срок сегодня"
    assert P("!! Проверить сигнализацию", mon) == ("Проверить сигнализацию", "HIGH", None)
    # обычные слова сроком и срочностью не становятся
    assert P("Перенести встречу на завтрак", mon) == ("Перенести встречу на завтрак", "MEDIUM", None)
    assert P("Купить срочно нужные лампы для зала", mon)[1] == "MEDIUM"
    assert P("Повесить полку в кабинет", mon) == ("Повесить полку в кабинет", "MEDIUM", None)
    assert P("завтра", mon) == ("завтра", "MEDIUM", None), "от задачи должно остаться название"
    assert P("Отнести ключи до 45.13", mon)[2] is None


def test_task_command_in_dm_then_assign_to_position():
    with _world() as w:
        pos = _position(w, holders=[w.valya])
        w.sent.clear()
        task_bot.handle_command(w.s, {"message_id": 5, "text": "/task Купить лампу в кабинет 3 срочно до пятницы",
                                      "from": {"id": 1}, "chat": {"id": 1, "type": "private"}}, "/task")
        task = w.s.exec(select(AdminTask)).one()
        assert (task.title, task.priority) == ("Купить лампу в кабинет 3", "HIGH")
        assert tn.deadline_day(task) == date(2026, 10, 9) and task.created_by == str(w.owner.id)
        say = [p for m, p in w.calls if m == "sendMessage"][0]
        assert "кому назначить" in say["text"] and "срочно" in say["text"] and "пт, 9 октября" in say["text"], \
            "бот должен показать, что он понял из текста"
        assert f"tk:a:1:p:{pos.id}" in _callbacks(say["reply_markup"])
        assert not w.sent, "пока не выбрали, кому, — никого не беспокоим"
        _press(w, w.owner, f"tk:a:1:p:{pos.id}")
        w.s.refresh(task)
        assert task.position_id == pos.id and task.assignee_id is None
        assert len(_to(w, w.valya)) == 1 and "новая" in _first_line(_to(w, w.valya)[0])
        assert len(_to(w, TEAM_CHAT)) == 1, "срочная — в рабочий чат"
        assert not _to(w, w.owner)


def test_task_command_in_team_chat_from_quoted_message():
    with _world() as w:
        task_bot.handle_command(w.s, {
            "message_id": 8, "text": "/task@Unbox_Booking_G_Bot",
            "from": {"id": 2}, "chat": {"id": int(TEAM_CHAT), "type": "supergroup"},
            "reply_to_message": {"text": "В третьем кабинете не работает обогреватель\nКлиенты мёрзнут",
                                 "from": {"first_name": "Ирина", "id": 3}},
        }, "/task")
        task = w.s.exec(select(AdminTask)).one()
        assert task.title == "В третьем кабинете не работает обогреватель"
        assert "Клиенты мёрзнут" in task.description and "Ирина" in task.description
        say = [p for m, p in w.calls if m == "sendMessage"][0]
        assert say["chat_id"] == int(TEAM_CHAT) and "<blockquote>" in say["text"] and tn.TEAM_TAG in say["text"]
        # «Беру себе» в чате нажимает другой человек — задача его, автор узнаёт в личке
        _press(w, w.ira, "tk:a:1:m", chat_id=int(TEAM_CHAT), chat_type="supergroup")
        w.s.refresh(task)
        assert task.assignee_id == str(w.ira.id)
        assert not _to(w, TEAM_CHAT), "карточка уже в чате — дубль не нужен"
        assert not _to(w, w.ira), "тот, кто сам взял, сообщение о своей задаче не получает"


def test_task_command_ignores_outsiders():
    with _world() as w:
        for who, chat in ((w.client, {"id": 6, "type": "private"}), (w.liza, {"id": 4, "type": "private"})):
            w.calls.clear()
            task_bot.handle_command(w.s, {"message_id": 1, "text": "/task Сделать", "from": {"id": int(who.telegram_id)},
                                          "chat": chat}, "/task")
            assert [m for m, _ in w.calls] == ["sendMessage"], "в личке — объяснить, почему нельзя"
        w.calls.clear()
        task_bot.handle_command(w.s, {"message_id": 1, "text": "/task Сделать", "from": {"id": 6},
                                      "chat": {"id": int(TEAM_CHAT), "type": "supergroup"}}, "/task")
        assert not w.calls, "в рабочем чате посторонним не отвечаем"
        assert w.s.exec(select(AdminTask)).first() is None
        task_bot.handle_command(w.s, {"message_id": 1, "text": "/task", "from": {"id": 1},
                                      "chat": {"id": 1, "type": "private"}}, "/task")
        assert w.s.exec(select(AdminTask)).first() is None, "пустая команда не должна заводить задачу"


def test_tasks_list_command():
    with _world() as w:
        pos = _position(w, holders=[w.valya])
        _create(w, w.owner, title="На должности", position_id=pos.id)
        _create(w, w.owner, title="Лично Вале", assignee_id=str(w.valya.id), priority="HIGH",
                deadline=_end_of(date(2026, 10, 2)))
        _create(w, w.owner, title="Чужая", assignee_id=str(w.ira.id))
        w.calls.clear()
        task_bot.handle_command(w.s, {"message_id": 1, "text": "/tasks", "from": {"id": 2},
                                      "chat": {"id": 2, "type": "private"}}, "/tasks")
        say = w.calls[0][1]
        assert "Лично Вале" in say["text"] and "На должности" in say["text"] and "Чужая" not in say["text"]
        assert "Просрочено" in say["text"]
        assert _callbacks(say["reply_markup"]) == ["tk:o:2", "tk:o:1"], "сначала просроченная и срочная"
        w.calls.clear()
        task_bot.handle_command(w.s, {"message_id": 1, "text": "/tasks", "from": {"id": 2},
                                      "chat": {"id": int(TEAM_CHAT), "type": "supergroup"}}, "/tasks")
        assert "ОТКРЫТО 3" in w.calls[0][1]["text"] and "Чужая" in w.calls[0][1]["text"]


def test_reply_to_bot_message_becomes_comment():
    with _world() as w:
        task = _create(w, w.owner, title="Договор аренды", assignee_id=str(w.valya.id))
        card = _to(w, w.valya)[0]["text"]
        plain = card.replace("<b>", "").replace("</b>", "")
        w.sent.clear()
        handled = task_bot.handle_reply(w.s, {
            "message_id": 77, "text": "Подписан, скан в папке", "from": {"id": 2},
            "chat": {"id": 2, "type": "private"}, "reply_to_message": {"from": BOT, "text": plain},
        })
        assert handled is True
        comment = w.s.exec(select(AdminTaskComment)).one()
        assert (comment.task_id, comment.text, comment.author_name) == (task.id, "Подписан, скан в папке", "Валентина")
        assert [m for m, _ in w.calls] == ["setMessageReaction"], "подтверждение — отметкой, без лишнего сообщения"
        got = _to(w, w.owner)
        assert len(got) == 1 and "Валентина пишет" in _first_line(got[0]) and "Подписан, скан в папке" in got[0]["text"]
        # ответ на сообщение о комментарии — тоже комментарий
        reply_plain = got[0]["text"].replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", "")
        assert task_bot.handle_reply(w.s, {
            "message_id": 78, "text": "Спасибо", "from": {"id": 1}, "chat": {"id": 1, "type": "private"},
            "reply_to_message": {"from": BOT, "text": reply_plain},
        }) is True
        assert len(w.s.exec(select(AdminTaskComment)).all()) == 2


def test_reply_guards():
    with _world(reaction_ok=False) as w:
        _create(w, w.owner, title="Задача", assignee_id=str(w.valya.id))
        ours = {"from": BOT, "text": "📌 Задача №1 · новая"}
        base = {"message_id": 1, "from": {"id": 2}, "chat": {"id": 2, "type": "private"}}

        def reply(**over):
            return task_bot.handle_reply(w.s, {**base, "text": "текст", "reply_to_message": ours, **over})

        assert reply(reply_to_message={"from": {"is_bot": False, "id": 3}, "text": ours["text"]}) is False, \
            "ответ на сообщение человека с «Задача №1» комментарием не становится"
        assert reply(reply_to_message={"from": {"is_bot": True, "username": "OtherBot"}, "text": ours["text"]}) is False
        assert reply(reply_to_message={"from": BOT, "text": "☀️ Ваши задачи · пн\n• №1 Задача"}) is False, \
            "ответ на утреннюю сводку не должен угадывать задачу"
        assert reply(reply_to_message={"from": BOT, "text": "📌 Задача №555 · новая"}) is False
        assert reply(text="/tasks") is False, "команда в ответе — это команда, а не комментарий"
        assert reply(reply_to_message=None) is False
        assert reply(**{"from": {"id": 6}, "chat": {"id": int(TEAM_CHAT), "type": "supergroup"}}) is False, \
            "посторонний в чате не оставляет комментариев (и бот ему не отвечает)"
        assert not w.s.exec(select(AdminTaskComment)).all()
        # отметка не поставилась (чат без реакций) — подтверждаем словами
        w.calls.clear()
        assert reply() is True
        assert [m for m, _ in w.calls] == ["setMessageReaction", "sendMessage"]


# ── Ревизия безопасности 07.12 ───────────────────────────────────────────────

def test_foreign_group_is_deaf():
    """Бот состоит и в других группах. Команда, кнопка и ответ там не работают:
    иначе список задач команды увидели бы посторонние."""
    with _world() as w:
        _create(w, w.owner, title="Договор аренды", assignee_id=str(w.valya.id))
        w.calls.clear()
        group = {"id": OTHER_GROUP, "type": "supergroup"}
        for text, word in (("/tasks", "/tasks"), ("/task Купить лампу", "/task")):
            task_bot.handle_command(w.s, {"message_id": 1, "text": text, "from": {"id": 1}, "chat": group}, word)
        assert not w.calls, "в чужой группе бот на /task и /tasks молчит"
        assert len(w.s.exec(select(AdminTask)).all()) == 1
        assert task_bot.handle_reply(w.s, {
            "message_id": 2, "text": "комментарий", "from": {"id": 1}, "chat": group,
            "reply_to_message": {"from": BOT, "text": "📌 Задача №1 · новая"},
        }) is False
        assert not w.s.exec(select(AdminTaskComment)).all()
        _press(w, w.owner, "tk:d:1", chat_id=OTHER_GROUP, chat_type="supergroup")
        assert w.s.exec(select(AdminTask)).one().status == "TODO", "кнопка в чужой группе не должна менять задачу"
        assert _alerts(w) and not [m for m, _ in w.calls if m in ("sendMessage", "editMessageText")]


def test_no_team_chat_means_groups_are_closed_but_dm_works():
    with _world(team_chat=None) as w:
        task_bot.handle_command(w.s, {"message_id": 1, "text": "/task Сделать", "from": {"id": 1},
                                      "chat": {"id": int(TEAM_CHAT), "type": "supergroup"}}, "/task")
        assert not w.calls and w.s.exec(select(AdminTask)).first() is None
        task_bot.handle_command(w.s, {"message_id": 1, "text": "/task Сделать", "from": {"id": 1},
                                      "chat": {"id": 1, "type": "private"}}, "/task")
        assert w.s.exec(select(AdminTask)).one().title == "Сделать"


def test_command_for_another_bot_is_ignored():
    with _world() as w:
        chat = {"id": int(TEAM_CHAT), "type": "supergroup"}
        task_bot.handle_command(w.s, {"message_id": 1, "text": "/task@SomeOtherBot Сделать", "from": {"id": 1},
                                      "chat": chat}, "/task")
        assert not w.calls and w.s.exec(select(AdminTask)).first() is None
        task_bot.handle_command(w.s, {"message_id": 2, "text": "/task@unbox_booking_g_bot Сделать",
                                      "from": {"id": 1}, "chat": chat}, "/task")
        assert w.s.exec(select(AdminTask)).one().title == "Сделать", "имя бота сравнивается без учёта регистра"


def test_edited_message_is_not_a_new_command_or_comment():
    """Человек поправил опечатку в «/task …» или в ответе-комментарии — Telegram
    присылает это как edited_message. Второй задачи и второго комментария нет."""
    from app.api.v1 import telegram as tg_api
    from app.services import tg_archive
    with _world() as w:
        settings.TELEGRAM_WEBHOOK_SECRET = "s"
        real_archive = tg_archive.maybe_archive
        tg_archive.maybe_archive = lambda update: False     # архив чата пишет на диск — в проверке не нужен
        try:
            def hook(kind, msg):
                return tg_api.telegram_webhook({kind: msg}, session=w.s, x_telegram_bot_api_secret_token="s")

            cmd = {"message_id": 5, "text": "/task Купить лампу", "from": {"id": 1},
                   "chat": {"id": 1, "type": "private"}}
            hook("message", cmd)
            assert len(w.s.exec(select(AdminTask)).all()) == 1, "команда /task через webhook не завела задачу"
            w.calls.clear()
            hook("edited_message", {**cmd, "text": "/task Купить лампу в кабинет 3"})
            assert len(w.s.exec(select(AdminTask)).all()) == 1 and not w.calls, "правка команды завела вторую задачу"

            answer = {"message_id": 6, "text": "Купил", "from": {"id": 2},
                      "chat": {"id": int(TEAM_CHAT), "type": "supergroup"},
                      "reply_to_message": {"from": BOT, "text": "📌 ЗАДАЧА №1 · НОВАЯ — КТО ВОЗЬМЁТ?"}}
            hook("message", answer)
            assert len(w.s.exec(select(AdminTaskComment)).all()) == 1
            hook("edited_message", {**answer, "text": "Купил, чек в папке"})
            assert len(w.s.exec(select(AdminTaskComment)).all()) == 1, "правка ответа стала вторым комментарием"
        finally:
            tg_archive.maybe_archive = real_archive


def test_reply_is_checked_by_bot_id_not_by_name():
    with _world() as w:
        _create(w, w.owner, title="Задача", assignee_id=str(w.valya.id))
        base = {"message_id": 1, "text": "текст", "from": {"id": 2}, "chat": {"id": 2, "type": "private"}}
        card = "📌 Задача №1 · новая"
        fake = {"is_bot": True, "username": BOT["username"], "id": 777}
        assert task_bot.handle_reply(w.s, {**base, "reply_to_message": {"from": fake, "text": card}}) is False, \
            "другой бот с таким же именем — не наш: сверяем по id"
        nameless = {"is_bot": True, "id": None}
        assert task_bot.handle_reply(w.s, {**base, "reply_to_message": {"from": nameless, "text": card}}) is False
        assert task_bot.handle_reply(w.s, {**base, "reply_to_message": {"from": BOT, "text": card}}) is True


def test_stale_assign_buttons_do_not_override():
    with _world() as w:
        task_bot.handle_command(w.s, {"message_id": 5, "text": "/task Заказать воду", "from": {"id": 1},
                                      "chat": {"id": 1, "type": "private"}}, "/task")
        task = w.s.exec(select(AdminTask)).one()
        _update(w, w.owner, task, assignee_id=str(w.ira.id))     # тем временем назначили на сайте
        w.sent.clear()
        w.calls.clear()
        _press(w, w.owner, f"tk:a:1:u:{w.valya.id}")              # старая кнопка под сообщением
        w.s.refresh(task)
        assert task.assignee_id == str(w.ira.id), "устаревшая кнопка перебила исполнителя"
        assert any("Уже назначена" in a for a in _alerts(w)) and not w.sent
        # «пока никому» дважды подряд — в рабочий чат уходит одно сообщение
        task_bot.handle_command(w.s, {"message_id": 6, "text": "/task Починить кран", "from": {"id": 1},
                                      "chat": {"id": 1, "type": "private"}}, "/task")
        _press(w, w.owner, "tk:a:2:n")
        _press(w, w.owner, "tk:a:2:n")
        assert len(_to(w, TEAM_CHAT)) == 1, "повторное нажатие «пока никому» продублировало сообщение в чате"


def test_numbers_are_never_reused():
    with _world() as w:
        a = _create(w, w.owner, title="Первая")
        b = _create(w, w.owner, title="Вторая")
        assert (a.number, b.number) == (1, 2)
        api.delete_task(b.id, session=w.s, current_user=w.owner)
        c = _create(w, w.owner, title="Третья")
        assert c.number == 3, "номер удалённой задачи выдан заново — старая кнопка в Telegram попала бы по новой"
        _press(w, w.owner, "tk:d:2")
        assert c.status == "TODO" and any("уже нет" in x for x in _alerts(w))


def test_bad_fields_are_refused():
    with _world() as w:
        def refused(fn):
            try:
                fn()
            except HTTPException as e:
                return e.status_code == 400
            return False

        assert refused(lambda: _create(w, w.owner, title="x", status="WHATEVER"))
        assert refused(lambda: _create(w, w.owner, title="x", priority="ULTRA"))
        for outsider in (w.client, w.liza, w.egor):
            assert refused(lambda: _create(w, w.owner, title="x", assignee_id=str(outsider.id))), \
                "исполнителем можно назначить только действующего сотрудника"
        assert refused(lambda: _create(w, w.owner, title="x", position_id="нет-такой"))
        assert w.s.exec(select(AdminTask)).first() is None
        # старая задача на человеке, который уже не в команде: править её можно
        task = _create(w, w.owner, title="Старая", assignee_id=str(w.valya.id))
        w.valya.view_only_from = "2026-09-01"
        w.s.add(w.valya)
        w.s.commit()
        assert _update(w, w.owner, task, title="Старая, поправили", assignee_id=str(w.valya.id)).title \
            == "Старая, поправили"
        assert refused(lambda: _update(w, w.owner, task, status="ARCHIVE"))


def test_nick_instead_of_telegram_id_is_not_connected():
    with _world() as w:
        w.valya.telegram_id = "@valya"        # ник, вписанный от руки: боту по нему не написать
        w.s.add(w.valya)
        w.s.commit()
        _create(w, w.owner, title="Позвонить мастеру", assignee_id=str(w.valya.id))
        assert not _to(w, "@valya"), "бот попытался написать по нику"
        assert len(_to(w, TEAM_CHAT)) == 1, "ответственному не написать — задача должна появиться в рабочем чате"
        with H.frozen_time(at=_utc(10)):
            assert tn.run_scheduled(w.s)["digests"] == 0


def test_bot_token_never_gets_into_logs():
    import logging
    import requests
    seen: list = []

    class Catch(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    saved_token, saved_post = settings.TELEGRAM_BOT_TOKEN, requests.post
    handler = Catch()
    task_bot.logger.addHandler(handler)
    settings.TELEGRAM_BOT_TOKEN = BOT_TOKEN

    def boom(url, **kw):
        raise requests.ConnectionError(f"не удалось открыть {url}")

    requests.post = boom
    try:
        assert task_bot._tg("sendMessage", {"chat_id": 1, "text": "x"}) is None
    finally:
        requests.post = saved_post
        settings.TELEGRAM_BOT_TOKEN = saved_token
        task_bot.logger.removeHandler(handler)
    assert seen and not any("424242" in m or "api.telegram.org" in m for m in seen), \
        "в журнал попал адрес с токеном бота"


# ── Повтор ───────────────────────────────────────────────────────────────────

def test_recurring_task_spawns_next_from_site_and_bot_exactly_once():
    with _world() as w:
        pos = _position(w, holders=[w.valya])
        task = _create(w, w.owner, title="Закрыть смену", position_id=pos.id, labels=["regular:daily", "finance"],
                       deadline=_end_of(date(2026, 10, 5)), checklist=[{"id": "a", "text": "Касса", "done": True}])
        _update(w, w.valya, task, status="IN_PROGRESS")
        _update(w, w.valya, task, status="DONE")          # с компьютера: раньше повтор тут обрывался
        rows = w.s.exec(select(AdminTask).order_by(AdminTask.number)).all()
        assert len(rows) == 2, "закрыли повторяющуюся задачу — следующая не появилась"
        nxt = rows[1]
        assert (nxt.status, nxt.number, nxt.position_id, nxt.assignee_id) == ("TODO", 2, pos.id, None), \
            "следующая возвращается всей должности"
        assert tn.deadline_day(nxt) == date(2026, 10, 6) and nxt.labels == ["regular:daily", "finance"]
        assert nxt.checklist == [{"id": "a", "text": "Касса", "done": False}], "чек-лист должен начаться заново"
        # старая версия сайта в телефоне сама шлёт «создать следующую» — второй не будет
        again = _create(w, w.valya, title="Закрыть смену", labels=["regular:daily"], position_id=pos.id)
        assert again.id == nxt.id and len(w.s.exec(select(AdminTask)).all()) == 2
        # вернули и снова закрыли первую — третьей не появляется
        _update(w, w.owner, task, status="TODO")
        _update(w, w.owner, task, status="DONE")
        assert len(w.s.exec(select(AdminTask)).all()) == 2
        # из бота
        _press(w, w.valya, "tk:d:2")
        rows = w.s.exec(select(AdminTask).order_by(AdminTask.number)).all()
        assert len(rows) == 3 and tn.deadline_day(rows[2]) == date(2026, 10, 7)
        assert any("Следующая — до ср, 7 октября" in (p.get("text") or "") for m, p in w.calls if m == "answerCallbackQuery")


def test_same_named_recurring_tasks_of_different_owners_stay_separate():
    with _world() as w:
        pos = _position(w, holders=[w.valya])
        a = _create(w, w.owner, title="Уборка", position_id=pos.id, labels=["regular:weekly"])
        b = _create(w, w.owner, title="Уборка", assignee_id=str(w.ira.id), labels=["regular:weekly"])
        assert a.id != b.id, "одноимённая повторяющаяся задача другого ответственного молча слилась с первой"
        _update(w, w.valya, a, status="DONE")
        rows = w.s.exec(select(AdminTask).where(AdminTask.status != "DONE")).all()
        assert sorted((t.position_id or "", t.assignee_id or "") for t in rows) == \
            sorted([(pos.id, ""), ("", str(w.ira.id))]), \
            "закрыли «Уборку» должности — следующая не появилась из-за одноимённой задачи Ирины"


def test_next_deadline_rolls_forward_and_handles_month_end():
    now = datetime(2026, 10, 5, 6, 0)
    assert tn.next_deadline(datetime(2026, 9, 1, 19, 59, 59), "weekly", now) == datetime(2026, 10, 6, 19, 59, 59), \
        "закрыли с опозданием — срок следующей должен быть в будущем"
    assert tn.next_deadline(datetime(2027, 1, 31, 19, 59, 59), "monthly", now) == datetime(2027, 2, 28, 19, 59, 59)
    assert tn.next_deadline(datetime(2026, 12, 15, 19, 59, 59), "monthly", now) == datetime(2027, 1, 15, 19, 59, 59)
    assert tn.next_deadline(None, "daily", now) == datetime(2026, 10, 6, 19, 59, 59), "без срока — конец завтрашнего дня"
    assert tn.next_deadline(datetime(2026, 10, 9, 19, 59, 59), "biweekly", now) == datetime(2026, 10, 23, 19, 59, 59)


# ── По расписанию ────────────────────────────────────────────────────────────

def test_morning_digest_once_a_day_only_with_tasks_only_in_the_morning():
    with _world() as w:
        pos = _position(w, holders=[w.valya])
        _create(w, w.owner, title="Просроченная", assignee_id=str(w.valya.id), deadline=_end_of(date(2026, 10, 2)))
        _create(w, w.owner, title="На сегодня", position_id=pos.id, deadline=_end_of(date(2026, 10, 5)), priority="HIGH")
        _create(w, w.owner, title="Завтрашняя", assignee_id=str(w.valya.id), deadline=_end_of(date(2026, 10, 6)))
        _create(w, w.owner, title="Без срока", assignee_id=str(w.valya.id))
        _create(w, w.owner, title="Готовая", assignee_id=str(w.valya.id), status="DONE")
        w.sent.clear()
        res = tn.run_scheduled(w.s)
        assert res["digests"] == 1, res
        text = _to(w, w.valya)[0]["text"]
        order = [text.index(x) for x in ("Просрочено", "Сегодня", "Завтра", "Дальше и без срока")]
        assert order == sorted(order) and "Готовая" not in text and "Всего открыто: 4" in text
        assert "🔥" in text and "срок был пт, 2 октября" in text
        assert not _to(w, w.owner) and not _to(w, w.ira), "сводка ушла человеку без задач"
        w.sent.clear()
        assert tn.run_scheduled(w.s)["digests"] == 0 and not _to(w, w.valya), "сводка ушла второй раз за день"
    for hh in (8, 12, 23):
        with _world() as w:
            _create(w, w.owner, title="Задача", assignee_id=str(w.valya.id))
            w.sent.clear()
            with H.frozen_time(at=_utc(hh, 30)):
                assert tn.run_scheduled(w.s)["digests"] == 0 and not w.sent, f"сводка ушла в {hh}:30"


def test_digest_comes_again_next_morning():
    with _world() as w:
        _create(w, w.owner, title="Задача", assignee_id=str(w.valya.id))
        tn.run_scheduled(w.s)
        w.sent.clear()
        with H.frozen_time(at=_utc(9, 0, day=6)):
            assert tn.run_scheduled(w.s)["digests"] == 1 and len(_to(w, w.valya)) == 1


def test_weekly_summary_monday_once_in_team_chat():
    with _world() as w:
        t1 = _create(w, w.owner, title="Сделанная", assignee_id=str(w.valya.id))
        _update(w, w.valya, t1, status="DONE")
        _create(w, w.owner, title="Просроченная", assignee_id=str(w.ira.id), deadline=_end_of(date(2026, 10, 1)))
        _create(w, w.owner, title="Ничья срочная", priority="HIGH")
        w.sent.clear()
        assert tn.run_scheduled(w.s)["weekly"] == 1
        post = _to(w, TEAM_CHAT)
        assert len(post) == 1 and not _to(w, FEED_CHAT)
        text = post[0]["text"]
        assert "ИТОГИ НЕДЕЛИ" in text and "<blockquote>" in text and text.rstrip().endswith(tn.TEAM_TAG)
        assert "Сделано за неделю: 1" in text and "Открыто: 2" in text and "Просрочено: 1" in text
        assert "без исполнителя — 1" in text and "Ирина — 1" in text
        w.sent.clear()
        assert tn.run_scheduled(w.s)["weekly"] == 0 and not _to(w, TEAM_CHAT), "итоги недели ушли дважды"
        with H.frozen_time(at=_utc(10, 0, day=6)):      # вторник
            w.s.exec(select(AdminTaskNotifyLog)).all()
            assert tn.run_scheduled(w.s)["weekly"] == 0
    with _world() as w:
        assert tn.run_scheduled(w.s) == {"enabled": True, "digests": 0, "weekly": 0, "due": 0}, \
            "задач нет — писать не о чем"
        assert not w.sent


# Напоминания о сроке (владелец 07.12: «пусть бот ещё напоминает о приближающемся дедлайне»)

def test_deadline_reminder_evening_before_and_on_the_day():
    with _world() as w:
        t = _create(w, w.owner, title="Отчёт", assignee_id=str(w.valya.id), deadline=_end_of(date(2026, 10, 6)))
        _create(w, w.owner, title="Далёкая", assignee_id=str(w.valya.id), deadline=_end_of(date(2026, 10, 9)))
        _create(w, w.owner, title="Без срока", assignee_id=str(w.valya.id))
        _create(w, w.owner, title="Готовая", assignee_id=str(w.valya.id), status="DONE",
                deadline=_end_of(date(2026, 10, 6)))
        _create(w, w.owner, title="Каждый день", assignee_id=str(w.valya.id), labels=["regular:daily"],
                deadline=_end_of(date(2026, 10, 6)))
        w.sent.clear()
        for hh, mm in ((14, 50), (17, 50), (21, 0)):
            with H.frozen_time(at=_utc(hh, mm)):
                assert tn.run_scheduled(w.s)["due"] == 0 and not w.sent, f"напоминание ушло в {hh}:{mm:02d}"
        with H.frozen_time(at=_utc(18, 10)):
            assert tn.run_scheduled(w.s)["due"] == 1
            got = _to(w, w.valya)
            assert len(w.sent) == 1 and len(got) == 1, "накануне — одно сообщение и только ответственному"
            assert f"Задача №{t.number}" in _first_line(got[0]) and "напоминание: срок завтра" in _first_line(got[0])
            assert "Отчёт" in got[0]["text"] and "Каждый день" not in got[0]["text"]
            assert f"tk:d:{t.number}" in _callbacks(got[0]["markup"]), "под напоминанием нужны кнопки"
            w.sent.clear()
        with H.frozen_time(at=_utc(18, 20)):
            assert tn.run_scheduled(w.s)["due"] == 0 and not w.sent, "напоминание накануне ушло дважды"
        with H.frozen_time(at=_utc(15, 10, day=6)):
            assert tn.run_scheduled(w.s)["due"] == 1
            got = _to(w, w.valya)
            assert len(w.sent) == 1 and "срок сегодня, задача ещё открыта" in _first_line(got[0])
            w.sent.clear()
            assert tn.run_scheduled(w.s)["due"] == 0 and not w.sent, "напоминание в день срока ушло дважды"
    with _world() as w:
        t = _create(w, w.owner, title="Отчёт", assignee_id=str(w.valya.id), deadline=_end_of(date(2026, 10, 5)))
        _update(w, w.valya, t, status="DONE")
        w.sent.clear()
        with H.frozen_time(at=_utc(15, 10)):
            assert tn.run_scheduled(w.s)["due"] == 0 and not w.sent, "о закрытой задаче напоминать незачем"


def test_deadline_reminder_is_one_list_per_person_not_a_pile():
    with _world() as w:
        pos = _position(w, holders=[w.valya, w.ira])
        _create(w, w.owner, title="Личная", assignee_id=str(w.valya.id), deadline=_end_of(date(2026, 10, 6)))
        _create(w, w.owner, title="Срочная должности", position_id=pos.id, priority="HIGH",
                deadline=_end_of(date(2026, 10, 6)))
        w.sent.clear()
        with H.frozen_time(at=_utc(18, 0)):
            assert tn.run_scheduled(w.s)["due"] == 2
        mine, hers = _to(w, w.valya), _to(w, w.ira)
        assert len(mine) == 1 and len(hers) == 1 and not _to(w, w.owner) and not _to(w, TEAM_CHAT)
        text = mine[0]["text"]
        assert "Срок завтра" in _first_line(mine[0]) and "задач: 2" in _first_line(mine[0])
        assert text.index("Срочная должности") < text.index("Личная"), "срочные — первыми"
        assert mine[0]["markup"] is None and "/tasks" in text
        assert task_bot.TASK_REF_RE.search(_first_line(mine[0])) is None, \
            "ответ на список не должен стать комментарием к случайной задаче"
        assert "Задача №" in _first_line(hers[0]) and "Личная" not in hers[0]["text"], \
            "у второго человека на должности задача одна — ему карточка, чужая личная задача не видна"


def test_deadline_reminder_without_reachable_owner_goes_to_team_chat():
    with _world() as w:
        t = _create(w, w.owner, title="Ничья", deadline=_end_of(date(2026, 10, 6)))
        w.sent.clear()
        with H.frozen_time(at=_utc(18, 0)):
            assert tn.run_scheduled(w.s)["due"] == 1
        post = _to(w, TEAM_CHAT)
        assert len(w.sent) == 1 and len(post) == 1 and not _to(w, FEED_CHAT)
        assert f"ЗАДАЧА №{t.number}" in _first_line(post[0]) and "СРОК ЗАВТРА — кто возьмёт?" in _first_line(post[0])
        assert "<blockquote>" in post[0]["text"] and post[0]["text"].rstrip().endswith(tn.TEAM_TAG)
        assert f"tk:t:{t.number}" in _callbacks(post[0]["markup"])
    with _world() as w:
        _create(w, w.owner, title="Ничья", deadline=_end_of(date(2026, 10, 5)))
        _create(w, w.owner, title="Без телеграма", assignee_id=str(w.newbie.id), deadline=_end_of(date(2026, 10, 5)))
        w.sent.clear()
        with H.frozen_time(at=_utc(15, 0)):
            assert tn.run_scheduled(w.s)["due"] == 1
            post = _to(w, TEAM_CHAT)
            assert len(w.sent) == 1 and len(post) == 1
            text = post[0]["text"]
            assert "ЗАДАЧИ · СРОК СЕГОДНЯ, ЕЩЁ ОТКРЫТЫ" in _first_line(post[0]) and text.rstrip().endswith(tn.TEAM_TAG)
            assert "исполнителя нет" in text and "Новый админ" in text
            w.sent.clear()
            assert tn.run_scheduled(w.s)["due"] == 0 and not w.sent
    with _world(team_chat=None) as w:
        _create(w, w.owner, title="Ничья", deadline=_end_of(date(2026, 10, 6)))
        w.sent.clear()
        with H.frozen_time(at=_utc(18, 0)):
            assert tn.run_scheduled(w.s)["due"] == 0 and not w.sent, "нет рабочего чата — в ленту бота не пишем"


def test_task_created_inside_reminder_window_is_not_nagged_at_once():
    with _world() as w:
        with H.frozen_time(at=_utc(15, 0)):
            assert tn.run_scheduled(w.s)["due"] == 0
        with H.frozen_time(at=_utc(15, 30)):
            _create(w, w.owner, title="Только что завели", assignee_id=str(w.valya.id),
                    deadline=_end_of(date(2026, 10, 5)))
            w.sent.clear()
        with H.frozen_time(at=_utc(15, 40)):
            assert tn.run_scheduled(w.s)["due"] == 0 and not w.sent, \
                "задача заведена минуту назад — «срок сегодня» человек уже видел в сообщении о ней"


def test_deadline_reminders_wait_while_bot_is_off():
    with _world(enabled=False) as w:
        _create(w, w.owner, title="Отчёт", assignee_id=str(w.valya.id), deadline=_end_of(date(2026, 10, 6)))
        with H.frozen_time(at=_utc(18, 0)):
            assert tn.run_scheduled(w.s) == {"enabled": False, "digests": 0, "weekly": 0, "due": 0} and not w.sent
            assert not w.s.exec(select(AdminTaskNotifyLog)).all(), "выключенный бот не должен «тратить» отметки"
            settings.TASKS_BOT_ENABLED = True
            assert tn.run_scheduled(w.s)["due"] == 1 and len(_to(w, w.valya)) == 1, \
                "включили бота в тот же вечер — напоминание должно прийти"


def test_morning_run_sends_no_deadline_reminders():
    with _world() as w:
        _create(w, w.owner, title="На сегодня", assignee_id=str(w.valya.id), deadline=_end_of(date(2026, 10, 5)))
        _create(w, w.owner, title="На завтра", assignee_id=str(w.valya.id), deadline=_end_of(date(2026, 10, 6)))
        w.sent.clear()
        res = tn.run_scheduled(w.s)       # 10:00 — время утренней сводки
        assert res["digests"] == 1 and res["due"] == 0 and len(_to(w, w.valya)) == 1


def test_schedule_step_is_wired_and_cannot_break_reminders():
    src = _src("backend", "app", "api", "v1", "telegram.py")
    body = src[src.index("def send_reminders_endpoint"):src.index('@router.post("/daily-summary")')]
    step = body[body.index("task_notify.run_scheduled(session)") - 400:]
    assert "try:" in step and "except Exception" in step and "session.rollback()" in step, \
        "сводка задач должна быть в своём try: её сбой не роняет напоминания о бронях"
    assert '"team_tasks": team_tasks' in body


# ── Подключение ──────────────────────────────────────────────────────────────

def test_bot_hooks_are_wired_in_webhook():
    src = _src("backend", "app", "api", "v1", "telegram.py")
    cb = src[src.index("def _handle_callback"):src.index("# ── Step 1 already in _handle_book_start")]
    assert 'data.startswith("tk:")' in cb and "task_bot.handle_callback(session, callback)" in cb
    assert cb.index('data.startswith("tk:")') < cb.index("# Require bound user for all booking callbacks"), \
        "кнопки задач должны разбираться до проверки «личный чат привязан» — они живут и в рабочем чате"
    hook = src[src.index("def telegram_webhook"):src.index("def _handle_start")]
    reply_at = hook.index("task_bot.handle_reply(session, message)")
    cmd_at = hook.index("task_bot.handle_command(session, message, first_word)")
    silent_at = hook.index("if in_group and not first_word:")
    bound_at = hook.index("# ── Other commands — require a bound user")
    assert reply_at < silent_at, "ответ-комментарий должен сработать до правила «в группах на текст молчим»"
    assert cmd_at < bound_at, "/task в рабочем чате: человека берём из message.from, а не из chat_id группы"
    for cmd in task_bot.COMMANDS:
        assert f'"{cmd}"' in hook, f"команда {cmd} не подключена в webhook"


def test_numbers_backfill_and_columns_migration():
    with _world() as w:
        for i in range(3):
            w.s.add(AdminTask(title=f"Старая {i}", created_at=datetime(2026, 9, 1 + i)))
        w.s.commit()
        assert tn.backfill_numbers(w.s) == 3
        rows = w.s.exec(select(AdminTask).order_by(AdminTask.created_at)).all()
        assert [t.number for t in rows] == [1, 2, 3]
        assert tn.backfill_numbers(w.s) == 0
        assert _create(w, w.owner, title="Новая").number == 4
    init = _src("backend", "app", "db", "init_data.py")
    for col in ("position_id", "position_name", "number", "completed_at", "completed_by_name"):
        assert f'("{col}",' in init, f"колонка admin_tasks.{col} не добавляется при старте сервера"
    assert "prepare_team_tasks()" in init[init.index("def init_data():"):]


def test_view_only_admin_cannot_read_positions():
    from app.services.staff_scope import view_only_may_read
    for path in ("/admin/tasks", "/admin/tasks/positions"):
        assert not view_only_may_read(path), f"{path} открыт администратору «только просмотр»"


def test_screens_know_positions_and_do_not_spawn_recurring_themselves():
    desktop = _src("src", "pages", "admin", "TasksBoard.tsx")
    mobile = _src("src", "pages", "mobile", "admin", "MobileAdminTasks.tsx")
    today = _src("src", "pages", "mobile", "MobileToday.tsx")
    api_ts = _src("src", "api", "adminTasks.ts")
    assert "positionId" in api_ts and "listPositions" in api_ts
    assert "positionId" in desktop and "positionId" in mobile, "экраны не показывают должность"
    for name, body in (("телефон", mobile), ("«Сегодня»", today)):
        assert "nextDeadline(" not in body, \
            f"{name} сам заводит следующую повторяющуюся задачу — теперь это делает сервер, будет две"
    assert "searchParams.get('task')" in desktop and "searchParams.get('task')" in mobile, \
        "кнопка «Открыть на сайте» ведёт на ?task=<id> — экран должен открыть эту задачу"


def test_screens_survive_twin_answer_and_failed_load():
    """Ревизия экранов 07.12."""
    desktop = _src("src", "pages", "admin", "TasksBoard.tsx")
    mobile = _src("src", "pages", "mobile", "admin", "MobileAdminTasks.tsx")
    store = _src("src", "store", "adminTaskStore.ts")
    # сервер вернул уже открытую повторяющуюся задачу — вторую карточку с тем же id не рисуем
    assert "const existed = get().tasks.some((t) => t.id === task.id);" in store
    assert "const existed = tasks.some(x => x.id === t.id);" in mobile
    assert "вторую не заводили" in desktop and "вторую не заводили" in mobile
    # список не загрузился — не говорим «задачи уже нет» и ссылку из бота не теряем
    assert "if (!id || !loadedOnce || loading || error) return;" in desktop
    assert "if (!id || loading || failed) return;" in mobile
    # срок поменяли и закрыли окно — должен быть вопрос «закрыть без сохранения?»
    assert "startDate !== day(task.startDate) || deadline !== day(task.deadline)" in desktop
    # задачи без исполнителя и должности видны на телефоне отдельной вкладкой
    assert "['free', 'Свободные', freeCount]" in mobile
    # вторая копия формулы «следующий срок» на экране не нужна — считает сервер
    assert "nextDeadline" not in _src("src", "pages", "mobile", "admin", "taskRecurrence.ts")


if __name__ == "__main__":
    failures = 0
    total = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            total += 1
            try:
                fn()
                print(f"  ✓ {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                import traceback
                print(f"  ✗ {name}: {type(exc).__name__}: {str(exc)[:600]}")
                traceback.print_exc(limit=4)
    print(f"проверок: {total}")
    print("СТОРОЖ team-tasks-bot: OK" if not failures
          else f"СТОРОЖ team-tasks-bot: УПАЛ ({failures}) — деплой НЕ выкатывать")
    sys.exit(1 if failures else 0)


def test_task_screens_load_people_themselves():
    """07.12: по ссылке из бота («Открыть на сайте») человек попадает на «Задачи»
    сразу. Экран на компьютере не загружал сотрудников сам: исполнителя выбрать
    было не из кого, а в «Должностях» вместо имён стояло «Сотрудник»."""
    board = _src("src", "pages", "admin", "TasksBoard.tsx")
    assert "if (users.length === 0) fetchUsers().catch(() => {});" in board, \
        "экран задач на компьютере должен сам подгружать сотрудников"
    assert "{!person ? allUsers.length > 0 && (" in board, \
        "«не в команде задач» нельзя показывать, пока список сотрудников ещё грузится"
    mobile = _src("src", "pages", "mobile", "admin", "MobileAdminTasks.tsx")
    assert "if (!users || users.length === 0) fetchUsers().catch(() => {});" in mobile
