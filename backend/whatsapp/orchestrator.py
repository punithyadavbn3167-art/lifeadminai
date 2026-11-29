
import logging
import asyncio
from typing import Any

from agents.bill_agent import build_ambiguous_bill_lookup_reply, handle_bill_task
from agents.intent_detector import analyze_ambiguous_bill_statement, detect_intent

from agents.workflow_service import (
    start_workflow,
    retrieve_workflow,
    handle_workflow_decision,
)

from agents.workflow_store import (
    create_conversation,
    get_user_conversations,
    get_conversation_history,
    get_workflow_by_source_message_id,
    add_message,
    set_active_workflow,
)


logger = logging.getLogger("lifeadmin.whatsapp.orchestrator")


TERMINAL_STATUSES = {
    "COMPLETED",
    "REJECTED",
    "CANCELLED",
}

INACTIVE_WORKFLOW_STATUSES = {
    "BLOCKED",
    "NEEDS_INTEGRATION",
    "FAILED",
}


def get_or_create_conversation(user_id: str) -> dict:
    """Return the user's latest active conversation."""

    conversations = get_user_conversations(user_id)

    for conversation in conversations:
        if conversation.get("status") == "ACTIVE":
            return conversation

    return create_conversation(user_id)


def save_assistant_message(
    conversation_id: str,
    message: str,
    metadata: dict[str, Any] | None = None,
):
    add_message(
        conversation_id=conversation_id,
        role="assistant",
        content=message,
        metadata=metadata,
    )


def has_assistant_reply_for_source(
    conversation_id: str,
    source_message_id: str,
) -> bool:
    """
    Check whether an assistant reply has already been saved
    for a particular incoming WhatsApp message.
    """

    history = get_conversation_history(
        conversation_id,
        limit=100,
    )

    for message in history:
        if message.get("role") != "assistant":
            continue

        metadata = message.get("metadata") or {}

        if metadata.get("source_message_id") == source_message_id:
            return True

    return False


def recover_existing_workflow(
    user_id: str,
    conversation_id: str,
    source_message_id: str,
) -> dict[str, Any] | None:
    """
    Recover a workflow created by an earlier attempt to process
    the same WhatsApp message.

    This prevents duplicate workflow creation after a crash
    between workflow persistence and WhatsApp reply persistence.
    """

    existing = get_workflow_by_source_message_id(
        source_message_id
    )

    if not existing:
        return None

    # Prevent a message ID from another user from being reused.
    if existing.get("user_id") != user_id:
        raise ValueError(
            "WhatsApp source message ID belongs to another user."
        )

    workflow_id = existing["workflow_id"]
    workflow_status = existing.get("status")

    plan = existing.get("plan") or {}

    result = {
        "workflow_id": workflow_id,
        "status": workflow_status,
        "decision_status": plan.get("decision_status"),
        "saved_workflow": existing,
        "reused_existing": True,
    }

    # Restore the active workflow reference when appropriate.
    if workflow_status not in (
        TERMINAL_STATUSES | INACTIVE_WORKFLOW_STATUSES
    ):
        set_active_workflow(
            conversation_id,
            workflow_id,
        )

    # Reconstruct the original plan response.
    if workflow_status == "AWAITING_PLAN_ACCEPTANCE":
        reply = format_workflow_plan(result)

    else:
        reply = (
            "This request has already been processed. "
            "I'm returning its existing workflow rather than "
            "creating another one."
        )

    # Avoid duplicate assistant conversation messages.
    if not has_assistant_reply_for_source(
        conversation_id,
        source_message_id,
    ):
        save_assistant_message(
            conversation_id,
            reply,
            metadata={
                "workflow_id": workflow_id,
                "status": workflow_status,
                "source_message_id": source_message_id,
                "recovered": True,
            },
        )

    logger.info(
        "Recovered existing workflow %s for WhatsApp message %s.",
        workflow_id,
        source_message_id,
    )

    return result | {"message": reply}


def format_workflow_plan(workflow_result: dict) -> str:
    """Format a saved workflow into a WhatsApp-readable plan."""

    saved = workflow_result.get("saved_workflow") or {}
    plan = saved.get("plan") or {}

    lines = [
        "I've prepared your LifeAdmin plan:",
        "",
    ]

    for index, task in enumerate(plan.get("tasks", []), start=1):
        intent = task.get("intent", "unknown")
        entities = task.get("entities") or task.get("details") or {}

        if intent == "manual_bill_entry":
            category = entities.get("category") or entities.get("bill_type") or "utility"
            amount = entities.get("amount")
            currency = entities.get("currency") or "INR"
            due_date = entities.get("due_date") or "unknown date"
            amt_part = f"{currency} {amount:g} " if amount is not None else ""
            description = (
                f"Save your {amt_part}{category} bill "
                f"(due {due_date}, source: MANUAL)"
            )

        elif intent == "bill_status":
            provider = entities.get("provider") or "your provider"
            description = f"Check your {provider} electricity bill"

        elif intent == "bill_reminder":
            provider = entities.get("provider") or "your bill"
            rem_date = entities.get("reminder_date")
            if rem_date:
                description = (
                    f"Set a reminder for your {provider} bill on {rem_date}"
                )
            else:
                interval = entities.get(
                    "reminder_interval",
                    entities.get("remind_before_days", "specified"),
                )

                interval_text = (
                    f"{interval} days"
                    if str(interval).isdigit()
                    else str(interval)
                )

                description = (
                    f"Set a reminder for your {provider} bill "
                    f"({interval_text} before the due date)"
                )

        else:
            description = intent.replace("_", " ").capitalize()

        lines.append(f"{index}. {description}")

    lines.extend([
        "",
        "No tasks have been executed yet.",
        "",
        "Reply ACCEPT THIS PLAN to proceed.",
        "Reply REJECT THE PLAN to reject it.",
        "You can also ask me to modify the plan.",
    ])

    return "\n".join(lines)


def format_execution_result(result: dict) -> str:
    """Convert workflow execution results into a clear user response."""

    status = result.get("status", "UNKNOWN")

    if status == "COMPLETED":
        execution = result.get("execution") or {}
        results = execution.get("results") or []
        detail_lines = [
            item.get("message")
            for item in results
            if isinstance(item, dict) and item.get("message")
        ]
        if detail_lines:
            return "\n".join(detail_lines)
        return (
            "The workflow has finished processing. "
            "I'll report the results returned by the connected providers."
        )

    if status in {"BLOCKED", "NEEDS_INTEGRATION"}:
        execution = result.get("execution") or {}
        results = execution.get("results") or []

        lines = [
            "Your plan was accepted, but some tasks cannot proceed yet.",
            "",
        ]

        for item in results:
            item_status = item.get("status")
            message = item.get("message")

            if item_status == "NEEDS_INTEGRATION":
                lines.append(
                    "Integration required: "
                    + (
                        message
                        or "The required provider is not connected."
                    )
                )

            elif item_status == "BLOCKED":
                lines.append(
                    "Dependent task paused: "
                    + (
                        message
                        or "A prerequisite has not been completed."
                    )
                )

        lines.extend([
            "",
            "No dependent reminder was scheduled.",
            "You can start another request while this integration is pending.",
        ])

        return "\n".join(lines)

    if status == "NEEDS_CLARIFICATION":
        return (
            result.get("message")
            or "I need some more information before continuing."
        )

    if status == "AWAITING_PLAN_ACCEPTANCE":
        return format_workflow_plan(result)

    if status == "REJECTED":
        return "The plan was rejected. No tasks were executed."

    if status == "CANCELLED":
        return "The workflow was cancelled."

    return result.get("message") or f"Workflow status: {status}"


def process_whatsapp_text(
    user_id: str,
    user_text: str,
    source_message_id: str | None = None,
) -> dict[str, Any]:
    """
    Process an incoming WhatsApp text message.

    Uses the original WhatsApp message ID as a workflow-level
    idempotency key.

    If the same incoming message is retried after a crash,
    an existing workflow is recovered instead of creating
    another workflow or duplicate conversation messages.

    Plan acceptance is separate from protected-action approval.
    """

    if not user_id or not user_id.strip():
        raise ValueError("WhatsApp user ID is required.")

    if not user_text or not user_text.strip():
        raise ValueError("Message cannot be empty.")

    user_id = user_id.strip()
    user_text = user_text.strip()

    if source_message_id:
        source_message_id = source_message_id.strip()

        if not source_message_id:
            source_message_id = None

    conversation = get_or_create_conversation(user_id)
    conversation_id = conversation["conversation_id"]

    # Recover before inserting another user message or examining
    # the active workflow. This is important when the original
    # attempt created a workflow but crashed before saving its reply.
    if source_message_id:
        recovered = recover_existing_workflow(
            user_id=user_id,
            conversation_id=conversation_id,
            source_message_id=source_message_id,
        )

        if recovered is not None:
            return recovered

    # Persist the incoming user message.
    user_metadata = {
        "channel": "WHATSAPP",
    }

    if source_message_id:
        user_metadata["source_message_id"] = source_message_id

    add_message(
        conversation_id=conversation_id,
        role="user",
        content=user_text,
        metadata=user_metadata,
    )

    history = get_conversation_history(
        conversation_id,
        limit=50,
    )

    active_workflow_id = conversation.get("active_workflow_id")

    active_workflow = (
        retrieve_workflow(active_workflow_id)
        if active_workflow_id
        else None
    )

    # Clear stale references to workflows that are no longer active.
    if active_workflow and active_workflow.get("status") in (
        TERMINAL_STATUSES | INACTIVE_WORKFLOW_STATUSES
    ):
        set_active_workflow(conversation_id, None)
        active_workflow = None
        active_workflow_id = None

    # Handle an existing workflow awaiting plan acceptance.
    if active_workflow:
        active_plan = active_workflow.get("plan") or {}
        decision_status = active_plan.get("decision_status")

        if decision_status == "PENDING_ACCEPTANCE":

            analysis = _detect_sync(user_text, history)
            decision = analysis.get("decision")

            allowed_decisions = {
                "ACCEPT_PLAN",
                "REJECT_PLAN",
                "MODIFY_PLAN",
                "REMOVE_TASK",
                "CANCEL_WORKFLOW",
            }

            if decision not in allowed_decisions:
                reply = (
                    "You already have a plan awaiting your decision. "
                    "Reply ACCEPT THIS PLAN, REJECT THE PLAN, "
                    "or tell me what you want changed."
                )

                save_assistant_message(
                    conversation_id,
                    reply,
                    metadata={
                        "workflow_id": active_workflow_id,
                        "source_message_id": source_message_id,
                    },
                )

                return {
                    "status": "AWAITING_PLAN_ACCEPTANCE",
                    "message": reply,
                    "workflow_id": active_workflow_id,
                }

            result = handle_workflow_decision(
                workflow_id=active_workflow_id,
                decision=decision,
                decision_target=analysis.get("decision_target"),
                modifications=analysis.get("modifications"),
            )

            reply = format_execution_result(result)

            save_assistant_message(
                conversation_id,
                reply,
                metadata={
                    "workflow_id": active_workflow_id,
                    "decision": decision,
                    "source_message_id": source_message_id,
                },
            )

            # Release the conversation for a new request when
            # the workflow has reached a terminal or blocked state.
            if result.get("status") in (
                TERMINAL_STATUSES | INACTIVE_WORKFLOW_STATUSES
            ):
                set_active_workflow(conversation_id, None)

            return result | {"message": reply}

        reply = (
            "Your previous workflow is still active. "
            "Please finish or cancel it before starting another request."
        )

        save_assistant_message(
            conversation_id,
            reply,
            metadata={
                "workflow_id": active_workflow_id,
                "source_message_id": source_message_id,
            },
        )

        return {
            "status": "ACTIVE_WORKFLOW_EXISTS",
            "message": reply,
            "workflow_id": active_workflow_id,
        }

    # No unfinished workflow: classify the new message.
    analysis = _detect_sync(user_text, history)
    decision = analysis.get("decision")

    if decision == "NEW_REQUEST":
        planned_tasks = analysis.get("tasks") or []
        if planned_tasks and all(
            isinstance(t, dict) and t.get("intent") == "bill_query"
            for t in planned_tasks
        ):
            details = planned_tasks[0].get("details") or {}
            res = handle_bill_task(
                {"task_id": "bill_query", "intent": "bill_query", "entities": details},
                context={"user_id": user_id},
            )
            reply = res.get("message") or "No bills found."
            save_assistant_message(
                conversation_id,
                reply,
                metadata={
                    "source_message_id": source_message_id,
                },
            )
            return {
                "status": "INFO",
                "message": reply,
            }

        if analysis.get("needs_clarification"):
            reply = (
                analysis.get("clarification_question")
                or "I need more information to prepare your plan."
            )

            save_assistant_message(
                conversation_id,
                reply,
                metadata={
                    "source_message_id": source_message_id,
                },
            )

            return {
                "status": "NEEDS_CLARIFICATION",
                "message": reply,
            }

        result = start_workflow(
            request_text=user_text,
            analysis=analysis,
            user_id=user_id,
            source_message_id=source_message_id,
        )

        if result.get("workflow_id"):

            set_active_workflow(
                conversation_id,
                result["workflow_id"],
            )

            reply = format_workflow_plan(result)

            save_assistant_message(
                conversation_id,
                reply,
                metadata={
                    "workflow_id": result["workflow_id"],
                    "status": result.get("status"),
                    "source_message_id": source_message_id,
                },
            )

            return result | {"message": reply}

        reply = result.get(
            "message",
            "I could not prepare a workflow.",
        )

        save_assistant_message(
            conversation_id,
            reply,
            metadata={
                "source_message_id": source_message_id,
            },
        )

        return result | {"message": reply}

    if decision == "ANSWER_CLARIFICATION":
        reply = (
            "I received your clarification, but there is no "
            "active workflow waiting for that answer."
        )

        save_assistant_message(
            conversation_id,
            reply,
            metadata={
                "source_message_id": source_message_id,
            },
        )

        return {
            "status": "NO_ACTIVE_CLARIFICATION",
            "message": reply,
        }

    if decision == "APPROVE_ACTION":
        reply = (
            "Protected action approval is not available yet. "
            "Plan acceptance does not authorize payments or bookings."
        )

        save_assistant_message(
            conversation_id,
            reply,
            metadata={
                "source_message_id": source_message_id,
            },
        )

        return {
            "status": "APPROVAL_NOT_IMPLEMENTED",
            "message": reply,
        }

    ambig = analyze_ambiguous_bill_statement(user_text) if decision == "UNKNOWN" else None
    if ambig is not None and not ambig.get("is_help_request"):
        reply = build_ambiguous_bill_lookup_reply(
            user_id=user_id,
            category=ambig.get("category"),
            is_upcoming_uncertainty=bool(ambig.get("is_upcoming_uncertainty", True)),
        )
    else:
        reply = (
            analysis.get("clarification_question")
            or "I couldn't determine what you want me to do. "
            "Could you rephrase your request?"
        )

    save_assistant_message(
        conversation_id,
        reply,
        metadata={
            "source_message_id": source_message_id,
        },
    )

    return {
        "status": "NEEDS_CLARIFICATION",
        "message": reply,
        "decision": decision,
    }


def _detect_sync(
    user_text: str,
    history: list[dict],
) -> dict:
    """Run the asynchronous intent detector from synchronous code."""

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(
            detect_intent(user_text, history)
        )

    raise RuntimeError(
        "process_whatsapp_text must run outside an active "
        "asyncio event loop."
    )
