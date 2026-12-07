"""Users — admin management endpoints (list, update, freeze, discount, etc.)."""
from typing import Any, List, Optional
from datetime import datetime
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Body, Query
from sqlmodel import Session, select
from pydantic import BaseModel
from app.api import deps
from app.db.session import get_session
from app.models.user import User, UserRead, UserUpdateAdmin
from app.services import subscription_pool

router = APIRouter()


# ── Helpers ───────────────────────────────────────────────────────────────────

from app.services import senior_watch

_STAFF_RANK = {"owner": 3, "senior_admin": 2, "admin": 1}


def _forbid_peer_target(current_user: User, *targets: User) -> None:
    """Аудит 23.10: старший админ мог сменить email владельцу, склеить его
    аккаунт с чужим и т.п. Не-владелец не трогает аккаунты своего уровня и выше."""
    if current_user.role == "owner":
        return
    my = _STAFF_RANK.get(current_user.role, 0)
    for t in targets:
        if t is not None and _STAFF_RANK.get(t.role, 0) >= my:
            raise HTTPException(403, "Аккаунты сотрудников вашего уровня и выше меняет только владелец")


def _resolve_user(session: Session, user_id: str) -> User:
    """Resolve user by UUID or email. Raises 404 if not found."""
    user = None
    try:
        user = session.get(User, UUID(user_id))
    except ValueError:
        pass
    if not user:
        user = session.exec(select(User).where(User.email == user_id)).first()
    if not user:
        raise HTTPException(status_code=404, detail=f"User not found (ID: {user_id})")
    return user


# ── List users ────────────────────────────────────────────────────────────────

@router.get("/", response_model=List[UserRead])
def read_users(
    session: Session = Depends(get_session),
    skip: int = 0,
    limit: int = Query(1000, le=5000),
    include_archived: bool = Query(False, description="Include soft-deleted users (Excel #11)"),
    current_user: User = Depends(deps.require_admin),
) -> Any:
    """Retrieve users (Admin only). Excludes archived by default.

    Limit raised from 100 → 1000 default (cap 5000) so the admin user-list
    page and /admin/users/<email> deep-links return ALL users in one call.
    Earlier defaults silently truncated past the 100th user; deep-link
    targets falling off the tail rendered as "Клиент не найден".
    """
    stmt = select(User)
    if not include_archived:
        stmt = stmt.where(User.archived_at.is_(None))  # type: ignore
    users = session.exec(stmt.offset(skip).limit(limit)).all()
    # 01.12.2026: администратор «только просмотр» получает список людей, чтобы
    # у брони было имя, — но без денег, скидок, абонементов и контактов.
    from app.services.staff_scope import is_view_only, mask_user_for_view_only
    if is_view_only(current_user):
        return [mask_user_for_view_only(UserRead.model_validate(u).model_dump(), current_user) for u in users]
    return users


# ── Archive / Unarchive (Soft delete) — Excel #11 ─────────────────────────────

class ArchiveRequest(BaseModel):
    reason: Optional[str] = None


@router.post("/{user_id}/archive", response_model=UserRead)
def archive_user(
    *,
    user_id: str,
    payload: ArchiveRequest = Body(default_factory=ArchiveRequest),
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
) -> Any:
    """Soft-delete a user (Excel #11).

    Archived users can't log in and are hidden from the admin list by default
    (pass `?include_archived=true` to see them). All related history
    (bookings, payments, bonuses) is preserved. Only `owner` can hard-delete
    via direct SQL — there is no UI path for permanent deletion.
    """
    user = _resolve_user(session, user_id)

    # Safety: can't archive yourself or another owner
    if user.id == current_user.id:
        raise HTTPException(status_code=400, detail="Нельзя архивировать собственный аккаунт")
    if user.role == "owner":
        raise HTTPException(status_code=403, detail="Нельзя архивировать владельца центра")
    # Senior admins can archive admins/specialists/users; regular admins — users/specialists only
    if current_user.role == "admin" and user.role in ("senior_admin", "admin"):
        raise HTTPException(status_code=403, detail="Недостаточно прав для архивации администратора")
    _forbid_peer_target(current_user, user)
    if user.role in _STAFF_RANK and user.archived_at is None:
        senior_watch.mark(current_user, "отправил(а) в архив аккаунт сотрудника", client=user)

    if user.archived_at is not None:
        return user  # already archived, idempotent

    user.archived_at = datetime.now()
    user.archived_by_id = str(current_user.id)
    user.archived_reason = (payload.reason or "").strip() or None
    user.updated_at = datetime.now()
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


@router.post("/{user_id}/unarchive", response_model=UserRead)
def unarchive_user(
    *,
    user_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
) -> Any:
    """Restore an archived user (Excel #11)."""
    user = _resolve_user(session, user_id)
    _forbid_peer_target(current_user, user)
    if user.archived_at is None:
        return user  # not archived, idempotent
    if user.role in _STAFF_RANK:
        senior_watch.mark(current_user, "вернул(а) из архива аккаунт сотрудника", client=user)
    user.archived_at = None
    user.archived_by_id = None
    user.archived_reason = None
    user.updated_at = datetime.now()
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


# ── Update user (Admin) ──────────────────────────────────────────────────────

# ── Цены клиента: только с правом «Установка скидки напрямую» ────────────────
# Ревизия 03.10: личную скидку и тип цен админ менял в обход права через общий
# PATCH /users/{id} (модалка «Роль, скидка и тип цен»), хотя отдельный
# /users/{id}/discount право проверял. Личная ставка за час живёт в
# crm_data['personal_hourly_rate'] (pricing.py) — её тоже можно было прислать
# в crm_data. Теперь все три — только с subscriptions.set_discount (по
# умолчанию у старшего администратора и владельца) и с записью в историю.
PRICING_DENIED_DETAIL = (
    "Менять персональную скидку, тип цен и личную ставку может только старший "
    "администратор или владелец (право «Установка скидки напрямую»)."
)
_PRICING_SYSTEM_LABEL = {"personal": "персональный", "standard": "стандарт"}


def _hourly_rate(value) -> Optional[float]:
    """Личная ставка как число (>0) или None — как её читает pricing.py."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _pricing_changes(user: User, data: dict) -> dict:
    """Что из цен клиента меняет этот PATCH: {поле: (было, стало)}."""
    changes: dict = {}
    if "pricing_system" in data and (data["pricing_system"] or "standard") != (user.pricing_system or "standard"):
        changes["pricing_system"] = (user.pricing_system or "standard", data["pricing_system"] or "standard")
    if "personal_discount_percent" in data and \
            int(data["personal_discount_percent"] or 0) != int(user.personal_discount_percent or 0):
        changes["personal_discount_percent"] = (int(user.personal_discount_percent or 0),
                                                int(data["personal_discount_percent"] or 0))
    if "crm_data" in data:
        old_rate = _hourly_rate((user.crm_data or {}).get("personal_hourly_rate"))
        new_rate = _hourly_rate((data["crm_data"] or {}).get("personal_hourly_rate"))
        if old_rate != new_rate:
            changes["personal_hourly_rate"] = (old_rate, new_rate)
    return changes


def _pricing_change_reason(changes: dict) -> str:
    parts = []
    if "personal_discount_percent" in changes:
        o, n = changes["personal_discount_percent"]
        parts.append(f"скидка {o}% → {n}%")
    if "pricing_system" in changes:
        o, n = changes["pricing_system"]
        parts.append(f"тип цен: {_PRICING_SYSTEM_LABEL.get(o, o)} → {_PRICING_SYSTEM_LABEL.get(n, n)}")
    if "personal_hourly_rate" in changes:
        o, n = changes["personal_hourly_rate"]
        fmt = lambda v: "нет" if v is None else f"{v:g} ₾/ч"  # noqa: E731
        parts.append(f"личная ставка: {fmt(o)} → {fmt(n)}")
    return "Настройки клиента: " + "; ".join(parts)


def _validate_pricing_fields(data: dict) -> None:
    """Границы — как у /users/{id}/discount (ревизия 03.10): скидка вне 0–100 %
    дала бы бесплатные или «отрицательные» брони; тип цен — только из двух."""
    if data.get("personal_discount_percent") is not None:
        try:
            pct = int(data["personal_discount_percent"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Скидка должна быть целым числом от 0 до 100 %")
        if not 0 <= pct <= 100:
            raise HTTPException(status_code=400, detail="Скидка должна быть от 0 до 100 %")
        data["personal_discount_percent"] = pct
    if data.get("pricing_system") is not None and data["pricing_system"] not in ("standard", "personal"):
        raise HTTPException(status_code=400, detail="Тип цен — «standard» или «personal»")


def _record_pricing_change(user: User, changes: dict, old_percent: int, actor: User) -> None:
    """История скидки — как у /users/{id}/discount: та же запись, тот же экран."""
    from sqlalchemy.orm.attributes import flag_modified
    history = list(user.discount_history) if user.discount_history else []
    history.insert(0, {
        "id": f"log-{int(datetime.now().timestamp())}-{uuid4().hex[:6]}",
        "date": datetime.now().isoformat(),
        "oldValue": old_percent,
        "newValue": int(user.personal_discount_percent or 0),
        "reason": _pricing_change_reason(changes),
        "adminName": actor.name,
    })
    user.discount_history = history
    flag_modified(user, "discount_history")


@router.patch("/{user_id}", response_model=UserRead)
def update_user(
    *,
    user_id: str,
    session: Session = Depends(get_session),
    user_in: UserUpdateAdmin,
    current_user: User = Depends(deps.require_admin),
) -> Any:
    """Update a user by ID or Email (Admin only)."""
    user = _resolve_user(session, user_id)

    # Аудит безопасности 23.10 (Trail of Bits): PATCH писал в профиль всё подряд
    # и смотрел только смену роли — админ вписывал владельцу свой Telegram и
    # входил через Telegram под владельцем. Теперь: менять профиль сотрудника
    # своего уровня и выше нельзя (owner — всех; senior — admin и ниже; admin —
    # клиентов и специалистов). Себя — только безопасные поля.
    _RANK = {"owner": 3, "senior_admin": 2, "admin": 1}
    if "telegram_id" in user_in.dict(exclude_unset=True):
        user_in.telegram_id = str(user_in.telegram_id or "").strip() or None  # «» = отвязать
    from app.models.user import drop_echoed_avatar
    _sent = drop_echoed_avatar(user_in.dict(exclude_unset=True))
    _SENSITIVE = {"telegram_id", "role", "subscription", "credit_limit", "balance",
                  "pricing_system", "personal_discount_percent", "crm_data"}
    _changed_sensitive = {k for k in _SENSITIVE & set(_sent)
                          if (_sent.get(k) or None) != (getattr(user, k, None) or None)}
    if "crm_data" in _changed_sensitive and current_user.role != "owner":
        # Тут же лежит календарь специалиста — его проверяет /crm/settings; в обход
        # можно было вписать календарь кабинета или коллеги.
        _cal_keys = ("calendar_id", "gcal_source_of_truth", "sync_ignore_names")
        _old_crm, _new_crm = user.crm_data or {}, _sent.get("crm_data") or {}
        if any(_old_crm.get(k) != _new_crm.get(k) for k in _cal_keys):
            raise HTTPException(403, "Календарь специалиста меняет только он сам (или владелец)")
    if user.id == current_user.id and current_user.role != "owner":
        if _changed_sensitive:
            raise HTTPException(403, "Свои роль, Telegram, абонемент, лимит и цены через админку не меняются — попросите владельца")
    elif (current_user.role != "owner" and _RANK.get(current_user.role, 0) <= _RANK.get(user.role, 0)
          and (_changed_sensitive or {"name", "phone", "email", "avatar_url", "is_admin"} & set(_sent))):
        # Служебные пометки (теги, задачи, контакты, статус) коллеге ставить можно.
        raise HTTPException(403, "Профиль сотрудника вашего уровня или выше меняет только владелец")
    elif (user.id != current_user.id and user.role in _RANK
          and (_changed_sensitive or {"name", "phone", "email", "avatar_url", "is_admin"} & set(_sent))):
        # Обычный администратор профиль сотрудника не меняет вовсе. Отмечаем то,
        # что действительно поменялось: форма присылает и нетронутые поля.
        _staff_changed = _changed_sensitive | {
            k for k in {"name", "phone", "email", "avatar_url", "is_admin"} & set(_sent)
            if (_sent.get(k) or None) != (getattr(user, k, None) or None)}
        if _staff_changed:
            senior_watch.mark(current_user, "правка профиля сотрудника: " + ", ".join(sorted(_staff_changed)),
                              client=user)

    # Один Telegram — один аккаунт (вход через Telegram ищет по нему).
    if _sent.get("telegram_id"):
        _tg = _sent["telegram_id"]
        _other = session.exec(select(User).where(User.telegram_id == _tg, User.id != user.id,
                                                 User.archived_at.is_(None))).first()
        if _other is not None:
            raise HTTPException(409, f"Этот Telegram уже привязан к другому аккаунту ({_other.name or _other.email}). "
                                     "Если это один человек — сначала склейте аккаунты")

    # Role Update Protection
    if user_in.role is not None:
        target_role = user_in.role
        current_role_db = user.role

        if current_user.role == "owner":
            pass  # Allowed
        elif current_user.role == "senior_admin":
            # Senior admin can assign any role that isn't more privileged than
            # their own. That includes "specialist" now — practitioners
            # joining the platform need a role flip, not a ticket to the owner.
            if target_role not in ["admin", "user", "specialist"]:
                raise HTTPException(
                    status_code=403,
                    detail="Старший администратор может назначать только роли: 'admin', 'specialist', 'user'",
                )
            if current_role_db in ["owner", "senior_admin"]:
                raise HTTPException(
                    status_code=403,
                    detail="Старший администратор не может менять роль Владельца или другого Старшего администратора",
                )
            if target_role != current_role_db:
                senior_watch.mark(current_user, f"смена роли: {current_role_db} → {target_role}", client=user)
        else:
            raise HTTPException(status_code=403, detail="Not authorized to change roles")

        # Prevent demoting the last owner
        if user.role == "owner" and user_in.role != "owner":
            other_owners = session.exec(
                select(User).where(User.role == "owner").where(User.id != user.id)
            ).all()
            if not other_owners:
                raise HTTPException(status_code=400, detail="Cannot demote the last Owner")

    from app.models.user import drop_echoed_avatar
    user_data = drop_echoed_avatar(user_in.dict(exclude_unset=True))
    # БАЛАНС — только через wallet, иначе движение не попадает в ленту и
    # инвариант «сумма ленты == баланс» ломается. Так было с выдачей абонемента
    # «за счёт баланса»: фронт слал сюда новый balance напрямую (UserDetails
    # handleAssignSubscription), деньги списывались молча, а в истории пусто —
    # у Валерии Костенецкой так «исчезли» 650₾ за Профи+.
    _new_balance = user_data.pop("balance", None)
    # То же право и для balance через generic PATCH (второй обходной путь,
    # найденный аудитом 27.08): без него любой admin менял чужой баланс.
    if _new_balance is not None and not deps.has_permission(current_user, "finance.balance_correction"):
        raise HTTPException(
            status_code=403,
            detail="Нет права «Корректировка баланса» — попросите старшего администратора",
        )
    # Цены клиента (скидка, тип цен, личная ставка) — только с правом и в
    # границах, с записью в историю (ревизия 03.10, см. _pricing_changes).
    if _new_balance is not None and abs(float(_new_balance) - float(user.balance or 0)) >= 0.005:
        senior_watch.mark(current_user, f"баланс клиента изменён через карточку: "
                          f"{senior_watch.num(user.balance)} → {senior_watch.num(_new_balance)} ₾", client=user)
    _validate_pricing_fields(user_data)
    _price_changes = _pricing_changes(user, user_data)
    if _price_changes and not deps.has_permission(current_user, "subscriptions.set_discount"):
        raise HTTPException(status_code=403, detail=PRICING_DENIED_DETAIL)
    if _price_changes:
        senior_watch.mark(current_user, "цены клиента: " + _pricing_change_reason(_price_changes), client=user)
    _old_percent = int(user.personal_discount_percent or 0)
    # Абонемент и кредитный лимит через общий PATCH — только с правом и всегда
    # с записью в журнал (аудит 23.10: админ мог тихо дописать часы или снять
    # лимит, без следа в кассе и ленте).
    _audit: list[str] = []
    if "credit_limit" in user_data and float(user_data["credit_limit"] or 0) != float(user.credit_limit or 0):
        if not deps.has_permission(current_user, "finance.set_credit_limit"):
            raise HTTPException(403, "Нет права «Кредитный лимит» — его выдаёт владелец или старший администратор")
        _audit.append(f"кредитный лимит {float(user.credit_limit or 0):g} → {float(user_data['credit_limit'] or 0):g} ₾")
    if "subscription" in user_data:
        from app.services import subscription_pool as _sp
        _old_sub, _new_sub = user.subscription or {}, user_data.get("subscription") or {}
        _HOURS = ("remaining_hours", "used_hours", "total_hours", "bonus_hours",
                  "extra_hours_remaining", "extra_hours_used", "extra_hours_total")
        if not deps.has_permission(current_user, "subscriptions.manage"):
            raise HTTPException(403, "Нужно право «Абонементы: управление»")
        # Абонемент хранит срок в двух написаниях (expiry_date / expiryDate), а
        # карточка шлёт новое только в одном — второе остаётся старым, и срок
        # «не менялся». Берём то написание, что реально изменилось.
        _exp = next((_new_sub.get(k) for k in ("expiryDate", "expiry_date")
                     if _new_sub.get(k) and _new_sub.get(k) != _old_sub.get(k)), None)
        if bool(_old_sub) != bool(_new_sub) and current_user.role not in ("owner", "senior_admin"):
            raise HTTPException(403, "Выдать или снять абонемент целиком — через «Продать абонемент» или старшего администратора")
        if _old_sub and _new_sub and current_user.role not in ("owner", "senior_admin"):
            # Обычный админ через профиль меняет только срок; остальное (без срока,
            # скидка, пакет, заморозки) — старший/владелец или свои кнопки.
            _new_sub = _sp.update(_old_sub, expiry_date=_exp) if _exp else dict(_old_sub)
            user_data["subscription"] = _new_sub
        elif _old_sub and _new_sub:
            # Часы через общий PATCH не меняются ни у кого: фронт шлёт весь объект
            # абонемента (правка срока), и устаревшие часы из открытой карточки
            # затёрли бы свежие. Часы — только «Пополнить часы» (с историей).
            _new_sub = dict(_new_sub)
            for k in _HOURS:
                for key in {k, _sp._ALIASES.get(k, k)}:
                    if key in _old_sub:
                        _new_sub[key] = _old_sub[key]
                    else:
                        _new_sub.pop(key, None)
            if _exp:
                _new_sub = _sp.update(_new_sub, expiry_date=_exp)
            user_data["subscription"] = _new_sub
            _other_keys = sorted(k for k in set(_old_sub) | set(_new_sub)
                                 if k not in ("expiry_date", "expiryDate") and _old_sub.get(k) != _new_sub.get(k))
            if _other_keys:
                _audit.append("абонемент: " + ", ".join(f"{k} {_old_sub.get(k)!r} → {_new_sub.get(k)!r}" for k in _other_keys[:10]))
        elif _old_sub != _new_sub:
            _audit.append("абонемент " + ("снят" if _old_sub else "выдан") + " целиком через правку профиля")
        if str(_sp.get(_old_sub, "expiry_date") or "") != str(_sp.get(_new_sub, "expiry_date") or ""):
            _audit.append(f"абонемент срок: {str(_sp.get(_old_sub, 'expiry_date') or '—')[:10]} → {str(_sp.get(_new_sub, 'expiry_date') or '—')[:10]}")
    # Абонемент целиком и всё, кроме срока, через карточку меняет только старший
    # (обычному админу выше — отказ или только срок).
    _sub_senior = [a for a in _audit if a.startswith(("абонемент: ", "абонемент снят", "абонемент выдан"))]
    if _sub_senior:
        senior_watch.mark(current_user, "правка абонемента через карточку — " + "; ".join(_sub_senior), client=user)
    if "telegram_id" in user_data and (user_data.get("telegram_id") or "") != (user.telegram_id or ""):
        _audit.append(f"Telegram: {user.telegram_id or '—'} → {user_data.get('telegram_id') or '—'}")
    for key, value in user_data.items():
        setattr(user, key, value)
    if _audit:
        from app.services.timeline import timeline_service as _tl
        _tl.log_event(session=session, actor_id=current_user.id, actor_role=current_user.role,
                      target_id=str(user.id), target_type="user", event_type="admin_profile_change",
                      description="Правка профиля: " + "; ".join(_audit), metadata={"changes": _audit}, commit=False)
    if _price_changes:
        _record_pricing_change(user, _price_changes, _old_percent, current_user)
    if _new_balance is not None:
        from app.services import wallet as _wallet
        _wallet.set_balance(
            session, user, float(_new_balance), reason="correction",
            description="Изменение баланса через админку",
            ref_type="user", ref_id=str(user.id), actor=current_user,
        )

    # Sync is_admin flag based on role for backward compatibility
    if user.role in ["owner", "senior_admin", "admin"]:
        user.is_admin = True
    else:
        user.is_admin = False

    session.add(user)
    session.commit()
    session.refresh(user)

    # --- AUDIT LOGGING ---
    from app.services.timeline import timeline_service

    if _price_changes:
        timeline_service.log_event(
            session=session,
            actor_id=current_user.id,
            actor_role=current_user.role,
            target_id=str(user.id),
            target_type="user",
            event_type="discount_change",
            description=_pricing_change_reason(_price_changes),
            metadata={k: {"old": o, "new": n} for k, (o, n) in _price_changes.items()},
        )

    if user_in.role is not None and user_in.role != current_role_db:
        timeline_service.log_event(
            session=session,
            actor_id=current_user.id,
            actor_role=current_user.role,
            target_id=str(user.id),
            target_type="user",
            event_type="role_change",
            description=f"Changed role from {current_role_db} to {user_in.role}",
            metadata={"old_role": current_role_db, "new_role": user_in.role},
        )

    return user


# ── Subscription freeze ──────────────────────────────────────────────────────

@router.post("/{user_id}/subscription/freeze", response_model=UserRead)
def toggle_subscription_freeze(
    *,
    user_id: str,
    payload: Optional[dict] = Body(None),
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
) -> Any:
    """Поставить / снять паузу абонемента (заморозка по тарифу, владелец 01.10).

    Бюджет дней паузы — по тарифу «как на сайте»: Регулярный 7, Профи+ 30,
    остальные 0; делится на несколько пауз. Без `days` пауза ставится на весь
    остаток бюджета. Снятие: срок абонемента +min(факт, выдано на эту паузу).
    payload (необязательно): {"days": N} — владелец / старший администратор
    могут дать паузу сверх бюджета (и при бюджете 0); админ — не больше остатка.
    {"action": "freeze" | "unfreeze"} — что хочет экран; не совпало с базой — 409.
    Без action — прежний переключатель.
    Правила — services/subscription_perks.py (там же автоснятие по сроку).
    """
    from app.services import subscription_perks

    user = _resolve_user(session, user_id)
    # Строка клиента под замком: не столкнуться с автоснятием паузы кроном.
    user = session.exec(
        select(User).where(User.id == user.id).with_for_update()
        .execution_options(populate_existing=True)
    ).one()

    if not user.subscription:
        raise HTTPException(status_code=400, detail="У клиента нет активного абонемента")

    # Both dialects again: the freeze flag was written snake-only, while the UI
    # reads isFrozen — so a frozen subscription still rendered as active.
    is_frozen = bool(subscription_pool.get(user.subscription, "is_frozen", False))
    # 03.10: пауза снимается и сама — новой бронью клиента (bookings/routes.py).
    # Кнопка в карточке — переключатель: если клиент только что снял паузу бронью,
    # а у админа открыта старая карточка, «Снять паузу» молча ставила бы НОВУЮ
    # паузу на весь остаток дней. Экран говорит, что хочет сделать; не совпало — 409.
    want = (payload or {}).get("action")
    if want not in (None, "", "freeze", "unfreeze"):
        session.rollback()
        raise HTTPException(status_code=400, detail="action: freeze или unfreeze")
    if want == "unfreeze" and not is_frozen:
        session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Пауза уже снята — например, клиент сам забронировал по абонементу. Карточка обновлена.",
        )
    if want == "freeze" and is_frozen:
        session.rollback()
        raise HTTPException(status_code=409, detail="Абонемент уже на паузе. Карточка обновлена.")
    days = (payload or {}).get("days")
    days = None if days in (None, "") else days
    override = current_user.role in ("owner", "senior_admin")

    now = datetime.utcnow()
    meta: dict = {"previous_state_frozen": is_frozen}
    try:
        if not is_frozen:
            new_sub = subscription_perks.start_freeze(user.subscription, now, days=days, override=override)
            if override and days is not None:
                # Сверх лимита тарифа паузу ставит только старший (обычному админу — отказ).
                try:
                    _left = (subscription_perks.freeze_days_total(user.subscription)
                             - subscription_perks.freeze_days_used(user.subscription))
                    if float(days) > _left + 0.001:
                        senior_watch.mark(current_user, f"пауза абонемента сверх лимита тарифа: {senior_watch.num(days)} дн. "
                                          f"при остатке {senior_watch.num(max(_left, 0))} дн.", client=user)
                except Exception:
                    pass
            meta.update(granted_days=subscription_pool.get(new_sub, "frozen_days_granted"),
                        frozen_until=subscription_pool.get(new_sub, "frozen_until"),
                        override=bool(days is not None and override))
        else:
            new_sub, fact, extend = subscription_perks.end_freeze(user.subscription, now)
            meta.update(fact_days=fact, extended_days=extend,
                        expiry_date=subscription_pool.get(new_sub, "expiry_date"))
    except subscription_perks.FreezeError as e:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    meta["freeze_days_left"] = subscription_pool.get(new_sub, "freeze_days_left")

    user.subscription = new_sub
    session.add(user)
    session.commit()
    session.refresh(user)

    # --- AUDIT LOGGING ---
    from app.services.timeline import timeline_service

    action = "Freezing" if not is_frozen else "Unfreezing"
    meta["action"] = action
    timeline_service.log_event(
        session=session,
        actor_id=current_user.id,
        actor_role=current_user.role,
        target_id=str(user.id),
        target_type="user",
        event_type="subscription_freeze",
        description=f"{action} subscription",
        metadata=meta,
    )

    return user


# ── Personal discount ────────────────────────────────────────────────────────

@router.post("/{user_id}/discount", response_model=UserRead)
def update_personal_discount(
    *,
    user_id: str,
    payload: dict,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
) -> Any:
    """Update personal discount with logging."""
    # Setting a discount is a senior-only privileged op — gate on the same
    # permission used elsewhere for discount changes. Owner/senior_admin have
    # it by default; a plain admin needs the explicit grant.
    if not deps.has_permission(current_user, "subscriptions.set_discount"):
        raise HTTPException(
            status_code=403, detail="Requires subscriptions.set_discount permission"
        )

    user = _resolve_user(session, user_id)

    percent = payload.get("percent")
    reason = payload.get("reason", "Manual Admin Update")

    if percent is None:
        raise HTTPException(status_code=400, detail="percent required")

    # Clamp/validate range — anything outside 0..100 would produce free or
    # negative-priced bookings.
    try:
        percent = int(percent)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="percent must be an integer 0..100")
    if percent < 0 or percent > 100:
        raise HTTPException(status_code=400, detail="percent must be between 0 and 100")

    old_percent = user.personal_discount_percent
    if int(old_percent or 0) != percent:
        senior_watch.mark(current_user, f"личная скидка: {int(old_percent or 0)}% → {percent}%. Причина: {reason}",
                          client=user)

    log_entry = {
        "id": f"log-{int(datetime.now().timestamp())}",
        "date": datetime.now().isoformat(),
        "oldValue": old_percent,
        "newValue": percent,
        "reason": reason,
        "adminName": current_user.name,
    }

    current_history = list(user.discount_history) if user.discount_history else []
    current_history.insert(0, log_entry)

    user.personal_discount_percent = percent
    user.discount_history = current_history

    # Auto-switch pricing system
    if percent > 0:
        user.pricing_system = "personal"
    else:
        user.pricing_system = "standard"

    from sqlalchemy.orm.attributes import flag_modified

    flag_modified(user, "discount_history")

    session.add(user)
    session.commit()
    session.refresh(user)

    # --- AUDIT LOGGING ---
    from app.services.timeline import timeline_service

    timeline_service.log_event(
        session=session,
        actor_id=current_user.id,
        actor_role=current_user.role,
        target_id=str(user.id),
        target_type="user",
        event_type="discount_change",
        description=f"Changed discount from {old_percent}% to {percent}%. Reason: {reason}",
        metadata={"old_percent": old_percent, "new_percent": percent, "reason": reason},
    )

    return user


# ── Balance correction ──────────────────────────────────────────────────────
# Owner + Egor 2026-05-27: admins need a fast way to set User.balance to an
# exact value (e.g. matching the Excel reconciliation) without having to add
# ── Balance ledger ────────────────────────────────────────────────────────────
# Сверка 19.08.2026 (Лиза): в карточке клиента «История транзакций» показывала
# ТОЛЬКО кассовые приходы. Списания за брони, возвраты, недельные скидки,
# продления и корректировки живут в balance_ledger, а ручки к ней не было
# вовсе — их не видел никто, кроме как напрямую в базе. Из-за этого админ
# физически не мог свести баланс и сверял по своему Excel: у Кристины Ропель
# карточка писала «Операций по счету не найдено» при десятках строк в ленте.
#
# Лента — источник истины по балансу. Инвариант: sum(delta) == user.balance;
# отдаём его посчитанным, чтобы интерфейс сразу показывал, сходится ли.
@router.get("/{user_id}/balance-ledger")
def get_user_balance_ledger(
    *,
    user_id: str,
    limit: int = Query(500, ge=1, le=2000),
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
) -> Any:
    from app.models.balance_ledger import BalanceLedger

    user = _resolve_user(session, user_id)
    rows = session.exec(
        select(BalanceLedger)
        .where(BalanceLedger.user_id == str(user.id))
        .order_by(BalanceLedger.created_at.desc())  # type: ignore
        .limit(limit)
    ).all()

    ledger_sum = round(sum(float(r.delta or 0) for r in rows), 2)
    balance = round(float(user.balance or 0), 2)
    # Расхождение имеет смысл только когда лента отдана целиком: при обрезании
    # по limit сумма заведомо неполная, и «не сходится» было бы ложной тревогой.
    truncated = len(rows) >= limit
    return {
        "userId": str(user.id),
        "balance": balance,
        "ledgerSum": ledger_sum,
        "reconciles": None if truncated else abs(ledger_sum - balance) < 0.01,
        "truncated": truncated,
        "entries": [
            {
                "id": str(r.id),
                "date": r.created_at.isoformat() if r.created_at else None,
                "delta": round(float(r.delta or 0), 2),
                "balanceAfter": round(float(r.balance_after or 0), 2),
                "reason": r.reason,
                "description": r.description or "",
                "refType": r.ref_type,
                "refId": r.ref_id,
                "actorName": r.actor_name,
            }
            for r in rows
        ],
    }


# a one-off cashbox transaction and remember to flip credit_user_balance.
# This endpoint takes the new absolute balance + a reason, and writes BOTH:
#   1. The User.balance field directly.
#   2. A CashboxTransaction(type="adjustment") capturing the delta + reason,
#      so the change is visible in audit history alongside regular payments.
@router.post("/{user_id}/balance-correction", response_model=UserRead)
def correct_user_balance(
    *,
    user_id: str,
    payload: dict,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
) -> Any:
    # Аудит 2026-08-27 (решение владельца, вариант «а»): корректировка баланса —
    # только с правом finance.balance_correction (по матрице: senior_admin/owner
    # по умолчанию; обычному админу — персональной выдачей). Раньше этот
    # эндпоинт дублировал cashbox-корректировку БЕЗ проверки права.
    if not deps.has_permission(current_user, "finance.balance_correction"):
        raise HTTPException(
            status_code=403,
            detail="Нет права «Корректировка баланса» — попросите старшего администратора",
        )
    user = _resolve_user(session, user_id)

    new_balance = payload.get("new_balance")
    reason = (payload.get("reason") or "").strip()

    if new_balance is None:
        raise HTTPException(status_code=400, detail="new_balance required")
    if not reason:
        raise HTTPException(status_code=400, detail="reason required")

    try:
        new_balance = float(new_balance)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="new_balance must be a number")

    old_balance = float(user.balance or 0)
    delta = round(new_balance - old_balance, 2)
    if abs(delta) >= 0.01:
        senior_watch.mark(current_user, f"корректировка баланса: {old_balance:.2f} → {new_balance:.2f} ₾ "
                          f"({delta:+.2f}). Причина: {reason}", client=user)
    if abs(delta) < 0.01:
        raise HTTPException(status_code=400, detail="Новое значение совпадает с текущим балансом")

    from app.services import wallet
    wallet.set_balance(session, user, new_balance, reason="correction",
                       description=f"Ручная корректировка: {reason}", actor=current_user)

    # Audit row in cashbox so the change shows up in finance history (positive
    # delta → income, negative → expense). adjustment is its own type so it
    # never gets re-categorised by future reports.
    from app.models.cashbox_transaction import CashboxTransaction
    tx = CashboxTransaction(
        type="income" if delta > 0 else "expense",
        amount=abs(delta),
        currency="GEL",
        payment_method="adjustment",
        description=f"Корректировка баланса {old_balance:.2f} → {new_balance:.2f}. {reason}",
        branch=None,
        date=datetime.now(),
        admin_id=str(current_user.id),
        admin_name=current_user.name or current_user.email or "admin",
        client_id=str(user.id),
        client_name=user.name,
        credited_user_id=str(user.id) if delta > 0 else None,
    )
    session.add(tx)
    session.commit()
    session.refresh(user)

    from app.services.timeline import timeline_service
    timeline_service.log_event(
        session=session,
        actor_id=current_user.id,
        actor_role=current_user.role,
        target_id=str(user.id),
        target_type="user",
        event_type="balance_correction",
        description=f"Balance {old_balance:.2f} → {new_balance:.2f} (Δ {delta:+.2f}). {reason}",
        metadata={
            "old_balance": old_balance,
            "new_balance": new_balance,
            "delta": delta,
            "reason": reason,
        },
    )
    return user


# ── Change password ──────────────────────────────────────────────────────────

@router.post("/{user_id}/change-password")
def change_user_password(
    *,
    user_id: str,
    payload: dict = Body(...),
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
) -> Any:
    """
    Change password for a user (Admin only).
    Owner can change any user's password.
    Senior admin can change passwords for admin/specialist/user roles.
    """
    from app.core.security import get_password_hash

    new_password = payload.get("new_password")
    if not new_password or len(new_password) < 6:
        raise HTTPException(
            status_code=400, detail="Password must be at least 6 characters"
        )

    user = _resolve_user(session, user_id)

    # Permission check
    if current_user.role == "owner":
        pass
    elif current_user.role == "senior_admin":
        if user.role in ["owner", "senior_admin"]:
            raise HTTPException(
                status_code=403,
                detail="Senior Admin cannot change Owner/Senior Admin passwords",
            )
    else:
        raise HTTPException(status_code=403, detail="Not authorized to change passwords")
    senior_watch.mark(current_user, "сменил(а) пароль пользователю", client=user)

    user.hashed_password = get_password_hash(new_password)
    user.updated_at = datetime.now()
    session.add(user)
    session.commit()

    # Audit log
    from app.services.timeline import timeline_service

    timeline_service.log_event(
        session=session,
        actor_id=current_user.id,
        actor_role=current_user.role,
        target_id=str(user.id),
        target_type="user",
        event_type="password_change",
        description=f"Password changed by {current_user.name}",
        metadata={"changed_by": current_user.name},
    )

    return {"status": "ok", "message": "Password changed successfully"}


# ── Permissions management ───────────────────────────────────────────────────

@router.patch("/{user_id}/permissions", response_model=UserRead)
def update_permissions(
    user_id: str,
    permissions: List[str] = Body(..., embed=True),
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
) -> Any:
    """
    Update granular permissions for a user.
    Owner: can grant/revoke any permission.
    Senior Admin: can only grant/revoke permissions within SENIOR_ADMIN_GRANTABLE set.
    Admin: 403 — раньше ветка else пускала обычного admin выдать себе любые
    права (ревизия безопасности 01.10).
    """
    if current_user.role not in ("owner", "senior_admin"):
        raise HTTPException(403, "Менять права может только владелец или старший администратор")
    user = _resolve_user(session, user_id)
    if current_user.role == "senior_admin" and user.role == "owner":
        raise HTTPException(403, "Старший администратор не может менять права владельца")
    _forbid_peer_target(current_user, user)

    invalid = [p for p in permissions if p not in deps.ALL_GRANTABLE]
    if invalid:
        raise HTTPException(400, f"Unknown permissions: {invalid}")

    if current_user.role == "senior_admin":
        disallowed = [p for p in permissions if p not in deps.SENIOR_ADMIN_GRANTABLE]
        if disallowed:
            raise HTTPException(403, f"Senior Admin cannot grant: {disallowed}")
        existing_owner_perms = [
            p for p in (user.permissions or []) if p in deps.OWNER_ONLY_GRANTABLE
        ]
        senior_perms = [p for p in permissions if p in deps.SENIOR_ADMIN_GRANTABLE]
        final_permissions = existing_owner_perms + senior_perms
    else:  # owner
        final_permissions = permissions

    _was, _now = set(user.permissions or []), set(final_permissions)
    if _was != _now:
        senior_watch.mark(current_user, "изменение прав доступа: "
                          + "; ".join(x for x in (
                              "выдано — " + ", ".join(sorted(_now - _was)) if _now - _was else "",
                              "снято — " + ", ".join(sorted(_was - _now)) if _was - _now else "") if x),
                          client=user)
    user.permissions = final_permissions
    user.updated_at = datetime.now()
    session.add(user)

    comment_history = list(user.comment_history or [])
    comment_history.append({
        "date": datetime.now().isoformat(),
        "adminName": current_user.name,
        "text": f"Обновлены права доступа: {', '.join(final_permissions) if final_permissions else 'все сброшены'}",
        "type": "permissions_update",
    })
    user.comment_history = comment_history
    session.commit()
    session.refresh(user)
    return user


# ── Subscription top-up ──────────────────────────────────────────────────────

@router.post("/{user_id}/subscription/topup", response_model=UserRead)
def topup_subscription(
    user_id: str,
    payload: dict = Body(...),
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
) -> Any:
    """
    Top-up subscription hours for a user.
    payload: { hours: float, amount: float, payment_method: str, account: str, note?: str }
    """
    if current_user.role == "admin" and not deps.has_permission(
        current_user, "subscriptions.manage"
    ):
        raise HTTPException(403, "Requires subscriptions.manage permission")

    user = _resolve_user(session, user_id)

    hours = float(payload.get("hours", 0))
    amount = float(payload.get("amount", 0))
    payment_method = payload.get("payment_method", "")
    account = payload.get("account", "")
    note = payload.get("note", "")

    # Доп. пул (часы капсулы / «индивидуально») пополняется отдельным полем —
    # `hours` всегда про основной пул, как и раньше.
    extra_hours = float(payload.get("extra_hours", 0) or 0)
    if extra_hours < 0:
        raise HTTPException(400, "extra_hours must not be negative")
    if hours <= 0 and extra_hours <= 0:
        raise HTTPException(400, "Hours must be positive")
    if hours < 0:
        raise HTTPException(400, "Hours must be positive")

    # Write both dialects: this used to be camelCase-only, so billing_defer
    # (snake-only) saw remaining_hours=0, fell back to cash and charged the
    # client's balance for hours they had just paid for. See subscription_pool.
    if hours > 0:
        user.subscription = subscription_pool.grant_hours(user.subscription, hours)
    if extra_hours > 0:
        user.subscription = subscription_pool.grant_extra_hours(user.subscription, extra_hours)

    comment_history = list(user.comment_history or [])
    log_text = (
        f"Пополнение абонемента: +{hours}ч"
        + (f" (+{extra_hours:g} ч доп. пула)" if extra_hours > 0 else "")
        + f" · {amount} · {payment_method} · счёт: {account}"
        + (f" · {note}" if note else "")
    )
    comment_history.append({
        "date": datetime.now().isoformat(),
        "adminName": current_user.name,
        "text": log_text,
        "type": "subscription_topup",
        "meta": {
            "hours": hours,
            "extra_hours": extra_hours,
            "amount": amount,
            "payment_method": payment_method,
            "account": account,
        },
    })
    user.comment_history = comment_history
    user.updated_at = datetime.now()
    session.add(user)

    # Auto-create cashbox income transaction
    if amount > 0:
        from app.models.cashbox_transaction import CashboxTransaction as CashboxTx
        # Map payment_method to cashbox account
        account_map = {"cash": "cash", "card": "card_tbc", "transfer": "card_bog"}
        cashbox_method = account or account_map.get(payment_method, "cash")
        branch = payload.get("branch", None)
        cashbox_tx = CashboxTx(
            type="income",
            amount=amount,
            currency="GEL",
            payment_method=cashbox_method,
            description=f"Абонемент: {user.name} +{hours}ч" + (f" ({note})" if note else ""),
            branch=branch,
            date=datetime.now(),
            admin_id=str(current_user.id),
            admin_name=current_user.name or "",
        )
        session.add(cashbox_tx)

    session.commit()
    session.refresh(user)
    return user


@router.post("/{user_id}/subscription/sell")
def sell_subscription_endpoint(
    user_id: str,
    payload: dict = Body(...),
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
) -> Any:
    """Продажа абонемента одной операцией: касса/баланс + списание за абонемент +
    включение абонемента + перевод будущих денежных броней на часы.
    payload: { plan_id, payment_method: cash|card_tbc|card_bog|balance, amount?, branch? }
    См. app/services/subscription_sale.py."""
    if current_user.role == "admin" and not deps.has_permission(current_user, "subscriptions.manage"):
        raise HTTPException(403, "Нужно право «Абонементы: управление» — обратитесь к старшему администратору")
    from app.services.subscription_sale import sell_subscription, SaleError
    from app.services.timeline import timeline_service

    user = _resolve_user(session, user_id)
    user = session.exec(select(User).where(User.id == user.id).with_for_update()).one()
    amount = payload.get("amount")
    try:
        _paid_now = float(payload["paid_now"]) if payload.get("paid_now") not in (None, "") else None
    except (TypeError, ValueError):
        raise HTTPException(400, "«Внесено сейчас» — должно быть число")
    try:
        result = sell_subscription(
            session, user,
            plan_id=str(payload.get("plan_id") or ""),
            method=str(payload.get("payment_method") or ""),
            actor=current_user,
            amount=float(amount) if amount not in (None, "") else None,
            branch=payload.get("branch") or None,
            category_id=payload.get("category_id") or None,
            paid_now=_paid_now,
        )
    except SaleError as e:
        session.rollback()
        raise HTTPException(400, str(e))
    timeline_service.log_event(
        session=session,
        actor_id=current_user.id,
        actor_role=current_user.role,
        target_id=str(user.id),
        target_type="user",
        event_type="subscription_sold",
        description=(f"Продан абонемент «{result['plan']}» за {result['price']:g} ₾ ({result['method']})"
                     + (f", внесено {result['paid_now']:g} ₾, долг {result['debt']:g} ₾" if result.get("debt") else "")
                     + (f", перенесено {result['carried_hours']:g} ч" if result["carried_hours"] else "")
                     + (f", на часы переведено броней: {len(result['converted_bookings'])}" if result["converted_bookings"] else "")),
        metadata=result,
    )
    session.commit()
    return result


# ── Change email (senior_admin / owner only) ─────────────────────────────────
# Excel #47. Email is used as a soft foreign key in legacy tables
# (Booking.user_id, Waitlist.user_id, etc.). This endpoint atomically updates
# User.email plus every row that pins to the old email — so history and balance
# stay attached to the user after the change.

from pydantic import BaseModel as _Pyd


class _ChangeEmailRequest(_Pyd):
    new_email: str


@router.post("/{user_id}/change-email", response_model=UserRead)
def change_user_email(
    *,
    user_id: str,
    session: Session = Depends(get_session),
    payload: _ChangeEmailRequest,
    current_user: User = Depends(deps.require_admin),
) -> Any:
    # Only senior_admin / owner may rename emails — it's a rare privileged op.
    if current_user.role not in ("senior_admin", "owner"):
        raise HTTPException(
            status_code=403,
            detail="Только старший администратор или владелец может менять email пользователя",
        )

    user = _resolve_user(session, user_id)
    _forbid_peer_target(current_user, user)
    old_email = user.email
    new_email = (payload.new_email or "").strip().lower()
    senior_watch.mark(current_user, f"смена почты (входа): {old_email} → {new_email}", client=user, link=new_email)

    if not new_email:
        raise HTTPException(400, "Новый email не может быть пустым")

    # Адрес из OWNER_EMAILS при перезапуске получает права владельца —
    # вписать его может только сам владелец.
    from app.core.config import settings as _settings
    _owner_emails = {e.strip().lower() for e in (_settings.OWNER_EMAILS or "").split(",") if e.strip()}
    if new_email in _owner_emails and current_user.role != "owner":
        raise HTTPException(403, "Этот адрес закреплён за владельцем")

    import re
    if not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", new_email):
        raise HTTPException(400, "Email имеет некорректный формат")

    if new_email == (old_email or "").lower():
        raise HTTPException(400, "Новый email совпадает с текущим")

    existing = session.exec(select(User).where(User.email == new_email)).first()
    if existing and existing.id != user.id:
        raise HTTPException(409, f"Email {new_email} уже используется другим пользователем")

    # ── Cascade-update every table that stores this email as a soft FK ──
    from sqlalchemy import text
    updates: dict[str, int] = {}

    def _bulk(sql: str, label: str) -> None:
        res = session.execute(text(sql), {"old": old_email, "new": new_email})
        updates[label] = int(getattr(res, "rowcount", 0) or 0)

    # Bookings — owner reference via email
    _bulk('UPDATE booking SET user_id = :new WHERE user_id = :old', "booking.user_id")
    # Bookings — cancelled_by audit field
    _bulk('UPDATE booking SET cancelled_by = :new WHERE cancelled_by = :old', "booking.cancelled_by")
    # Waitlist — owner reference via email
    _bulk('UPDATE waitlist SET user_id = :new WHERE user_id = :old', "waitlist.user_id")
    # Cashbox — client_id may be stored as email for unregistered picks
    _bulk(
        'UPDATE cashbox_transactions SET client_id = :new WHERE client_id = :old',
        "cashbox_transactions.client_id",
    )
    # User self-refs. Postgres requires quoting the reserved word "user".
    user_table = '"user"' if session.bind.dialect.name == 'postgresql' else 'user'
    _bulk(
        f'UPDATE {user_table} SET responsible_admin_id = :new WHERE responsible_admin_id = :old',
        "user.responsible_admin_id",
    )
    _bulk(
        f'UPDATE {user_table} SET attracted_by_admin_id = :new WHERE attracted_by_admin_id = :old',
        "user.attracted_by_admin_id",
    )

    user.email = new_email
    user.updated_at = datetime.now()
    session.add(user)

    comment_history = (user.comment_history or []).copy()
    comment_history.append({
        "text": f"Email изменён: {old_email} → {new_email}",
        "author_id": str(current_user.id),
        "author_name": current_user.name or current_user.email,
        "created_at": datetime.now().isoformat(),
        "type": "email_change",
        "old_email": old_email,
        "new_email": new_email,
        "cascade": updates,
    })
    user.comment_history = comment_history

    session.commit()
    session.refresh(user)
    return user


# ── Merge two user accounts ──────────────────────────────────────────────────
# Closes a long-standing duplicate-account problem: the same human can end up
# with both a placeholder Telegram-Login user (`<chat_id>@telegram.unbox`) and
# a regular site account (`real@gmail.com`). Merging consolidates everything
# the user owns onto the keeper and deletes the duplicate.

class _MergeUsersRequest(_Pyd):
    """source: account to absorb (will be deleted).
       target: account to keep (gets all data)."""
    source: str  # email or UUID of the account being absorbed
    target: str  # email or UUID of the account being kept


@router.post("/merge", response_model=UserRead)
def merge_users(
    *,
    session: Session = Depends(get_session),
    payload: _MergeUsersRequest,
    current_user: User = Depends(deps.require_admin),
) -> Any:
    if current_user.role not in ("senior_admin", "owner"):
        raise HTTPException(403, "Только старший администратор или владелец")

    src = _resolve_user(session, payload.source)
    tgt = _resolve_user(session, payload.target)
    if src.id == tgt.id:
        raise HTTPException(400, "Нельзя слить аккаунт сам с собой")
    _forbid_peer_target(current_user, src, tgt)
    senior_watch.mark(current_user, f"склейка аккаунтов: {src.name or src.email} ({src.email}) влит(а) в "
                      f"{tgt.name or tgt.email} ({tgt.email})", client=tgt)
    if current_user.role != "owner":
        # Склейка переносит CRM психолога (клиенты, сессии, заметки) — то же,
        # что restore-crm-data, а его делает только владелец.
        from sqlalchemy import text as _t
        _has_crm = src.role == "specialist" or any(
            session.execute(_t(f"SELECT 1 FROM {tbl} WHERE specialist_id = :s LIMIT 1"), {"s": str(src.id)}).first()
            for tbl in ("therapist_clients", "therapy_sessions", "therapist_notes", "therapist_payments")
        )
        if _has_crm:
            raise HTTPException(403, "У аккаунта есть данные CRM психолога — склеивает только владелец")

    from sqlalchemy import text
    user_table = '"user"' if session.bind.dialect.name == 'postgresql' else 'user'

    moved: dict[str, int] = {}

    def _bulk(sql: str, label: str, params: dict) -> None:
        res = session.execute(text(sql), params)
        moved[label] = int(getattr(res, "rowcount", 0) or 0)

    # 1) Re-point all referencing rows from src → tgt.
    # Bookings (uuid + email)
    _bulk(
        'UPDATE booking SET user_uuid = :t WHERE user_uuid = :s',
        "booking.user_uuid", {"s": src.id, "t": tgt.id},
    )
    _bulk(
        'UPDATE booking SET user_id = :t_email WHERE user_id = :s_email',
        "booking.user_id", {"s_email": src.email, "t_email": tgt.email},
    )
    _bulk(
        'UPDATE booking SET cancelled_by = :t_email WHERE cancelled_by = :s_email',
        "booking.cancelled_by", {"s_email": src.email, "t_email": tgt.email},
    )
    # Waitlist
    _bulk(
        'UPDATE waitlist SET user_uuid = :t WHERE user_uuid = :s',
        "waitlist.user_uuid", {"s": src.id, "t": tgt.id},
    )
    _bulk(
        'UPDATE waitlist SET user_id = :t_email WHERE user_id = :s_email',
        "waitlist.user_id", {"s_email": src.email, "t_email": tgt.email},
    )
    # Cashbox: client_id (email or UUID) + credited_user_id (UUID)
    _bulk(
        'UPDATE cashbox_transactions SET client_id = :t_email WHERE client_id = :s_email',
        "cashbox_transactions.client_id(email)",
        {"s_email": src.email, "t_email": tgt.email},
    )
    _bulk(
        'UPDATE cashbox_transactions SET client_id = :t_uuid WHERE client_id = :s_uuid',
        "cashbox_transactions.client_id(uuid)",
        {"s_uuid": str(src.id), "t_uuid": str(tgt.id)},
    )
    _bulk(
        'UPDATE cashbox_transactions SET credited_user_id = :t WHERE credited_user_id = :s',
        "cashbox_transactions.credited_user_id",
        {"s": str(src.id), "t": str(tgt.id)},
    )
    # Notifications
    _bulk(
        'UPDATE notifications SET recipient_id = :t WHERE recipient_id = :s',
        "notifications.recipient_id", {"s": str(src.id), "t": str(tgt.id)},
    )
    # Psy-CRM data (therapist_* tables use specialist_id == user.id).
    # Without these, a merge leaves clients/sessions/payments/notes
    # orphaned under the absorbed UUID and they vanish from CRM. Was
    # exactly the trap that bit koren.nikolas when his Telegram got
    # mis-bound to a sibling account.
    _bulk(
        'UPDATE therapist_clients SET specialist_id = :t WHERE specialist_id = :s',
        "therapist_clients.specialist_id", {"s": str(src.id), "t": str(tgt.id)},
    )
    _bulk(
        'UPDATE therapy_sessions SET specialist_id = :t WHERE specialist_id = :s',
        "therapy_sessions.specialist_id", {"s": str(src.id), "t": str(tgt.id)},
    )
    _bulk(
        'UPDATE therapist_payments SET specialist_id = :t WHERE specialist_id = :s',
        "therapist_payments.specialist_id", {"s": str(src.id), "t": str(tgt.id)},
    )
    _bulk(
        'UPDATE therapist_notes SET specialist_id = :t WHERE specialist_id = :s',
        "therapist_notes.specialist_id", {"s": str(src.id), "t": str(tgt.id)},
    )
    # User self-refs (responsible / attracted admin links by email)
    _bulk(
        f'UPDATE {user_table} SET responsible_admin_id = :t_email WHERE responsible_admin_id = :s_email',
        "user.responsible_admin_id", {"s_email": src.email, "t_email": tgt.email},
    )
    _bulk(
        f'UPDATE {user_table} SET attracted_by_admin_id = :t_email WHERE attracted_by_admin_id = :s_email',
        "user.attracted_by_admin_id", {"s_email": src.email, "t_email": tgt.email},
    )

    # 2) Carry over scalar/JSON fields where the target is empty.
    if not tgt.telegram_id and src.telegram_id:
        tgt.telegram_id = src.telegram_id
    if not tgt.google_id and src.google_id:
        tgt.google_id = src.google_id
    if not tgt.phone and src.phone:
        tgt.phone = src.phone
    if not tgt.avatar_url and src.avatar_url:
        tgt.avatar_url = src.avatar_url
    if not tgt.name and src.name:
        tgt.name = src.name
    # Sum balances; src can be negative (debt) — we honour that.
    from app.services import wallet as _wallet
    if abs(float(src.balance or 0)) >= 0.01:
        _wallet.apply(session, tgt, float(src.balance or 0), reason="merge",
                      description=f"Слияние баланса из {src.email}", actor=current_user)
    # Take the higher credit limit / personal discount
    tgt.credit_limit = max(float(tgt.credit_limit or 0), float(src.credit_limit or 0))
    tgt.personal_discount_percent = max(
        int(tgt.personal_discount_percent or 0),
        int(src.personal_discount_percent or 0),
    )
    # Subscription: keep target's, fall back to src's
    if not tgt.subscription and src.subscription:
        tgt.subscription = src.subscription
    # Append history lists
    if src.comment_history:
        tgt.comment_history = (tgt.comment_history or []) + list(src.comment_history)
    if src.admin_tasks:
        tgt.admin_tasks = (tgt.admin_tasks or []) + list(src.admin_tasks)
    if getattr(src, "discount_history", None):
        tgt.discount_history = (tgt.discount_history or []) + list(src.discount_history)
    # Tags union
    if src.tags:
        tgt.tags = sorted(set((tgt.tags or []) + list(src.tags)))

    # 3) Drop telegram_id from src first (avoids any unique-collision
    # downstream if we ever add a unique constraint).
    src.telegram_id = None
    src.email = f"merged-into-{tgt.id}-{src.id}@deleted.unbox"  # unique placeholder
    session.add(src)

    # 4) Audit on the keeper.
    audit = (tgt.comment_history or []).copy()
    audit.append({
        "text": f"Слияние аккаунта {src.email if not src.email.startswith('merged-into-') else '(deleted source)'} → {tgt.email}",
        "author_id": str(current_user.id),
        "author_name": current_user.name or current_user.email,
        "created_at": datetime.now().isoformat(),
        "type": "user_merge",
        "absorbed_id": str(src.id),
        "moved": moved,
    })
    tgt.comment_history = audit
    tgt.updated_at = datetime.now()
    session.add(tgt)
    session.flush()

    # 5) Delete the absorbed user.
    session.delete(src)
    session.commit()
    session.refresh(tgt)
    return tgt


# ── Restore orphaned Psy-CRM data ────────────────────────────────────────────
# When a user gets re-created (e.g. Telegram linked to the wrong sibling
# account, then corrected), their therapist_* rows keep the *old* user_id
# as specialist_id and fall out of reach — the CRM filters by the new
# user_id and finds nothing. `merge` can't rescue it because the source
# isn't a user anymore, it's a bare UUID in the CRM tables.
#
# This endpoint re-points all CRM rows from a raw specialist_id to the
# current user. Owner-only, reversible by calling it again with the
# arguments swapped.

class _RestoreCrmRequest(_Pyd):
    """source_specialist_id: the orphaned UUID (no matching user row).
       target_user_id: the live user whose CRM this data should appear in."""
    source_specialist_id: str
    target_user_id: str


@router.post("/restore-crm-data")
def restore_orphaned_crm(
    *,
    session: Session = Depends(get_session),
    payload: _RestoreCrmRequest,
    current_user: User = Depends(deps.require_admin),
) -> Any:
    # Аудит 23.10: перенос CRM (клиенты, сессии, заметки психолога) — только
    # владелец и только с «осиротевшего» id. Раньше старший админ мог забрать
    # себе базу живого специалиста.
    if current_user.role != "owner":
        raise HTTPException(403, "Перенос CRM-данных делает только владелец")

    # Validate UUIDs and target user
    try:
        src_id = str(UUID(payload.source_specialist_id))
        tgt_id = str(UUID(payload.target_user_id))
    except ValueError:
        raise HTTPException(400, "Некорректный UUID")

    if src_id == tgt_id:
        raise HTTPException(400, "source и target совпадают")

    tgt = session.get(User, UUID(tgt_id))
    if not tgt:
        raise HTTPException(404, f"Целевой пользователь не найден: {tgt_id}")
    if session.get(User, UUID(src_id)) is not None:
        raise HTTPException(409, "Источник — живой аккаунт. Переносить можно только данные удалённого аккаунта")

    from sqlalchemy import text
    moved: dict[str, int] = {}

    def _bulk(sql: str, label: str) -> None:
        res = session.execute(text(sql), {"s": src_id, "t": tgt_id})
        moved[label] = int(getattr(res, "rowcount", 0) or 0)

    _bulk(
        "UPDATE therapist_clients  SET specialist_id = :t WHERE specialist_id = :s",
        "therapist_clients",
    )
    _bulk(
        "UPDATE therapy_sessions   SET specialist_id = :t WHERE specialist_id = :s",
        "therapy_sessions",
    )
    _bulk(
        "UPDATE therapist_payments SET specialist_id = :t WHERE specialist_id = :s",
        "therapist_payments",
    )
    _bulk(
        "UPDATE therapist_notes    SET specialist_id = :t WHERE specialist_id = :s",
        "therapist_notes",
    )

    # Audit the operation on the recipient.
    audit = (tgt.comment_history or []).copy()
    audit.append({
        "text": f"Восстановление CRM: перенесены записи от specialist_id={src_id}",
        "author_id": str(current_user.id),
        "author_name": current_user.name or current_user.email,
        "created_at": datetime.now().isoformat(),
        "type": "crm_restore",
        "source_specialist_id": src_id,
        "moved": moved,
    })
    tgt.comment_history = audit
    tgt.updated_at = datetime.now()
    session.add(tgt)
    session.commit()

    return {
        "ok": True,
        "source_specialist_id": src_id,
        "target_user_id": tgt_id,
        "moved": moved,
    }
