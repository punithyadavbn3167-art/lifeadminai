"""Shared formatting and badge helpers for the LifeAdmin AI UI."""

from __future__ import annotations

import base64
import html
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


DISPLAY_TZ = ZoneInfo("Asia/Kolkata")
ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"


def robot_avatar_data_uri() -> str:
    """Return base64 SVG data URI for the LifeAdmin AI robot mascot."""
    for name in ("lifeadmin_robot.svg", "lifeadmin_logo.svg"):
        path = ASSETS_DIR / name
        if path.exists():
            encoded = base64.b64encode(path.read_bytes()).decode("ascii")
            return f"data:image/svg+xml;base64,{encoded}"
    return ""


def escape_html(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def render_html(raw_html: str) -> str:
    """Strip indentation and blank lines so Streamlit Markdown never parses HTML as code."""
    return "\n".join(line.strip() for line in raw_html.splitlines() if line.strip())


def parse_iso_datetime(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=DISPLAY_TZ)
        return dt.astimezone(DISPLAY_TZ)
    except ValueError:
        return None


def format_time_short(value: str | None) -> str:
    dt = parse_iso_datetime(value)
    if not dt:
        return ""
    now = datetime.now(DISPLAY_TZ)
    if dt.date() == now.date():
        return dt.strftime("%I:%M %p").lstrip("0")
    if (now.date() - dt.date()).days == 1:
        return "Yesterday"
    return dt.strftime("%b %d")


def format_due_date_pretty(value: str | None) -> str:
    if not value:
        return "—"
    try:
        d = date.fromisoformat(str(value)[:10])
        return d.strftime("%B %d, %Y")
    except ValueError:
        return str(value)


def format_datetime_full(value: str | None) -> str:
    dt = parse_iso_datetime(value)
    if not dt:
        return value or "—"
    return dt.strftime("%b %d, %Y • %I:%M %p")


def status_badge_class(status: str | None) -> str:
    s = (status or "").upper()
    if s in {"COMPLETED", "QUEUED", "SIMULATED", "CONFIRMED"}:
        return "la-badge-success"
    if s in {"AWAITING_PLAN_ACCEPTANCE", "PENDING_ACCEPTANCE", "PENDING", "READY_TO_NOTIFY", "RETRY_WAIT", "NEEDS_USER_INPUT"}:
        return "la-badge-pending"
    if s in {"BLOCKED", "NEEDS_INTEGRATION", "NEEDS_APPROVAL", "NEEDS_RECONCILIATION"}:
        return "la-badge-warning"
    if s in {"REJECTED", "CANCELLED", "FAILED"}:
        return "la-badge-danger"
    if s in {"EXECUTING", "RUNNING", "IN_PROGRESS", "PROCESSING"}:
        return "la-badge-info"
    return "la-badge-neutral"


def format_task_description(task: dict[str, Any]) -> str:
    intent = task.get("intent", "unknown")
    entities = task.get("entities") or task.get("details") or {}

    if intent == "manual_bill_entry":
        category = (entities.get("category") or entities.get("bill_type") or "utility").capitalize()
        amount = entities.get("amount")
        currency = entities.get("currency") or "INR"
        due = entities.get("due_date")
        amt_part = f"{currency} {amount:g} " if amount is not None else ""
        due_part = f" (due {due})" if due else ""
        return f"Save {amt_part}{category} bill{due_part}"
    if intent == "bill_status":
        provider = entities.get("provider") or "electricity provider"
        return f"Check {provider} bill status"
    if intent == "bill_reminder":
        bill_type = (entities.get("bill_type") or "electricity").capitalize()
        provider = entities.get("provider")
        rem_date = entities.get("reminder_date")
        if rem_date:
            return f"Schedule {bill_type} bill reminder on {rem_date}"
        if provider and provider != "ELECTRICITY":
            return f"Pay {provider} {bill_type} Bill"
        return f"Pay {bill_type} Bill"
    if intent == "bill_payment":
        provider = entities.get("provider") or "bill"
        return f"Process {provider} bill payment"
    if intent in {"create_task", "add_task"}:
        title = entities.get("title") or entities.get("task_title") or entities.get("description") or "Task"
        due = entities.get("due_date")
        return f"{title} (due {due})" if due else title
    if intent == "create_reminder":
        title = entities.get("title") or entities.get("task_title") or "Reminder"
        due = entities.get("due_date") or entities.get("reminder_date")
        return f"Remind: {title} ({due})" if due else f"Remind: {title}"
    if intent == "delete_task":
        if entities.get("record_found") is False:
            return entities.get("not_found_reason") or "No related payment task found (no action needed)"
        title = entities.get("title") or entities.get("task_title") or entities.get("title_query") or "task"
        due = entities.get("due_date")
        tid = entities.get("target_task_id")
        parts = [f'Remove task "{title}"']
        if due:
            parts.append(f"(due {due})")
        if tid:
            parts.append(f"[{tid}]")
        return " ".join(parts)
    if intent == "delete_bill":
        cat = str(entities.get("category") or entities.get("bill_type") or "bill").replace("_", " ").capitalize()
        amt = entities.get("amount")
        curr = entities.get("currency") or "INR"
        due = entities.get("due_date")
        bid = entities.get("bill_id")
        amt_str = f"{curr} {amt:g}, " if amt is not None else ""
        due_str = f"due {due}" if due else ""
        id_str = f" [{bid[:12]}]" if bid else ""
        return f"Delete {cat} bill ({amt_str}{due_str}){id_str}"
    if intent == "cancel_reminder":
        if entities.get("record_found") is False:
            return entities.get("not_found_reason") or "No linked reminder found (no action needed)"
        prov = entities.get("provider") or "reminder"
        due = entities.get("due_date")
        rid = entities.get("reminder_id")
        due_str = f" (due {due})" if due else ""
        id_str = f" [{rid[:12]}]" if rid else ""
        return f"Cancel {prov} reminder{due_str}{id_str}"
    if intent == "document_management":
        return entities.get("description") or "Organize documents"
    return intent.replace("_", " ").capitalize()
