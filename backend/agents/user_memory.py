
import sqlite3
import uuid

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


DB_PATH = Path(__file__).resolve().parent.parent / "lifeadmin.db"


def get_connection():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def current_timestamp():
    return datetime.now(timezone.utc).isoformat()


def initialize_memory_table():
    connection = get_connection()

    try:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS user_memories (
                memory_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                category TEXT NOT NULL,
                memory_key TEXT NOT NULL,
                memory_value TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'USER_EXPLICIT',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(user_id, category, memory_key)
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_user_memories_user
            ON user_memories(user_id)
        """)

        connection.commit()

    finally:
        connection.close()


def save_memory(
    user_id: str,
    category: str,
    memory_key: str,
    memory_value: str,
    source: str = "USER_EXPLICIT"
):
    user_id = str(user_id).strip()
    category = str(category).strip().lower()
    memory_key = str(memory_key).strip()
    memory_value = str(memory_value).strip()
    source = str(source).strip()

    if not all([user_id, category, memory_key, memory_value, source]):
        raise ValueError("All memory fields must contain values.")

    if len(memory_value) > 2000:
        raise ValueError("Memory value cannot exceed 2000 characters.")

    connection = get_connection()
    now = current_timestamp()

    try:
        existing = connection.execute("""
            SELECT memory_id
            FROM user_memories
            WHERE user_id = ?
              AND category = ?
              AND memory_key = ?
        """, (user_id, category, memory_key)).fetchone()

        if existing:
            memory_id = existing["memory_id"]

            connection.execute("""
                UPDATE user_memories
                SET memory_value = ?,
                    source = ?,
                    updated_at = ?
                WHERE memory_id = ?
                  AND user_id = ?
            """, (
                memory_value,
                source,
                now,
                memory_id,
                user_id
            ))

        else:
            memory_id = str(uuid.uuid4())

            connection.execute("""
                INSERT INTO user_memories (
                    memory_id,
                    user_id,
                    category,
                    memory_key,
                    memory_value,
                    source,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                memory_id,
                user_id,
                category,
                memory_key,
                memory_value,
                source,
                now,
                now
            ))

        connection.commit()

        return {
            "status": "SAVED",
            "memory_id": memory_id,
            "user_id": user_id,
            "category": category,
            "memory_key": memory_key,
            "memory_value": memory_value
        }

    finally:
        connection.close()


def get_memories(
    user_id: str,
    category: Optional[str] = None
):
    user_id = str(user_id).strip()

    if not user_id:
        raise ValueError("user_id is required.")

    connection = get_connection()

    try:
        if category:
            rows = connection.execute("""
                SELECT *
                FROM user_memories
                WHERE user_id = ?
                  AND category = ?
                ORDER BY updated_at DESC
            """, (user_id, category.strip().lower())).fetchall()

        else:
            rows = connection.execute("""
                SELECT *
                FROM user_memories
                WHERE user_id = ?
                ORDER BY updated_at DESC
            """, (user_id,)).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


def get_memory(
    user_id: str,
    category: str,
    memory_key: str
):
    connection = get_connection()

    try:
        row = connection.execute("""
            SELECT *
            FROM user_memories
            WHERE user_id = ?
              AND category = ?
              AND memory_key = ?
        """, (
            str(user_id).strip(),
            str(category).strip().lower(),
            str(memory_key).strip()
        )).fetchone()

        return dict(row) if row else None

    finally:
        connection.close()


def delete_memory(user_id: str, memory_id: str):
    connection = get_connection()

    try:
        cursor = connection.execute("""
            DELETE FROM user_memories
            WHERE user_id = ?
              AND memory_id = ?
        """, (
            str(user_id).strip(),
            str(memory_id).strip()
        ))

        connection.commit()

        return {
            "status": "DELETED" if cursor.rowcount else "NOT_FOUND",
            "memory_id": memory_id
        }

    finally:
        connection.close()


# Create the table when this module is imported.
initialize_memory_table()
