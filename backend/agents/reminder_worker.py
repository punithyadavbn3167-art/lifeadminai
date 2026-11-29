
import sqlite3

from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from agents.reminder_scheduler import initialize_reminder_table
from agents.notification_service import deliver_ready_reminders


DB_PATH = Path(__file__).resolve().parent.parent / "lifeadmin.db"
TIMEZONE = ZoneInfo("Asia/Kolkata")


def process_due_reminders() -> dict[str, Any]:
    """
    Find reminders whose scheduled time has arrived.

    Moves them from QUEUED to READY_TO_NOTIFY.
    Does not send notifications by itself.
    """
    initialize_reminder_table()

    now = datetime.now(TIMEZONE).isoformat()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    try:
        # Prevent two workers from claiming the same reminders.
        conn.execute("BEGIN IMMEDIATE")

        rows = conn.execute("""
            SELECT *
            FROM reminders
            WHERE status = 'QUEUED'
              AND scheduled_at <= ?
            ORDER BY scheduled_at ASC
        """, (now,)).fetchall()

        ready_reminders = []

        for row in rows:
            updated = conn.execute("""
                UPDATE reminders
                SET status = 'READY_TO_NOTIFY'
                WHERE reminder_id = ?
                  AND status = 'QUEUED'
            """, (row["reminder_id"],))

            if updated.rowcount == 1:
                ready_reminders.append(dict(row))

        conn.commit()

        return {
            "status": "SUCCESS",
            "checked_at": now,
            "ready_count": len(ready_reminders),
            "reminders": ready_reminders,
            "notification_status": "NOT_SENT"
        }

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


def get_ready_reminders() -> list[dict[str, Any]]:
    """Retrieve reminders waiting for notification delivery."""

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    try:
        rows = conn.execute("""
            SELECT *
            FROM reminders
            WHERE status = 'READY_TO_NOTIFY'
            ORDER BY scheduled_at ASC
        """).fetchall()

        return [dict(row) for row in rows]

    finally:
        conn.close()


def process_and_deliver_due_reminders() -> dict[str, Any]:
    """
    Process due reminders and pass ready reminders to the
    notification service.

    The notification service handles recipient checks,
    delivery attempts, retries, and notification history.
    """

    processing_result = process_due_reminders()

    delivery_result = deliver_ready_reminders()

    return {
        "status": "SUCCESS",
        "checked_at": processing_result["checked_at"],
        "newly_ready_count": processing_result["ready_count"],
        "delivery": delivery_result
    }
