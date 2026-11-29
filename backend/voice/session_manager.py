
import sqlite3
import uuid
from datetime import datetime, timezone

DB_PATH = "voice_sessions.db"


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def initialize_database():
    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS voice_sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT,
                transcription TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'REVIEWING',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        conn.commit()


def create_session(user_id=None):
    session_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()

    with get_connection() as conn:
        conn.execute("""
            INSERT INTO voice_sessions
            (session_id, user_id, transcription, status, created_at, updated_at)
            VALUES (?, ?, '', 'REVIEWING', ?, ?)
        """, (session_id, user_id, now, now))
        conn.commit()

    return get_session(session_id)


def get_session(session_id):
    with get_connection() as conn:
        row = conn.execute("""
            SELECT * FROM voice_sessions
            WHERE session_id = ?
        """, (session_id,)).fetchone()

    return dict(row) if row else None


def update_transcription(session_id, transcription):
    now = datetime.now(timezone.utc).isoformat()

    with get_connection() as conn:
        cursor = conn.execute("""
            UPDATE voice_sessions
            SET transcription = ?, status = 'REVIEWING', updated_at = ?
            WHERE session_id = ?
        """, (transcription, now, session_id))
        conn.commit()

    if cursor.rowcount == 0:
        return None

    return get_session(session_id)


def append_text(session_id, additional_text):
    session = get_session(session_id)

    if not session:
        return None

    current_text = session["transcription"].strip()
    additional_text = additional_text.strip()

    if not additional_text:
        return session

    combined_text = (
        f"{current_text}\n{additional_text}"
        if current_text
        else additional_text
    )

    return update_transcription(session_id, combined_text)


def confirm_session(session_id):
    session = get_session(session_id)

    if not session:
        return None

    if not session["transcription"].strip():
        raise ValueError("Cannot confirm an empty voice session.")

    now = datetime.now(timezone.utc).isoformat()

    with get_connection() as conn:
        conn.execute("""
            UPDATE voice_sessions
            SET status = 'CONFIRMED', updated_at = ?
            WHERE session_id = ?
        """, (now, session_id))
        conn.commit()

    return get_session(session_id)


initialize_database()
