"""Persistent SQLite storage for user to-do tasks."""

from __future__ import annotations

import logging
import sqlite3
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


DB_PATH = Path(__file__).resolve().parent.parent / "lifeadmin.db"
TIMEZONE = ZoneInfo("Asia/Kolkata")
VALID_TASK_STATUSES = {"PENDING", "COMPLETED", "CANCELLED", "DELETED"}

logger = logging.getLogger("lifeadmin.tasks")


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def current_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _validate_optional_iso_date(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10]).isoformat()
    except ValueError as exc:
        raise ValueError(f"Invalid {field_name}. Expected YYYY-MM-DD.") from exc


def initialize_tasks_table() -> None:
    """Create the user_tasks table and indexes without altering existing tables."""
    with get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_tasks (
                task_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                workflow_id TEXT,
                workflow_task_id TEXT,
                bill_id TEXT,
                title TEXT NOT NULL,
                description TEXT,
                due_date TEXT,
                date_range_start TEXT,
                date_range_end TEXT,
                relative_date_label TEXT,
                status TEXT NOT NULL DEFAULT 'PENDING',
                source TEXT NOT NULL DEFAULT 'CHAT',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )

        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(user_tasks)").fetchall()
        }
        if "bill_id" not in columns:
            conn.execute("ALTER TABLE user_tasks ADD COLUMN bill_id TEXT")

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_user_tasks_user_due
            ON user_tasks(user_id, status, due_date)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_user_tasks_bill_id
            ON user_tasks(bill_id)
            WHERE bill_id IS NOT NULL
            """
        )

        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_user_tasks_workflow_task
            ON user_tasks(user_id, workflow_id, workflow_task_id)
            WHERE workflow_id IS NOT NULL AND workflow_task_id IS NOT NULL
            """
        )

        conn.commit()


def save_user_task(
    *,
    user_id: str,
    title: str,
    due_date: str | None = None,
    date_range_start: str | None = None,
    date_range_end: str | None = None,
    relative_date_label: str | None = None,
    description: str | None = None,
    bill_id: str | None = None,
    workflow_id: str | None = None,
    workflow_task_id: str | None = None,
    source: str = "CHAT",
) -> dict[str, Any]:
    """Persist a user to-do task in SQLite, idempotent per (user_id, workflow_id, workflow_task_id)."""
    clean_user_id = str(user_id or "").strip()
    if not clean_user_id:
        raise ValueError("User ID is required.")

    clean_title = " ".join(str(title or "").strip().split())
    if not clean_title:
        raise ValueError("Task title is required.")

    norm_due_date = _validate_optional_iso_date(due_date, "due_date")
    norm_range_start = _validate_optional_iso_date(date_range_start, "date_range_start")
    norm_range_end = _validate_optional_iso_date(date_range_end, "date_range_end")

    clean_label = str(relative_date_label or "").strip() or None
    clean_desc = str(description or "").strip() or None
    clean_bill_id = str(bill_id or "").strip() or None
    clean_wf_id = str(workflow_id or "").strip() or None
    clean_wf_task_id = str(workflow_task_id or "").strip() or None
    clean_source = str(source or "CHAT").strip().upper() or "CHAT"

    initialize_tasks_table()
    now = current_timestamp()

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")

        if clean_wf_id and clean_wf_task_id:
            existing = conn.execute(
                """
                SELECT * FROM user_tasks
                WHERE user_id = ? AND workflow_id = ? AND workflow_task_id = ?
                """,
                (clean_user_id, clean_wf_id, clean_wf_task_id),
            ).fetchone()
            if existing is not None:
                result = dict(existing)
                result["reused_existing"] = True
                return result

        task_id = f"tsk_{uuid.uuid4().hex[:12]}"
        conn.execute(
            """
            INSERT INTO user_tasks (
                task_id,
                user_id,
                workflow_id,
                workflow_task_id,
                bill_id,
                title,
                description,
                due_date,
                date_range_start,
                date_range_end,
                relative_date_label,
                status,
                source,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
            """,
            (
                task_id,
                clean_user_id,
                clean_wf_id,
                clean_wf_task_id,
                clean_bill_id,
                clean_title,
                clean_desc,
                norm_due_date,
                norm_range_start,
                norm_range_end,
                clean_label,
                clean_source,
                now,
                now,
            ),
        )
        saved = conn.execute(
            "SELECT * FROM user_tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        conn.commit()

    result = dict(saved)
    result["reused_existing"] = False
    logger.info(
        "Persisted user task %s for user %s (due_date=%s)",
        task_id,
        clean_user_id,
        norm_due_date,
    )
    return result


def list_user_tasks(
    user_id: str,
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """Return user tasks strictly scoped to user_id."""
    clean_user_id = str(user_id or "").strip()
    if not clean_user_id:
        raise ValueError("User ID is required.")

    initialize_tasks_table()
    where_clauses = ["user_id = ?"]
    params: list[Any] = [clean_user_id]

    if status:
        clean_status = status.strip().upper()
        if clean_status not in VALID_TASK_STATUSES:
            raise ValueError(f"Unsupported task status filter: {status}")
        where_clauses.append("status = ?")
        params.append(clean_status)
    else:
        where_clauses.append("UPPER(COALESCE(status, 'PENDING')) != 'DELETED'")

    where_sql = " AND ".join(where_clauses)
    with get_connection() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) FROM user_tasks WHERE {where_sql}",
            tuple(params),
        ).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT * FROM user_tasks
            WHERE {where_sql}
            ORDER BY
                CASE status WHEN 'PENDING' THEN 0 WHEN 'COMPLETED' THEN 1 ELSE 2 END ASC,
                COALESCE(due_date, date_range_start, '9999-12-31') ASC,
                created_at DESC
            LIMIT ? OFFSET ?
            """,
            tuple([*params, max(1, min(limit, 500)), max(0, offset)]),
        ).fetchall()

    tasks = [dict(row) for row in rows]
    pending_count = sum(1 for t in tasks if t.get("status") == "PENDING")
    return {
        "user_id": clean_user_id,
        "count": len(tasks),
        "total_count": int(total),
        "pending_count": pending_count,
        "tasks": tasks,
    }


def get_user_task(user_id: str, task_id: str) -> dict[str, Any] | None:
    """Fetch a single task only if owned by user_id."""
    clean_user_id = str(user_id or "").strip()
    clean_task_id = str(task_id or "").strip()
    if not clean_user_id or not clean_task_id:
        return None

    initialize_tasks_table()
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM user_tasks WHERE task_id = ? AND user_id = ?",
            (clean_task_id, clean_user_id),
        ).fetchone()
    return dict(row) if row is not None else None


def get_task_by_id(task_id: str) -> dict[str, Any] | None:
    """Fetch raw task record by primary key for route-level 404 vs 403 checks."""
    clean_task_id = str(task_id or "").strip()
    if not clean_task_id:
        return None
    initialize_tasks_table()
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM user_tasks WHERE task_id = ?",
            (clean_task_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def complete_user_task(user_id: str, task_id: str) -> dict[str, Any] | None:
    """Mark a task owned by user_id as COMPLETED."""
    clean_user_id = str(user_id or "").strip()
    clean_task_id = str(task_id or "").strip()
    if not clean_user_id or not clean_task_id:
        return None

    initialize_tasks_table()
    now = current_timestamp()
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT * FROM user_tasks WHERE task_id = ? AND user_id = ?",
            (clean_task_id, clean_user_id),
        ).fetchone()
        if existing is None:
            return None
        conn.execute(
            """
            UPDATE user_tasks
            SET status = 'COMPLETED', updated_at = ?
            WHERE task_id = ? AND user_id = ?
            """,
            (now, clean_task_id, clean_user_id),
        )
        updated = conn.execute(
            "SELECT * FROM user_tasks WHERE task_id = ? AND user_id = ?",
            (clean_task_id, clean_user_id),
        ).fetchone()
        conn.commit()
    return dict(updated) if updated is not None else None


def find_matching_tasks_for_deletion(
    user_id: str,
    *,
    target_task_id: str | None = None,
    bill: dict[str, Any] | None = None,
    category: str | None = None,
    provider: str | None = None,
    title_query: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Find active (non-deleted) tasks owned strictly by user_id."""
    all_tasks = list_user_tasks(user_id, limit=limit)["tasks"]
    if not all_tasks:
        return []

    if target_task_id:
        clean_tid = str(target_task_id).strip()
        return [t for t in all_tasks if t.get("task_id") == clean_tid]

    if bill:
        bill_id = str(bill.get("bill_id") or "").strip()
        if bill_id:
            fk_hits = [t for t in all_tasks if t.get("bill_id") == bill_id]
            if fk_hits:
                return fk_hits

        bill_cat = str(bill.get("category") or category or "").strip().lower()
        bill_prov = str(bill.get("provider") or provider or "").strip().lower()
        bill_due = str(bill.get("due_date") or "")[:10]

        scored: list[tuple[int, dict[str, Any]]] = []
        for t in all_tasks:
            text_l = f"{t.get('title') or ''} {t.get('description') or ''}".lower()
            score = 0
            if bill_due and str(t.get("due_date") or "")[:10] == bill_due:
                score += 4
            if bill_cat and bill_cat != "utility" and bill_cat in text_l:
                score += 4
            if bill_prov and bill_prov != bill_cat and bill_prov in text_l:
                score += 3
            if "bill" in text_l and ("pay" in text_l or "payment" in text_l):
                score += 2
            # Require at least a category/provider/due-date+bill signal; never match unrelated tasks.
            if score >= 4 or (bill_cat and bill_cat != "utility" and bill_cat in text_l):
                scored.append((score, t))

        if scored:
            scored.sort(key=lambda item: (-item[0], str(item[1].get("due_date") or "9999-12-31")))
            top_score = scored[0][0]
            return [item[1] for item in scored if item[0] == top_score]
        return []

    stop_words = {
        "my", "the", "a", "an", "this", "that", "its", "old", "related",
        "linked", "task", "tasks", "to", "for", "delete", "remove", "cancel",
    }
    raw_q = str(title_query or "").lower()
    tokens = [w for w in raw_q.replace("-", " ").split() if w not in stop_words and len(w) >= 3]
    if category and str(category).lower() != "utility" and str(category).lower() not in tokens:
        tokens.append(str(category).lower())

    if not tokens:
        return all_tasks

    matches = [
        t
        for t in all_tasks
        if any(
            tok in f"{t.get('title') or ''} {t.get('description') or ''}".lower()
            for tok in tokens
        )
    ]
    return matches


def delete_user_task_record(
    user_id: str,
    task_id: str,
    *,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Soft-delete an owned task (status='DELETED'), optionally inside an external transaction."""
    clean_user = str(user_id or "").strip()
    clean_tid = str(task_id or "").strip()
    if not clean_user:
        raise ValueError("User ID is required.")
    if not clean_tid:
        raise ValueError("Task ID is required.")

    initialize_tasks_table()
    now = current_timestamp()

    def _run(db_conn: sqlite3.Connection) -> dict[str, Any]:
        existing = db_conn.execute(
            "SELECT * FROM user_tasks WHERE task_id = ?",
            (clean_tid,),
        ).fetchone()
        if existing is None:
            raise LookupError("Task not found.")
        if existing["user_id"] != clean_user:
            raise PermissionError("Task does not belong to this user.")
        if str(existing["status"] or "").upper() == "DELETED":
            res = dict(existing)
            res["already_deleted"] = True
            return res

        db_conn.execute(
            """
            UPDATE user_tasks
            SET status = 'DELETED', updated_at = ?
            WHERE task_id = ? AND user_id = ?
            """,
            (now, clean_tid, clean_user),
        )
        updated = db_conn.execute(
            "SELECT * FROM user_tasks WHERE task_id = ?",
            (clean_tid,),
        ).fetchone()
        res = dict(updated)
        res["already_deleted"] = False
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
