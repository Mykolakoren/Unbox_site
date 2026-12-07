"""Admin Tasks — доска задач команды и должности.

07.12.2026: о каждом значимом изменении задачи бот пишет в Telegram
(services/task_notify.py). Сообщения собираются сразу, а уходят в фоне — экран
не ждёт Telegram. Ответственным может быть должность (StaffPosition).
"""
from typing import List, Optional
from datetime import datetime
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlmodel import Session, select
from pydantic import BaseModel
from app.api import deps
from app.db.session import get_session
from app.models.user import User
from app.models.admin_task import (
    AdminTask, AdminTaskCreate, AdminTaskRead, AdminTaskUpdate,
    AdminTaskComment, AdminTaskCommentCreate, AdminTaskCommentRead,
    StaffPosition, StaffPositionCreate, StaffPositionRead, StaffPositionUpdate,
)
from app.services import task_notify

router = APIRouter()

POSITION_MANAGERS = {"owner", "senior_admin"}


# ── Должности ─────────────────────────────────────────────────────────────────
# Объявлены ДО «/{task_id}»: иначе адрес «/positions» сервер примет за id задачи.

def _require_position_manager(user: User) -> None:
    if user.role not in POSITION_MANAGERS:
        raise HTTPException(403, "Должности меняют владелец и старший администратор")
    from app.services import senior_watch
    senior_watch.mark(user, "изменены должности в задачах команды")


def _clean_holders(session: Session, raw_ids: List[str]) -> List[str]:
    """Только действующие сотрудники, без повторов."""
    out: List[str] = []
    for raw in raw_ids or []:
        user = task_notify.user_by_id(session, raw)
        if user is None or not task_notify.is_team_member(user):
            raise HTTPException(400, "На должность можно поставить только действующего сотрудника")
        if str(user.id) not in out:
            out.append(str(user.id))
    return out


@router.get("/positions", response_model=List[StaffPositionRead])
def list_positions(
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
):
    return task_notify.positions(session)


@router.post("/positions", response_model=StaffPositionRead)
def create_position(
    data: StaffPositionCreate,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
):
    _require_position_manager(current_user)
    title = (data.title or "").strip()
    if not title:
        raise HTTPException(400, "Назовите должность")
    existing = task_notify.positions(session)
    if any((p.title or "").strip().lower() == title.lower() for p in existing):
        raise HTTPException(400, "Такая должность уже есть")
    pos = StaffPosition(
        title=title,
        holder_ids=_clean_holders(session, data.holder_ids),
        sort_order=max([p.sort_order for p in existing], default=-1) + 1,
    )
    session.add(pos)
    session.commit()
    session.refresh(pos)
    newcomers = [u for u in task_notify.holders(session, pos)]
    background_tasks.add_task(
        task_notify.deliver,
        task_notify.safe_plan(task_notify.plan_position_joined, session, pos, newcomers, current_user),
    )
    return pos


@router.patch("/positions/{position_id}", response_model=StaffPositionRead)
def update_position(
    position_id: str,
    data: StaffPositionUpdate,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
):
    _require_position_manager(current_user)
    pos = task_notify.position_by_id(session, position_id)
    if pos is None:
        raise HTTPException(404, "Должность не найдена")
    changes = data.model_dump(exclude_unset=True)
    newcomers: List[User] = []

    if "title" in changes:
        title = (changes["title"] or "").strip()
        if not title:
            raise HTTPException(400, "Назовите должность")
        if any(p.id != pos.id and (p.title or "").strip().lower() == title.lower()
               for p in task_notify.positions(session)):
            raise HTTPException(400, "Такая должность уже есть")
        if title != pos.title:
            pos.title = title
            # название должности записано и в задачах — обновляем его там
            for task in session.exec(select(AdminTask).where(AdminTask.position_id == pos.id)).all():
                task.position_name = title
                session.add(task)

    if "holder_ids" in changes:
        before = [str(x) for x in (pos.holder_ids or [])]
        after = _clean_holders(session, changes["holder_ids"] or [])
        removed = set(before) - set(after)
        if removed:
            # Человек ушёл с должности: её открытые задачи, которые он взял,
            # возвращаются всей должности — их увидит тот, кто пришёл на смену.
            for task in session.exec(select(AdminTask).where(
                AdminTask.position_id == pos.id, AdminTask.status != "DONE",
            )).all():
                if task.assignee_id and str(task.assignee_id) in removed:
                    task.assignee_id = None
                    task.assignee_name = None
                    if task.status == "IN_PROGRESS":
                        task.status = "TODO"
                    task.updated_at = datetime.now()
                    session.add(task)
        pos.holder_ids = after
        newcomers = [u for u in (task_notify.user_by_id(session, x) for x in after if x not in before) if u]

    session.add(pos)
    session.commit()
    session.refresh(pos)
    if newcomers:
        background_tasks.add_task(
            task_notify.deliver,
            task_notify.safe_plan(task_notify.plan_position_joined, session, pos, newcomers, current_user),
        )
    return pos


@router.delete("/positions/{position_id}")
def delete_position(
    position_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
):
    _require_position_manager(current_user)
    pos = task_notify.position_by_id(session, position_id)
    if pos is None:
        raise HTTPException(404, "Должность не найдена")
    open_count = len(session.exec(select(AdminTask).where(
        AdminTask.position_id == pos.id, AdminTask.status != "DONE",
    )).all())
    if open_count:
        raise HTTPException(
            409, f"На должности открытых задач: {open_count}. Сначала передайте их или закройте.",
        )
    pos.archived_at = datetime.now()
    session.add(pos)
    session.commit()
    return {"ok": True}


# ── Задачи ────────────────────────────────────────────────────────────────────

@router.get("/", response_model=List[AdminTaskRead])
def list_tasks(
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
    status: Optional[str] = Query(None),
    assignee_id: Optional[str] = Query(None),
    priority: Optional[str] = Query(None),
    mine: bool = Query(False),
):
    """List all admin tasks with optional filters.

    mine=true — «мои»: я исполнитель или задача на моей должности и её ещё
    никто не взял."""
    stmt = select(AdminTask).order_by(AdminTask.sort_order, AdminTask.created_at.desc())

    if status:
        stmt = stmt.where(AdminTask.status == status)
    if assignee_id:
        stmt = stmt.where(AdminTask.assignee_id == assignee_id)
    if priority:
        stmt = stmt.where(AdminTask.priority == priority)

    rows = session.exec(stmt).all()
    if mine:
        my_positions = task_notify.position_ids_of(session, current_user)
        rows = [t for t in rows if task_notify.is_mine(t, current_user, my_positions)]
    return rows


@router.post("/", response_model=AdminTaskRead)
def create_task(
    data: AdminTaskCreate,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
):
    """Create a new admin task."""
    try:
        task, created = task_notify.create_task(session, current_user, data.model_dump())
    except task_notify.TaskError as e:
        raise HTTPException(400, str(e))
    if created:
        background_tasks.add_task(
            task_notify.deliver,
            task_notify.safe_plan(task_notify.plan_created, session, task, current_user),
        )
    return task


@router.get("/{task_id}", response_model=AdminTaskRead)
def get_task(
    task_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
):
    task = session.get(AdminTask, task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    return task


@router.patch("/{task_id}", response_model=AdminTaskRead)
def update_task(
    task_id: str,
    data: AdminTaskUpdate,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
):
    """Update task fields (partial update)."""
    task = session.get(AdminTask, task_id)
    if not task:
        raise HTTPException(404, "Task not found")

    try:
        outs, _ = task_notify.apply_update(session, task, data.model_dump(exclude_unset=True), current_user)
    except task_notify.TaskError as e:
        raise HTTPException(400, str(e))
    background_tasks.add_task(task_notify.deliver, outs)
    return task


@router.delete("/{task_id}")
def delete_task(
    task_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
):
    task = session.get(AdminTask, task_id)
    if not task:
        raise HTTPException(404, "Task not found")

    # Delete comments too
    comments = session.exec(
        select(AdminTaskComment).where(AdminTaskComment.task_id == task_id)
    ).all()
    for c in comments:
        session.delete(c)

    session.delete(task)
    session.commit()
    return {"ok": True}


class ReorderItem(BaseModel):
    id: str
    sort_order: int
    status: Optional[str] = None


class ReorderRequest(BaseModel):
    items: List[ReorderItem]


@router.patch("/batch/reorder")
def reorder_tasks(
    data: ReorderRequest,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
):
    """Batch update sort_order (and optionally status) for multiple tasks."""
    outs: list = []
    for item in data.items:
        task = session.get(AdminTask, item.id)
        if not task:
            continue
        if item.status and item.status != task.status:
            # смена колонки — то же событие, что и смена статуса в карточке
            try:
                more, _ = task_notify.apply_update(
                    session, task, {"sort_order": item.sort_order, "status": item.status}, current_user,
                )
            except task_notify.TaskError as e:
                raise HTTPException(400, str(e))
            outs += more
        else:
            task.sort_order = item.sort_order
            session.add(task)
    session.commit()
    background_tasks.add_task(task_notify.deliver, outs)
    return {"ok": True, "updated": len(data.items)}


# ── Comments ──────────────────────────────────────────────────────────────────

@router.get("/{task_id}/comments", response_model=List[AdminTaskCommentRead])
def list_comments(
    task_id: str,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
):
    return session.exec(
        select(AdminTaskComment)
        .where(AdminTaskComment.task_id == task_id)
        .order_by(AdminTaskComment.created_at.desc())
    ).all()


@router.post("/{task_id}/comments", response_model=AdminTaskCommentRead)
def add_comment(
    task_id: str,
    data: AdminTaskCommentCreate,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.require_admin),
):
    task = session.get(AdminTask, task_id)
    if not task:
        raise HTTPException(404, "Task not found")

    comment = AdminTaskComment(
        task_id=task_id,
        text=data.text,
        author_id=str(current_user.id),
        author_name=current_user.name,
    )
    session.add(comment)
    session.commit()
    session.refresh(comment)
    background_tasks.add_task(
        task_notify.deliver,
        task_notify.safe_plan(task_notify.plan_comment, session, task, data.text, current_user),
    )
    return comment
