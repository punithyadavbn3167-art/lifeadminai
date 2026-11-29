
from fastapi import APIRouter, HTTPException, Query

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
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0)
):
    """
    List reminders with optional status filtering.
    """

    initialize_notification_tables()

    query = "SELECT * FROM reminders"
    parameters = []

    if status:
        query += " WHERE status = ?"
        parameters.append(status.strip().upper())

    query += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
    parameters.extend([limit, offset])

    with get_connection() as conn:
        rows = conn.execute(
            query,
            parameters
        ).fetchall()

        count_query = "SELECT COUNT(*) FROM reminders"
        count_parameters = []

        if status:
            count_query += " WHERE status = ?"
            count_parameters.append(status.strip().upper())

        total = conn.execute(
            count_query,
            count_parameters
        ).fetchone()[0]

    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "reminders": [dict(row) for row in rows]
    }


@router.get("/reminders/{reminder_id}")
def get_reminder_details(reminder_id: str):
    """
    Retrieve one reminder.
    """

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

    return dict(row)


@router.get("/reminders/{reminder_id}/history")
def get_reminder_history(reminder_id: str):
    """
    Retrieve all notification delivery attempts for a reminder.
    """

    initialize_notification_tables()

    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT reminder_id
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

    history = get_notification_history(reminder_id)

    return {
        "reminder_id": reminder_id,
        "attempt_count": len(history),
        "history": history
    }
