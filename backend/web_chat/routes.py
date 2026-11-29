"""Authenticated web chat, bills, workflows, reminders, and preferences routes."""

import os
import uuid
from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from auth.dependencies import get_current_user
from integrations.base import IntegrationProviderError
from integrations.gemini_provider import GeminiIntentProvider
from integrations.gemini_voice_provider import GeminiVoiceProvider
from agents.bill_agent import (
    build_ambiguous_bill_lookup_reply,
    extract_notification_time,
    format_bill_query_response,
)
from agents.bill_store import get_user_bills, query_user_bills
from agents.intent_detector import (
    analyze_ambiguous_bill_statement,
    classify_local_bill_query,
    detect_intent,
    extract_local_bill_query,
    extract_reminder_days,
    is_valid_provider_clarification,
)
from agents.notification_recipients import (
    get_eligible_notification_recipient,
    get_notification_recipient,
    register_notification_recipient,
    revoke_notification_consent,
)
from agents.notification_service import (
    get_connection as get_notification_connection,
    initialize_notification_tables,
)
from agents.preference_service import (
    get_pending_preference,
    handle_preference_message,
    resolve_preference_proposal,
)
from agents.reminder_scheduler import schedule_bill_reminder
from agents.reminder_worker import process_and_deliver_due_reminders
from agents.task_agent import format_task_list_response
from agents.task_store import (
    complete_user_task,
    get_task_by_id,
    initialize_tasks_table,
    list_user_tasks,
)
from agents.user_memory import delete_memory, get_memories, get_memory, save_memory
from agents.whatsapp_notification_provider import WhatsAppCloudNotificationProvider
from agents.workflow_service import (
    answer_workflow,
    handle_workflow_decision,
    retrieve_workflow,
    start_workflow,
)
from agents.workflow_store import (
    get_conversation,
    get_conversation_history,
    set_active_workflow,
)
from web_chat.store import (
    add_dedup_message,
    create_web_conversation,
    delete_conversation,
    get_assistant_reply_for_client_id,
    list_user_conversations_summary,
    list_workflows_for_user,
    mark_conversation_read,
    rename_conversation,
)
from whatsapp.orchestrator import (
    INACTIVE_WORKFLOW_STATUSES,
    TERMINAL_STATUSES,
    format_execution_result,
)


router = APIRouter(tags=["Web Interface"])

DISPLAY_TZ = ZoneInfo("Asia/Kolkata")


class CreateConversationRequest(BaseModel):
    user_id: str | None = None
    title: str | None = None


class RenameConversationRequest(BaseModel):
    title: str = Field(min_length=1, max_length=80)


class ReadConversationRequest(BaseModel):
    user_id: str | None = None


class SendWebMessageRequest(BaseModel):
    user_id: str | None = None
    content: str = Field(min_length=1)
    client_message_id: str | None = None


class SyncWorkflowEventRequest(BaseModel):
    user_id: str | None = None
    workflow_id: str = Field(min_length=1)
    client_message_id: str | None = None


class CreateReminderRequest(BaseModel):
    user_id: str | None = None
    provider: str = Field(min_length=1)
    due_date: str = Field(min_length=1)
    remind_before_days: int = Field(default=3, ge=1, le=365)
    notification_time: str | None = None


class SavePreferenceRequest(BaseModel):
    category: str = Field(default="preferences", min_length=1)
    memory_key: str = Field(min_length=1)
    memory_value: str = Field(min_length=1)


class ResolveProposalRequest(BaseModel):
    decision: str = Field(min_length=1)


class RegisterRecipientRequest(BaseModel):
    phone_number: str = Field(min_length=5)
    consent_given: bool
    consent_source: str = Field(default="WEB_UI", min_length=1)


def _resolve_auth_user_id(
    supplied_user_id: str | None,
    current_user: dict[str, Any],
) -> str:
    """Derive user_id strictly from verified auth context; reject spoofed user_id."""
    auth_uid = current_user["user_id"]
    if supplied_user_id is not None and supplied_user_id.strip():
        if supplied_user_id.strip() != auth_uid:
            raise HTTPException(
                status_code=403,
                detail="Cannot access or modify another user's data.",
            )
    return auth_uid


def _get_owned_conversation(
    conversation_id: str,
    auth_uid: str,
) -> dict[str, Any]:
    conversation = get_conversation(conversation_id)
    if not conversation:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    if conversation.get("user_id") != auth_uid:
        raise HTTPException(
            status_code=403,
            detail="Conversation does not belong to this user.",
        )
    return conversation


def _extract_provider(text: str) -> str | None:
    lower = text.lower()
    if "bescom" in lower:
        return "BESCOM"
    if "tneb" in lower:
        return "TNEB"
    if "tata power" in lower:
        return "TATA POWER"
    if "adani" in lower:
        return "ADANI ELECTRICITY"
    if "msedcl" in lower:
        return "MSEDCL"
    return None


def _format_permission_proposal(workflow_result: dict[str, Any]) -> str:
    """Format a concise conversational intro for the inline permission card."""
    saved = workflow_result.get("saved_workflow") or {}
    plan = saved.get("plan") or {}
    tasks = plan.get("tasks") or []
    intents = [t.get("intent") for t in tasks]

    if any(i in {"delete_bill", "cancel_reminder", "delete_task"} for i in intents):
        found_parts: list[str] = []
        missing_parts: list[str] = []
        for t in tasks:
            intent_t = t.get("intent")
            ent = t.get("entities") or t.get("details") or {}
            if ent.get("record_found") is False:
                missing_parts.append(ent.get("not_found_reason") or f"No matching record found for {intent_t}.")
                continue
            if intent_t == "delete_bill":
                amt = _format_currency_amount(ent.get("amount"), ent.get("currency"))
                cat = str(ent.get("category") or "bill").replace("_", " ")
                due = _format_pretty_date(ent.get("due_date"))
                found_parts.append(f"Delete {cat} bill ({amt}, due {due})")
            elif intent_t == "cancel_reminder":
                prov = ent.get("provider") or "reminder"
                due = _format_pretty_date(ent.get("due_date"))
                found_parts.append(f"Cancel reminder for {prov} (due {due})")
            elif intent_t == "delete_task":
                title_t = ent.get("title") or ent.get("task_title") or "task"
                found_parts.append(f'Remove task "{title_t}"')
        summary_line = "I found these matching items and prepared a plan for your confirmation: " + "; ".join(found_parts) + "."
        if missing_parts:
            summary_line += "\n\nNote: " + " ".join(missing_parts)
        return summary_line

    if "manual_bill_entry" in intents and "bill_reminder" in intents:
        return "Sure! I've prepared a plan to save your bill and schedule a reminder."
    if intents == ["manual_bill_entry"]:
        return "Sure! I'll help you save this bill."
    if len(tasks) == 1 and tasks[0].get("intent") == "bill_reminder":
        entities = tasks[0].get("entities") or {}
        bill_type = entities.get("bill_type") or "electricity"
        if entities.get("bill_id") and entities.get("due_date"):
            due_pretty = _format_pretty_date(entities.get("due_date"))
            return (
                f"Sure! I found your saved {bill_type} bill due on {due_pretty} "
                f"and prepared a reminder linked to it."
            )
        return f"Sure! I'll help you set a reminder for your {bill_type} bill."
    if len(tasks) == 1 and tasks[0].get("intent") in {"create_task", "add_task"}:
        entities = tasks[0].get("entities") or tasks[0].get("details") or {}
        title = entities.get("title") or entities.get("task_title") or "your task"
        due = entities.get("due_date")
        if due:
            due_pretty = _format_pretty_date(due)
            return f'Sure! I\'ve prepared a task to "{title}" for {due_pretty}.'
        return f'Sure! I\'ve prepared a task to "{title}".'
    if len(tasks) == 1 and tasks[0].get("intent") == "create_reminder":
        entities = tasks[0].get("entities") or tasks[0].get("details") or {}
        title = entities.get("title") or entities.get("task_title") or "your task"
        due = entities.get("due_date") or entities.get("reminder_date")
        if due:
            due_pretty = _format_pretty_date(due)
            return f'Sure! I\'ve prepared a reminder to "{title}" on {due_pretty}.'
        return f'Sure! I\'ve prepared a reminder to "{title}".'
    if len(tasks) == 1 and tasks[0].get("intent") == "document_management":
        return "Sure! I've prepared a task to organize your documents."
    return "Sure! I've prepared a plan based on your request."


def _format_currency_amount(amount: Any, currency: str | None) -> str:
    if amount is None:
        return "Not specified"
    curr = (currency or "INR").upper()
    symbol = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}.get(curr, f"{curr} ")
    num_val = float(amount)
    formatted_num = f"{int(num_val):,}" if num_val.is_integer() else f"{num_val:,.2f}"
    return f"{symbol}{formatted_num}"


def _format_pretty_date(value: Any) -> str:
    if not value:
        return "—"
    try:
        return date.fromisoformat(str(value)[:10]).strftime("%B %d, %Y")
    except ValueError:
        return str(value)


def _format_web_execution_summary(result: dict[str, Any]) -> str:
    """Format execution outcomes clearly for the ChatApp interface."""
    status = result.get("status", "UNKNOWN")
    if status == "COMPLETED":
        execution = result.get("execution") or {}
        results = execution.get("results") or []

        has_destructive = any(
            r.get("deleted_bill_id")
            or r.get("reminder_status") == "CANCELLED"
            or r.get("deleted_task_id")
            or r.get("skipped_not_found")
            for r in results
        )
        if has_destructive:
            lines = ["Confirmed actions completed:", ""]
            for r in results:
                if r.get("deleted_bill_id"):
                    amt_d = _format_currency_amount(r.get("amount"), r.get("currency"))
                    due_d = _format_pretty_date(r.get("due_date"))
                    lines.append(
                        f"- Bill deleted: {str(r.get('category') or 'bill').capitalize()} "
                        f"({amt_d}, due {due_d}) [Bill ID: {r['deleted_bill_id']}]"
                    )
                elif r.get("reminder_status") == "CANCELLED" and r.get("reminder_id"):
                    lines.append(
                        f"- Reminder cancelled: {r.get('provider')} "
                        f"(due {_format_pretty_date(r.get('due_date'))}) [Reminder ID: {r['reminder_id']}]"
                    )
                elif r.get("deleted_task_id"):
                    lines.append(
                        f'- Task removed: "{r.get("title") or "Task"}" '
                        f"[Task ID: {r['deleted_task_id']}]"
                    )
                elif r.get("skipped_not_found"):
                    lines.append(f"- Note: {r.get('message')}")
            return "\n".join(lines)

        bill_item = next((r for r in results if r.get("bill_id") and not r.get("reminder_id")), None)
        rem_item = next((r for r in results if r.get("reminder_id")), None)
        task_item = next((r for r in results if r.get("task_record_id") or r.get("user_task_id")), None)

        if task_item and not bill_item and not rem_item:
            task_title = task_item.get("title") or "Untitled task"
            due_display = _format_pretty_date(task_item.get("due_date"))
            task_id_val = task_item.get("task_record_id") or task_item.get("user_task_id")
            return (
                "Task saved successfully.\n"
                f"Task: {task_title}\n"
                f"Due date: {due_display}\n"
                f"Status: {task_item.get('task_status', 'PENDING')}\n"
                f"Task ID: {task_id_val}"
            )

        if bill_item and rem_item:
            amt_display = _format_currency_amount(
                bill_item.get("amount"), bill_item.get("currency")
            )
            category_display = str(bill_item.get("category") or "utility").capitalize()
            due_display = _format_pretty_date(bill_item.get("due_date"))
            rem_date_raw = rem_item.get("reminder_date") or str(
                rem_item.get("scheduled_at", "")
            )[:10]
            rem_display = _format_pretty_date(rem_date_raw)
            return (
                "Bill saved successfully.\n"
                f"Amount: {amt_display}\n"
                f"Category: {category_display}\n"
                f"Due date: {due_display}\n"
                "Source: Manual entry\n\n"
                "Reminder scheduled successfully.\n"
                f"Reminder date: {rem_display}\n"
                f"Linked bill ID: {bill_item['bill_id']}\n"
                "Notification delivery: Not sent yet / queued."
            )
        if bill_item:
            amt_display = _format_currency_amount(
                bill_item.get("amount"), bill_item.get("currency")
            )
            category_display = str(bill_item.get("category") or "utility").capitalize()
            due_display = _format_pretty_date(bill_item.get("due_date"))
            return (
                "Bill saved successfully.\n"
                f"Amount: {amt_display}\n"
                f"Category: {category_display}\n"
                f"Due date: {due_display}\n"
                "Source: Manual entry\n"
                f"Bill ID: {bill_item['bill_id']}"
            )
        if rem_item and rem_item.get("reminder_id") and rem_item.get("status") == "QUEUED":
            due = rem_item.get("due_date")
            days = rem_item.get("remind_before_days", 3)
            try:
                due_pretty = date.fromisoformat(str(due)).strftime("%B %d")
            except ValueError:
                due_pretty = str(due)
            if rem_item.get("reminder_type") == "TASK" and not rem_item.get("bill_id"):
                task_title = rem_item.get("title") or rem_item.get("provider") or "your task"
                return "\n".join([
                    "Great! Your reminder has been created successfully.",
                    f"Task: {task_title}",
                    f"Scheduled date: {_format_pretty_date(rem_item.get('reminder_date') or due)}",
                    f"Reminder ID: {rem_item['reminder_id']}",
                    "Notification delivery: Not sent yet / queued.",
                ])
            lines = [
                "Great! Your reminder has been created successfully.",
                f"I'll remind you {days} day(s) before {due_pretty} to pay your bill.",
            ]
            if rem_item.get("bill_id"):
                lines.append(f"Linked bill ID: {rem_item['bill_id']}")
            lines.append(f"Reminder ID: {rem_item['reminder_id']}")
            lines.append("Notification delivery: Not sent yet / queued.")
            return "\n".join(lines)
        return "Approved and executed successfully."
    return format_execution_result(result)


def _handle_read_only_query(user_id: str, user_text: str) -> str | None:
    """Answer read-only bill/reminder/pending-task questions strictly for the authenticated user."""
    bill_query = extract_local_bill_query(user_text)
    if bill_query is not None:
        bill_query_type, bill_category = bill_query
        query_res = query_user_bills(
            user_id=user_id,
            query_type=bill_query_type,
            category=bill_category,
        )
        return format_bill_query_response(query_res, query_type=bill_query_type)

    lower = user_text.strip().lower()

    if any(
        p in lower
        for p in ("show my upcoming reminders", "upcoming reminders", "my reminders", "list reminders")
    ):
        initialize_notification_tables()
        with get_notification_connection() as conn:
            rows = conn.execute(
                """
                SELECT provider, due_date, scheduled_at, status
                FROM reminders
                WHERE user_id = ?
                  AND status NOT IN ('COMPLETED', 'CANCELLED')
                ORDER BY scheduled_at ASC
                LIMIT 10
                """,
                (user_id,),
            ).fetchall()

        if not rows:
            return "You have no upcoming or active reminders right now. You can ask me to schedule one or open the Reminders tab."

        lines = [f"Here are your current reminders ({len(rows)}):", ""]
        for i, row in enumerate(rows, start=1):
            lines.append(
                f"{i}. {row['provider']} bill due {row['due_date']} — scheduled {row['scheduled_at']} ({row['status']})"
            )
        lines.append("\nNote: Notification delivery runs in simulated/dry-run mode.")
        return "\n".join(lines)

    if any(
        p in lower
        for p in ("show my tasks", "list my tasks", "my tasks", "show saved tasks", "view my tasks", "what are my tasks")
    ):
        task_res = list_user_tasks(user_id=user_id)
        return format_task_list_response(task_res)

    if any(
        p in lower
        for p in ("what tasks are pending", "pending tasks", "pending workflows", "active workflows")
    ):
        wf_data = list_workflows_for_user(user_id=user_id, limit=25)
        pending = [
            w
            for w in wf_data.get("workflows", [])
            if w.get("status")
            in {"AWAITING_PLAN_ACCEPTANCE", "EXECUTING", "NEEDS_USER_INPUT", "NEEDS_APPROVAL", "BLOCKED"}
        ]
        if not pending:
            return "You have no pending tasks or workflows awaiting approval right now."

        lines = [f"You have {len(pending)} pending workflow(s):", ""]
        for i, wf in enumerate(pending[:10], start=1):
            summary = (wf.get("plan") or {}).get("summary") or wf.get("request_text")
            lines.append(f"{i}. {summary} — status: {wf.get('status')}")
        return "\n".join(lines)

    return None


def _build_local_web_analysis(
    user_text: str,
    history: list[dict[str, Any]],
    detected: dict[str, Any],
) -> dict[str, Any]:
    """Enhance local deterministic web-chat task handling without modifying existing tests."""
    decision = detected.get("decision")
    lower = user_text.strip().lower()

    if decision == "ANSWER_CLARIFICATION" and is_valid_provider_clarification(user_text):
        provider = _extract_provider(user_text) or user_text.strip().upper()
        prior_req = ""
        for msg in reversed(history[:-1]):
            if msg.get("role") == "user":
                content_l = str(msg.get("content", "")).lower()
                if any(k in content_l for k in ("bill", "electricity", "remind", "pay")):
                    prior_req = str(msg.get("content", ""))
                    break

        if prior_req:
            days = extract_reminder_days(prior_req) or 3
            tasks = [
                {
                    "intent": "bill_status",
                    "details": {"provider": provider, "bill_type": "electricity"},
                }
            ]
            if "remind" in prior_req.lower():
                tasks.append(
                    {
                        "intent": "bill_reminder",
                        "details": {
                            "provider": provider,
                            "bill_type": "electricity",
                            "remind_before_days": days,
                        },
                    }
                )
            return {
                "decision": "NEW_REQUEST",
                "decision_target": None,
                "modifications": {},
                "summary": f"Manage {provider} electricity bill",
                "tasks": tasks,
                "needs_clarification": False,
                "clarification_question": None,
            }

    if any(t.get("intent") == "manual_bill_entry" for t in (detected.get("tasks") or [])):
        return detected

    if decision == "NEW_REQUEST":
        return detected

    if (
        decision == "UNKNOWN"
        and "bill" not in lower
        and "could you explain what you would like lifeadmin to do"
        in (detected.get("clarification_question") or "").lower()
    ):
        if any(w in lower for w in ("document", "documents", "file", "files", "organize")):
            return {
                "decision": "NEW_REQUEST",
                "decision_target": None,
                "modifications": {},
                "summary": "Organize your documents",
                "tasks": [{"intent": "document_management", "details": {"description": user_text.strip()}}],
                "needs_clarification": False,
                "clarification_question": None,
            }
        if any(w in lower for w in ("calendar", "meeting", "appointment", "event")):
            return {
                "decision": "NEW_REQUEST",
                "decision_target": None,
                "modifications": {},
                "summary": "Manage calendar schedule",
                "tasks": [{"intent": "calendar_management", "details": {"description": user_text.strip()}}],
                "needs_clarification": False,
                "clarification_question": None,
            }
        if any(w in lower for w in ("grocery", "groceries", "shopping")):
            return {
                "decision": "NEW_REQUEST",
                "decision_target": None,
                "modifications": {},
                "summary": "Manage grocery list",
                "tasks": [{"intent": "grocery_management", "details": {"description": user_text.strip()}}],
                "needs_clarification": False,
                "clarification_question": None,
            }
        if any(w in lower for w in ("travel", "trip", "flight", "hotel")):
            return {
                "decision": "NEW_REQUEST",
                "decision_target": None,
                "modifications": {},
                "summary": "Plan travel itinerary",
                "tasks": [{"intent": "travel_planning", "details": {"description": user_text.strip()}}],
                "needs_clarification": False,
                "clarification_question": None,
            }

    return detected


def _hydrate_conversation_workflows(
    conversation: dict[str, Any],
    messages: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]]]:
    workflows_by_id: dict[str, dict[str, Any]] = {}
    owner_id = conversation.get("user_id")

    active_wf_id = conversation.get("active_workflow_id")
    active_workflow = retrieve_workflow(active_wf_id) if active_wf_id else None
    if active_workflow and active_workflow.get("user_id") == owner_id:
        workflows_by_id[active_workflow["workflow_id"]] = active_workflow
    else:
        active_workflow = None

    for msg in messages:
        wf_id = (msg.get("metadata") or {}).get("workflow_id")
        if wf_id and wf_id not in workflows_by_id:
            wf = retrieve_workflow(wf_id)
            if wf and wf.get("user_id") == owner_id:
                workflows_by_id[wf_id] = wf

    return active_workflow, workflows_by_id


# --------------------------------------------------
# CONVERSATIONS & WEB CHAT (AUTHENTICATED)
# --------------------------------------------------


@router.get("/conversations")
def list_conversations_endpoint(
    user_id: str | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
):
    auth_uid = _resolve_auth_user_id(user_id, current_user)
    conversations = list_user_conversations_summary(
        user_id=auth_uid,
        search=search,
        limit=limit,
    )
    return {
        "user_id": auth_uid,
        "total": len(conversations),
        "conversations": conversations,
    }


@router.post("/conversations")
def create_conversation_endpoint(
    request: CreateConversationRequest,
    current_user: dict = Depends(get_current_user),
):
    auth_uid = _resolve_auth_user_id(request.user_id, current_user)
    try:
        conversation = create_web_conversation(
            user_id=auth_uid,
            title=request.title,
        )
        return {"conversation": conversation}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/conversations/{conversation_id}")
def get_conversation_endpoint(
    conversation_id: str,
    user_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    current_user: dict = Depends(get_current_user),
):
    auth_uid = _resolve_auth_user_id(user_id, current_user)
    conversation = _get_owned_conversation(conversation_id, auth_uid)

    messages = get_conversation_history(conversation_id, limit=limit)
    active_workflow, workflows_by_id = _hydrate_conversation_workflows(
        conversation, messages
    )

    return {
        "conversation": conversation,
        "messages": messages,
        "active_workflow": active_workflow,
        "workflows_by_id": workflows_by_id,
    }


@router.patch("/conversations/{conversation_id}")
def rename_conversation_endpoint(
    conversation_id: str,
    request: RenameConversationRequest,
    current_user: dict = Depends(get_current_user),
):
    auth_uid = current_user["user_id"]
    _get_owned_conversation(conversation_id, auth_uid)
    try:
        updated = rename_conversation(conversation_id, auth_uid, request.title)
        return {"conversation": updated}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/conversations/{conversation_id}")
def delete_conversation_endpoint(
    conversation_id: str,
    current_user: dict = Depends(get_current_user),
):
    auth_uid = current_user["user_id"]
    _get_owned_conversation(conversation_id, auth_uid)
    deleted = delete_conversation(conversation_id, auth_uid)
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return {"status": "DELETED", "conversation_id": conversation_id}


@router.post("/conversations/{conversation_id}/read")
def mark_conversation_read_endpoint(
    conversation_id: str,
    request: ReadConversationRequest | None = None,
    current_user: dict = Depends(get_current_user),
):
    auth_uid = _resolve_auth_user_id(
        request.user_id if request else None, current_user
    )
    _get_owned_conversation(conversation_id, auth_uid)
    updated = mark_conversation_read(conversation_id, auth_uid)
    return {"conversation": updated}


@router.post("/conversations/{conversation_id}/messages")
async def send_web_message_endpoint(
    conversation_id: str,
    request: SendWebMessageRequest,
    current_user: dict = Depends(get_current_user),
):
    """Process an authenticated web-chat message without WhatsApp Cloud API."""
    auth_uid = _resolve_auth_user_id(request.user_id, current_user)
    return await process_authenticated_web_message(
        conversation_id=conversation_id,
        auth_uid=auth_uid,
        content=request.content,
        client_message_id=request.client_message_id,
    )


async def process_authenticated_web_message(
    *,
    conversation_id: str,
    auth_uid: str,
    content: str,
    client_message_id: str | None = None,
    channel: str = "WEB",
) -> dict[str, Any]:
    """Process an authenticated user message through preference, intent, and workflow approval flows."""
    user_text = content.strip()
    if not user_text:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    conversation = _get_owned_conversation(conversation_id, auth_uid)

    client_msg_id = (
        client_message_id.strip()
        if isinstance(client_message_id, str)
        and client_message_id.strip()
        else str(uuid.uuid4())
    )

    user_msg, deduplicated = add_dedup_message(
        conversation_id=conversation_id,
        role="user",
        content=user_text,
        metadata={"channel": channel, "client_message_id": client_msg_id},
        client_message_id=client_msg_id,
    )

    if deduplicated:
        existing_reply = get_assistant_reply_for_client_id(
            conversation_id, client_msg_id
        )
        if existing_reply:
            wf_id = (existing_reply.get("metadata") or {}).get("workflow_id")
            wf = retrieve_workflow(wf_id) if wf_id else None
            if wf and wf.get("user_id") != auth_uid:
                wf = None
            return {
                "status": (existing_reply.get("metadata") or {}).get(
                    "status", "DEDUPLICATED"
                ),
                "deduplicated": True,
                "user_message": user_msg,
                "assistant_message": existing_reply,
                "workflow": wf,
            }

    reply_client_id = f"reply:{client_msg_id}"

    # 1. Preference proposal / confirmation flow.
    preference_result = handle_preference_message(
        user_id=auth_uid,
        message=user_text,
    )
    if preference_result is not None:
        reply_text = (
            preference_result.get("message")
            or "Your preference request was processed."
        )
        assistant_msg, _ = add_dedup_message(
            conversation_id=conversation_id,
            role="assistant",
            content=reply_text,
            metadata={
                "channel": "WEB",
                "type": "preference",
                "status": preference_result.get("status"),
                "source_client_message_id": client_msg_id,
            },
            client_message_id=reply_client_id,
        )
        mark_conversation_read(conversation_id, auth_uid)
        return {
            "status": preference_result.get("status", "PREFERENCE_HANDLED"),
            "deduplicated": False,
            "user_message": user_msg,
            "assistant_message": assistant_msg,
            "workflow": None,
        }

    # 2. Check existing active workflow on the conversation.
    history = get_conversation_history(conversation_id, limit=50)
    active_workflow_id = conversation.get("active_workflow_id")
    active_workflow = (
        retrieve_workflow(active_workflow_id) if active_workflow_id else None
    )
    if active_workflow and active_workflow.get("user_id") != auth_uid:
        active_workflow = None
        active_workflow_id = None

    if active_workflow and active_workflow.get("status") in (
        TERMINAL_STATUSES | INACTIVE_WORKFLOW_STATUSES
    ):
        set_active_workflow(conversation_id, None)
        active_workflow = None
        active_workflow_id = None

    if active_workflow:
        active_plan = active_workflow.get("plan") or {}
        decision_status = active_plan.get("decision_status")

        if decision_status == "PENDING_ACCEPTANCE":
            lower_msg = user_text.lower()
            try:
                analysis = await detect_intent(user_text, history)
            except IntegrationProviderError as exc:
                raise HTTPException(status_code=exc.http_status, detail=exc.message) from exc
            decision = analysis.get("decision")

            if lower_msg in {"approve", "yes", "yes please", "ok", "okay", "confirm", "approve plan"}:
                decision = "ACCEPT_PLAN"
            elif lower_msg in {"reject", "no", "decline", "reject plan", "cancel"}:
                decision = "REJECT_PLAN"

            allowed_decisions = {
                "ACCEPT_PLAN",
                "REJECT_PLAN",
                "MODIFY_PLAN",
                "REMOVE_TASK",
                "CANCEL_WORKFLOW",
            }

            if decision not in allowed_decisions:
                reply_text = (
                    "I am waiting for your permission on the proposed plan above. "
                    "Click **Approve** or **Reject** on the permission card, or reply `approve` / `reject`."
                )
                assistant_msg, _ = add_dedup_message(
                    conversation_id=conversation_id,
                    role="assistant",
                    content=reply_text,
                    metadata={
                        "channel": "WEB",
                        "workflow_id": active_workflow_id,
                        "status": "AWAITING_PLAN_ACCEPTANCE",
                        "source_client_message_id": client_msg_id,
                    },
                    client_message_id=reply_client_id,
                )
                mark_conversation_read(conversation_id, auth_uid)
                return {
                    "status": "AWAITING_PLAN_ACCEPTANCE",
                    "deduplicated": False,
                    "user_message": user_msg,
                    "assistant_message": assistant_msg,
                    "workflow": active_workflow,
                }

            result = handle_workflow_decision(
                workflow_id=active_workflow_id,
                decision=decision,
                decision_target=analysis.get("decision_target"),
                modifications=analysis.get("modifications"),
            )
            reply_text = _format_web_execution_summary(result)
            if result.get("status") in (
                TERMINAL_STATUSES | INACTIVE_WORKFLOW_STATUSES
            ):
                set_active_workflow(conversation_id, None)

            assistant_msg, _ = add_dedup_message(
                conversation_id=conversation_id,
                role="assistant",
                content=reply_text,
                metadata={
                    "channel": "WEB",
                    "workflow_id": active_workflow_id,
                    "decision": decision,
                    "status": result.get("status"),
                    "source_client_message_id": client_msg_id,
                },
                client_message_id=reply_client_id,
            )
            mark_conversation_read(conversation_id, auth_uid)
            return {
                "status": result.get("status", "UPDATED"),
                "deduplicated": False,
                "user_message": user_msg,
                "assistant_message": assistant_msg,
                "workflow": retrieve_workflow(active_workflow_id),
            }

        if active_workflow.get("status") == "NEEDS_USER_INPUT":
            ro_bill_qtype = classify_local_bill_query(user_text)
            if ro_bill_qtype is not None:
                ro_text = format_bill_query_response(
                    query_user_bills(user_id=auth_uid, query_type=ro_bill_qtype),
                    query_type=ro_bill_qtype,
                )
                assistant_msg, _ = add_dedup_message(
                    conversation_id=conversation_id,
                    role="assistant",
                    content=ro_text,
                    metadata={
                        "channel": "WEB",
                        "status": "INFO",
                        "source_client_message_id": client_msg_id,
                    },
                    client_message_id=reply_client_id,
                )
                mark_conversation_read(conversation_id, auth_uid)
                return {
                    "status": "INFO",
                    "deduplicated": False,
                    "user_message": user_msg,
                    "assistant_message": assistant_msg,
                    "workflow": None,
                }
            try:
                analysis = await detect_intent(user_text, history)
            except IntegrationProviderError as exc:
                raise HTTPException(status_code=exc.http_status, detail=exc.message) from exc
            if analysis.get("decision") == "ANSWER_CLARIFICATION":
                tasks = active_plan.get("tasks") or []
                target_task = next(
                    (
                        t
                        for t in tasks
                        if t.get("intent") == "bill_status"
                        and t.get("status") == "NEEDS_USER_INPUT"
                    ),
                    None,
                )
                if target_task:
                    resumed = answer_workflow(
                        workflow_id=active_workflow_id,
                        task_id=target_task["task_id"],
                        user_answer=user_text,
                    )
                    reply_text = _format_web_execution_summary(resumed)
                    if resumed.get("status") in (
                        TERMINAL_STATUSES | INACTIVE_WORKFLOW_STATUSES
                    ):
                        set_active_workflow(conversation_id, None)
                    assistant_msg, _ = add_dedup_message(
                        conversation_id=conversation_id,
                        role="assistant",
                        content=reply_text,
                        metadata={
                            "channel": "WEB",
                            "workflow_id": active_workflow_id,
                            "status": resumed.get("status"),
                            "source_client_message_id": client_msg_id,
                        },
                        client_message_id=reply_client_id,
                    )
                    mark_conversation_read(conversation_id, auth_uid)
                    return {
                        "status": resumed.get("status"),
                        "deduplicated": False,
                        "user_message": user_msg,
                        "assistant_message": assistant_msg,
                        "workflow": retrieve_workflow(active_workflow_id),
                    }

        reply_text = (
            "Your previous workflow is still active. "
            "Please complete or cancel it before starting another request."
        )
        assistant_msg, _ = add_dedup_message(
            conversation_id=conversation_id,
            role="assistant",
            content=reply_text,
            metadata={
                "channel": "WEB",
                "workflow_id": active_workflow_id,
                "status": "ACTIVE_WORKFLOW_EXISTS",
                "source_client_message_id": client_msg_id,
            },
            client_message_id=reply_client_id,
        )
        mark_conversation_read(conversation_id, auth_uid)
        return {
            "status": "ACTIVE_WORKFLOW_EXISTS",
            "deduplicated": False,
            "user_message": user_msg,
            "assistant_message": assistant_msg,
            "workflow": active_workflow,
        }

    # 3. Read-only queries bound strictly to auth_uid.
    read_only_reply = _handle_read_only_query(auth_uid, user_text)
    if read_only_reply is not None:
        assistant_msg, _ = add_dedup_message(
            conversation_id=conversation_id,
            role="assistant",
            content=read_only_reply,
            metadata={
                "channel": "WEB",
                "status": "INFO",
                "source_client_message_id": client_msg_id,
            },
            client_message_id=reply_client_id,
        )
        mark_conversation_read(conversation_id, auth_uid)
        return {
            "status": "INFO",
            "deduplicated": False,
            "user_message": user_msg,
            "assistant_message": assistant_msg,
            "workflow": None,
        }

    # 4. No active workflow: interpret new message.
    try:
        detected = await detect_intent(user_text, history)
        analysis = _build_local_web_analysis(user_text, history, detected)
    except IntegrationProviderError as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.message) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    decision = analysis.get("decision")

    if decision == "NEW_REQUEST":
        planned_tasks = analysis.get("tasks") or []
        if planned_tasks and all(
            isinstance(t, dict) and t.get("intent") == "bill_query"
            for t in planned_tasks
        ):
            details = planned_tasks[0].get("details") or planned_tasks[0].get("entities") or {}
            qtype = str(details.get("query_type") or details.get("bill_query_type") or "upcoming")
            qcat = details.get("category") or details.get("bill_type")
            reply_text = format_bill_query_response(
                query_user_bills(
                    user_id=auth_uid,
                    query_type=qtype,
                    category=str(qcat) if qcat else None,
                ),
                query_type=qtype,
            )
            assistant_msg, _ = add_dedup_message(
                conversation_id=conversation_id,
                role="assistant",
                content=reply_text,
                metadata={
                    "channel": "WEB",
                    "status": "INFO",
                    "source_client_message_id": client_msg_id,
                },
                client_message_id=reply_client_id,
            )
            mark_conversation_read(conversation_id, auth_uid)
            return {
                "status": "INFO",
                "deduplicated": False,
                "user_message": user_msg,
                "assistant_message": assistant_msg,
                "workflow": None,
            }

        if analysis.get("needs_clarification"):
            reply_text = (
                analysis.get("clarification_question")
                or "I need a bit more information to prepare your plan."
            )
            assistant_msg, _ = add_dedup_message(
                conversation_id=conversation_id,
                role="assistant",
                content=reply_text,
                metadata={
                    "channel": "WEB",
                    "status": "NEEDS_CLARIFICATION",
                    "source_client_message_id": client_msg_id,
                },
                client_message_id=reply_client_id,
            )
            mark_conversation_read(conversation_id, auth_uid)
            return {
                "status": "NEEDS_CLARIFICATION",
                "deduplicated": False,
                "user_message": user_msg,
                "assistant_message": assistant_msg,
                "workflow": None,
            }

        wf_result = start_workflow(
            request_text=user_text,
            analysis=analysis,
            user_id=auth_uid,
            source_message_id=client_msg_id,
        )

        if wf_result.get("workflow_id"):
            wf_id = wf_result["workflow_id"]
            set_active_workflow(conversation_id, wf_id)
            reply_text = _format_permission_proposal(wf_result)
            assistant_msg, _ = add_dedup_message(
                conversation_id=conversation_id,
                role="assistant",
                content=reply_text,
                metadata={
                    "channel": "WEB",
                    "type": "workflow_proposal",
                    "workflow_id": wf_id,
                    "status": wf_result.get("status"),
                    "source_client_message_id": client_msg_id,
                },
                client_message_id=reply_client_id,
            )
            mark_conversation_read(conversation_id, auth_uid)
            return {
                "status": wf_result.get("status"),
                "deduplicated": False,
                "user_message": user_msg,
                "assistant_message": assistant_msg,
                "workflow": retrieve_workflow(wf_id),
            }

        reply_text = wf_result.get("message") or "I could not prepare a workflow."
        assistant_msg, _ = add_dedup_message(
            conversation_id=conversation_id,
            role="assistant",
            content=reply_text,
            metadata={
                "channel": "WEB",
                "status": wf_result.get("status", "UNKNOWN"),
                "source_client_message_id": client_msg_id,
            },
            client_message_id=reply_client_id,
        )
        mark_conversation_read(conversation_id, auth_uid)
        return {
            "status": wf_result.get("status", "UNKNOWN"),
            "deduplicated": False,
            "user_message": user_msg,
            "assistant_message": assistant_msg,
            "workflow": None,
        }

    if decision == "APPROVE_ACTION":
        reply_text = (
            "Protected action approval is not available yet. "
            "Plan acceptance does not authorize payments or bookings."
        )
        status_label = "APPROVAL_NOT_IMPLEMENTED"
    elif decision == "ANSWER_CLARIFICATION":
        reply_text = (
            "I received your clarification, but there is no active request "
            "waiting for that answer. Please tell me what you would like to schedule or check."
        )
        status_label = "NO_ACTIVE_CLARIFICATION"
    else:
        ambig = analyze_ambiguous_bill_statement(user_text) if decision == "UNKNOWN" else None
        if ambig is not None and not ambig.get("is_help_request"):
            reply_text = build_ambiguous_bill_lookup_reply(
                user_id=auth_uid,
                category=ambig.get("category"),
                is_upcoming_uncertainty=bool(ambig.get("is_upcoming_uncertainty", True)),
            )
        else:
            reply_text = (
                analysis.get("clarification_question")
                or "I couldn't determine what you want me to do. "
                "Try asking me to save a bill, schedule a reminder, or create a task."
            )
        status_label = "NEEDS_CLARIFICATION"

    assistant_msg, _ = add_dedup_message(
        conversation_id=conversation_id,
        role="assistant",
        content=reply_text,
        metadata={
            "channel": "WEB",
            "status": status_label,
            "decision": decision,
            "source_client_message_id": client_msg_id,
        },
        client_message_id=reply_client_id,
    )
    mark_conversation_read(conversation_id, auth_uid)
    return {
        "status": status_label,
        "deduplicated": False,
        "user_message": user_msg,
        "assistant_message": assistant_msg,
        "workflow": None,
    }


@router.post("/conversations/{conversation_id}/workflow-sync")
def sync_workflow_event_endpoint(
    conversation_id: str,
    request: SyncWorkflowEventRequest,
    current_user: dict = Depends(get_current_user),
):
    """Persist an explicit workflow decision outcome in conversation history."""
    auth_uid = _resolve_auth_user_id(request.user_id, current_user)
    conversation = _get_owned_conversation(conversation_id, auth_uid)

    workflow = retrieve_workflow(request.workflow_id)
    if not workflow:
        raise HTTPException(status_code=404, detail="Workflow not found.")
    if workflow.get("user_id") != auth_uid:
        raise HTTPException(
            status_code=403,
            detail="Workflow does not belong to this user.",
        )

    wf_status = workflow.get("status", "UNKNOWN")
    if wf_status in (TERMINAL_STATUSES | INACTIVE_WORKFLOW_STATUSES):
        if conversation.get("active_workflow_id") == request.workflow_id:
            set_active_workflow(conversation_id, None)

    plan = workflow.get("plan") or {}
    last_exec = plan.get("last_execution") or {}
    formatted = _format_web_execution_summary(
        {
            "status": wf_status,
            "execution": last_exec,
            "saved_workflow": workflow,
        }
    )

    sync_key = (
        request.client_message_id.strip()
        if isinstance(request.client_message_id, str)
        and request.client_message_id.strip()
        else f"wf-sync:{request.workflow_id}:{wf_status}"
    )

    assistant_msg, deduplicated = add_dedup_message(
        conversation_id=conversation_id,
        role="assistant",
        content=formatted,
        metadata={
            "channel": "WEB",
            "type": "workflow_execution",
            "workflow_id": request.workflow_id,
            "status": wf_status,
        },
        client_message_id=sync_key,
    )
    mark_conversation_read(conversation_id, auth_uid)

    return {
        "status": wf_status,
        "deduplicated": deduplicated,
        "assistant_message": assistant_msg,
        "workflow": workflow,
    }


# --------------------------------------------------
# BILLS & WORKFLOWS LISTING (STRICTLY USER-ISOLATED)
# --------------------------------------------------


@router.get("/bills")
def list_bills_endpoint(
    user_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
):
    auth_uid = _resolve_auth_user_id(user_id, current_user)
    bills = get_user_bills(user_id=auth_uid, limit=limit)
    return {"user_id": auth_uid, "total": len(bills), "bills": bills}


@router.get("/workflows")
def list_workflows_endpoint(
    user_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    auth_uid = _resolve_auth_user_id(user_id, current_user)
    return list_workflows_for_user(
        user_id=auth_uid,
        status=status,
        limit=limit,
        offset=offset,
    )


# --------------------------------------------------
# REMINDERS CREATION, COMPLETION & WORKER TRIGGER
# --------------------------------------------------


@router.post("/notifications/reminders")
def create_reminder_endpoint(
    request: CreateReminderRequest,
    current_user: dict = Depends(get_current_user),
):
    """Create a reminder for the authenticated user."""
    auth_uid = _resolve_auth_user_id(request.user_id, current_user)
    notif_time = request.notification_time

    if notif_time:
        parsed_time = extract_notification_time(notif_time)
        if not parsed_time:
            raise HTTPException(
                status_code=400,
                detail="Invalid notification time. Use HH:MM (e.g. 09:00) or 9:00 AM.",
            )
    else:
        saved_pref = get_memory(auth_uid, "preferences", "notification_time")
        parsed_time = (
            extract_notification_time(saved_pref["memory_value"])
            if saved_pref
            else None
        ) or "09:00"

    try:
        result = schedule_bill_reminder(
            due_date=request.due_date.strip(),
            remind_before_days=request.remind_before_days,
            task_id=f"web_{uuid.uuid4().hex[:12]}",
            provider=request.provider.strip().upper(),
            user_id=auth_uid,
            notification_time=parsed_time,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if result.get("status") != "QUEUED":
        raise HTTPException(
            status_code=400,
            detail=result.get("message", "Could not schedule reminder."),
        )

    return result


@router.post("/notifications/reminders/{reminder_id}/complete")
def complete_reminder_endpoint(
    reminder_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Mark an owned reminder as COMPLETED in SQLite."""
    auth_uid = current_user["user_id"]
    initialize_notification_tables()

    with get_notification_connection() as conn:
        row = conn.execute(
            "SELECT * FROM reminders WHERE reminder_id = ?",
            (reminder_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Reminder not found.")
        if row["user_id"] != auth_uid:
            raise HTTPException(
                status_code=403,
                detail="Reminder does not belong to this user.",
            )

        conn.execute(
            """
            UPDATE reminders
            SET status = 'COMPLETED',
                processing_started_at = NULL,
                retry_at = NULL
            WHERE reminder_id = ? AND user_id = ?
            """,
            (reminder_id, auth_uid),
        )
        updated = conn.execute(
            "SELECT * FROM reminders WHERE reminder_id = ?",
            (reminder_id,),
        ).fetchone()
        conn.commit()

    return {"status": "COMPLETED", "reminder": dict(updated)}


@router.get("/tasks")
def list_my_tasks_endpoint(
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    """List saved personal tasks strictly belonging to the authenticated user."""
    auth_uid = current_user["user_id"]
    initialize_tasks_table()
    try:
        return list_user_tasks(
            user_id=auth_uid,
            status=status,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/tasks/{task_id}")
def get_my_task_endpoint(
    task_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Fetch a single saved task belonging to the authenticated user."""
    auth_uid = current_user["user_id"]
    row = get_task_by_id(task_id)
    if not row:
        raise HTTPException(status_code=404, detail="Task not found.")
    if row["user_id"] != auth_uid:
        raise HTTPException(status_code=403, detail="Task does not belong to this user.")
    return {"task": row}


@router.post("/tasks/{task_id}/complete")
def complete_my_task_endpoint(
    task_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Mark an owned saved task as COMPLETED."""
    auth_uid = current_user["user_id"]
    row = get_task_by_id(task_id)
    if not row:
        raise HTTPException(status_code=404, detail="Task not found.")
    if row["user_id"] != auth_uid:
        raise HTTPException(status_code=403, detail="Task does not belong to this user.")
    updated = complete_user_task(auth_uid, task_id)
    return {"status": "COMPLETED", "task": updated}


@router.post("/notifications/process-due")
def run_due_reminder_worker_endpoint(
    current_user: dict = Depends(get_current_user),
):
    """Run the existing due-reminder worker and return simulated summary."""
    return process_and_deliver_due_reminders()


# --------------------------------------------------
# PREFERENCES & USER MEMORY (STRICTLY USER-ISOLATED)
# --------------------------------------------------


@router.get("/preferences")
def get_my_preferences_endpoint(current_user: dict = Depends(get_current_user)):
    auth_uid = current_user["user_id"]
    return {
        "user_id": auth_uid,
        "memories": get_memories(auth_uid),
        "pending_proposal": get_pending_preference(auth_uid),
    }


@router.get("/preferences/{user_id}")
def get_user_preferences_endpoint(
    user_id: str,
    current_user: dict = Depends(get_current_user),
):
    auth_uid = _resolve_auth_user_id(user_id, current_user)
    return {
        "user_id": auth_uid,
        "memories": get_memories(auth_uid),
        "pending_proposal": get_pending_preference(auth_uid),
    }


@router.put("/preferences")
def save_my_preference_endpoint(
    request: SavePreferenceRequest,
    current_user: dict = Depends(get_current_user),
):
    return save_user_preference_endpoint(
        user_id=current_user["user_id"],
        request=request,
        current_user=current_user,
    )


@router.put("/preferences/{user_id}")
def save_user_preference_endpoint(
    user_id: str,
    request: SavePreferenceRequest,
    current_user: dict = Depends(get_current_user),
):
    auth_uid = _resolve_auth_user_id(user_id, current_user)
    category = request.category.strip().lower()
    memory_key = request.memory_key.strip()
    memory_value = request.memory_value.strip()

    if category == "preferences" and memory_key == "notification_time":
        normalized = extract_notification_time(memory_value)
        if not normalized:
            raise HTTPException(
                status_code=400,
                detail="Invalid time format. Use HH:MM (e.g. 09:00) or 8:00 AM.",
            )
        memory_value = normalized

    try:
        return save_memory(
            user_id=auth_uid,
            category=category,
            memory_key=memory_key,
            memory_value=memory_value,
            source="USER_EXPLICIT",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/preferences/{user_id}/{memory_id}")
def delete_user_preference_endpoint(
    user_id: str,
    memory_id: str,
    current_user: dict = Depends(get_current_user),
):
    auth_uid = _resolve_auth_user_id(user_id, current_user)
    result = delete_memory(user_id=auth_uid, memory_id=memory_id.strip())
    if result.get("status") == "NOT_FOUND":
        raise HTTPException(status_code=404, detail="Preference not found.")
    return result


@router.post("/preferences/{user_id}/proposal/resolve")
def resolve_preference_proposal_endpoint(
    user_id: str,
    request: ResolveProposalRequest,
    current_user: dict = Depends(get_current_user),
):
    auth_uid = _resolve_auth_user_id(user_id, current_user)
    decision = request.decision.strip().lower()
    if decision not in {"yes", "no"}:
        raise HTTPException(
            status_code=400,
            detail="Decision must be 'yes' or 'no'.",
        )
    result = resolve_preference_proposal(user_id=auth_uid, decision=decision)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail="No pending preference proposal found.",
        )
    return result


# --------------------------------------------------
# NOTIFICATION RECIPIENTS & INTEGRATION STATUS
# --------------------------------------------------


@router.get("/notifications/recipients/{user_id}")
def get_notification_recipient_endpoint(
    user_id: str,
    current_user: dict = Depends(get_current_user),
):
    auth_uid = _resolve_auth_user_id(user_id, current_user)
    recipient = get_notification_recipient(auth_uid)
    eligibility = get_eligible_notification_recipient(auth_uid)
    return {
        "user_id": auth_uid,
        "recipient": recipient,
        "eligibility": eligibility,
    }


@router.post("/notifications/recipients/{user_id}")
def register_notification_recipient_endpoint(
    user_id: str,
    request: RegisterRecipientRequest,
    current_user: dict = Depends(get_current_user),
):
    auth_uid = _resolve_auth_user_id(user_id, current_user)
    try:
        recipient = register_notification_recipient(
            user_id=auth_uid,
            phone_number=request.phone_number,
            consent_given=request.consent_given,
            consent_source=request.consent_source,
        )
        return {
            "status": "REGISTERED",
            "recipient": recipient,
            "eligibility": get_eligible_notification_recipient(auth_uid),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/notifications/recipients/{user_id}/revoke")
def revoke_notification_recipient_endpoint(
    user_id: str,
    current_user: dict = Depends(get_current_user),
):
    auth_uid = _resolve_auth_user_id(user_id, current_user)
    return revoke_notification_consent(auth_uid)


@router.get("/integrations/status")
def get_integrations_status_endpoint(
    current_user: dict = Depends(get_current_user),
):
    notif_provider = os.getenv("NOTIFICATION_PROVIDER", "DEVELOPMENT").strip().upper()
    wa_status = WhatsAppCloudNotificationProvider().get_configuration_status()
    gemini_status = GeminiIntentProvider().get_status()
    voice_status = GeminiVoiceProvider().get_status()

    return {
        "intent_detector": gemini_status,
        "voice": voice_status,
        "notification_delivery": {
            "provider": notif_provider,
            "simulated_only": True,
            "real_messages_sent": False,
            "whatsapp_cloud_dry_run": wa_status,
        },
        "bill_providers": {
            "BESCOM": {
                "registered": True,
                "live_fetch_connected": False,
                "status": "NEEDS_INTEGRATION",
            }
        },
        "protected_actions": {
            "bill_payment": "APPROVAL_FLOW_NOT_IMPLEMENTED",
            "travel_booking": "APPROVAL_FLOW_NOT_IMPLEMENTED",
        },
        "other_agents": {
            "document_management": "NEEDS_INTEGRATION",
            "calendar_management": "NEEDS_INTEGRATION",
            "travel_planning": "NEEDS_INTEGRATION",
            "grocery_management": "NEEDS_INTEGRATION",
        },
    }
