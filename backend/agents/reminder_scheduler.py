import logging
import re
import sqlite3
import uuid

from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


# Use the same database as the workflow engine.
DB_PATH = Path(__file__).resolve().parent.parent / "lifeadmin.db"

TIMEZONE = ZoneInfo("Asia/Kolkata")

logger = logging.getLogger("lifeadmin.reminders")


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _has_unique_constraint(conn, expected_columns: tuple[str, ...]) -> bool:
    """Check whether a table has a unique index on the given columns."""

    indexes = conn.execute(
        "PRAGMA index_list(reminders)"
    ).fetchall()

    for index in indexes:
        if not index["unique"]:
            continue

        index_name = index["name"].replace('"', '""')
        columns = conn.execute(
            f'PRAGMA index_info("{index_name}")'
        ).fetchall()

        actual_columns = tuple(column["name"] for column in columns)

        if actual_columns == expected_columns:
            return True

    return False


def _migrate_reminder_uniqueness(conn):
    """
    Change reminder uniqueness from:
        (task_id, due_date, remind_before_days)

    to:
        (user_id, task_id, due_date, remind_before_days)

    Existing reminder records and additional columns are preserved.
    """

    table_info = conn.execute(
        "PRAGMA table_info(reminders)"
    ).fetchall()

    columns = [row["name"] for row in table_info]

    table_record = conn.execute("""
        SELECT sql
        FROM sqlite_master
        WHERE type = 'table'
          AND name = 'reminders'
    """).fetchone()

    if not table_record or not table_record["sql"]:
        raise RuntimeError(
            "Could not inspect the existing reminders table."
        )

    original_sql = table_record["sql"]

    migrated_sql = re.sub(
        r"UNIQUE\s*\(\s*task_id\s*,\s*due_date\s*,\s*remind_before_days\s*\)",
        "UNIQUE(user_id, task_id, due_date, remind_before_days)",
        original_sql,
        count=1,
        flags=re.IGNORECASE
    )

    if migrated_sql == original_sql:
        raise RuntimeError(
            "The existing reminders table has an unexpected "
            "uniqueness definition. No migration was performed."
        )

    migrated_sql = re.sub(
        r"^\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
        r'(?:"reminders"|reminders)\b',
        "CREATE TABLE reminders_new",
        migrated_sql,
        count=1,
        flags=re.IGNORECASE
    )

    if "CREATE TABLE reminders_new" not in migrated_sql:
        raise RuntimeError(
            "Could not prepare the reminders table migration."
        )

    # Preserve explicitly-created indexes.
    existing_indexes = conn.execute("""
        SELECT sql
        FROM sqlite_master
        WHERE type = 'index'
          AND tbl_name = 'reminders'
          AND sql IS NOT NULL
    """).fetchall()

    conn.execute("DROP TABLE IF EXISTS reminders_new")
    conn.execute(migrated_sql)

    quoted_columns = ", ".join(
        '"' + column.replace('"', '""') + '"'
        for column in columns
    )

    conn.execute(
        f"""
        INSERT INTO reminders_new ({quoted_columns})
        SELECT {quoted_columns}
        FROM reminders
        """
    )

    conn.execute("DROP TABLE reminders")
    conn.execute(
        "ALTER TABLE reminders_new RENAME TO reminders"
    )

    # Recreate explicit indexes after the table has been renamed.
    for index in existing_indexes:
        conn.execute(index["sql"])


def _ensure_reminder_columns(conn) -> None:
    """Safely add optional relational columns to existing reminders tables."""
    columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(reminders)").fetchall()
    }
    if "bill_id" not in columns:
        conn.execute("ALTER TABLE reminders ADD COLUMN bill_id TEXT")
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_reminders_bill_id
        ON reminders(bill_id)
        WHERE bill_id IS NOT NULL
        """
    )


def initialize_reminder_table():
    """Create or safely migrate the reminder storage table."""

    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reminders (
                reminder_id TEXT PRIMARY KEY,
                task_id TEXT,
                user_id TEXT NOT NULL,
                provider TEXT NOT NULL,
                due_date TEXT NOT NULL,
                remind_before_days INTEGER NOT NULL,
                scheduled_at TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                bill_id TEXT,
                UNIQUE(user_id, task_id, due_date, remind_before_days)
            )
        """)

        desired_unique_columns = (
            "user_id",
            "task_id",
            "due_date",
            "remind_before_days"
        )

        if _has_unique_constraint(conn, desired_unique_columns):
            _ensure_reminder_columns(conn)
            return

        old_unique_columns = (
            "task_id",
            "due_date",
            "remind_before_days"
        )

        if _has_unique_constraint(conn, old_unique_columns):
            _migrate_reminder_uniqueness(conn)
            _ensure_reminder_columns(conn)
            return

        raise RuntimeError(
            "The reminders table does not have the expected "
            "unique constraint. Manual inspection is required."
        )


def schedule_bill_reminder(
    due_date: str,
    remind_before_days: int | None,
    task_id: str,
    provider: str,
    user_id: str = "test_user",
    notification_time: str = "09:00",
    bill_id: str | None = None,
    reminder_date: str | None = None,
) -> dict[str, Any]:
    """
    Store a bill reminder in the local reminder queue.

    Supports either an explicit reminder_date (YYYY-MM-DD) or
    a positive integer remind_before_days offset from due_date.

    This does not send a notification. A separate worker
    and notification integration are required.
    """

    if not isinstance(due_date, str):
        raise ValueError("Due date must be a YYYY-MM-DD string.")

    try:
        parsed_due_date = date.fromisoformat(due_date.strip())
    except ValueError:
        raise ValueError("Invalid due date. Use YYYY-MM-DD.")

    if not task_id or not provider or not user_id:
        raise ValueError("Task ID, provider and user ID are required.")

    try:
        parsed_time = time.fromisoformat(notification_time)
    except ValueError:
        raise ValueError("Invalid notification time. Use HH:MM.")

    if parsed_time.tzinfo is not None:
        raise ValueError("Notification time must not include a timezone.")

    if reminder_date is not None:
        if not isinstance(reminder_date, str):
            raise ValueError("Reminder date must be a YYYY-MM-DD string.")
        try:
            parsed_reminder_date = date.fromisoformat(reminder_date.strip())
        except ValueError:
            raise ValueError("Invalid reminder date. Use YYYY-MM-DD.")

        if parsed_reminder_date > parsed_due_date:
            return {
                "status": "NEEDS_USER_INPUT",
                "message": (
                    "The reminder date cannot be after the bill due date. "
                    "Choose a reminder date on or before the due date."
                ),
                "due_date": parsed_due_date.isoformat(),
                "reminder_date": parsed_reminder_date.isoformat(),
            }

        effective_days = (parsed_due_date - parsed_reminder_date).days
    else:
        if (
            not isinstance(remind_before_days, int)
            or isinstance(remind_before_days, bool)
            or remind_before_days <= 0
        ):
            raise ValueError("Reminder interval must be a positive integer.")

        effective_days = remind_before_days
        parsed_reminder_date = parsed_due_date - timedelta(days=effective_days)

    scheduled_datetime = datetime.combine(
        parsed_reminder_date,
        parsed_time,
        tzinfo=TIMEZONE
    )

    now = datetime.now(TIMEZONE)

    if scheduled_datetime <= now:
        return {
            "status": "NEEDS_USER_INPUT",
            "message": (
                "The calculated reminder time is in the past. "
                "Choose a future reminder time or due date."
            ),
            "due_date": parsed_due_date.isoformat(),
            "reminder_date": parsed_reminder_date.isoformat()
        }

    initialize_reminder_table()

    reminder_id = str(uuid.uuid4())
    created_at = now.isoformat()
    clean_bill_id = (
        bill_id.strip()
        if isinstance(bill_id, str) and bill_id.strip()
        else None
    )

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("""
                INSERT OR IGNORE INTO reminders (
                    reminder_id,
                    task_id,
                    user_id,
                    provider,
                    due_date,
                    remind_before_days,
                    scheduled_at,
                    status,
                    created_at,
                    bill_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                reminder_id,
                task_id,
                user_id,
                provider.upper(),
                parsed_due_date.isoformat(),
                effective_days,
                scheduled_datetime.isoformat(),
                "QUEUED",
                created_at,
                clean_bill_id,
            ))

            row = conn.execute("""
                SELECT * FROM reminders
                WHERE user_id = ?
                  AND task_id = ?
                  AND due_date = ?
                  AND remind_before_days = ?
            """, (
                user_id,
                task_id,
                parsed_due_date.isoformat(),
                effective_days,
            )).fetchone()

            if row is None:
                raise RuntimeError("Reminder could not be saved or retrieved.")

            # If an idempotent retry hit an existing row without bill_id, attach it safely.
            if clean_bill_id and not row["bill_id"]:
                conn.execute(
                    "UPDATE reminders SET bill_id = ? WHERE reminder_id = ?",
                    (clean_bill_id, row["reminder_id"]),
                )
                row = conn.execute(
                    "SELECT * FROM reminders WHERE reminder_id = ?",
                    (row["reminder_id"],),
                ).fetchone()

            conn.commit()
        except Exception:
            conn.rollback()
            raise

    logger.info(
        "Bill reminder scheduled: reminder_id=%s bill_id=%s user_id=%s scheduled_at=%s",
        row["reminder_id"],
        row["bill_id"],
        user_id,
        row["scheduled_at"],
    )

    return {
        "status": "QUEUED",
        "reminder_id": row["reminder_id"],
        "bill_id": row["bill_id"],
        "provider": row["provider"],
        "due_date": row["due_date"],
        "reminder_date": parsed_reminder_date.isoformat(),
        "remind_before_days": row["remind_before_days"],
        "scheduled_at": row["scheduled_at"],
        "timezone": "Asia/Kolkata",
        "notification_status": "NOT_SENT",
        "message": (
            "Reminder saved in the local queue. "
            "No notification has been sent."
        )
    }


def get_reminder(reminder_id: str) -> dict[str, Any] | None:
    initialize_reminder_table()

    with get_connection() as conn:
        row = conn.execute("""
            SELECT * FROM reminders
            WHERE reminder_id = ?
        """, (reminder_id,)).fetchone()

    return dict(row) if row else None


def get_pending_reminders() -> list[dict[str, Any]]:
    """Return reminders waiting in the local queue."""

    initialize_reminder_table()

    with get_connection() as conn:
        rows = conn.execute("""
            SELECT * FROM reminders
            WHERE status = 'QUEUED'
            ORDER BY scheduled_at ASC
        """).fetchall()

    return [dict(row) for row in rows]
