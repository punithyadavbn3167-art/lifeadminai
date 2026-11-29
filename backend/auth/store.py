"""Persistent SQLite storage for users and authenticated sessions."""

import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from auth.config import SESSION_TTL_SECONDS
from auth.security import (
    hash_password,
    hash_session_token,
    sign_session_token,
    unsign_session_token,
    verify_password,
)


DB_PATH = Path(__file__).resolve().parent.parent / "lifeadmin.db"

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,40}$")


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def current_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def initialize_auth_tables() -> None:
    """Create users and auth_sessions tables without affecting existing tables."""
    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS auth_sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                revoked_at TEXT,
                FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
            )
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_auth_sessions_user
            ON auth_sessions(user_id, revoked_at)
        """)
        conn.commit()


def _public_user(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    data.pop("password_hash", None)
    return data


def register_user(
    username: str,
    password: str,
    display_name: str | None = None,
    role: str = "user",
) -> dict[str, Any]:
    """Register a new user with scrypt-hashed password."""
    initialize_auth_tables()

    if not isinstance(username, str) or not USERNAME_RE.fullmatch(username.strip()):
        raise ValueError(
            "Username must be 3-40 characters using letters, numbers, '.', '_' or '-'."
        )
    clean_username = username.strip().lower()
    clean_display = (
        display_name.strip()
        if isinstance(display_name, str) and display_name.strip()
        else username.strip()
    )
    pw_hash = hash_password(password)
    user_id = f"usr_{uuid.uuid4().hex[:16]}"
    now = current_timestamp()

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            existing = conn.execute(
                "SELECT user_id FROM users WHERE LOWER(username) = ?",
                (clean_username,),
            ).fetchone()
            if existing:
                conn.rollback()
                raise FileExistsError("An account with this username already exists.")

            conn.execute(
                """
                INSERT INTO users (
                    user_id, username, display_name, password_hash,
                    role, is_active, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (user_id, clean_username, clean_display, pw_hash, role, now, now),
            )
            row = conn.execute(
                "SELECT * FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    return _public_user(row)


def authenticate_user(username: str, password: str) -> dict[str, Any] | None:
    """Verify username and password and return public user info or None."""
    initialize_auth_tables()
    if not isinstance(username, str) or not username.strip():
        return None
    clean_username = username.strip().lower()

    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE LOWER(username) = ?",
            (clean_username,),
        ).fetchone()

    if not row or not row["is_active"]:
        return None
    if not verify_password(password, row["password_hash"]):
        return None
    return _public_user(row)


def create_session(user_id: str) -> dict[str, Any]:
    """Create a persistent server-side session and return the signed token."""
    initialize_auth_tables()
    session_id = str(uuid.uuid4())
    token = sign_session_token(session_id=session_id, user_id=user_id)
    token_hash = hash_session_token(token)
    now = datetime.now(timezone.utc)
    expires_at = (now + timedelta(seconds=SESSION_TTL_SECONDS)).isoformat()

    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO auth_sessions (
                session_id, user_id, token_hash, created_at, expires_at, revoked_at
            )
            VALUES (?, ?, ?, ?, ?, NULL)
            """,
            (session_id, user_id, token_hash, now.isoformat(), expires_at),
        )
        conn.commit()

    return {
        "session_id": session_id,
        "access_token": token,
        "expires_at": expires_at,
    }


def verify_session_token(token: str | None) -> dict[str, Any] | None:
    """Validate cryptographic token signature, SQLite session record, and active user."""
    if not token:
        return None
    payload = unsign_session_token(token)
    if not payload:
        return None

    initialize_auth_tables()
    session_id = payload["sid"]
    user_id = payload["uid"]
    token_hash = hash_session_token(token)
    now_iso = current_timestamp()

    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT u.*, s.session_id, s.expires_at, s.revoked_at
            FROM auth_sessions s
            JOIN users u ON s.user_id = u.user_id
            WHERE s.session_id = ?
              AND s.user_id = ?
              AND s.token_hash = ?
            """,
            (session_id, user_id, token_hash),
        ).fetchone()

    if not row:
        return None
    if row["revoked_at"] is not None:
        return None
    if row["expires_at"] <= now_iso:
        return None
    if not row["is_active"]:
        return None

    return {
        "user_id": row["user_id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "session_id": row["session_id"],
        "expires_at": row["expires_at"],
    }


def revoke_session_token(token: str | None) -> bool:
    """Revoke an active session token in SQLite on logout."""
    if not token:
        return False
    initialize_auth_tables()
    token_hash = hash_session_token(token)
    now = current_timestamp()

    with get_connection() as conn:
        cursor = conn.execute(
            """
            UPDATE auth_sessions
            SET revoked_at = ?
            WHERE token_hash = ? AND revoked_at IS NULL
            """,
            (now, token_hash),
        )
        conn.commit()
    return cursor.rowcount > 0


def update_user_display_name(user_id: str, display_name: str) -> dict[str, Any]:
    initialize_auth_tables()
    clean_name = display_name.strip()
    if not clean_name:
        raise ValueError("Display name cannot be empty.")
    now = current_timestamp()
    with get_connection() as conn:
        conn.execute(
            "UPDATE users SET display_name = ?, updated_at = ? WHERE user_id = ?",
            (clean_name, now, user_id),
        )
        row = conn.execute(
            "SELECT * FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        conn.commit()
    if not row:
        raise ValueError("User not found.")
    return _public_user(row)


initialize_auth_tables()
