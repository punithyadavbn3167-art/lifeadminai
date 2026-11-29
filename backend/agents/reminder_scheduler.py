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


def find_matching_reminders_for_cancel(
    user_id: str,
    *,
    reminder_id: str | None = None,
    bill_id: str | None = None,
    bill_due_date: str | None = None,
    category: str | None = None,
    provider: str | None = None,
    title_query: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Find active (non-completed, non-cancelled) reminders strictly owned by user_id."""
    clean_user = str(user_id or "").strip()
    if not clean_user:
        raise ValueError("User ID is required.")

    initialize_reminder_table()
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT * FROM reminders
            WHERE user_id = ?
              AND UPPER(COALESCE(status, 'QUEUED')) NOT IN ('COMPLETED', 'CANCELLED')
            ORDER BY scheduled_at ASC, created_at ASC
            LIMIT ?
            """,
            (clean_user, limit),
        ).fetchall()

    candidates = [dict(row) for row in rows]
    if not candidates:
        return []

    if reminder_id:
        clean_rid = str(reminder_id).strip()
        return [r for r in candidates if r.get("reminder_id") == clean_rid]

    if bill_id:
        clean_bid = str(bill_id).strip()
        fk_matches = [r for r in candidates if r.get("bill_id") == clean_bid]
        if fk_matches:
            return fk_matches

        # Fallback only when a reminder has no bill_id FK: match due_date + category/provider.
        cat_l = str(category or "").strip().lower()
        prov_u = str(provider or "").strip().upper()
        due_norm = str(bill_due_date or "")[:10]
        unlinked_matches = []
        for r in candidates:
            if r.get("bill_id"):
                continue
            if due_norm and str(r.get("due_date") or "")[:10] != due_norm:
                continue
            r_prov = str(r.get("provider") or "").strip().upper()
            cat_ok = (not cat_l or cat_l == "utility" or cat_l in r_prov.lower())
            prov_ok = (not prov_u or prov_u in r_prov or r_prov in prov_u)
            if cat_ok or prov_ok:
                unlinked_matches.append(r)
        return unlinked_matches

    clean_prov = str(provider or "").strip().upper()
    clean_cat = str(category or "").strip().lower()
    if clean_prov and clean_cat and clean_prov == clean_cat.upper():
        clean_prov = ""

    filtered = candidates
    if clean_prov:
        prov_hits = [r for r in filtered if clean_prov in str(r.get("provider") or "").upper()]
        if prov_hits:
            filtered = prov_hits
        else:
            filtered = []
    elif clean_cat and clean_cat != "utility":
        cat_hits = [r for r in filtered if clean_cat in str(r.get("provider") or "").lower()]
        filtered = cat_hits
    elif title_query:
        stop = {"my", "the", "a", "an", "this", "that", "its", "old", "related", "linked", "reminder", "reminders", "bill", "cancel", "delete", "remove"}
        tokens = [w for w in str(title_query).lower().split() if w not in stop and len(w) >= 3]
        if tokens:
            q_hits = [
                r
                for r in filtered
                if any(tok in str(r.get("provider") or "").lower() for tok in tokens)
            ]
            filtered = q_hits

    return filtered


def cancel_reminder_record(
    user_id: str,
    reminder_id: str,
    *,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Cancel an owned reminder (status='CANCELLED'), optionally inside an external transaction."""
    clean_user = str(user_id or "").strip()
    clean_rid = str(reminder_id or "").strip()
    if not clean_user:
        raise ValueError("User ID is required.")
    if not clean_rid:
        raise ValueError("Reminder ID is required.")

    initialize_reminder_table()

    def _run(db_conn: sqlite3.Connection) -> dict[str, Any]:
        existing = db_conn.execute(
            "SELECT * FROM reminders WHERE reminder_id = ?",
            (clean_rid,),
        ).fetchone()
        if existing is None:
            raise LookupError("Reminder not found.")
        if existing["user_id"] != clean_user:
            raise PermissionError("Reminder does not belong to this user.")
        if str(existing["status"] or "").upper() == "CANCELLED":
            res = dict(existing)
            res["already_cancelled"] = True
            return res

        db_conn.execute(
            """
            UPDATE reminders
            SET status = 'CANCELLED',
                processing_started_at = NULL,
                retry_at = NULL
            WHERE reminder_id = ? AND user_id = ?
            """,
            (clean_rid, clean_user),
        )
        updated = db_conn.execute(
            "SELECT * FROM reminders WHERE reminder_id = ?",
            (clean_rid,),
        ).fetchone()
        res = dict(updated)
        res["already_cancelled"] = False
        return res

    if conn is not None:
        return _run(conn)

    with get_connection() as own_conn:
        own_conn.execute("BEGIN IMMEDIATE")
        try:
            res = _run(own_conn)
            own_conn.commit()
            return res
        except Exception:
            own_conn.rollback()
            raise


def handle_reminder_task(
    task: dict[str, Any],
    context: dict[str, Any],
) -> dict[str, Any]:
    """Specialist execution handler for Reminder Agent operations (cancel_reminder)."""
    if not isinstance(task, dict):
        raise ValueError("Task payload must be a dictionary.")

    workflow_task_id = task.get("task_id")
    intent = str(task.get("intent") or "").strip().lower()
    entities = dict(task.get("entities") or task.get("details") or {})
    user_id = str(context.get("user_id") or "").strip()

    if not user_id:
        return {
            "status": "NEEDS_USER_INPUT",
            "task_id": workflow_task_id,
            "message": "User identity is required to modify reminders.",
        }

    if intent != "cancel_reminder":
        return {
            "status": "UNSUPPORTED",
            "task_id": workflow_task_id,
            "message": f"Unsupported reminder-agent intent: {intent}",
        }

    if entities.get("record_found") is False:
        return {
            "status": "COMPLETED",
            "task_id": workflow_task_id,
            "skipped_not_found": True,
            "reminder_id": None,
            "message": entities.get("not_found_reason") or "No matching active reminder was found; nothing to cancel.",
        }

    target_rid = entities.get("reminder_id")
    if not target_rid:
        linked_bill_id = entities.get("bill_id") or context.get("last_deleted_bill_id")
        matches = find_matching_reminders_for_cancel(
            user_id=user_id,
            bill_id=linked_bill_id,
            bill_due_date=entities.get("due_date") or context.get("last_deleted_bill_due_date"),
            category=entities.get("category") or entities.get("bill_type"),
            provider=entities.get("provider"),
            title_query=entities.get("title_query") or entities.get("title"),
        )
        if not matches:
            return {
                "status": "COMPLETED",
                "task_id": workflow_task_id,
                "skipped_not_found": True,
                "reminder_id": None,
                "message": "No matching active reminder was found; nothing to cancel.",
            }
        if len(matches) > 1 and not linked_bill_id:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": workflow_task_id,
                "message": "Multiple matching reminders exist. Please specify which reminder to cancel.",
                "question": "Multiple active reminders match. Which reminder would you like to cancel?",
            }
        target_rid = matches[0]["reminder_id"]

    cancelled = cancel_reminder_record(user_id=user_id, reminder_id=target_rid)
    return {
        "status": "COMPLETED",
        "task_id": workflow_task_id,
        "reminder_id": cancelled["reminder_id"],
        "bill_id": cancelled.get("bill_id"),
        "provider": cancelled.get("provider"),
        "due_date": cancelled.get("due_date"),
        "reminder_status": cancelled.get("status", "CANCELLED"),
        "already_cancelled": cancelled.get("already_cancelled", False),
        "message": (
            f"Reminder cancelled for {cancelled.get('provider')} "
            f"(Reminder ID: {cancelled['reminder_id']})."
        ),
    }
