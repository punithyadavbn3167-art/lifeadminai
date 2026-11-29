
import sqlite3

from datetime import datetime, timedelta, timezone
from pathlib import Path


DB_PATH = Path(__file__).resolve().parent.parent / "lifeadmin.db"

PROCESSING_LEASE_MINUTES = 5


def get_connection():
    connection = sqlite3.connect(
        DB_PATH,
        timeout=10
    )
    connection.row_factory = sqlite3.Row
    return connection


def current_timestamp():
    return datetime.now(timezone.utc).isoformat()


def initialize_message_table():
    with get_connection() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS whatsapp_incoming_messages (
                message_id TEXT PRIMARY KEY,
                sender TEXT NOT NULL,
                status TEXT NOT NULL,
                received_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_error TEXT,
                reply_text TEXT
            )
        """)

        # Migrate existing databases without deleting message history.
        columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(whatsapp_incoming_messages)"
            ).fetchall()
        }

        if "reply_text" not in columns:
            connection.execute("""
                ALTER TABLE whatsapp_incoming_messages
                ADD COLUMN reply_text TEXT
            """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_whatsapp_messages_status
            ON whatsapp_incoming_messages(status)
        """)

        connection.commit()


def claim_incoming_message(message_id: str, sender: str) -> dict:
    """
    Atomically claim an incoming WhatsApp message.

    PROCESSED messages cannot be replayed.

    Recent PROCESSING and REPLY_PENDING messages are protected
    by the processing lease.

    FAILED messages and stale messages can be retried.

    A previously prepared reply is returned for reuse.
    """

    message_id = str(message_id).strip()
    sender = str(sender).strip()

    if not message_id or not sender:
        raise ValueError("Message ID and sender are required.")

    now = datetime.now(timezone.utc)
    now_text = now.isoformat()

    stale_before = (
        now - timedelta(minutes=PROCESSING_LEASE_MINUTES)
    ).isoformat()

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")

        row = connection.execute("""
            SELECT *
            FROM whatsapp_incoming_messages
            WHERE message_id = ?
        """, (message_id,)).fetchone()

        if row is None:
            connection.execute("""
                INSERT INTO whatsapp_incoming_messages (
                    message_id,
                    sender,
                    status,
                    received_at,
                    updated_at,
                    last_error,
                    reply_text
                )
                VALUES (?, ?, 'PROCESSING', ?, ?, NULL, NULL)
            """, (
                message_id,
                sender,
                now_text,
                now_text
            ))

            connection.commit()

            return {
                "claimed": True,
                "status": "PROCESSING",
                "message_id": message_id,
                "reply_text": None,
                "recovered": False
            }

        status = row["status"]

        if status == "PROCESSED":
            connection.commit()

            return {
                "claimed": False,
                "status": "PROCESSED",
                "message_id": message_id,
                "reply_text": row["reply_text"]
            }

        if (
            status in {"PROCESSING", "REPLY_PENDING"}
            and row["updated_at"] > stale_before
        ):
            connection.commit()

            return {
                "claimed": False,
                "status": status,
                "message_id": message_id,
                "reply_text": row["reply_text"]
            }

        # Recover failed messages or stale processing/reply leases.
        connection.execute("""
            UPDATE whatsapp_incoming_messages
            SET sender = ?,
                status = 'PROCESSING',
                updated_at = ?,
                last_error = NULL
            WHERE message_id = ?
        """, (
            sender,
            now_text,
            message_id
        ))

        connection.commit()

        return {
            "claimed": True,
            "status": "PROCESSING",
            "message_id": message_id,
            "reply_text": row["reply_text"],
            "recovered": True
        }


def save_message_reply(message_id: str, reply_text: str) -> bool:
    """Persist a prepared reply before attempting WhatsApp delivery."""

    if not reply_text or not reply_text.strip():
        raise ValueError("Reply text cannot be empty.")

    with get_connection() as connection:
        cursor = connection.execute("""
            UPDATE whatsapp_incoming_messages
            SET reply_text = ?,
                status = 'REPLY_PENDING',
                updated_at = ?,
                last_error = NULL
            WHERE message_id = ?
              AND status = 'PROCESSING'
        """, (
            reply_text.strip(),
            current_timestamp(),
            message_id
        ))

        connection.commit()

        return cursor.rowcount == 1


def mark_message_processed(message_id: str):
    """Mark a message processed after successful reply delivery."""

    with get_connection() as connection:
        cursor = connection.execute("""
            UPDATE whatsapp_incoming_messages
            SET status = 'PROCESSED',
                updated_at = ?,
                last_error = NULL
            WHERE message_id = ?
              AND status IN ('PROCESSING', 'REPLY_PENDING')
        """, (
            current_timestamp(),
            message_id
        ))

        connection.commit()

        return cursor.rowcount == 1


def mark_message_failed(message_id: str, error: str):
    """
    Mark processing or delivery as failed.

    Do not clear reply_text: a prepared reply must survive
    a failed delivery attempt.
    """

    with get_connection() as connection:
        cursor = connection.execute("""
            UPDATE whatsapp_incoming_messages
            SET status = 'FAILED',
                updated_at = ?,
                last_error = ?
            WHERE message_id = ?
              AND status IN ('PROCESSING', 'REPLY_PENDING')
        """, (
            current_timestamp(),
            str(error)[:1000],
            message_id
        ))

        connection.commit()

        return cursor.rowcount == 1


def get_incoming_message(message_id: str):
    with get_connection() as connection:
        row = connection.execute("""
            SELECT *
            FROM whatsapp_incoming_messages
            WHERE message_id = ?
        """, (message_id,)).fetchone()

    return dict(row) if row else None


initialize_message_table()
