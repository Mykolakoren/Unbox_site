"""AdminTask — задачи команды (Kanban-доска) и должности.

07.12.2026 (владелец): ответственным у задачи может быть не только человек, но
и ДОЛЖНОСТЬ (StaffPosition): пришёл новый администратор — его добавили к
должности, и задачи должности вместе с сообщениями бота сразу его. Сообщения
бота — services/task_notify.py, кнопки и команды — services/task_bot.py.
"""
from typing import Optional, List
from uuid import uuid4
from datetime import datetime
from sqlmodel import SQLModel, Field, JSON
from sqlalchemy import Column


class AdminTaskBase(SQLModel):
    title: str
    description: str = Field(default="")
    status: str = Field(default="TODO", index=True)  # TODO, IN_PROGRESS, DONE
    priority: str = Field(default="MEDIUM")  # LOW, MEDIUM, HIGH
    assignee_id: Optional[str] = Field(default=None, index=True)
    assignee_name: Optional[str] = Field(default=None)
    # Должность-ответственный (StaffPosition.id). Задача «на должности» видна всем,
    # кто её сейчас занимает; assignee_id при этом — кто именно взял в работу.
    position_id: Optional[str] = Field(default=None, index=True)
    position_name: Optional[str] = Field(default=None)
    participants: List[dict] = Field(default_factory=list, sa_column=Column(JSON))  # [{id, name}]
    deadline: Optional[datetime] = Field(default=None)
    start_date: Optional[datetime] = Field(default=None)
    labels: List[str] = Field(default_factory=list, sa_column=Column(JSON))
    checklist: List[dict] = Field(default_factory=list, sa_column=Column(JSON))
    attachments: List[dict] = Field(default_factory=list, sa_column=Column(JSON))  # [{id, type, name, url, size?, createdAt}]
    sort_order: int = Field(default=0)


class AdminTask(AdminTaskBase, table=True):
    __tablename__ = "admin_tasks"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    created_by: str = Field(default="")
    created_by_name: str = Field(default="")
    created_at: datetime = Field(default_factory=datetime.now, index=True)
    updated_at: datetime = Field(default_factory=datetime.now)
    # Короткий номер «№42»: по нему задачу называют в разговоре, он же стоит в
    # сообщениях бота (ответ на такое сообщение становится комментарием).
    number: Optional[int] = Field(default=None, index=True)
    # Когда и кем закрыта (сводка «сделано за неделю»). Сбрасывается при возврате в работу.
    completed_at: Optional[datetime] = Field(default=None)
    completed_by_name: Optional[str] = Field(default=None)


class AdminTaskCreate(SQLModel):
    title: str
    description: str = ""
    status: str = "TODO"
    priority: str = "MEDIUM"
    assignee_id: Optional[str] = None
    assignee_name: Optional[str] = None
    position_id: Optional[str] = None
    position_name: Optional[str] = None
    participants: List[dict] = []
    deadline: Optional[datetime] = None
    start_date: Optional[datetime] = None
    labels: List[str] = []
    checklist: List[dict] = []
    attachments: List[dict] = []
    sort_order: int = 0


class AdminTaskUpdate(SQLModel):
    title: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None
    priority: Optional[str] = None
    assignee_id: Optional[str] = None
    assignee_name: Optional[str] = None
    position_id: Optional[str] = None
    position_name: Optional[str] = None
    participants: Optional[List[dict]] = None
    deadline: Optional[datetime] = None
    start_date: Optional[datetime] = None
    labels: Optional[List[str]] = None
    checklist: Optional[List[dict]] = None
    attachments: Optional[List[dict]] = None
    sort_order: Optional[int] = None


class AdminTaskRead(AdminTaskBase):
    id: str
    created_by: str
    created_by_name: str
    created_at: datetime
    updated_at: datetime
    number: Optional[int] = None
    completed_at: Optional[datetime] = None
    completed_by_name: Optional[str] = None


# ── Comments ──────────────────────────────────────────────────────────────────


class AdminTaskCommentBase(SQLModel):
    text: str


class AdminTaskComment(AdminTaskCommentBase, table=True):
    __tablename__ = "admin_task_comments"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    task_id: str = Field(index=True)
    author_id: str = Field(default="")
    author_name: str = Field(default="")
    created_at: datetime = Field(default_factory=datetime.now, index=True)


class AdminTaskCommentCreate(SQLModel):
    text: str


class AdminTaskCommentRead(AdminTaskCommentBase):
    id: str
    task_id: str
    author_id: str
    author_name: str
    created_at: datetime


# ── Должности ─────────────────────────────────────────────────────────────────


class StaffPosition(SQLModel, table=True):
    """Должность в команде («Администратор»). Задачу можно поставить на должность:
    её получают все, кто должность сейчас занимает. Сменился человек — меняется
    список holder_ids, задачи остаются на месте."""
    __tablename__ = "staff_positions"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    title: str
    holder_ids: List[str] = Field(default_factory=list, sa_column=Column(JSON))  # User.id строками
    sort_order: int = Field(default=0)
    created_at: datetime = Field(default_factory=datetime.now)
    archived_at: Optional[datetime] = Field(default=None)


class StaffPositionCreate(SQLModel):
    title: str
    holder_ids: List[str] = []


class StaffPositionUpdate(SQLModel):
    title: Optional[str] = None
    holder_ids: Optional[List[str]] = None


class StaffPositionRead(SQLModel):
    id: str
    title: str
    holder_ids: List[str] = []
    sort_order: int = 0


class AdminTaskCounter(SQLModel, table=True):
    """Счётчик номеров задач. Номер выдаётся один раз и не возвращается: если
    задачу №42 удалили, новая №42 не появится — иначе старая кнопка «Готово» в
    Telegram закрыла бы чужую задачу. Строка одна (id=1)."""
    __tablename__ = "admin_task_counter"

    id: int = Field(default=1, primary_key=True)
    last_number: int = Field(default=0)


class AdminTaskNotifyLog(SQLModel, table=True):
    """Что бот уже отправил по расписанию (утренняя сводка, сводка недели), —
    чтобы запуск каждые 10 минут не слал одно и то же дважды. key — например
    «digest:<user_id>:2026-12-08»."""
    __tablename__ = "admin_task_notify_log"

    key: str = Field(primary_key=True)
    created_at: datetime = Field(default_factory=datetime.now)
