"""Сообщения владельцу о действиях «сверх прав администратора» (07.12.2026).

Владелец, повышая Валентину до старшего администратора: «повышаем, но с записью в
истории по клиентам и уведомлением меня — всё, что выше сценария администратора».
Запись в истории — TimelineEvent(event_type="above_admin"); здесь — очередь
сообщений владельцу: строка появляется вместе с действием, а уходит в Telegram
сразу и, если не вышло, досылается по расписанию (services/senior_watch.py).
"""
from datetime import datetime
from typing import Optional
from uuid import uuid4

from sqlmodel import Field, SQLModel


class OwnerAlert(SQLModel, table=True):
    __tablename__ = "owner_alerts"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)  # UTC
    actor_id: str = Field(default="")
    actor_name: str = Field(default="")
    actor_role: str = Field(default="")
    text: str = Field(default="")
    client_id: Optional[str] = Field(default=None)
    client_name: Optional[str] = Field(default=None)
    client_ref: Optional[str] = Field(default=None)   # почта клиента — для ссылки на карточку
    sent_at: Optional[datetime] = Field(default=None, index=True)
