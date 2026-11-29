
import sqlite3
import json
import uuid

from pathlib import Path
from datetime import datetime, timezone
from typing import Any


DB_PATH = Path(__file__).resolve().parent.parent / "lifeadmin.db"


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def current_timestamp():
    return datetime.now(timezone.utc).isoformat()


# =====================================================
# DATABASE INITIALIZATION
# =====================================================

def initialize_database():

    with get_connection() as conn:

        conn.execute("""
            CREATE TABLE IF NOT EXISTS workflow_runs (
                workflow_id TEXT PRIMARY KEY,
                user_id TEXT,
                request_text TEXT NOT NULL,
                plan_json TEXT NOT NULL,
                context_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        # Safe migration for existing databases.
        workflow_columns = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(workflow_runs)"
            ).fetchall()
        }

        if "source_message_id" not in workflow_columns:
            conn.execute("""
                ALTER TABLE workflow_runs
                ADD COLUMN source_message_id TEXT
            """)

        # One WhatsApp message can create at most one workflow.
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS
            idx_workflow_source_message
            ON workflow_runs(source_message_id)
            WHERE source_message_id IS NOT NULL
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS conversations (
                conversation_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                active_workflow_id TEXT,
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS conversation_messages (
                message_id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,

                FOREIGN KEY (conversation_id)
                REFERENCES conversations(conversation_id)
                ON DELETE CASCADE
            )
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_conversations_user
            ON conversations(user_id)
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_messages_conversation
            ON conversation_messages(
                conversation_id,
                created_at
            )
        """)

        conn.commit()


# =====================================================
# WORKFLOW STORAGE
# =====================================================

def create_workflow(
    request_text: str,
    plan: dict[str, Any],
    user_id: str | None = None,
    context: dict[str, Any] | None = None,
    source_message_id: str | None = None,
    status: str | None = None,
):
    """
    Atomically create a workflow.

    Repeated requests with the same source_message_id
    return the original workflow instead of creating another.
    """

    if not request_text or not request_text.strip():
        raise ValueError("Request text cannot be empty.")

    if not isinstance(plan, dict):
        raise ValueError("Plan must be a dictionary.")

    if source_message_id is not None:
        source_message_id = str(source_message_id).strip()

        if not source_message_id:
            raise ValueError("Source message ID cannot be empty.")

    workflow_id = str(uuid.uuid4())
    now = current_timestamp()
    workflow_status = status or plan.get("status", "UNKNOWN")

    with get_connection() as conn:

        conn.execute("BEGIN IMMEDIATE")

        # Return an existing workflow for this message.
        if source_message_id:
            existing = conn.execute("""
                SELECT workflow_id
                FROM workflow_runs
                WHERE source_message_id = ?
            """, (source_message_id,)).fetchone()

            if existing:
                existing_id = existing["workflow_id"]
                conn.commit()
                return get_workflow(existing_id)

        try:
            conn.execute("""
                INSERT INTO workflow_runs (
                    workflow_id,
                    user_id,
                    request_text,
                    plan_json,
                    context_json,
                    status,
                    created_at,
                    updated_at,
                    source_message_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                workflow_id,
                user_id,
                request_text.strip(),
                json.dumps(plan),
                json.dumps(context or {}),
                workflow_status,
                now,
                now,
                source_message_id,
            ))

            conn.commit()

        except sqlite3.IntegrityError:
            conn.rollback()

            # Recover if another request inserted the same key.
            if source_message_id:
                existing = conn.execute("""
                    SELECT workflow_id
                    FROM workflow_runs
                    WHERE source_message_id = ?
                """, (source_message_id,)).fetchone()

                if existing:
                    return get_workflow(existing["workflow_id"])

            raise

    return get_workflow(workflow_id)


def get_workflow(workflow_id: str):

    with get_connection() as conn:

        row = conn.execute("""
            SELECT * FROM workflow_runs
            WHERE workflow_id = ?
        """, (workflow_id,)).fetchone()

    if not row:
        return None

    workflow = dict(row)

    workflow["plan"] = json.loads(
        workflow.pop("plan_json")
    )

    workflow["context"] = json.loads(
        workflow.pop("context_json")
    )

    return workflow


def get_workflow_by_source_message_id(source_message_id: str):
    """Find a workflow using its originating WhatsApp message ID."""

    if not source_message_id:
        return None

    with get_connection() as conn:

        row = conn.execute("""
            SELECT workflow_id
            FROM workflow_runs
            WHERE source_message_id = ?
        """, (str(source_message_id).strip(),)).fetchone()

    if not row:
        return None

    return get_workflow(row["workflow_id"])


def update_workflow(
    workflow_id: str,
    plan: dict[str, Any],
    context: dict[str, Any] | None = None,
    status: str | None = None
):

    if not isinstance(plan, dict):
        raise ValueError("Plan must be a dictionary.")

    now = current_timestamp()

    with get_connection() as conn:

        cursor = conn.execute("""
            UPDATE workflow_runs
            SET plan_json = ?,
                context_json = ?,
                status = ?,
                updated_at = ?
            WHERE workflow_id = ?
        """, (
            json.dumps(plan),
            json.dumps(context or {}),
            status or plan.get("status", "UNKNOWN"),
            now,
            workflow_id
        ))

        conn.commit()

    if cursor.rowcount == 0:
        return None

    return get_workflow(workflow_id)


# =====================================================
# CONVERSATION MANAGEMENT
# =====================================================

def create_conversation(user_id: str):

    if not user_id or not user_id.strip():
        raise ValueError("User ID cannot be empty.")

    conversation_id = str(uuid.uuid4())
    now = current_timestamp()

    with get_connection() as conn:

        conn.execute("""
            INSERT INTO conversations (
                conversation_id,
                user_id,
                active_workflow_id,
                status,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            conversation_id,
            user_id,
            None,
            "ACTIVE",
            now,
            now
        ))

        conn.commit()

    return get_conversation(conversation_id)


def get_conversation(conversation_id: str):

    with get_connection() as conn:

        row = conn.execute("""
            SELECT * FROM conversations
            WHERE conversation_id = ?
        """, (conversation_id,)).fetchone()

    if not row:
        return None

    return dict(row)


def get_user_conversations(user_id: str):

    with get_connection() as conn:

        rows = conn.execute("""
            SELECT * FROM conversations
            WHERE user_id = ?
            ORDER BY updated_at DESC
        """, (user_id,)).fetchall()

    return [dict(row) for row in rows]


def set_active_workflow(
    conversation_id: str,
    workflow_id: str | None
):

    now = current_timestamp()

    with get_connection() as conn:

        cursor = conn.execute("""
            UPDATE conversations
            SET active_workflow_id = ?,
                updated_at = ?
            WHERE conversation_id = ?
        """, (
            workflow_id,
            now,
            conversation_id
        ))

        conn.commit()

    if cursor.rowcount == 0:
        return None

    return get_conversation(conversation_id)


def add_message(
    conversation_id: str,
    role: str,
    content: str,
    metadata: dict[str, Any] | None = None
):

    allowed_roles = {
        "user",
        "assistant",
        "system",
        "agent"
    }

    if role not in allowed_roles:
        raise ValueError("Invalid message role.")

    if not content or not content.strip():
        raise ValueError("Message content cannot be empty.")

    message_id = str(uuid.uuid4())
    now = current_timestamp()

    with get_connection() as conn:

        conversation = conn.execute("""
            SELECT conversation_id
            FROM conversations
            WHERE conversation_id = ?
        """, (conversation_id,)).fetchone()

        if not conversation:
            raise ValueError("Conversation not found.")

        conn.execute("""
            INSERT INTO conversation_messages (
                message_id,
                conversation_id,
                role,
                content,
                metadata_json,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            message_id,
            conversation_id,
            role,
            content.strip(),
            json.dumps(metadata or {}),
            now
        ))

        conn.execute("""
            UPDATE conversations
            SET updated_at = ?
            WHERE conversation_id = ?
        """, (
            now,
            conversation_id
        ))

        conn.commit()

    return get_message(message_id)


def get_message(message_id: str):

    with get_connection() as conn:

        row = conn.execute("""
            SELECT * FROM conversation_messages
            WHERE message_id = ?
        """, (message_id,)).fetchone()

    if not row:
        return None

    message = dict(row)

    message["metadata"] = json.loads(
        message.pop("metadata_json")
    )

    return message


def get_conversation_history(conversation_id: str, limit: int = 50):

    with get_connection() as conn:

        rows = conn.execute("""
            SELECT *
            FROM (
                SELECT
                    rowid AS message_order,
                    message_id,
                    conversation_id,
                    role,
                    content,
                    metadata_json,
                    created_at
                FROM conversation_messages
                WHERE conversation_id = ?
                ORDER BY rowid DESC
                LIMIT ?
            )
            ORDER BY message_order ASC
        """, (conversation_id, limit)).fetchall()

    messages = []

    for row in rows:
        message = dict(row)
        message["metadata"] = json.loads(
            message.pop("metadata_json") or "{}"
        )
        message.pop("message_order", None)
        messages.append(message)

    return messages


def close_conversation(conversation_id: str):

    now = current_timestamp()

    with get_connection() as conn:

        cursor = conn.execute("""
            UPDATE conversations
            SET status = 'CLOSED',
                active_workflow_id = NULL,
                updated_at = ?
            WHERE conversation_id = ?
        """, (
            now,
            conversation_id
        ))

        conn.commit()

    if cursor.rowcount == 0:
        return None

    return get_conversation(conversation_id)


initialize_database()
