
import re
import sqlite3

from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DB_PATH = Path(__file__).resolve().parent.parent / "lifeadmin.db"


def get_connection():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def normalize_phone_number(phone_number: str) -> str:
    """
    Validate and normalize an international phone number.

    Expected format: + followed by 8 to 15 digits.
    Example: +919999999999

    This checks formatting only. It does not verify ownership.
    """

    if not isinstance(phone_number, str):
        raise ValueError("Phone number must be a string.")

    normalized = phone_number.strip()

    if not re.fullmatch(r"\+[1-9]\d{7,14}", normalized):
        raise ValueError(
            "Invalid phone number. Use international format, "
            "for example +919999999999."
        )

    return normalized


def initialize_recipient_table():

    with get_connection() as conn:

        conn.execute("""
            CREATE TABLE IF NOT EXISTS notification_recipients (
                user_id TEXT PRIMARY KEY,
                phone_number TEXT NOT NULL,
                consent_given INTEGER NOT NULL DEFAULT 0,
                consent_given_at TEXT,
                consent_source TEXT,
                verified INTEGER NOT NULL DEFAULT 0,
                verified_at TEXT,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_notification_recipients_phone
            ON notification_recipients(phone_number)
        """)


def register_notification_recipient(
    user_id: str,
    phone_number: str,
    consent_given: bool,
    consent_source: str = "LOCAL_TEST"
) -> dict[str, Any]:
    """
    Register or update a user's notification recipient.

    Explicit consent is required.
    New or changed phone numbers are always unverified.
    """

    initialize_recipient_table()

    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("A valid user_id is required.")

    if consent_given is not True:
        raise ValueError(
            "Explicit notification consent is required."
        )

    if not isinstance(consent_source, str) or not consent_source.strip():
        raise ValueError("A consent source is required.")

    normalized_phone = normalize_phone_number(phone_number)

    user_id = user_id.strip()
    now = utc_now()

    with get_connection() as conn:

        existing = conn.execute("""
            SELECT *
            FROM notification_recipients
            WHERE user_id = ?
        """, (user_id,)).fetchone()

        if existing:

            # A changed phone number must be verified again.
            phone_changed = (
                existing["phone_number"] != normalized_phone
            )

            conn.execute("""
                UPDATE notification_recipients
                SET phone_number = ?,
                    consent_given = 1,
                    consent_given_at = ?,
                    consent_source = ?,
                    verified = CASE
                        WHEN phone_number != ? THEN 0
                        ELSE verified
                    END,
                    verified_at = CASE
                        WHEN phone_number != ? THEN NULL
                        ELSE verified_at
                    END,
                    active = 1,
                    updated_at = ?
                WHERE user_id = ?
            """, (
                normalized_phone,
                now,
                consent_source.strip(),
                normalized_phone,
                normalized_phone,
                now,
                user_id
            ))

        else:

            conn.execute("""
                INSERT INTO notification_recipients (
                    user_id,
                    phone_number,
                    consent_given,
                    consent_given_at,
                    consent_source,
                    verified,
                    verified_at,
                    active,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, 1, ?, ?, 0, NULL, 1, ?, ?)
            """, (
                user_id,
                normalized_phone,
                now,
                consent_source.strip(),
                now,
                now
            ))

        row = conn.execute("""
            SELECT *
            FROM notification_recipients
            WHERE user_id = ?
        """, (user_id,)).fetchone()

    return dict(row)


def get_notification_recipient(
    user_id: str
) -> dict[str, Any] | None:

    initialize_recipient_table()

    with get_connection() as conn:

        row = conn.execute("""
            SELECT *
            FROM notification_recipients
            WHERE user_id = ?
        """, (user_id,)).fetchone()

    return dict(row) if row else None


def get_eligible_notification_recipient(
    user_id: str
) -> dict[str, Any]:

    recipient = get_notification_recipient(user_id)

    if not recipient:
        return {
            "eligible": False,
            "reason": "RECIPIENT_NOT_REGISTERED"
        }

    if not recipient["active"]:
        return {
            "eligible": False,
            "reason": "RECIPIENT_INACTIVE"
        }

    if not recipient["consent_given"]:
        return {
            "eligible": False,
            "reason": "NOTIFICATION_CONSENT_REQUIRED"
        }

    if not recipient["verified"]:
        return {
            "eligible": False,
            "reason": "PHONE_NUMBER_NOT_VERIFIED"
        }

    return {
        "eligible": True,
        "user_id": recipient["user_id"],
        "phone_number": recipient["phone_number"]
    }


def revoke_notification_consent(
    user_id: str
) -> dict[str, Any]:

    initialize_recipient_table()

    now = utc_now()

    with get_connection() as conn:

        result = conn.execute("""
            UPDATE notification_recipients
            SET consent_given = 0,
                active = 0,
                updated_at = ?
            WHERE user_id = ?
        """, (now, user_id))

        if result.rowcount == 0:
            return {
                "status": "NOT_FOUND",
                "user_id": user_id
            }

    return {
        "status": "CONSENT_REVOKED",
        "user_id": user_id,
        "message": "Notification consent has been revoked."
    }
