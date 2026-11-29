
from fastapi import APIRouter, Depends, HTTPException, Query

from auth.dependencies import get_current_user
from agents.notification_service import (
    get_connection,
    get_notification_history,
    initialize_notification_tables
)

router = APIRouter(
    prefix="/notifications",
    tags=["Notifications"]
)


@router.get("/reminders")
def list_reminders(
    status: str | None = Query(default=None),
    user_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    auth_uid = current_user["user_id"]
    if user_id is not None and user_id.strip() and user_id.strip() != auth_uid:
        raise HTTPException(
            status_code=403,
            detail="Cannot view another user's reminders.",
        )

    initialize_notification_tables()

    where_clauses = ["user_id = ?"]
    parameters: list = [auth_uid]

    if status:
        where_clauses.append("status = ?")
        parameters.append(status.strip().upper())

    where_sql = " WHERE " + " AND ".join(where_clauses)

    query = (
        f"SELECT * FROM reminders{where_sql} "
        "ORDER BY created_at DESC LIMIT ? OFFSET ?"
    )
    query_params = [*parameters, limit, offset]

    with get_connection() as conn:
        rows = conn.execute(
            query,
            query_params
        ).fetchall()

        count_query = f"SELECT COUNT(*) FROM reminders{where_sql}"

        total = conn.execute(
            count_query,
            parameters
        ).fetchone()[0]

    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "reminders": [dict(row) for row in rows]
    }


@router.get("/reminders/{reminder_id}")
def get_reminder_details(
    reminder_id: str,
    current_user: dict = Depends(get_current_user),
):

    initialize_notification_tables()

    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT *
            FROM reminders
            WHERE reminder_id = ?
            """,
            (reminder_id,)
        ).fetchone()

    if not row:
        raise HTTPException(
            status_code=404,
            detail="Reminder not found."
        )

    if row["user_id"] != current_user["user_id"]:
        raise HTTPException(
            status_code=403,
            detail="Reminder does not belong to this user."
        )

    return dict(row)


@router.get("/reminders/{reminder_id}/history")
def get_reminder_history(
    reminder_id: str,
    current_user: dict = Depends(get_current_user),
):

    initialize_notification_tables()

    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT reminder_id, user_id
            FROM reminders
            WHERE reminder_id = ?
            """,
            (reminder_id,)
        ).fetchone()

    if not row:
        raise HTTPException(
            status_code=404,
            detail="Reminder not found."
        )

    if row["user_id"] != current_user["user_id"]:
        raise HTTPException(
            status_code=403,
            detail="Reminder does not belong to this user."
        )

    history = get_notification_history(reminder_id)

    return {
        "reminder_id": reminder_id,
        "attempt_count": len(history),
        "history": history
    }
