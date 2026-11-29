"""Specialist Task Agent for creating user tasks and non-bill reminders."""

from __future__ import annotations

from datetime import date
from typing import Any

from agents.bill_agent import get_preferred_notification_time
from agents.reminder_scheduler import schedule_bill_reminder
from agents.task_store import (
    delete_user_task_record,
    find_matching_tasks_for_deletion,
    save_user_task,
)


def _extract_task_title(entities: dict[str, Any]) -> str:
    for key in ("title", "task_title", "description", "provider", "requested_action"):
        val = entities.get(key)
        if isinstance(val, str) and val.strip():
            return " ".join(val.strip().split())
    return ""


def _pretty_date(iso_str: str | None) -> str:
    if not iso_str:
        return ""
    try:
        return date.fromisoformat(iso_str[:10]).strftime("%B %d, %Y")
    except ValueError:
        return iso_str


def handle_task_agent_task(
    task: dict[str, Any],
    context: dict[str, Any],
) -> dict[str, Any]:
    """Execute create_task / add_task / create_reminder within an approved workflow."""
    if not isinstance(task, dict):
        raise ValueError("Task payload must be a dictionary.")

    workflow_task_id = task.get("task_id")
    intent = str(task.get("intent") or "create_task").lower()
    if intent in {"add_task", "task_creation"}:
        intent = "create_task"

    entities = dict(task.get("entities") or task.get("details") or {})
    user_id = str(context.get("user_id") or "").strip()

    if not user_id:
        return {
            "status": "NEEDS_USER_INPUT",
            "task_id": workflow_task_id,
            "message": "The user identity is missing. Cannot save task without an authenticated user.",
        }

    title = _extract_task_title(entities)

    if intent == "create_task":
        if not title:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": workflow_task_id,
                "message": "Task title is missing.",
                "question": "What task would you like me to save?",
            }

        due_date = entities.get("due_date") or entities.get("scheduled_date")
        date_range_start = entities.get("date_range_start")
        date_range_end = entities.get("date_range_end")
        relative_date_label = entities.get("relative_date_label")

        if (date_range_start and date_range_end) and not due_date:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": workflow_task_id,
                "message": "An exact due date is required within the requested date range before saving this task.",
                "question": f'Which day would you like me to schedule "{title}" for?',
            }

        saved = save_user_task(
            user_id=user_id,
            title=title,
            due_date=due_date,
            date_range_start=date_range_start,
            date_range_end=date_range_end,
            relative_date_label=relative_date_label,
            description=entities.get("description"),
            bill_id=entities.get("bill_id"),
            workflow_id=context.get("workflow_id"),
            workflow_task_id=workflow_task_id,
            source=entities.get("source") or "CHAT",
        )

        due_label = _pretty_date(saved.get("due_date"))
        return {
            "status": "COMPLETED",
            "task_id": workflow_task_id,
            "task_record_id": saved["task_id"],
            "user_task_id": saved["task_id"],
            "user_id": user_id,
            "title": saved["title"],
            "due_date": saved.get("due_date"),
            "date_range_start": saved.get("date_range_start"),
            "date_range_end": saved.get("date_range_end"),
            "relative_date_label": saved.get("relative_date_label"),
            "task_status": saved["status"],
            "reused_existing": saved.get("reused_existing", False),
            "task": saved,
            "message": (
                f'Task saved: "{saved["title"]}" for {due_label} ({saved["due_date"]}).'
                if due_label
                else f'Task saved: "{saved["title"]}".'
            ),
        }

    if intent == "create_reminder":
        if not title:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": workflow_task_id,
                "message": "Reminder subject is missing.",
                "question": "What would you like me to remind you about?",
            }

        due_date = entities.get("due_date") or entities.get("reminder_date")
        reminder_date = entities.get("reminder_date") or due_date
        if not due_date:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": workflow_task_id,
                "message": "Reminder date is missing.",
                "question": f'When should I remind you to {title.lower()}?',
            }

        notification_time, time_source = get_preferred_notification_time(context, entities)
        if notification_time is None:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": workflow_task_id,
                "message": "The notification time could not be interpreted.",
                "question": "What time should I send this reminder?",
                "time_source": time_source,
            }

        result = schedule_bill_reminder(
            due_date=due_date,
            remind_before_days=entities.get("remind_before_days"),
            task_id=workflow_task_id or "task_1",
            provider=title,
            user_id=user_id,
            notification_time=notification_time,
            bill_id=None,
            reminder_date=reminder_date,
        )
        result["task_id"] = workflow_task_id
        result["title"] = title
        result["reminder_type"] = "TASK"
        result["notification_time"] = notification_time
        result["notification_time_source"] = time_source
        return result

    if intent == "delete_task":
        if entities.get("record_found") is False:
            return {
                "status": "COMPLETED",
                "task_id": workflow_task_id,
                "skipped_not_found": True,
                "deleted_task_id": None,
                "message": entities.get("not_found_reason") or "No matching saved task was found; nothing to remove.",
            }

        target_tid = entities.get("target_task_id") or entities.get("user_task_id")
        if not target_tid:
            linked_bill = None
            if entities.get("bill_id") or context.get("last_deleted_bill_id"):
                linked_bill = {
                    "bill_id": entities.get("bill_id") or context.get("last_deleted_bill_id"),
                    "category": entities.get("category") or entities.get("bill_type"),
                    "provider": entities.get("provider"),
                    "due_date": entities.get("due_date") or context.get("last_deleted_bill_due_date"),
                }
            matches = find_matching_tasks_for_deletion(
                user_id=user_id,
                bill=linked_bill,
                category=entities.get("category") or entities.get("bill_type"),
                provider=entities.get("provider"),
                title_query=entities.get("title_query") or title,
            )
            if not matches:
                return {
                    "status": "COMPLETED",
                    "task_id": workflow_task_id,
                    "skipped_not_found": True,
                    "deleted_task_id": None,
                    "message": "No matching saved task was found; nothing to remove.",
                }
            if len(matches) > 1 and linked_bill is None:
                return {
                    "status": "NEEDS_USER_INPUT",
                    "task_id": workflow_task_id,
                    "message": "Multiple saved tasks matched. Please clarify which task to remove.",
                    "question": "Multiple tasks matched. Which task would you like me to remove?",
                }
            target_tid = matches[0]["task_id"]

        deleted = delete_user_task_record(user_id=user_id, task_id=target_tid)
        return {
            "status": "COMPLETED",
            "task_id": workflow_task_id,
            "task_record_id": deleted["task_id"],
            "deleted_task_id": deleted["task_id"],
            "title": deleted.get("title"),
            "due_date": deleted.get("due_date"),
            "task_status": deleted.get("status", "DELETED"),
            "already_deleted": deleted.get("already_deleted", False),
            "message": f'Removed task "{deleted.get("title")}" (Task ID: {deleted["task_id"]}).',
        }

    return {
        "status": "UNSUPPORTED",
        "task_id": workflow_task_id,
        "message": f"Unsupported task-agent intent: {intent}",
    }


def format_task_list_response(task_result: dict[str, Any]) -> str:
    """Format a user's saved tasks from SQLite for conversational display."""
    tasks = task_result.get("tasks") or []
    if not tasks:
        return (
            "You don't have any saved tasks right now. "
            'Try saying "Add a task to renew my driving licence next week."'
        )

    lines = [f"Here are your saved tasks ({len(tasks)}):", ""]
    for idx, item in enumerate(tasks[:15], start=1):
        title = item.get("title") or "Untitled task"
        status = item.get("status") or "PENDING"
        due = item.get("due_date")
        if due:
            due_str = f"due {_pretty_date(due)} ({due})"
        elif item.get("date_range_start") and item.get("date_range_end"):
            due_str = f"{item['date_range_start']} to {item['date_range_end']}"
        else:
            due_str = "no date set"
        lines.append(f"{idx}. {title} — {due_str} [{status}] (Task ID: {item['task_id']})")
    return "\n".join(lines)
