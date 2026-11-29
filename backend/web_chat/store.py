"""Additive SQLite persistence helpers for the LifeAdmin AI web interface."""

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agents.workflow_store import (
    create_conversation,
    get_conversation,
    initialize_database,
)


DB_PATH = Path(__file__).resolve().parent.parent / "lifeadmin.db"


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def current_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def initialize_web_storage() -> None:
    """Safely extend existing conversation tables without altering existing rows."""
    initialize_database()

    with get_connection() as conn:
        conv_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(conversations)").fetchall()
        }
        if "title" not in conv_cols:
            conn.execute("ALTER TABLE conversations ADD COLUMN title TEXT")
        if "last_read_at" not in conv_cols:
            conn.execute("ALTER TABLE conversations ADD COLUMN last_read_at TEXT")

        msg_cols = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(conversation_messages)"
            ).fetchall()
        }
        if "client_message_id" not in msg_cols:
            conn.execute(
                "ALTER TABLE conversation_messages ADD COLUMN client_message_id TEXT"
            )

        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_client_id
            ON conversation_messages(conversation_id, client_message_id)
            WHERE client_message_id IS NOT NULL
            """
        )
        conn.commit()


def _derive_title(text: str, max_len: int = 44) -> str:
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return "New Conversation"
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


def create_web_conversation(user_id: str, title: str | None = None) -> dict[str, Any]:
    """Create a persisted web conversation associated with user_id."""
    initialize_web_storage()
    conversation = create_conversation(user_id.strip())
    now = current_timestamp()
    clean_title = title.strip() if isinstance(title, str) and title.strip() else None

    with get_connection() as conn:
        conn.execute(
            """
            UPDATE conversations
            SET title = ?, last_read_at = ?
            WHERE conversation_id = ?
            """,
            (clean_title, now, conversation["conversation_id"]),
        )
        conn.commit()

    return get_conversation(conversation["conversation_id"])


def mark_conversation_read(conversation_id: str, user_id: str) -> dict[str, Any] | None:
    """Record the latest read timestamp for unread badge calculation."""
    initialize_web_storage()
    now = current_timestamp()

    with get_connection() as conn:
        cursor = conn.execute(
            """
            UPDATE conversations
            SET last_read_at = ?
            WHERE conversation_id = ? AND user_id = ?
            """,
            (now, conversation_id, user_id.strip()),
        )
        conn.commit()

    if cursor.rowcount == 0:
        return None
    return get_conversation(conversation_id)


def rename_conversation(
    conversation_id: str,
    user_id: str,
    title: str,
) -> dict[str, Any] | None:
    """Rename an existing conversation owned by user_id."""
    initialize_web_storage()
    clean_title = " ".join(title.strip().split())
    if not clean_title:
        raise ValueError("Conversation title cannot be empty.")
    if len(clean_title) > 80:
        clean_title = clean_title[:79].rstrip() + "…"
    now = current_timestamp()

    with get_connection() as conn:
        cursor = conn.execute(
            """
            UPDATE conversations
            SET title = ?, updated_at = ?
            WHERE conversation_id = ? AND user_id = ?
            """,
            (clean_title, now, conversation_id, user_id.strip()),
        )
        conn.commit()

    if cursor.rowcount == 0:
        return None
    return get_conversation(conversation_id)


def delete_conversation(conversation_id: str, user_id: str) -> bool:
    """Delete a conversation and its messages after verifying ownership."""
    initialize_web_storage()
    with get_connection() as conn:
        cursor = conn.execute(
            """
            DELETE FROM conversations
            WHERE conversation_id = ? AND user_id = ?
            """,
            (conversation_id, user_id.strip()),
        )
        conn.commit()
    return cursor.rowcount > 0


def add_dedup_message(
    conversation_id: str,
    role: str,
    content: str,
    metadata: dict[str, Any] | None = None,
    client_message_id: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """
    Persist a conversation message atomically while preventing duplicates.

    Returns (message_dict, deduplicated_bool).
    """
    initialize_web_storage()

    allowed_roles = {"user", "assistant", "system", "agent"}
    if role not in allowed_roles:
        raise ValueError("Invalid message role.")
    if not content or not content.strip():
        raise ValueError("Message content cannot be empty.")

    clean_client_id = (
        client_message_id.strip()
        if isinstance(client_message_id, str) and client_message_id.strip()
        else None
    )
    message_id = str(uuid.uuid4())
    now = current_timestamp()
    meta_json = json.dumps(metadata or {})

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")

        conv = conn.execute(
            "SELECT * FROM conversations WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        if not conv:
            conn.rollback()
            raise ValueError("Conversation not found.")

        if clean_client_id:
            existing = conn.execute(
                """
                SELECT * FROM conversation_messages
                WHERE conversation_id = ? AND client_message_id = ?
                """,
                (conversation_id, clean_client_id),
            ).fetchone()
            if existing:
                conn.commit()
                item = dict(existing)
                item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
                return item, True

        try:
            conn.execute(
                """
                INSERT INTO conversation_messages (
                    message_id,
                    conversation_id,
                    role,
                    content,
                    metadata_json,
                    created_at,
                    client_message_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message_id,
                    conversation_id,
                    role,
                    content.strip(),
                    meta_json,
                    now,
                    clean_client_id,
                ),
            )
        except sqlite3.IntegrityError:
            conn.rollback()
            if clean_client_id:
                existing = conn.execute(
                    """
                    SELECT * FROM conversation_messages
                    WHERE conversation_id = ? AND client_message_id = ?
                    """,
                    (conversation_id, clean_client_id),
                ).fetchone()
                if existing:
                    item = dict(existing)
                    item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
                    return item, True
            raise

        # Auto-title conversation on first user message when no title is set.
        if role == "user" and not conv["title"]:
            conn.execute(
                """
                UPDATE conversations
                SET title = ?, updated_at = ?
                WHERE conversation_id = ?
                """,
                (_derive_title(content), now, conversation_id),
            )
        else:
            conn.execute(
                """
                UPDATE conversations
                SET updated_at = ?
                WHERE conversation_id = ?
                """,
                (now, conversation_id),
            )

        row = conn.execute(
            "SELECT * FROM conversation_messages WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        conn.commit()

    item = dict(row)
    item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
    return item, False


def get_assistant_reply_for_client_id(
    conversation_id: str,
    client_message_id: str,
) -> dict[str, Any] | None:
    """Return the assistant reply already generated for a client_message_id."""
    initialize_web_storage()
    reply_key = f"reply:{client_message_id.strip()}"
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT * FROM conversation_messages
            WHERE conversation_id = ? AND client_message_id = ?
            """,
            (conversation_id, reply_key),
        ).fetchone()
    if not row:
        return None
    item = dict(row)
    item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
    return item


def list_user_conversations_summary(
    user_id: str,
    search: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List conversations with derived title, last message preview, and unread count."""
    initialize_web_storage()
    clean_user = user_id.strip()
    search_term = search.strip().lower() if isinstance(search, str) and search.strip() else None

    with get_connection() as conn:
        conv_rows = conn.execute(
            """
            SELECT c.*, w.status AS active_workflow_status
            FROM conversations c
            LEFT JOIN workflow_runs w ON c.active_workflow_id = w.workflow_id
            WHERE c.user_id = ?
            ORDER BY c.updated_at DESC
            LIMIT ?
            """,
            (clean_user, limit),
        ).fetchall()

        summaries: list[dict[str, Any]] = []
        for row in conv_rows:
            conv = dict(row)
            conv_id = conv["conversation_id"]

            last_msg = conn.execute(
                """
                SELECT role, content, created_at
                FROM conversation_messages
                WHERE conversation_id = ?
                ORDER BY rowid DESC
                LIMIT 1
                """,
                (conv_id,),
            ).fetchone()

            first_user_msg = conn.execute(
                """
                SELECT content
                FROM conversation_messages
                WHERE conversation_id = ? AND role = 'user'
                ORDER BY rowid ASC
                LIMIT 1
                """,
                (conv_id,),
            ).fetchone()

            last_read_at = conv.get("last_read_at") or ""
            unread_count = conn.execute(
                """
                SELECT COUNT(*)
                FROM conversation_messages
                WHERE conversation_id = ?
                  AND role = 'assistant'
                  AND created_at > ?
                """,
                (conv_id, last_read_at),
            ).fetchone()[0]

            msg_count = conn.execute(
                """
                SELECT COUNT(*)
                FROM conversation_messages
                WHERE conversation_id = ?
                """,
                (conv_id,),
            ).fetchone()[0]

            title = conv.get("title")
            if not title:
                title = (
                    _derive_title(first_user_msg["content"])
                    if first_user_msg
                    else "New Conversation"
                )

            preview = (
                " ".join(last_msg["content"].split())
                if last_msg
                else "No messages yet"
            )
            if len(preview) > 72:
                preview = preview[:71].rstrip() + "…"

            item = {
                "conversation_id": conv_id,
                "user_id": conv["user_id"],
                "title": title,
                "status": conv["status"],
                "active_workflow_id": conv.get("active_workflow_id"),
                "active_workflow_status": conv.get("active_workflow_status"),
                "last_message_preview": preview,
                "last_message_role": last_msg["role"] if last_msg else None,
                "last_activity_at": (
                    last_msg["created_at"] if last_msg else conv["updated_at"]
                ),
                "unread_count": int(unread_count or 0),
                "message_count": int(msg_count or 0),
                "created_at": conv["created_at"],
                "updated_at": conv["updated_at"],
            }

            if search_term:
                matches_meta = (
                    search_term in item["title"].lower()
                    or search_term in item["last_message_preview"].lower()
                )
                if not matches_meta:
                    msg_match = conn.execute(
                        """
                        SELECT 1 FROM conversation_messages
                        WHERE conversation_id = ? AND LOWER(content) LIKE ?
                        LIMIT 1
                        """,
                        (conv_id, f"%{search_term}%"),
                    ).fetchone()
                    if not msg_match:
                        continue

            summaries.append(item)

    return summaries


def list_workflows_for_user(
    user_id: str | None = None,
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """List persisted workflows from workflow_runs with optional filters."""
    initialize_web_storage()

    where_clauses: list[str] = []
    params: list[Any] = []

    if user_id and user_id.strip():
        where_clauses.append("user_id = ?")
        params.append(user_id.strip())

    if status and status.strip():
        where_clauses.append("status = ?")
        params.append(status.strip().upper())

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM workflow_runs
            {where_sql}
            ORDER BY updated_at DESC
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        ).fetchall()

        total = conn.execute(
            f"SELECT COUNT(*) FROM workflow_runs {where_sql}",
            params,
        ).fetchone()[0]

    workflows = []
    for row in rows:
        wf = dict(row)
        wf["plan"] = json.loads(wf.pop("plan_json") or "{}")
        wf["context"] = json.loads(wf.pop("context_json") or "{}")
        workflows.append(wf)

    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "workflows": workflows,
    }


initialize_web_storage()
