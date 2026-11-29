
import logging
import os
import sqlite3
import uuid

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from agents.reminder_scheduler import initialize_reminder_table
from agents.whatsapp_notification_provider import (
    WhatsAppCloudNotificationProvider
)
from agents.notification_recipients import (
    get_notification_recipient
)


DB_PATH = Path(__file__).resolve().parent.parent / "lifeadmin.db"

logger = logging.getLogger("lifeadmin.notifications")

MAX_DELIVERY_ATTEMPTS = 3

RETRY_DELAYS_MINUTES = {
    1: 1,
    2: 5
}


def utc_now():
    return datetime.now(timezone.utc)


def get_connection():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def initialize_notification_tables():

    initialize_reminder_table()

    with get_connection() as conn:

        columns = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(reminders)"
            ).fetchall()
        }

        migrations = {
            "delivery_attempts": "INTEGER NOT NULL DEFAULT 0",
            "processing_started_at": "TEXT",
            "last_error": "TEXT",
            "retry_at": "TEXT"
        }

        for column, definition in migrations.items():

            if column not in columns:

                conn.execute(
                    f"ALTER TABLE reminders ADD COLUMN "
                    f"{column} {definition}"
                )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS notification_history (
                attempt_id TEXT PRIMARY KEY,
                reminder_id TEXT NOT NULL,
                attempt_number INTEGER NOT NULL,
                provider TEXT NOT NULL,
                status TEXT NOT NULL,
                message TEXT,
                error TEXT,
                attempted_at TEXT NOT NULL,
                completed_at TEXT,
                UNIQUE(reminder_id, attempt_number),
                FOREIGN KEY(reminder_id)
                    REFERENCES reminders(reminder_id)
            )
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_notification_history_reminder
            ON notification_history(reminder_id, attempt_number)
        """)


class NotificationProvider:

    provider_name = "UNKNOWN"

    def send_notification(
        self,
        recipient: str,
        message: str
    ) -> dict[str, Any]:

        raise NotImplementedError(
            "Notification providers must implement send_notification()."
        )


class DevelopmentNotificationProvider(NotificationProvider):

    provider_name = "DEVELOPMENT"

    def send_notification(
        self,
        recipient: str,
        message: str
    ) -> dict[str, Any]:

        logger.info(
            "[SIMULATED NOTIFICATION] Recipient: %s | Message: %s",
            recipient,
            message
        )

        return {
            "status": "SIMULATED",
            "provider": self.provider_name,
            "message": "Simulated only. No real message was sent."
        }


def get_notification_provider() -> NotificationProvider:

    provider_mode = os.getenv(
        "NOTIFICATION_PROVIDER",
        "DEVELOPMENT"
    ).strip().upper()

    if provider_mode == "WHATSAPP_DRY_RUN":

        return WhatsAppCloudNotificationProvider()

    return DevelopmentNotificationProvider()


def build_reminder_message(
    reminder: dict[str, Any]
) -> str:

    provider = reminder.get(
        "provider",
        "your provider"
    )

    due_date = reminder.get(
        "due_date",
        "unknown"
    )

    return (
        f"Reminder: Your {provider} bill is due on {due_date}. "
        "This is your scheduled reminder."
    )


def claim_ready_reminders() -> list[dict[str, Any]]:

    initialize_notification_tables()

    now = utc_now()
    now_text = now.isoformat()

    stale_before = (
        now - timedelta(minutes=5)
    ).isoformat()

    conn = get_connection()

    try:

        conn.execute("BEGIN IMMEDIATE")

        stale_rows = conn.execute("""
            SELECT *
            FROM reminders
            WHERE status = 'PROCESSING'
              AND processing_started_at <= ?
        """, (stale_before,)).fetchall()

        for row in stale_rows:

            attempts = row["delivery_attempts"]

            if attempts >= MAX_DELIVERY_ATTEMPTS:

                new_status = "FAILED"
                retry_at = None

            else:

                new_status = "RETRY_WAIT"
                retry_at = now_text

            conn.execute("""
                UPDATE reminders
                SET status = ?,
                    processing_started_at = NULL,
                    retry_at = ?,
                    last_error = ?
                WHERE reminder_id = ?
                  AND status = 'PROCESSING'
            """, (
                new_status,
                retry_at,
                "Processing lease expired.",
                row["reminder_id"]
            ))

            conn.execute("""
                UPDATE notification_history
                SET status = 'FAILED',
                    error = 'Processing lease expired.',
                    completed_at = ?
                WHERE reminder_id = ?
                  AND attempt_number = ?
                  AND status = 'PROCESSING'
            """, (
                now_text,
                row["reminder_id"],
                attempts
            ))

        rows = conn.execute("""
            SELECT reminder_id
            FROM reminders
            WHERE (
                status = 'READY_TO_NOTIFY'
                OR (
                    status = 'RETRY_WAIT'
                    AND retry_at <= ?
                )
            )
            AND delivery_attempts < ?
            ORDER BY scheduled_at ASC
        """, (
            now_text,
            MAX_DELIVERY_ATTEMPTS
        )).fetchall()

        claimed_ids = []

        for row in rows:

            reminder_id = row["reminder_id"]

            result = conn.execute("""
                UPDATE reminders
                SET status = 'PROCESSING',
                    processing_started_at = ?,
                    delivery_attempts = delivery_attempts + 1,
                    retry_at = NULL,
                    last_error = NULL
                WHERE reminder_id = ?
                  AND (
                    status = 'READY_TO_NOTIFY'
                    OR (
                        status = 'RETRY_WAIT'
                        AND retry_at <= ?
                    )
                  )
            """, (
                now_text,
                reminder_id,
                now_text
            ))

            if result.rowcount != 1:
                continue

            updated = conn.execute("""
                SELECT delivery_attempts
                FROM reminders
                WHERE reminder_id = ?
            """, (reminder_id,)).fetchone()

            conn.execute("""
                INSERT INTO notification_history (
                    attempt_id,
                    reminder_id,
                    attempt_number,
                    provider,
                    status,
                    attempted_at
                )
                VALUES (?, ?, ?, ?, 'PROCESSING', ?)
            """, (
                str(uuid.uuid4()),
                reminder_id,
                updated["delivery_attempts"],
                "PENDING",
                now_text
            ))

            claimed_ids.append(reminder_id)

        if not claimed_ids:

            conn.commit()
            return []

        placeholders = ",".join(
            "?" for _ in claimed_ids
        )

        claimed_rows = conn.execute(
            f"""
            SELECT *
            FROM reminders
            WHERE reminder_id IN ({placeholders})
              AND status = 'PROCESSING'
            """,
            claimed_ids
        ).fetchall()

        conn.commit()

        return [
            dict(row)
            for row in claimed_rows
        ]

    except Exception:

        conn.rollback()
        raise

    finally:

        conn.close()


def record_delivery_result(
    reminder: dict[str, Any],
    status: str,
    message: str | None = None,
    error: str | None = None,
    provider_name: str = "UNKNOWN"
) -> dict[str, Any]:

    reminder_id = reminder["reminder_id"]

    attempt_number = reminder["delivery_attempts"]

    now_text = utc_now().isoformat()

    retry_at = None

    if status == "FAILED":

        if attempt_number >= MAX_DELIVERY_ATTEMPTS:

            reminder_status = "FAILED"

        else:

            delay = RETRY_DELAYS_MINUTES.get(
                attempt_number,
                5
            )

            retry_at = (
                utc_now() + timedelta(minutes=delay)
            ).isoformat()

            reminder_status = "RETRY_WAIT"

    else:

        reminder_status = status

    conn = get_connection()

    try:

        conn.execute("BEGIN IMMEDIATE")

        result = conn.execute("""
            UPDATE reminders
            SET status = ?,
                processing_started_at = NULL,
                retry_at = ?,
                last_error = ?
            WHERE reminder_id = ?
              AND status = 'PROCESSING'
        """, (
            reminder_status,
            retry_at,
            error,
            reminder_id
        ))

        if result.rowcount != 1:

            raise ValueError(
                "Reminder is no longer in PROCESSING state."
            )

        conn.execute("""
            UPDATE notification_history
            SET provider = ?,
                status = ?,
                message = ?,
                error = ?,
                completed_at = ?
            WHERE reminder_id = ?
              AND attempt_number = ?
              AND status = 'PROCESSING'
        """, (
            provider_name,
            status,
            message,
            error,
            now_text,
            reminder_id,
            attempt_number
        ))

        conn.commit()

        return {
            "status": reminder_status,
            "retry_at": retry_at
        }

    except Exception:

        conn.rollback()
        raise

    finally:

        conn.close()



def deliver_ready_reminders() -> dict[str, Any]:

    initialize_notification_tables()

    provider = get_notification_provider()
    reminders = claim_ready_reminders()

    simulated_count = 0
    failed_count = 0
    blocked_count = 0
    results = []

    # Only providers explicitly marked as dry-run,
    # or the development simulator, may use unverified numbers.
    dry_run_mode = (
        provider.provider_name == "DEVELOPMENT"
        or getattr(provider, "mode", None) == "DRY_RUN"
    )

    for reminder in reminders:

        reminder_id = reminder["reminder_id"]
        user_id = reminder["user_id"]

        try:

            recipient = get_notification_recipient(user_id)

            # A registered recipient is mandatory.
            if not recipient:

                error = "Notification recipient is not registered."

                state = record_delivery_result(
                    reminder=reminder,
                    status="BLOCKED",
                    error=error,
                    provider_name=provider.provider_name
                )

                blocked_count += 1

                results.append({
                    "reminder_id": reminder_id,
                    "delivery_status": state["status"],
                    "reason": error
                })

                continue

            # Consent and active status are mandatory.
            if not recipient["active"] or not recipient["consent_given"]:

                error = "Recipient is inactive or has not consented."

                state = record_delivery_result(
                    reminder=reminder,
                    status="BLOCKED",
                    error=error,
                    provider_name=provider.provider_name
                )

                blocked_count += 1

                results.append({
                    "reminder_id": reminder_id,
                    "delivery_status": state["status"],
                    "reason": error
                })

                continue

            # Real providers must require a verified number.
            if not dry_run_mode and not recipient["verified"]:

                error = "Recipient phone number is not verified."

                state = record_delivery_result(
                    reminder=reminder,
                    status="BLOCKED",
                    error=error,
                    provider_name=provider.provider_name
                )

                blocked_count += 1

                results.append({
                    "reminder_id": reminder_id,
                    "delivery_status": state["status"],
                    "reason": error
                })

                continue

            message = build_reminder_message(reminder)

            response = provider.send_notification(
                recipient=recipient["phone_number"],
                message=message
            )

            provider_name = response.get(
                "provider",
                provider.provider_name
            )

            response_status = response.get("status")

            if response_status in {"SIMULATED", "DRY_RUN"}:

                state = record_delivery_result(
                    reminder=reminder,
                    status="SIMULATED",
                    message=response.get("message"),
                    provider_name=provider_name
                )

                simulated_count += 1

            else:

                state = record_delivery_result(
                    reminder=reminder,
                    status="FAILED",
                    error=response.get(
                        "message",
                        "Notification delivery failed."
                    ),
                    provider_name=provider_name
                )

                failed_count += 1

            results.append({
                "reminder_id": reminder_id,
                "attempt_number": reminder["delivery_attempts"],
                "delivery_status": state["status"],
                "retry_at": state["retry_at"],
                "provider": provider_name,
                "message": response.get("message")
            })

        except Exception as exc:

            try:

                state = record_delivery_result(
                    reminder=reminder,
                    status="FAILED",
                    error=str(exc),
                    provider_name=provider.provider_name
                )

                failed_count += 1

                results.append({
                    "reminder_id": reminder_id,
                    "attempt_number": reminder["delivery_attempts"],
                    "delivery_status": state["status"],
                    "retry_at": state["retry_at"],
                    "provider": provider.provider_name,
                    "error": str(exc)
                })

            except Exception:

                logger.exception(
                    "Could not save failure for reminder %s",
                    reminder_id
                )

    return {
        "status": "SUCCESS",
        "processed_count": len(reminders),
        "simulated_count": simulated_count,
        "failed_count": failed_count,
        "blocked_count": blocked_count,
        "max_delivery_attempts": MAX_DELIVERY_ATTEMPTS,
        "results": results,
        "real_notifications_sent": 0
    }



def get_notification_history(
    reminder_id: str
) -> list[dict[str, Any]]:

    initialize_notification_tables()

    with get_connection() as conn:

        rows = conn.execute("""
            SELECT *
            FROM notification_history
            WHERE reminder_id = ?
            ORDER BY attempt_number ASC
        """, (reminder_id,)).fetchall()

    return [
        dict(row)
        for row in rows
    ]
