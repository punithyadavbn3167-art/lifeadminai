import re
import sqlite3
import uuid

from datetime import datetime, timedelta, timezone
from pathlib import Path

from agents.user_memory import save_memory


DB_PATH = Path(__file__).resolve().parent.parent / "lifeadmin.db"

PROPOSAL_EXPIRY_DAYS = 7


def get_connection():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def current_timestamp():
    return datetime.now(timezone.utc).isoformat()


def initialize_preference_table():
    with get_connection() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS preference_proposals (
                proposal_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                category TEXT NOT NULL,
                memory_key TEXT NOT NULL,
                proposed_value TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                resolved_at TEXT
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_preference_proposals_user
            ON preference_proposals(user_id, status)
        """)

        connection.commit()


def normalize_notification_time(message: str) -> str | None:
    """
    Convert an unambiguous time such as 8 AM or 8:30 PM
    into HH:MM (24-hour format).
    """

    text = message.lower()

    match = re.search(
        r"\b(?:at\s*)?(\d{1,2})(?::([0-5]\d))?\s*(am|pm)\b",
        text
    )

    if match:
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        meridiem = match.group(3)

        if not 1 <= hour <= 12:
            return None

        if meridiem == "am":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12

        return f"{hour:02d}:{minute:02d}"

    match = re.search(
        r"\b(?:at\s*)?([01]?\d|2[0-3]):([0-5]\d)\b",
        text
    )

    if match:
        return f"{int(match.group(1)):02d}:{match.group(2)}"

    return None


def detect_preference_proposal(message: str) -> dict | None:
    """
    Recognize explicit requests to remember a bill reminder time.
    """

    text = message.strip().lower()

    reminder_terms = (
        "bill reminder",
        "bill reminders",
        "reminder for my bill",
        "reminders for my bills"
    )

    preference_terms = (
        "always",
        "usually",
        "prefer",
        "preference",
        "from now on",
        "remember",
        "save"
    )

    if not any(term in text for term in reminder_terms):
        return None

    if not any(term in text for term in preference_terms):
        return None

    notification_time = normalize_notification_time(text)

    if notification_time is None:
        return None

    return {
        "category": "preferences",
        "memory_key": "notification_time",
        "proposed_value": notification_time
    }


def get_pending_preference(user_id: str) -> dict | None:
    user_id = str(user_id).strip()

    if not user_id:
        raise ValueError("user_id is required.")

    now = current_timestamp()

    with get_connection() as connection:
        connection.execute("""
            UPDATE preference_proposals
            SET status = 'EXPIRED',
                resolved_at = ?
            WHERE user_id = ?
              AND status = 'PENDING_CONFIRMATION'
              AND expires_at <= ?
        """, (now, user_id, now))

        row = connection.execute("""
            SELECT *
            FROM preference_proposals
            WHERE user_id = ?
              AND status = 'PENDING_CONFIRMATION'
            ORDER BY created_at DESC
            LIMIT 1
        """, (user_id,)).fetchone()

    return dict(row) if row else None


def create_preference_proposal(
    user_id: str,
    category: str,
    memory_key: str,
    proposed_value: str
) -> dict:
    user_id = str(user_id).strip()

    if not user_id:
        raise ValueError("user_id is required.")

    if not all([
        category.strip(),
        memory_key.strip(),
        proposed_value.strip()
    ]):
        raise ValueError("Preference proposal fields cannot be empty.")

    existing = get_pending_preference(user_id)

    if existing:
        return {
            "status": "PENDING_CONFIRMATION",
            "proposal": existing,
            "message": (
                "You already have a pending preference confirmation. "
                "Please answer yes or no before proposing another preference."
            )
        }

    proposal_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    expires_at = (
        now + timedelta(days=PROPOSAL_EXPIRY_DAYS)
    ).isoformat()

    with get_connection() as connection:
        connection.execute("""
            INSERT INTO preference_proposals (
                proposal_id,
                user_id,
                category,
                memory_key,
                proposed_value,
                status,
                created_at,
                expires_at,
                resolved_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            proposal_id,
            user_id,
            category.strip().lower(),
            memory_key.strip(),
            proposed_value.strip(),
            "PENDING_CONFIRMATION",
            now.isoformat(),
            expires_at,
            None
        ))

        connection.commit()

    return {
        "status": "PENDING_CONFIRMATION",
        "proposal": {
            "proposal_id": proposal_id,
            "user_id": user_id,
            "category": category.strip().lower(),
            "memory_key": memory_key.strip(),
            "proposed_value": proposed_value.strip(),
            "status": "PENDING_CONFIRMATION",
            "expires_at": expires_at
        },
        "message": (
            f"Would you like me to save {proposed_value} "
            "as your preferred bill reminder time for future reminders? "
            "Please reply yes or no."
        )
    }


def resolve_preference_proposal(
    user_id: str,
    decision: str
) -> dict | None:
    """
    Resolve a pending preference only through an explicit yes or no.
    """

    user_id = str(user_id).strip()
    decision = decision.strip().lower()

    if decision not in {"yes", "no"}:
        return None

    proposal = get_pending_preference(user_id)

    if not proposal:
        return None

    now = current_timestamp()

    if decision == "no":
        with get_connection() as connection:
            connection.execute("""
                UPDATE preference_proposals
                SET status = 'REJECTED',
                    resolved_at = ?
                WHERE proposal_id = ?
                  AND user_id = ?
                  AND status = 'PENDING_CONFIRMATION'
            """, (now, proposal["proposal_id"], user_id))

            connection.commit()

        return {
            "status": "REJECTED",
            "message": (
                "No problem. I have not saved this preference."
            )
        }

    # Save only after explicit confirmation.
    saved = save_memory(
        user_id=user_id,
        category=proposal["category"],
        memory_key=proposal["memory_key"],
        memory_value=proposal["proposed_value"],
        source="USER_CONFIRMED"
    )

    with get_connection() as connection:
        cursor = connection.execute("""
            UPDATE preference_proposals
            SET status = 'CONFIRMED',
                resolved_at = ?
            WHERE proposal_id = ?
              AND user_id = ?
              AND status = 'PENDING_CONFIRMATION'
        """, (now, proposal["proposal_id"], user_id))

        connection.commit()

    if cursor.rowcount != 1:
        raise ValueError("Preference proposal was already resolved.")

    return {
        "status": "CONFIRMED",
        "saved_memory": saved,
        "message": (
            f"Preference saved. Future bill reminders will use "
            f"{proposal['proposed_value']} by default."
        )
    }


def handle_preference_message(
    user_id: str,
    message: str
) -> dict | None:
    """
    Process preference proposals and their explicit confirmations.

    This function does not accept workflow or transaction approvals.
    """

    if not user_id or not str(user_id).strip():
        raise ValueError("user_id is required.")

    if not message or not message.strip():
        return None

    pending = get_pending_preference(user_id)

    if pending:
        decision = message.strip().lower()

        if decision in {"yes", "no"}:
            return resolve_preference_proposal(user_id, decision)

        return {
            "status": "PENDING_CONFIRMATION",
            "message": (
                "I still need your answer to the preference question. "
                "Please reply yes or no. No preference has been saved yet."
            )
        }

    proposal = detect_preference_proposal(message)

    if not proposal:
        return None

    return create_preference_proposal(
        user_id=user_id,
        category=proposal["category"],
        memory_key=proposal["memory_key"],
        proposed_value=proposal["proposed_value"]
    )


initialize_preference_table()