"""Persistent SQLite storage for manual and user-supplied bills."""

import logging
import math
import sqlite3
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


DB_PATH = Path(__file__).resolve().parent.parent / "lifeadmin.db"
TIMEZONE = ZoneInfo("Asia/Kolkata")
PAID_BILL_STATUSES = {"PAID", "CANCELLED", "VOID", "DELETED"}

logger = logging.getLogger("lifeadmin.bills")


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def current_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def initialize_bills_table() -> None:
    """Create the bills table and idempotency indexes without altering existing tables."""
    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS bills (
                bill_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                task_id TEXT,
                workflow_id TEXT,
                source_message_id TEXT,
                category TEXT NOT NULL,
                provider TEXT,
                amount REAL,
                currency TEXT NOT NULL DEFAULT 'INR',
                due_date TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'MANUAL',
                status TEXT NOT NULL DEFAULT 'SAVED',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_bills_user_due
            ON bills(user_id, due_date)
        """)

        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_bills_workflow_task
            ON bills(user_id, workflow_id, task_id)
            WHERE workflow_id IS NOT NULL AND task_id IS NOT NULL
        """)

        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_bills_source_message
            ON bills(user_id, source_message_id)
            WHERE source_message_id IS NOT NULL
        """)

        conn.commit()


def save_manual_bill(
    *,
    user_id: str,
    category: str,
    due_date: str,
    amount: float | int | None = None,
    currency: str = "INR",
    provider: str | None = None,
    task_id: str | None = None,
    workflow_id: str | None = None,
    source_message_id: str | None = None,
    allow_missing_amount: bool = False,
) -> dict[str, Any]:
    """
    Validate and persist a user-provided bill directly in SQLite (source='MANUAL').

    Never calls external bill providers.
    Supports idempotent retries via (user_id, workflow_id, task_id)
    and (user_id, source_message_id).
    """
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("A valid user_id is required to save a bill.")
    clean_user = user_id.strip()

    if not isinstance(category, str) or not category.strip():
        raise ValueError("Bill category is required.")
    clean_category = category.strip().lower()

    if not isinstance(due_date, str) or not due_date.strip():
        raise ValueError("A valid due date (YYYY-MM-DD) is required.")
    try:
        clean_due_date = date.fromisoformat(due_date.strip()).isoformat()
    except ValueError as exc:
        raise ValueError("Invalid due date. Use YYYY-MM-DD.") from exc

    clean_amount: float | None = None
    if amount is not None:
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            raise ValueError("Bill amount must be a positive number.")
        numeric_amount = float(amount)
        if not math.isfinite(numeric_amount) or numeric_amount <= 0:
            raise ValueError("Bill amount must be greater than zero.")
        clean_amount = round(numeric_amount, 2)
    elif not allow_missing_amount:
        raise ValueError("Bill amount is required unless saving without an amount is confirmed.")

    clean_currency = (
        currency.strip().upper()
        if isinstance(currency, str) and currency.strip()
        else "INR"
    )
    clean_provider = (
        provider.strip().upper()
        if isinstance(provider, str) and provider.strip()
        else clean_category.upper()
    )
    clean_task_id = task_id.strip() if isinstance(task_id, str) and task_id.strip() else None
    clean_workflow_id = (
        workflow_id.strip()
        if isinstance(workflow_id, str) and workflow_id.strip()
        else None
    )
    clean_source_msg_id = (
        source_message_id.strip()
        if isinstance(source_message_id, str) and source_message_id.strip()
        else None
    )

    initialize_bills_table()

    bill_id = str(uuid.uuid4())
    now = current_timestamp()

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")

        try:
            # Idempotency checks inside the transaction
            if clean_workflow_id and clean_task_id:
                existing = conn.execute(
                    """
                    SELECT * FROM bills
                    WHERE user_id = ? AND workflow_id = ? AND task_id = ?
                    """,
                    (clean_user, clean_workflow_id, clean_task_id),
                ).fetchone()
                if existing:
                    conn.commit()
                    record = dict(existing)
                    record["reused_existing"] = True
                    return record

            if clean_source_msg_id:
                existing = conn.execute(
                    """
                    SELECT * FROM bills
                    WHERE user_id = ? AND source_message_id = ?
                    """,
                    (clean_user, clean_source_msg_id),
                ).fetchone()
                if existing:
                    conn.commit()
                    record = dict(existing)
                    record["reused_existing"] = True
                    return record

            conn.execute(
                """
                INSERT INTO bills (
                    bill_id,
                    user_id,
                    task_id,
                    workflow_id,
                    source_message_id,
                    category,
                    provider,
                    amount,
                    currency,
                    due_date,
                    source,
                    status,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'MANUAL', 'SAVED', ?, ?)
                """,
                (
                    bill_id,
                    clean_user,
                    clean_task_id,
                    clean_workflow_id,
                    clean_source_msg_id,
                    clean_category,
                    clean_provider,
                    clean_amount,
                    clean_currency,
                    clean_due_date,
                    now,
                    now,
                ),
            )

            persisted = conn.execute(
                "SELECT * FROM bills WHERE bill_id = ?",
                (bill_id,),
            ).fetchone()

            if persisted is None:
                raise RuntimeError("Bill persistence verification failed.")

            conn.commit()

        except Exception:
            conn.rollback()
            raise

    record = dict(persisted)
    record["reused_existing"] = False
    logger.info(
        "Manual bill saved: bill_id=%s user_id=%s category=%s amount=%s %s due_date=%s",
        record["bill_id"],
        clean_user,
        clean_category,
        clean_amount,
        clean_currency,
        clean_due_date,
    )
    return record


def get_bill(bill_id: str) -> dict[str, Any] | None:
    initialize_bills_table()
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM bills WHERE bill_id = ?",
            (bill_id,),
        ).fetchone()
    return dict(row) if row else None


def get_user_bills(
    user_id: str,
    limit: int = 50,
    *,
    include_deleted: bool = False,
) -> list[dict[str, Any]]:
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("A valid user_id is required to retrieve bills.")
    initialize_bills_table()
    where_sql = "user_id = ?" if include_deleted else "user_id = ? AND UPPER(COALESCE(status, 'SAVED')) != 'DELETED'"
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM bills
            WHERE {where_sql}
            ORDER BY due_date ASC, created_at ASC
            LIMIT ?
            """,
            (user_id.strip(), limit),
        ).fetchall()
    return [dict(row) for row in rows]


def update_bill_status(user_id: str, bill_id: str, status: str) -> dict[str, Any]:
    """Update a bill's status strictly for the owning user."""
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("A valid user_id is required.")
    if not isinstance(bill_id, str) or not bill_id.strip():
        raise ValueError("A valid bill_id is required.")
    if not isinstance(status, str) or not status.strip():
        raise ValueError("A valid bill status is required.")

    clean_user = user_id.strip()
    clean_bill = bill_id.strip()
    clean_status = status.strip().upper()
    now = current_timestamp()

    initialize_bills_table()
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            existing = conn.execute(
                "SELECT * FROM bills WHERE bill_id = ?",
                (clean_bill,),
            ).fetchone()
            if existing is None:
                raise LookupError("Bill not found.")
            if existing["user_id"] != clean_user:
                raise PermissionError("Bill does not belong to this user.")

            conn.execute(
                "UPDATE bills SET status = ?, updated_at = ? WHERE bill_id = ? AND user_id = ?",
                (clean_status, now, clean_bill, clean_user),
            )
            updated = conn.execute(
                "SELECT * FROM bills WHERE bill_id = ?",
                (clean_bill,),
            ).fetchone()
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    return dict(updated)


def _is_paid_bill(bill: dict[str, Any]) -> bool:
    return str(bill.get("status") or "SAVED").strip().upper() in PAID_BILL_STATUSES


def find_matching_user_bills(
    user_id: str,
    *,
    category: str | None = None,
    provider: str | None = None,
    exclude_paid: bool = True,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Retrieve persisted bills for user_id matching category and/or provider, sorted by due_date ASC."""
    bills = get_user_bills(user_id, limit=limit)
    if exclude_paid:
        bills = [b for b in bills if not _is_paid_bill(b)]

    clean_cat = category.strip().lower() if isinstance(category, str) and category.strip() else None
    clean_prov = provider.strip().upper() if isinstance(provider, str) and provider.strip() else None

    # Ignore generic provider placeholders identical to category (e.g. ELECTRICITY) during strict provider match
    if clean_prov and clean_cat and clean_prov == clean_cat.upper():
        clean_prov = None

    if clean_prov:
        exact_prov = [
            b
            for b in bills
            if clean_prov in str(b.get("provider") or "").strip().upper()
            or (clean_cat and str(b.get("category") or "").strip().lower() == clean_cat)
        ]
        # Prefer records that explicitly match the requested provider first
        prov_only = [
            b for b in exact_prov if clean_prov in str(b.get("provider") or "").strip().upper()
        ]
        if prov_only:
            return prov_only
        bills = exact_prov

    if clean_cat and clean_cat != "utility":
        cat_matches = [
            b
            for b in bills
            if str(b.get("category") or "").strip().lower() == clean_cat
            or clean_cat in str(b.get("provider") or "").strip().lower()
        ]
        return cat_matches

    return bills


def query_user_bills(
    user_id: str,
    query_type: str = "upcoming",
    *,
    category: str | None = None,
    today: date | None = None,
    include_paid: bool = False,
    limit: int = 200,
) -> dict[str, Any]:
    """Query persisted local bills strictly for user_id without invoking any external provider."""
    all_bills = get_user_bills(user_id, limit=limit)
    ref_date = today or datetime.now(TIMEZONE).date()

    clean_cat = category.strip().lower() if isinstance(category, str) and category.strip() else None
    if clean_cat and clean_cat != "utility":
        scoped_all = [
            b
            for b in all_bills
            if str(b.get("category") or "").strip().lower() == clean_cat
            or clean_cat in str(b.get("provider") or "").strip().lower()
        ]
    else:
        scoped_all = all_bills

    open_bills = scoped_all if include_paid else [b for b in scoped_all if not _is_paid_bill(b)]

    overdue: list[dict[str, Any]] = []
    due_today: list[dict[str, Any]] = []
    future: list[dict[str, Any]] = []

    for bill in open_bills:
        raw_due = str(bill.get("due_date") or "")[:10]
        try:
            due = date.fromisoformat(raw_due)
        except ValueError:
            future.append(bill)
            continue

        if due < ref_date:
            overdue.append(bill)
        elif due == ref_date:
            due_today.append(bill)
        else:
            future.append(bill)

    upcoming = due_today + future
    next_bill = upcoming[0] if upcoming else (overdue[0] if overdue else None)

    totals_by_currency: dict[str, float] = {}
    missing_amount_count = 0
    for bill in open_bills:
        amt = bill.get("amount")
        if amt is None:
            missing_amount_count += 1
            continue
        curr = str(bill.get("currency") or "INR").strip().upper()
        totals_by_currency[curr] = round(totals_by_currency.get(curr, 0.0) + float(amt), 2)

    return {
        "user_id": user_id.strip(),
        "query_type": query_type,
        "category": clean_cat,
        "reference_date": ref_date.isoformat(),
        "has_any_bills": len(scoped_all) > 0,
        "total_recorded_count": len(scoped_all),
        "unpaid_count": len(open_bills),
        "bills": open_bills,
        "overdue": overdue,
        "due_today": due_today,
        "future": future,
        "upcoming": upcoming,
        "next_bill": next_bill,
        "totals_by_currency": totals_by_currency,
        "missing_amount_count": missing_amount_count,
    }


def find_bills_for_deletion(
    user_id: str,
    *,
    bill_id: str | None = None,
    category: str | None = None,
    provider: str | None = None,
    due_date: str | None = None,
    amount: float | int | None = None,
    is_old: bool = False,
    today: date | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Find non-deleted bills belonging strictly to user_id for deletion."""
    bills = get_user_bills(user_id, limit=limit, include_deleted=False)
    if bill_id:
        clean_bid = str(bill_id).strip()
        return [b for b in bills if b.get("bill_id") == clean_bid]

    clean_cat = category.strip().lower() if isinstance(category, str) and category.strip() else None
    clean_prov = provider.strip().upper() if isinstance(provider, str) and provider.strip() else None
    if clean_prov and clean_cat and clean_prov == clean_cat.upper():
        clean_prov = None

    filtered = bills
    if clean_cat and clean_cat != "utility":
        filtered = [
            b
            for b in filtered
            if str(b.get("category") or "").strip().lower() == clean_cat
            or clean_cat in str(b.get("provider") or "").strip().lower()
        ]
    if clean_prov:
        prov_matches = [
            b for b in filtered if clean_prov in str(b.get("provider") or "").strip().upper()
        ]
        if prov_matches:
            filtered = prov_matches
    if due_date:
        due_matches = [b for b in filtered if str(b.get("due_date") or "")[:10] == str(due_date)[:10]]
        if due_matches:
            filtered = due_matches
    if amount is not None:
        amt_val = round(float(amount), 2)
        amt_matches = [
            b
            for b in filtered
            if b.get("amount") is not None and round(float(b["amount"]), 2) == amt_val
        ]
        if amt_matches:
            filtered = amt_matches

    if is_old and len(filtered) > 1:
        ref_iso = (today or datetime.now(TIMEZONE).date()).isoformat()
        old_bucket = [
            b
            for b in filtered
            if str(b.get("due_date") or "")[:10] < ref_iso or _is_paid_bill(b)
        ]
        if old_bucket:
            return old_bucket

    return filtered


def soft_delete_bill(
    user_id: str,
    bill_id: str,
    *,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Soft-delete an owned bill (status='DELETED'), optionally inside an external transaction."""
    clean_user = str(user_id or "").strip()
    clean_bill = str(bill_id or "").strip()
    if not clean_user:
        raise ValueError("A valid user_id is required.")
    if not clean_bill:
        raise ValueError("A valid bill_id is required.")

    initialize_bills_table()
    now = current_timestamp()

    def _run(db_conn: sqlite3.Connection) -> dict[str, Any]:
        existing = db_conn.execute(
            "SELECT * FROM bills WHERE bill_id = ?",
            (clean_bill,),
        ).fetchone()
        if existing is None:
            raise LookupError("Bill not found.")
        if existing["user_id"] != clean_user:
            raise PermissionError("Bill does not belong to this user.")
        if str(existing["status"] or "").upper() == "DELETED":
            res = dict(existing)
            res["already_deleted"] = True
            return res

        db_conn.execute(
            "UPDATE bills SET status = 'DELETED', updated_at = ? WHERE bill_id = ? AND user_id = ?",
            (now, clean_bill, clean_user),
        )
        updated = db_conn.execute(
            "SELECT * FROM bills WHERE bill_id = ?",
            (clean_bill,),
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


initialize_bills_table()
