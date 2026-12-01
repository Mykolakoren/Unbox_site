from typing import Optional, List
from uuid import UUID, uuid4
from sqlmodel import Field, SQLModel, JSON
from sqlalchemy import Column
from datetime import datetime

class BookingBase(SQLModel):
    resource_id: str
    location_id: str = Field(default="unbox_one")
    date: datetime # Stored as datetime, frontend sends ISO string
    start_time: str # "10:00"
    duration: int # minutes
    status: str = Field(default="confirmed") # confirmed, cancelled
    
    # Pricing & Payment
    final_price: float
    base_price: Optional[float] = None
    applied_rule: Optional[str] = None # SUBSCRIPTION, HOT_BOOKING, etc.
    discount_amount: float = 0.0
    discount_percent: int = 0
    
    payment_method: str # balance, subscription
    payment_source: Optional[str] = None # deposit, credit, subscription
    hours_deducted: Optional[float] = None # For subscription payments
    
    # Metadata
    format: str = Field(default="individual") # individual, group
    extras: List[str] = Field(default_factory=list, sa_column=Column(JSON))
    
    # Cancellation Details
    cancellation_reason: Optional[str] = None
    cancelled_by: Optional[str] = None
    
    # Re-Rent Logic
    is_re_rent_listed: bool = Field(default=False)

    # CRM Client Link (for specialists)
    crm_client_id: Optional[str] = None

    # Google Calendar Sync
    gcal_event_id: Optional[str] = None
    gcal_calendar_id: Optional[str] = None

    # Recurring booking group
    recurring_group_id: Optional[str] = None

    # ── 24h-before-start billing (replaces upfront-charge-on-create) ──
    # `pending` — money/hours not yet deducted, will be at T-24h
    # `paid`    — deduction happened (legacy rows + post-charge state)
    # `waived`  — admin cancelled the charge with a reason; user keeps the
    #             slot but is not billed. NULL on legacy rows = `paid`.
    payment_status: Optional[str] = Field(default=None, index=True)
    charged_at: Optional[datetime] = None
    charge_amount: Optional[float] = None  # GEL actually deducted at T-24h (or hours snapshot for subscription)

    # Admin waiver audit trail — populated on POST /bookings/{id}/waive.
    # Reason is required (UI enforces) so the timeline + TG notification
    # always carry a human explanation.
    waiver_reason: Optional[str] = None
    waived_at: Optional[datetime] = None
    waived_by: Optional[UUID] = Field(default=None, foreign_key="user.id")


class Booking(BookingBase, table=True):
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    user_id: str = Field(index=True) # Linking to User.email for now (legacy compatibility), or User.id?
    # NOTE: Optimally should link to User.id (UUID), but frontend uses email as ID often.
    # Let's start with User.id (UUID) relation, but keep email if needed? 
    # Decision: Link to User.id (UUID). Frontend migration will need to handle this lookup.
    
    user_uuid: Optional[UUID] = Field(default=None, foreign_key="user.id")

    created_at: datetime = Field(default_factory=datetime.now, index=True)
    updated_at: datetime = Field(default_factory=datetime.now)

    # Excel #58 — when a T-minus-2h reminder was sent via Telegram. NULL = not
    # yet sent. The reminder scheduler skips bookings where this column is
    # populated so we never double-notify.
    reminder_sent_at: Optional[datetime] = Field(default=None, index=True)

    # ── Напоминания «накануне» и «перед концом» (шаг 4 мобильной брони, 28.11) ──
    # Сюда пишется НЕ «когда отправили», а «ДЛЯ КАКОГО МОМЕНТА отправили»:
    #   reminder_day_sent_for — начало брони (Тбилиси), про которое ушло
    #                           напоминание накануне;
    #   reminder_end_sent_for — конец брони (Тбилиси), перед которым ушло
    #                           «можно продлить».
    # «Ещё не отправляли» = колонка пуста ИЛИ не равна текущему началу/концу
    # брони. Поэтому перенос (сменилось начало) и продление/сокращение
    # (сменился конец) сами взводят напоминание заново — сбрасывать колонку в
    # путях брони (bookings/routes.py) не нужно, и забыть это невозможно.
    # Пишет их только services/booking_reminders.py. Без индекса: отбор идёт
    # по дню брони, колонка сравнивается уже в памяти.
    reminder_day_sent_for: Optional[datetime] = Field(default=None)
    reminder_end_sent_for: Optional[datetime] = Field(default=None)

    # Кто оформил бронь (для owner-аналитики «по админам»). Пишется при
    # создании = current_user. Клиент сам себе → это клиент; админ за клиента
    # → это админ. Заполняется только вперёд (2026-07-11). NULL у старых.
    created_by_id: Optional[str] = Field(default=None, index=True)
    created_by_name: Optional[str] = Field(default=None)

    # ── Из какого пула абонемента списаны часы (обещания тарифов, 01.10) ──
    # У абонемента два пула: основной (remaining_hours) и дополнительный —
    # «часы капсулы» (Пробный 1, Тёплый 4, Регулярный 6, Профи+ 10) или
    # «4 ч индивидуально» у Группового мастера. Возврат (отмена, сокращение,
    # вырезка) обязан вернуть часы РОВНО туда, откуда их сняли.
    #   hours_deducted        — всего часов абонемента (как раньше);
    #   extra_hours_deducted  — из них из доп. пула (NULL/0 = всё из основного);
    #   hours_pool            — ярлык для отчётов: 'main' | 'extra' | 'mixed',
    #                           NULL = как раньше (основной пул).
    # Только в таблице и в ответе — НЕ в BookingCreate: клиент не должен
    # присылать, из какого пула ему списать.
    hours_pool: Optional[str] = Field(default=None)
    extra_hours_deducted: Optional[float] = Field(default=None)

class BookingCreate(BookingBase):
    # Override required fields from BookingBase — backend computes pricing server-side
    final_price: float = 0.0
    payment_method: str = "balance"
    user_email: Optional[str] = None # Optional, derived from auth
    target_user_id: Optional[str] = None # Admin can specify target user (UUID or Email)

class BookingRead(BookingBase):
    id: UUID
    user_uuid: Optional[UUID]
    user_id: str # Return email for frontend compatibility
    created_at: datetime
    gcal_sync_failed: bool = False
    recurring_group_id: Optional[str] = None
    hours_pool: Optional[str] = None
    extra_hours_deducted: Optional[float] = None
    # Только в ответе одобрения срочной брони (ревизия 03.10): что списали,
    # если часов абонемента не хватило и бронь ушла в деньги. Не колонка.
    approval_note: Optional[str] = None


class BookingPublicRead(SQLModel):
    """Public-facing booking read — NO user PII (email, uuid)."""
    id: UUID
    resource_id: str
    location_id: str
    date: datetime
    start_time: str
    duration: int
    status: str
    format: str
    is_re_rent_listed: bool = False
    created_at: datetime
