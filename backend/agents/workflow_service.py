
from copy import deepcopy
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from agents.bill_store import find_matching_user_bills
from agents.supervisor import build_execution_plan
from agents.workflow import run_execution_plan, resume_workflow

from agents.workflow_store import (
    create_workflow,
    get_workflow,
    get_workflow_by_source_message_id,
    update_workflow,
)

from agents.user_memory import get_memories

from agents.task_execution_store import (
    authorize_and_claim_task_retry,
    get_task_execution,
)


TERMINAL_WORKFLOW_STATUSES = {
    "REJECTED",
    "CANCELLED",
    "COMPLETED",
}

PROTECTED_TASK_INTENTS = {
    "bill_payment",
    "travel_booking",
}


def _resolve_saved_bill_reminders_for_workflow(
    analysis: dict[str, Any],
    user_id: str | None,
) -> dict[str, Any]:
    """
    When a user asks for a reminder on an existing bill without giving a due date,
    resolve due_date and bill_id strictly from user_id's saved bills in SQLite.
    If no matching saved bill exists, request clarification instead of guessing or
    calling an external bill provider.
    """
    if not isinstance(analysis, dict) or not user_id or not user_id.strip():
        return analysis

    resolved = deepcopy(analysis)
    tasks = resolved.get("tasks") or []
    if not isinstance(tasks, list) or not tasks:
        return resolved

    has_upstream_bill_task = any(
        isinstance(t, dict) and t.get("intent") in {"manual_bill_entry", "bill_status"}
        for t in tasks
    )
    if has_upstream_bill_task:
        return resolved

    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    today_iso = today.isoformat()

    for task in tasks:
        if not isinstance(task, dict) or task.get("intent") != "bill_reminder":
            continue

        details = task.get("details")
        if not isinstance(details, dict):
            details = task.get("entities") if isinstance(task.get("entities"), dict) else {}
            task["details"] = details

        if details.get("due_date"):
            continue

        bill_type = details.get("bill_type") or details.get("category")
        provider = details.get("provider")
        matches = find_matching_user_bills(
            user_id=user_id,
            category=str(bill_type) if bill_type else None,
            provider=str(provider) if provider else None,
        )
        if not matches:
            label = str(bill_type or "utility").replace("_", " ")
            resolved["needs_clarification"] = True
            resolved["clarification_question"] = (
                f"I couldn't find a saved unpaid {label} bill in your account. "
                "What is the bill due date (for example, December 20 or 2026-12-20)?"
            )
            return resolved

        upcoming_matches = [m for m in matches if str(m.get("due_date") or "")[:10] >= today_iso]
        chosen = upcoming_matches[0] if upcoming_matches else matches[0]

        due_iso = str(chosen["due_date"])[:10]
        due_parsed = date.fromisoformat(due_iso)
        eff_days = details.get("remind_before_days") or details.get("reminder_interval") or 3
        if not isinstance(eff_days, int) or isinstance(eff_days, bool) or eff_days <= 0:
            eff_days = 3

        rem_date_raw = details.get("reminder_date")
        if rem_date_raw:
            rem_parsed = date.fromisoformat(str(rem_date_raw)[:10])
        else:
            rem_parsed = due_parsed - timedelta(days=eff_days)

        if rem_parsed <= today:
            resolved["needs_clarification"] = True
            resolved["clarification_question"] = (
                f"Your saved {chosen['category']} bill is due on {due_iso}, so a reminder "
                f"{eff_days} day(s) before ({rem_parsed.isoformat()}) is already in the past. "
                "What future reminder date or updated due date would you like me to use?"
            )
            return resolved

        details["due_date"] = due_iso
        details["bill_id"] = chosen["bill_id"]
        details["bill_type"] = chosen["category"]
        details["category"] = chosen["category"]
        details["provider"] = chosen["provider"]
        details["remind_before_days"] = eff_days
        details["reminder_interval"] = eff_days
        details["reminder_date"] = rem_parsed.isoformat()

    return resolved


def start_workflow(
    request_text: str,
    analysis: dict[str, Any],
    user_id: str | None = None,
    source_message_id: str | None = None,
) -> dict[str, Any]:
    """
    Build and persist a workflow.

    WhatsApp source_message_id prevents duplicate workflow creation
    when the same incoming message is retried.
    """

    if source_message_id:
        existing = get_workflow_by_source_message_id(
            source_message_id
        )

        if existing:
            existing_plan = existing.get("plan") or {}

            return {
                "workflow_id": existing["workflow_id"],
                "status": existing["status"],
                "decision_status": existing_plan.get(
                    "decision_status"
                ),
                "message": (
                    "This request has already been processed. "
                    "Returning its existing workflow."
                ),
                "saved_workflow": existing,
                "reused_existing": True,
            }

    resolved_analysis = _resolve_saved_bill_reminders_for_workflow(analysis, user_id)
    plan = build_execution_plan(resolved_analysis)

    if plan.get("status") != "PLAN_READY":
        return {
            "status": plan.get("status"),
            "message": plan.get("clarification_question"),
        }

    plan["decision_status"] = "PENDING_ACCEPTANCE"
    plan["last_execution"] = None

    user_memories = (
        get_memories(user_id)
        if user_id
        else []
    )

    initial_context = {
        "user_id": user_id,
        "user_memories": user_memories,
        "source_message_id": source_message_id,
    }

    saved = create_workflow(
        request_text=request_text,
        plan=plan,
        user_id=user_id,
        context=initial_context,
        source_message_id=source_message_id,
        status="AWAITING_PLAN_ACCEPTANCE",
    )

    return {
        "workflow_id": saved["workflow_id"],
        "status": saved["status"],
        "decision_status": saved["plan"].get(
            "decision_status"
        ),
        "message": (
            "I've prepared your plan. Please review and accept "
            "it before I proceed with any tasks."
        ),
        "saved_workflow": saved,
        "reused_existing": False,
    }


def _execute_accepted_workflow(
    workflow_id: str,
    plan: dict[str, Any],
    context: dict[str, Any],
) -> dict[str, Any]:
    """
    Execute an already accepted workflow.

    Acceptance is persisted before this function is called.
    The workflow ID connects every task to its durable journal.
    """

    execution = run_execution_plan(
        plan=plan,
        initial_context=context,
        workflow_id=workflow_id,
    )

    plan["last_execution"] = execution

    saved = update_workflow(
        workflow_id=workflow_id,
        plan=plan,
        context=context,
        status=execution["status"],
    )

    return {
        "workflow_id": workflow_id,
        "status": execution["status"],
        "decision_status": "ACCEPTED",
        "message": "Plan accepted. Execution has started.",
        "execution": execution,
        "saved_workflow": saved,
    }


def answer_workflow(
    workflow_id: str,
    task_id: str,
    user_answer: str,
) -> dict[str, Any]:

    workflow = get_workflow(workflow_id)

    if not workflow:
        raise ValueError("Workflow not found.")

    if workflow["status"] in TERMINAL_WORKFLOW_STATUSES:
        raise ValueError("This workflow is already closed.")

    plan = workflow["plan"]
    context = workflow["context"]

    if plan.get("decision_status") != "ACCEPTED":
        raise ValueError(
            "The workflow plan must be accepted before "
            "answering execution questions."
        )

    if not user_answer or not user_answer.strip():
        raise ValueError("User answer cannot be empty.")

    target_task = next(
        (
            task
            for task in plan.get("tasks", [])
            if task.get("task_id") == task_id
        ),
        None,
    )

    if not target_task:
        raise ValueError("Task not found.")

    if target_task.get("intent") != "bill_status":
        raise ValueError(
            "This task does not accept a provider answer."
        )

    target_task.setdefault("entities", {})
    target_task["entities"]["provider"] = user_answer.strip()

    execution = resume_workflow(
        plan=plan,
        task_id=task_id,
        user_answer=user_answer,
        initial_context=context,
        workflow_id=workflow_id,
    )

    plan["last_execution"] = execution

    saved_workflow = update_workflow(
        workflow_id=workflow_id,
        plan=plan,
        context=context,
        status=execution["status"],
    )

    return {
        "workflow_id": workflow_id,
        "status": execution["status"],
        "execution": execution,
        "saved_workflow": saved_workflow,
    }


def retry_workflow_task(
    workflow_id: str,
    task_id: str,
    user_id: str,
    reason: str,
) -> dict[str, Any]:
    """
    Explicitly authorize and execute one previously failed task.

    Safety rules:
    - Workflow must belong to the requesting user.
    - Workflow plan must already be accepted.
    - Task must exist in the saved plan.
    - Protected payment and booking tasks are blocked.
    - Every prerequisite must already be COMPLETED.
    - Retry must pass persistent reconciliation authorization.
    - Only the selected task is executed.
    - Other completed or pending tasks are not rerun.
    """

    if not user_id or not user_id.strip():
        raise ValueError("User ID is required.")

    if not reason or not reason.strip():
        raise ValueError("A retry reason is required.")

    workflow = get_workflow(workflow_id)

    if not workflow:
        raise LookupError("Workflow not found.")

    if workflow.get("user_id") != user_id:
        raise PermissionError(
            "Workflow does not belong to this user."
        )

    if workflow.get("status") in TERMINAL_WORKFLOW_STATUSES:
        raise ValueError("This workflow is already closed.")

    plan = workflow.get("plan") or {}
    context = workflow.get("context") or {}

    if plan.get("decision_status") != "ACCEPTED":
        raise ValueError(
            "The workflow plan must be accepted before retrying a task."
        )

    tasks = plan.get("tasks") or []

    target_task = next(
        (
            task
            for task in tasks
            if task.get("task_id") == task_id
        ),
        None,
    )

    if target_task is None:
        raise LookupError("Task not found in this workflow.")

    intent = target_task.get("intent")

    if (
        intent in PROTECTED_TASK_INTENTS
        or target_task.get("requires_approval") is True
    ):
        raise ValueError(
            "This task requires a separate protected-action approval "
            "flow. Retry execution is not enabled for it."
        )

    # --------------------------------------------------
    # VERIFY ALL PREREQUISITES
    # --------------------------------------------------

    dependencies = target_task.get("depends_on", [])

    if not isinstance(dependencies, list):
        raise ValueError("Task dependency structure is invalid.")

    task_ids = {
        task.get("task_id")
        for task in tasks
        if isinstance(task, dict)
    }

    unknown_dependencies = [
        dependency
        for dependency in dependencies
        if dependency not in task_ids
    ]

    if unknown_dependencies:
        raise ValueError(
            "Task contains unknown dependencies: "
            + ", ".join(unknown_dependencies)
        )

    for dependency_id in dependencies:

        dependency_execution = get_task_execution(
            workflow_id,
            dependency_id,
        )

        if (
            not dependency_execution
            or dependency_execution.get("status") != "COMPLETED"
        ):
            raise ValueError(
                f"Cannot retry this task because prerequisite "
                f"'{dependency_id}' is not completed."
            )

    # --------------------------------------------------
    # ATOMIC RETRY AUTHORIZATION AND CLAIM
    # --------------------------------------------------

    authorization = authorize_and_claim_task_retry(
        workflow_id=workflow_id,
        task_id=task_id,
        actor_id=user_id,
        reason=reason,
    )

    if not authorization.get("claimed"):
        raise ValueError(
            "The task retry could not be authorized."
        )

    # --------------------------------------------------
    # EXECUTE ONLY THE PRECLAIMED TASK
    # --------------------------------------------------

    # Use an isolated plan so unrelated pending tasks
    # cannot execute during this retry request.
    isolated_task = deepcopy(target_task)

    # Dependencies were verified against the persistent journal
    # immediately before this execution.
    isolated_task["depends_on"] = []

    isolated_plan = {
        "status": "PLAN_READY",
        "summary": (
            f"Explicit retry of task {task_id}"
        ),
        "tasks": [isolated_task],
        "execution_groups": [[task_id]],
    }

    execution = run_execution_plan(
        plan=isolated_plan,
        initial_context=context,
        workflow_id=workflow_id,
        preclaimed_retry_task_ids={task_id},
    )

    # --------------------------------------------------
    # READ THE AUTHORITATIVE JOURNAL STATUS
    # --------------------------------------------------

    task_execution = get_task_execution(
        workflow_id,
        task_id,
    )

    if not task_execution:
        raise RuntimeError(
            "Task execution record disappeared after retry."
        )

    journal_status = task_execution["status"]

    # Update the task in the original saved plan.
    target_task["status"] = (
        "COMPLETED"
        if journal_status == "COMPLETED"
        else journal_status
    )

    # Only report the workflow COMPLETED if every task
    # in the saved plan has a completed execution record.
    all_tasks_completed = True

    for task in tasks:

        saved_task_id = task.get("task_id")

        saved_execution = get_task_execution(
            workflow_id,
            saved_task_id,
        )

        if (
            not saved_execution
            or saved_execution.get("status") != "COMPLETED"
        ):
            all_tasks_completed = False
            break

    if all_tasks_completed:
        workflow_status = "COMPLETED"

    elif journal_status == "NEEDS_RECONCILIATION":
        workflow_status = "NEEDS_RECONCILIATION"

    elif journal_status == "FAILED":
        workflow_status = "FAILED"

    else:
        workflow_status = "EXECUTING"

    retry_execution = {
        "status": workflow_status,
        "task_status": journal_status,
        "task_id": task_id,
        "attempt_count": task_execution["attempt_count"],
        "retry": authorization["retry"],
        "results": execution.get("results", []),
    }

    plan["last_execution"] = retry_execution

    saved_workflow = update_workflow(
        workflow_id=workflow_id,
        plan=plan,
        context=context,
        status=workflow_status,
    )

    return {
        "workflow_id": workflow_id,
        "task_id": task_id,
        "status": workflow_status,
        "task_status": journal_status,
        "attempt_count": task_execution["attempt_count"],
        "retry_authorization": authorization["retry"],
        "execution": execution,
        "saved_workflow": saved_workflow,
        "message": (
            "The explicitly authorized task retry was executed."
            if journal_status == "COMPLETED"
            else (
                "The retry did not complete. "
                "Check the task journal and reconciliation status."
            )
        ),
    }


def _find_target_task(
    tasks: list[dict[str, Any]],
    target: str | None,
) -> dict[str, Any]:

    if not target:
        raise ValueError("A target task must be specified.")

    matches = [
        task
        for task in tasks
        if task.get("task_id") == target
        or task.get("intent") == target
    ]

    if not matches:
        raise ValueError(f"Target task not found: {target}")

    if len(matches) > 1:
        raise ValueError(
            "Multiple tasks match this target. "
            "A specific task ID is required."
        )

    return matches[0]


def _rebuild_plan(
    old_plan: dict[str, Any],
) -> dict[str, Any]:

    old_tasks = old_plan.get("tasks", [])

    old_id_to_index = {
        task["task_id"]: index
        for index, task in enumerate(old_tasks)
    }

    analysis_tasks = []

    for task in old_tasks:

        dependencies = []

        for dependency_id in task.get("depends_on", []):

            if dependency_id not in old_id_to_index:
                raise ValueError(
                    f"Unknown dependency: {dependency_id}"
                )

            dependencies.append(
                old_id_to_index[dependency_id]
            )

        analysis_tasks.append({
            "intent": task["intent"],
            "entities": dict(task.get("entities", {})),
            "depends_on": dependencies,
            "requires_approval": task.get(
                "requires_approval", False
            ),
        })

    analysis = {
        "summary": old_plan.get("summary", ""),
        "tasks": analysis_tasks,
        "needs_clarification": False,
    }

    return build_execution_plan(analysis)


def handle_workflow_decision(
    workflow_id: str,
    decision: str,
    decision_target: str | None = None,
    modifications: dict[str, Any] | None = None,
) -> dict[str, Any]:

    workflow = get_workflow(workflow_id)

    if not workflow:
        raise ValueError("Workflow not found.")

    plan = workflow["plan"]
    context = workflow["context"]
    tasks = plan.get("tasks", [])

    modifications = modifications or {}

    current_decision_status = plan.get("decision_status")

    # --------------------------------------------------
    # IDEMPOTENCY AND CRASH RECOVERY
    # --------------------------------------------------

    if (
        decision == "ACCEPT_PLAN"
        and current_decision_status == "ACCEPTED"
    ):

        previous_execution = plan.get("last_execution")

        if previous_execution is not None:
            return {
                "workflow_id": workflow_id,
                "status": workflow["status"],
                "decision_status": "ACCEPTED",
                "message": (
                    "This plan has already been accepted "
                    "and its latest execution result is saved."
                ),
                "execution": previous_execution,
            }

        return _execute_accepted_workflow(
            workflow_id=workflow_id,
            plan=plan,
            context=context,
        )

    # --------------------------------------------------
    # TERMINAL WORKFLOW PROTECTION
    # --------------------------------------------------

    if workflow["status"] in TERMINAL_WORKFLOW_STATUSES:
        raise ValueError("This workflow is already closed.")

    # --------------------------------------------------
    # ACCEPT PLAN
    # --------------------------------------------------

    if decision == "ACCEPT_PLAN":

        if current_decision_status != "PENDING_ACCEPTANCE":
            raise ValueError(
                "This workflow is not waiting for plan acceptance."
            )

        plan["decision_status"] = "ACCEPTED"
        plan["last_execution"] = None

        accepted_workflow = update_workflow(
            workflow_id=workflow_id,
            plan=plan,
            context=context,
            status="EXECUTING",
        )

        if not accepted_workflow:
            raise ValueError(
                "Could not persist workflow acceptance."
            )

        return _execute_accepted_workflow(
            workflow_id=workflow_id,
            plan=plan,
            context=context,
        )

    # --------------------------------------------------
    # REJECT PLAN
    # --------------------------------------------------

    if decision == "REJECT_PLAN":

        if current_decision_status != "PENDING_ACCEPTANCE":
            raise ValueError(
                "Only a plan awaiting acceptance can be rejected."
            )

        plan["decision_status"] = "REJECTED"

        saved = update_workflow(
            workflow_id=workflow_id,
            plan=plan,
            context=context,
            status="REJECTED",
        )

        return {
            "workflow_id": workflow_id,
            "status": "REJECTED",
            "decision_status": "REJECTED",
            "message": "The proposed plan was rejected.",
            "saved_workflow": saved,
        }

    # --------------------------------------------------
    # CANCEL WORKFLOW
    # --------------------------------------------------

    if decision == "CANCEL_WORKFLOW":

        if current_decision_status != "PENDING_ACCEPTANCE":
            raise ValueError(
                "This workflow cannot be cancelled through the "
                "pre-execution cancellation flow. "
                "A separate execution cancellation process is required."
            )

        plan["decision_status"] = "CANCELLED"

        saved = update_workflow(
            workflow_id=workflow_id,
            plan=plan,
            context=context,
            status="CANCELLED",
        )

        return {
            "workflow_id": workflow_id,
            "status": "CANCELLED",
            "decision_status": "CANCELLED",
            "message": "The workflow was cancelled.",
            "saved_workflow": saved,
        }

    # --------------------------------------------------
    # MODIFY PLAN
    # --------------------------------------------------

    if decision == "MODIFY_PLAN":

        if current_decision_status != "PENDING_ACCEPTANCE":
            raise ValueError(
                "Only a plan awaiting acceptance can be modified."
            )

        target = _find_target_task(tasks, decision_target)

        if target.get("intent") != "bill_reminder":
            raise ValueError(
                "Modification of this task type is not supported yet."
            )

        reminder_date = modifications.get("reminder_date")
        reminder_offset = modifications.get(
            "reminder_offset",
            modifications.get("reminder_interval"),
        )

        target.setdefault("entities", {})

        if isinstance(reminder_date, str) and reminder_date.strip():
            parsed_rem_date = date.fromisoformat(reminder_date.strip()[:10])
            target["entities"]["reminder_date"] = parsed_rem_date.isoformat()
            due_raw = target["entities"].get("due_date")
            if isinstance(due_raw, str) and due_raw.strip():
                due_parsed = date.fromisoformat(due_raw.strip()[:10])
                diff = (due_parsed - parsed_rem_date).days
                if diff >= 0:
                    target["entities"]["remind_before_days"] = diff
                    target["entities"]["reminder_interval"] = diff
        else:
            if not isinstance(reminder_offset, str):
                raise ValueError(
                    "A valid reminder interval or reminder date was not provided."
                )

            if not reminder_offset.strip():
                raise ValueError("Reminder interval cannot be empty.")

            target["entities"]["reminder_interval"] = (
                reminder_offset.strip()
            )

        rebuilt_plan = _rebuild_plan(plan)
        rebuilt_plan["decision_status"] = "PENDING_ACCEPTANCE"
        rebuilt_plan["last_execution"] = None

        saved = update_workflow(
            workflow_id=workflow_id,
            plan=rebuilt_plan,
            context=context,
            status="AWAITING_PLAN_ACCEPTANCE",
        )

        return {
            "workflow_id": workflow_id,
            "status": "AWAITING_PLAN_ACCEPTANCE",
            "decision_status": "PENDING_ACCEPTANCE",
            "message": (
                "The plan was modified. Please review and "
                "accept the revised plan before proceeding."
            ),
            "saved_workflow": saved,
        }

    # --------------------------------------------------
    # REMOVE TASK
    # --------------------------------------------------

    if decision == "REMOVE_TASK":

        if current_decision_status != "PENDING_ACCEPTANCE":
            raise ValueError(
                "Tasks can only be removed before plan acceptance."
            )

        target = _find_target_task(tasks, decision_target)
        target_id = target["task_id"]

        dependents = [
            task["task_id"]
            for task in tasks
            if target_id in task.get("depends_on", [])
        ]

        if dependents:
            raise ValueError(
                "This task is a prerequisite for "
                + ", ".join(dependents)
                + ". Remove or revise dependent tasks first."
            )

        remaining_tasks = [
            task
            for task in tasks
            if task["task_id"] != target_id
        ]

        if not remaining_tasks:

            plan["decision_status"] = "CANCELLED"

            saved = update_workflow(
                workflow_id=workflow_id,
                plan=plan,
                context=context,
                status="CANCELLED",
            )

            return {
                "workflow_id": workflow_id,
                "status": "CANCELLED",
                "decision_status": "CANCELLED",
                "message": "No tasks remain. Workflow cancelled.",
                "saved_workflow": saved,
            }

        plan["tasks"] = remaining_tasks

        rebuilt_plan = _rebuild_plan(plan)
        rebuilt_plan["decision_status"] = "PENDING_ACCEPTANCE"
        rebuilt_plan["last_execution"] = None

        saved = update_workflow(
            workflow_id=workflow_id,
            plan=rebuilt_plan,
            context=context,
            status="AWAITING_PLAN_ACCEPTANCE",
        )

        return {
            "workflow_id": workflow_id,
            "status": "AWAITING_PLAN_ACCEPTANCE",
            "decision_status": "PENDING_ACCEPTANCE",
            "message": (
                "The selected task was removed. "
                "Please review and accept the revised plan."
            ),
            "saved_workflow": saved,
        }

    # --------------------------------------------------
    # PROTECTED ACTION APPROVAL
    # --------------------------------------------------

    if decision == "APPROVE_ACTION":
        raise ValueError(
            "Protected action approval is not implemented yet. "
            "Payment and booking approvals need a separate "
            "explicit approval flow."
        )

    raise ValueError(
        f"Unsupported workflow decision: {decision}"
    )


def retrieve_workflow(workflow_id: str):
    """Retrieve a previously saved workflow."""
    return get_workflow(workflow_id)
