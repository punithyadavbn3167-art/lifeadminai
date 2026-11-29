
import json
import sqlite3
import uuid

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


DB_PATH = Path(__file__).resolve().parent.parent / "lifeadmin.db"

# A task left RUNNING beyond this period is considered interrupted.
DEFAULT_LEASE_MINUTES = 5

VALID_STATUSES = {
    "RUNNING",
    "COMPLETED",
    "FAILED",
    "NEEDS_RECONCILIATION",
}

VALID_RECONCILIATION_OUTCOMES = {
    "COMPLETED",
    "NOT_COMPLETED",
    "UNCERTAIN",
}


def get_connection():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def current_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def serialize_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
    )


def initialize_task_execution_table():
    """Create persistent task execution, reconciliation, and retry storage."""

    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS workflow_task_executions (
                execution_id TEXT PRIMARY KEY,
                workflow_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                status TEXT NOT NULL,
                attempt_count INTEGER NOT NULL DEFAULT 1,
                input_json TEXT NOT NULL DEFAULT '{}',
                result_json TEXT,
                last_error TEXT,
                started_at TEXT NOT NULL,
                completed_at TEXT,
                updated_at TEXT NOT NULL,

                UNIQUE(workflow_id, task_id),

                FOREIGN KEY (workflow_id)
                REFERENCES workflow_runs(workflow_id)
                ON DELETE CASCADE
            )
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_task_execution_status
            ON workflow_task_executions(status, updated_at)
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_reconciliation_audit (
                reconciliation_id TEXT PRIMARY KEY,
                execution_id TEXT NOT NULL,
                workflow_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                outcome TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                reason TEXT NOT NULL,
                verified_result_json TEXT,
                created_at TEXT NOT NULL,

                CHECK (
                    outcome IN (
                        'COMPLETED',
                        'NOT_COMPLETED',
                        'UNCERTAIN'
                    )
                ),

                FOREIGN KEY (execution_id)
                REFERENCES workflow_task_executions(execution_id)
                ON DELETE CASCADE,

                FOREIGN KEY (workflow_id)
                REFERENCES workflow_runs(workflow_id)
                ON DELETE CASCADE
            )
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_reconciliation_workflow_task
            ON task_reconciliation_audit(
                workflow_id,
                task_id,
                created_at
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_retry_audit (
                retry_id TEXT PRIMARY KEY,
                execution_id TEXT NOT NULL,
                workflow_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                attempt_number INTEGER NOT NULL,
                actor_id TEXT NOT NULL,
                reason TEXT NOT NULL,
                authorized_at TEXT NOT NULL,

                UNIQUE(workflow_id, task_id, attempt_number),

                FOREIGN KEY (execution_id)
                REFERENCES workflow_task_executions(execution_id)
                ON DELETE CASCADE,

                FOREIGN KEY (workflow_id)
                REFERENCES workflow_runs(workflow_id)
                ON DELETE CASCADE
            )
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_task_retry_workflow_task
            ON task_retry_audit(
                workflow_id,
                task_id,
                authorized_at
            )
        """)

        conn.commit()


def _row_to_execution(row):
    if not row:
        return None

    execution = dict(row)

    execution["input"] = json.loads(
        execution.pop("input_json") or "{}"
    )

    result_json = execution.pop("result_json")
    execution["result"] = (
        json.loads(result_json)
        if result_json is not None
        else None
    )

    return execution


def _row_to_reconciliation(row):
    if not row:
        return None

    record = dict(row)

    result_json = record.pop("verified_result_json")
    record["verified_result"] = (
        json.loads(result_json)
        if result_json is not None
        else None
    )

    return record


def _row_to_retry(row):
    if not row:
        return None

    return dict(row)


def get_task_execution(
    workflow_id: str,
    task_id: str,
) -> dict[str, Any] | None:

    initialize_task_execution_table()

    with get_connection() as conn:
        row = conn.execute("""
            SELECT *
            FROM workflow_task_executions
            WHERE workflow_id = ?
              AND task_id = ?
        """, (
            workflow_id,
            task_id,
        )).fetchone()

    return _row_to_execution(row)


def claim_task_execution(
    workflow_id: str,
    task_id: str,
    input_data: dict[str, Any] | None = None,
    allow_failed_retry: bool = False,
) -> dict[str, Any]:
    """
    Atomically claim a task for execution.

    Completed tasks are never claimed again.
    Running tasks cannot be claimed concurrently.
    Failed tasks require an explicit retry decision.
    Reconciliation tasks cannot be automatically retried.

    New user-authorized retries should use
    authorize_and_claim_task_retry().
    """

    if not workflow_id or not workflow_id.strip():
        raise ValueError("Workflow ID is required.")

    if not task_id or not task_id.strip():
        raise ValueError("Task ID is required.")

    if input_data is not None and not isinstance(input_data, dict):
        raise ValueError("Task input must be a dictionary.")

    initialize_task_execution_table()

    normalized_input = input_data or {}
    input_json = serialize_json(normalized_input)
    now = current_timestamp()

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")

        row = conn.execute("""
            SELECT *
            FROM workflow_task_executions
            WHERE workflow_id = ?
              AND task_id = ?
        """, (
            workflow_id,
            task_id,
        )).fetchone()

        if row:
            existing_input = row["input_json"] or "{}"

            if existing_input != input_json:
                raise ValueError(
                    "Task input changed after execution was journaled. "
                    "Create a revised workflow task instead."
                )

            status = row["status"]

            if status == "COMPLETED":
                conn.commit()
                return {
                    "claimed": False,
                    "reason": "ALREADY_COMPLETED",
                    "execution": _row_to_execution(row),
                }

            if status == "RUNNING":
                conn.commit()
                return {
                    "claimed": False,
                    "reason": "ALREADY_RUNNING",
                    "execution": _row_to_execution(row),
                }

            if status == "NEEDS_RECONCILIATION":
                conn.commit()
                return {
                    "claimed": False,
                    "reason": "RECONCILIATION_REQUIRED",
                    "execution": _row_to_execution(row),
                }

            if status == "FAILED" and not allow_failed_retry:
                conn.commit()
                return {
                    "claimed": False,
                    "reason": "EXPLICIT_RETRY_REQUIRED",
                    "execution": _row_to_execution(row),
                }

            if status != "FAILED":
                conn.commit()
                return {
                    "claimed": False,
                    "reason": "UNCLAIMABLE_STATUS",
                    "execution": _row_to_execution(row),
                }

            # Legacy clarification retry path.
            # New explicit user retries must use
            # authorize_and_claim_task_retry().
            conn.execute("""
                UPDATE workflow_task_executions
                SET status = 'RUNNING',
                    attempt_count = attempt_count + 1,
                    result_json = NULL,
                    last_error = NULL,
                    started_at = ?,
                    completed_at = NULL,
                    updated_at = ?
                WHERE workflow_id = ?
                  AND task_id = ?
            """, (
                now,
                now,
                workflow_id,
                task_id,
            ))

        else:
            conn.execute("""
                INSERT INTO workflow_task_executions (
                    execution_id,
                    workflow_id,
                    task_id,
                    status,
                    attempt_count,
                    input_json,
                    result_json,
                    last_error,
                    started_at,
                    completed_at,
                    updated_at
                )
                VALUES (?, ?, ?, 'RUNNING', 1, ?, NULL, NULL, ?, NULL, ?)
            """, (
                str(uuid.uuid4()),
                workflow_id,
                task_id,
                input_json,
                now,
                now,
            ))

        conn.commit()

    return {
        "claimed": True,
        "reason": "CLAIMED",
        "execution": get_task_execution(
            workflow_id,
            task_id,
        ),
    }


def authorize_and_claim_task_retry(
    workflow_id: str,
    task_id: str,
    actor_id: str,
    reason: str,
) -> dict[str, Any]:
    """
    Atomically authorize and claim a new task attempt.

    Requirements:
    - The task must be FAILED.
    - Its latest reconciliation outcome must be NOT_COMPLETED.
    - If this is not the first retry, the reconciliation must
      have been created after the previous retry authorization.
    - An explicit actor and reason must be provided.

    This function does not execute the specialist operation.
    """

    if not workflow_id or not workflow_id.strip():
        raise ValueError("Workflow ID is required.")

    if not task_id or not task_id.strip():
        raise ValueError("Task ID is required.")

    if not isinstance(actor_id, str) or not actor_id.strip():
        raise ValueError("A retry actor ID is required.")

    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("A retry reason is required.")

    initialize_task_execution_table()

    now = current_timestamp()
    retry_id = str(uuid.uuid4())

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")

        execution = conn.execute("""
            SELECT *
            FROM workflow_task_executions
            WHERE workflow_id = ?
              AND task_id = ?
        """, (
            workflow_id,
            task_id,
        )).fetchone()

        if not execution:
            raise ValueError("Task execution record not found.")

        if execution["status"] != "FAILED":
            raise ValueError(
                "Only FAILED tasks can receive a retry authorization."
            )

        latest_reconciliation = conn.execute("""
            SELECT *
            FROM task_reconciliation_audit
            WHERE workflow_id = ?
              AND task_id = ?
            ORDER BY created_at DESC, reconciliation_id DESC
            LIMIT 1
        """, (
            workflow_id,
            task_id,
        )).fetchone()

        if not latest_reconciliation:
            raise ValueError(
                "A task must be reconciled before retry authorization."
            )

        if latest_reconciliation["outcome"] != "NOT_COMPLETED":
            raise ValueError(
                "The latest reconciliation must confirm NOT_COMPLETED "
                "before a retry can be authorized."
            )

        latest_retry = conn.execute("""
            SELECT *
            FROM task_retry_audit
            WHERE workflow_id = ?
              AND task_id = ?
            ORDER BY attempt_number DESC
            LIMIT 1
        """, (
            workflow_id,
            task_id,
        )).fetchone()

        if latest_retry:

            # The current execution must correspond to
            # the most recently authorized retry attempt.
            if (
                latest_retry["attempt_number"]
                != execution["attempt_count"]
            ):
                raise ValueError(
                    "Retry history does not match the current "
                    "execution attempt. Manual investigation is required."
                )

            # A reconciliation from before the previous retry
            # cannot authorize another retry.
            if (
                latest_reconciliation["created_at"]
                <= latest_retry["authorized_at"]
            ):
                raise ValueError(
                    "A fresh reconciliation is required after the "
                    "previous retry attempt before another retry "
                    "can be authorized."
                )

        next_attempt = execution["attempt_count"] + 1

        conn.execute("""
            INSERT INTO task_retry_audit (
                retry_id,
                execution_id,
                workflow_id,
                task_id,
                attempt_number,
                actor_id,
                reason,
                authorized_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            retry_id,
            execution["execution_id"],
            workflow_id,
            task_id,
            next_attempt,
            actor_id.strip(),
            reason.strip(),
            now,
        ))

        cursor = conn.execute("""
            UPDATE workflow_task_executions
            SET status = 'RUNNING',
                attempt_count = ?,
                result_json = NULL,
                last_error = NULL,
                started_at = ?,
                completed_at = NULL,
                updated_at = ?
            WHERE workflow_id = ?
              AND task_id = ?
              AND status = 'FAILED'
              AND attempt_count = ?
        """, (
            next_attempt,
            now,
            now,
            workflow_id,
            task_id,
            execution["attempt_count"],
        ))

        if cursor.rowcount != 1:
            raise ValueError(
                "Task retry could not be claimed. "
                "The task may have changed concurrently."
            )

        conn.commit()

    return {
        "claimed": True,
        "retry": {
            "retry_id": retry_id,
            "workflow_id": workflow_id,
            "task_id": task_id,
            "attempt_number": next_attempt,
            "actor_id": actor_id.strip(),
            "reason": reason.strip(),
            "authorized_at": now,
        },
        "execution": get_task_execution(
            workflow_id,
            task_id,
        ),
        "message": (
            "Retry authorized and execution attempt claimed. "
            "The specialist operation has not yet been executed."
        ),
    }


def get_task_retry_history(
    workflow_id: str,
    task_id: str,
) -> list[dict[str, Any]]:
    """Return all explicit retry authorizations for a task."""

    initialize_task_execution_table()

    with get_connection() as conn:
        rows = conn.execute("""
            SELECT *
            FROM task_retry_audit
            WHERE workflow_id = ?
              AND task_id = ?
            ORDER BY attempt_number ASC, authorized_at ASC
        """, (
            workflow_id,
            task_id,
        )).fetchall()

    return [
        _row_to_retry(row)
        for row in rows
    ]


def complete_task_execution(
    workflow_id: str,
    task_id: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    """Persist a successful task result."""

    if not isinstance(result, dict):
        raise ValueError("Task result must be a dictionary.")

    initialize_task_execution_table()

    now = current_timestamp()

    with get_connection() as conn:
        cursor = conn.execute("""
            UPDATE workflow_task_executions
            SET status = 'COMPLETED',
                result_json = ?,
                last_error = NULL,
                completed_at = ?,
                updated_at = ?
            WHERE workflow_id = ?
              AND task_id = ?
              AND status = 'RUNNING'
        """, (
            serialize_json(result),
            now,
            now,
            workflow_id,
            task_id,
        ))

        conn.commit()

    if cursor.rowcount == 0:
        raise ValueError(
            "Task execution was not RUNNING. "
            "Its result cannot be marked completed."
        )

    return get_task_execution(workflow_id, task_id)


def fail_task_execution(
    workflow_id: str,
    task_id: str,
    error: str,
) -> dict[str, Any]:
    """
    Record a failed task execution.

    First-attempt failures become FAILED.

    Failures during an explicitly authorized retry become
    NEEDS_RECONCILIATION. A fresh reconciliation is required
    before another retry can be authorized.
    """

    if not isinstance(error, str) or not error.strip():
        raise ValueError("A failure description is required.")

    initialize_task_execution_table()

    now = current_timestamp()

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")

        row = conn.execute("""
            SELECT attempt_count, status
            FROM workflow_task_executions
            WHERE workflow_id = ?
              AND task_id = ?
        """, (
            workflow_id,
            task_id,
        )).fetchone()

        if not row:
            raise ValueError("Task execution record not found.")

        if row["status"] != "RUNNING":
            raise ValueError(
                "Only a RUNNING task can be marked failed."
            )

        # A retry attempt may have produced an external side effect
        # before reporting failure. Do not assume it did not.
        new_status = (
            "NEEDS_RECONCILIATION"
            if row["attempt_count"] > 1
            else "FAILED"
        )

        cursor = conn.execute("""
            UPDATE workflow_task_executions
            SET status = ?,
                last_error = ?,
                completed_at = NULL,
                updated_at = ?
            WHERE workflow_id = ?
              AND task_id = ?
              AND status = 'RUNNING'
        """, (
            new_status,
            error.strip(),
            now,
            workflow_id,
            task_id,
        ))

        if cursor.rowcount != 1:
            raise ValueError(
                "Task execution state changed before failure "
                "could be recorded."
            )

        conn.commit()

    return get_task_execution(workflow_id, task_id)


def mark_task_needs_reconciliation(
    workflow_id: str,
    task_id: str,
    reason: str,
) -> dict[str, Any]:
    """Mark an interrupted task for side-effect verification."""

    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("A reconciliation reason is required.")

    initialize_task_execution_table()

    now = current_timestamp()

    with get_connection() as conn:
        cursor = conn.execute("""
            UPDATE workflow_task_executions
            SET status = 'NEEDS_RECONCILIATION',
                last_error = ?,
                updated_at = ?
            WHERE workflow_id = ?
              AND task_id = ?
              AND status = 'RUNNING'
        """, (
            reason.strip(),
            now,
            workflow_id,
            task_id,
        ))

        conn.commit()

    if cursor.rowcount == 0:
        raise ValueError(
            "Only a RUNNING task can require reconciliation."
        )

    return get_task_execution(workflow_id, task_id)


def resolve_task_reconciliation(
    workflow_id: str,
    task_id: str,
    outcome: str,
    actor_id: str,
    reason: str,
    verified_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Record a human reconciliation decision atomically.

    COMPLETED:
        Store the verified result and mark the task completed.

    NOT_COMPLETED:
        Move the task to FAILED. A separate explicit retry
        decision is still required.

    UNCERTAIN:
        Keep the task in NEEDS_RECONCILIATION.

    This function never executes or retries a task.
    """

    if not workflow_id or not workflow_id.strip():
        raise ValueError("Workflow ID is required.")

    if not task_id or not task_id.strip():
        raise ValueError("Task ID is required.")

    if outcome not in VALID_RECONCILIATION_OUTCOMES:
        raise ValueError(
            "Outcome must be COMPLETED, NOT_COMPLETED, or UNCERTAIN."
        )

    if not isinstance(actor_id, str) or not actor_id.strip():
        raise ValueError("A reconciliation actor ID is required.")

    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("A reconciliation reason is required.")

    if verified_result is not None and not isinstance(
        verified_result,
        dict,
    ):
        raise ValueError("Verified result must be a dictionary.")

    if outcome == "COMPLETED" and not verified_result:
        raise ValueError(
            "A verified result is required when resolving a task "
            "as COMPLETED."
        )

    initialize_task_execution_table()

    now = current_timestamp()
    reconciliation_id = str(uuid.uuid4())

    result_json = (
        serialize_json(verified_result)
        if verified_result is not None
        else None
    )

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")

        row = conn.execute("""
            SELECT *
            FROM workflow_task_executions
            WHERE workflow_id = ?
              AND task_id = ?
        """, (
            workflow_id,
            task_id,
        )).fetchone()

        if not row:
            raise ValueError("Task execution record not found.")

        if row["status"] != "NEEDS_RECONCILIATION":
            raise ValueError(
                "Task is not awaiting reconciliation. "
                "Only NEEDS_RECONCILIATION tasks can be resolved."
            )

        if outcome == "COMPLETED":
            conn.execute("""
                UPDATE workflow_task_executions
                SET status = 'COMPLETED',
                    result_json = ?,
                    last_error = NULL,
                    completed_at = ?,
                    updated_at = ?
                WHERE execution_id = ?
                  AND status = 'NEEDS_RECONCILIATION'
            """, (
                result_json,
                now,
                now,
                row["execution_id"],
            ))

        elif outcome == "NOT_COMPLETED":
            conn.execute("""
                UPDATE workflow_task_executions
                SET status = 'FAILED',
                    last_error = ?,
                    completed_at = NULL,
                    updated_at = ?
                WHERE execution_id = ?
                  AND status = 'NEEDS_RECONCILIATION'
            """, (
                reason.strip(),
                now,
                row["execution_id"],
            ))

        # UNCERTAIN intentionally leaves the task status unchanged.

        conn.execute("""
            INSERT INTO task_reconciliation_audit (
                reconciliation_id,
                execution_id,
                workflow_id,
                task_id,
                outcome,
                actor_id,
                reason,
                verified_result_json,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            reconciliation_id,
            row["execution_id"],
            workflow_id,
            task_id,
            outcome,
            actor_id.strip(),
            reason.strip(),
            result_json,
            now,
        ))

        conn.commit()

    return {
        "reconciliation_id": reconciliation_id,
        "outcome": outcome,
        "execution": get_task_execution(workflow_id, task_id),
        "message": {
            "COMPLETED": (
                "The verified result was recorded. "
                "The task will not be executed again."
            ),
            "NOT_COMPLETED": (
                "The task was marked FAILED. "
                "A separate explicit retry decision is required."
            ),
            "UNCERTAIN": (
                "The task remains blocked pending further verification."
            ),
        }[outcome],
    }


def get_reconciliation_history(
    workflow_id: str,
    task_id: str,
) -> list[dict[str, Any]]:
    """Return the audit history for one workflow task."""

    initialize_task_execution_table()

    with get_connection() as conn:
        rows = conn.execute("""
            SELECT *
            FROM task_reconciliation_audit
            WHERE workflow_id = ?
              AND task_id = ?
            ORDER BY created_at ASC, reconciliation_id ASC
        """, (
            workflow_id,
            task_id,
        )).fetchall()

    return [
        _row_to_reconciliation(row)
        for row in rows
    ]


def recover_stale_task_executions(
    lease_minutes: int = DEFAULT_LEASE_MINUTES,
) -> list[dict[str, Any]]:
    """
    Identify tasks abandoned in RUNNING state.

    Stale tasks are moved to NEEDS_RECONCILIATION, not re-executed.
    """

    if (
        not isinstance(lease_minutes, int)
        or isinstance(lease_minutes, bool)
        or lease_minutes <= 0
    ):
        raise ValueError("Lease duration must be a positive integer.")

    initialize_task_execution_table()

    cutoff = (
        datetime.now(timezone.utc)
        - timedelta(minutes=lease_minutes)
    ).isoformat()

    now = current_timestamp()

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")

        rows = conn.execute("""
            SELECT workflow_id, task_id
            FROM workflow_task_executions
            WHERE status = 'RUNNING'
              AND updated_at < ?
        """, (cutoff,)).fetchall()

        if rows:
            conn.execute("""
                UPDATE workflow_task_executions
                SET status = 'NEEDS_RECONCILIATION',
                    last_error = ?,
                    updated_at = ?
                WHERE status = 'RUNNING'
                  AND updated_at < ?
            """, (
                "Execution lease expired. Verify possible side effects "
                "before retrying this task.",
                now,
                cutoff,
            ))

        conn.commit()

    return [
        get_task_execution(row["workflow_id"], row["task_id"])
        for row in rows
    ]


initialize_task_execution_table()
