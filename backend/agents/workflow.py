
from typing import Any

from agents.bill_agent import handle_bill_task

from agents.task_execution_store import (
    claim_task_execution,
    complete_task_execution,
    fail_task_execution,
    get_task_execution,
    get_task_retry_history,
)


BILL_INTENTS = {
    "manual_bill_entry",
    "bill_query",
    "bill_status",
    "bill_reminder",
    "bill_payment",
}


def is_task_successfully_completed(
    task: dict[str, Any],
    result: dict[str, Any],
) -> bool:
    """
    Determine whether the specialist operation is complete.

    A manual bill entry is complete only when a bill_id is returned
    after SQLite persistence.

    A bill reminder is complete when it has been
    successfully saved to the local reminder queue.
    Notification delivery remains a separate process.
    """

    status = result.get("status")

    if task.get("intent") == "manual_bill_entry":
        return status == "COMPLETED" and bool(result.get("bill_id"))

    if status == "COMPLETED":
        return True

    if (
        task.get("intent") == "bill_reminder"
        and status == "QUEUED"
        and result.get("reminder_id")
    ):
        return True

    return False


def _update_completed_context(
    task_id: str,
    result: dict[str, Any],
    context: dict[str, Any],
):
    """Add a completed task result to the execution context."""

    context[task_id] = result

    if result.get("due_date"):
        context["due_date"] = result["due_date"]

    if result.get("bill_id"):
        context["bill_id"] = result["bill_id"]

    if result.get("provider"):
        context["provider"] = result["provider"]


def _journal_task_input(
    task: dict[str, Any],
) -> dict[str, Any]:
    """
    Build a stable journal identity for an accepted task.

    The accepted task identity remains stable when a user
    supplies a clarification answer during execution.
    """

    return {
        "task_id": task["task_id"],
        "intent": task["intent"],
    }


def _get_journal_block_result(
    task_id: str,
    claim: dict[str, Any],
) -> dict[str, Any]:
    """Convert a journal claim refusal into an execution result."""

    reason = claim.get("reason")
    execution = claim.get("execution") or {}

    if reason == "ALREADY_COMPLETED":
        result = execution.get("result") or {
            "status": "COMPLETED",
            "message": "Previously completed task result recovered.",
        }

        result.setdefault("task_id", task_id)
        return result

    if reason == "ALREADY_RUNNING":
        return {
            "status": "IN_PROGRESS",
            "task_id": task_id,
            "message": (
                "This task is already claimed by another execution. "
                "It will not be started again."
            ),
        }

    if reason == "RECONCILIATION_REQUIRED":
        return {
            "status": "NEEDS_RECONCILIATION",
            "task_id": task_id,
            "message": (
                "A previous execution was interrupted. "
                "Verify whether its side effects occurred "
                "before attempting another execution."
            ),
        }

    if reason == "EXPLICIT_RETRY_REQUIRED":
        return {
            "status": "FAILED",
            "task_id": task_id,
            "message": (
                "A previous attempt failed. "
                "An explicit retry decision is required."
            ),
            "last_error": execution.get("last_error"),
        }

    return {
        "status": "FAILED",
        "task_id": task_id,
        "message": (
            "The task execution journal refused this execution."
        ),
        "journal_reason": reason,
    }


def _validate_preclaimed_retry(
    workflow_id: str,
    task_id: str,
) -> None:
    """
    Verify that a retry was already atomically authorized and claimed.

    The task must be RUNNING, and its latest retry audit entry
    must match the current journal attempt number.
    """

    execution = get_task_execution(
        workflow_id,
        task_id,
    )

    if not execution:
        raise ValueError(
            "Preclaimed retry has no execution journal record."
        )

    if execution.get("status") != "RUNNING":
        raise ValueError(
            "Preclaimed retry is not in RUNNING status."
        )

    retry_history = get_task_retry_history(
        workflow_id,
        task_id,
    )

    if not retry_history:
        raise ValueError(
            "Preclaimed retry has no authorization audit record."
        )

    latest_retry = retry_history[-1]

    if (
        latest_retry.get("attempt_number")
        != execution.get("attempt_count")
    ):
        raise ValueError(
            "Retry authorization does not match the current "
            "execution attempt."
        )


def run_execution_plan(
    plan: dict[str, Any],
    initial_context: dict[str, Any] | None = None,
    workflow_id: str | None = None,
    retry_task_ids: set[str] | None = None,
    preclaimed_retry_task_ids: set[str] | None = None,
) -> dict[str, Any]:
    """
    Execute an approved plan.

    When workflow_id is supplied, every task is protected
    by the persistent task execution journal.

    Completed tasks reuse their saved results.

    Running tasks cannot be claimed a second time.

    Interrupted tasks require reconciliation.

    Failed tasks require an explicit retry decision.

    Preclaimed retry tasks have already been authorized and
    claimed atomically. Their journal state and retry audit
    are verified before specialist execution.
    """

    if not isinstance(plan, dict):
        raise ValueError("Invalid execution plan.")

    if plan.get("status") != "PLAN_READY":
        raise ValueError("Only a PLAN_READY plan can be executed.")

    tasks = plan.get("tasks", [])

    if not isinstance(tasks, list) or not tasks:
        raise ValueError("The execution plan contains no tasks.")

    context = dict(initial_context or {})

    if not isinstance(context, dict):
        raise ValueError("Execution context must be a dictionary.")

    if workflow_id is not None:
        context.setdefault("workflow_id", workflow_id)

    retry_task_ids = set(retry_task_ids or set())
    preclaimed_retry_task_ids = set(
        preclaimed_retry_task_ids or set()
    )

    if preclaimed_retry_task_ids and workflow_id is None:
        raise ValueError(
            "Preclaimed retries require a workflow ID."
        )

    overlapping_retry_ids = (
        retry_task_ids & preclaimed_retry_task_ids
    )

    if overlapping_retry_ids:
        raise ValueError(
            "A task cannot use both legacy and preclaimed retry modes."
        )

    task_lookup = {}

    for task in tasks:
        if not isinstance(task, dict):
            raise ValueError("Invalid task in execution plan.")

        task_id = task.get("task_id")
        intent = task.get("intent")

        if not task_id or not intent:
            raise ValueError("Every task needs a task_id and intent.")

        if task_id in task_lookup:
            raise ValueError(f"Duplicate task ID: {task_id}")

        task_lookup[task_id] = task
        task["status"] = "PENDING"

    unknown_retry_ids = (
        retry_task_ids | preclaimed_retry_task_ids
    ) - set(task_lookup)

    if unknown_retry_ids:
        raise ValueError(
            "Retry references unknown task IDs: "
            + ", ".join(sorted(unknown_retry_ids))
        )

    execution_groups = plan.get("execution_groups")

    if not execution_groups:
        execution_groups = [
            [task["task_id"]]
            for task in tasks
        ]

    results = []
    completed_tasks = []
    task_statuses = {}

    for group in execution_groups:

        for task_id in group:

            task = task_lookup.get(task_id)

            if task is None:
                raise ValueError(
                    f"Execution plan references unknown task: {task_id}"
                )

            dependencies = task.get("depends_on", [])

            unmet_dependencies = [
                dependency
                for dependency in dependencies
                if task_statuses.get(dependency) != "COMPLETED"
            ]

            # ------------------------------------------
            # DEPENDENCY PROTECTION
            # ------------------------------------------

            if unmet_dependencies:

                result = {
                    "status": "BLOCKED",
                    "task_id": task_id,
                    "message": "Task dependencies are not completed.",
                    "blocked_by": unmet_dependencies,
                }

                task["status"] = "BLOCKED"
                task_statuses[task_id] = "BLOCKED"

                results.append(result)
                continue

            # ------------------------------------------
            # PERSISTENT EXECUTION JOURNAL
            # ------------------------------------------

            journal_enabled = workflow_id is not None
            is_preclaimed_retry = (
                task_id in preclaimed_retry_task_ids
            )

            if is_preclaimed_retry:

                # The retry authorization function already claimed
                # this attempt. Verify it, but do not claim again.
                _validate_preclaimed_retry(
                    workflow_id=workflow_id,
                    task_id=task_id,
                )

            elif journal_enabled:

                claim = claim_task_execution(
                    workflow_id=workflow_id,
                    task_id=task_id,
                    input_data=_journal_task_input(task),
                    allow_failed_retry=(
                        task_id in retry_task_ids
                    ),
                )

                if not claim["claimed"]:

                    result = _get_journal_block_result(
                        task_id,
                        claim,
                    )

                    reason = claim.get("reason")

                    already_completed = (
                        reason == "ALREADY_COMPLETED"
                    )

                    if already_completed:

                        task["status"] = "COMPLETED"
                        task_statuses[task_id] = "COMPLETED"

                        if task_id not in completed_tasks:
                            completed_tasks.append(task_id)

                        _update_completed_context(
                            task_id,
                            result,
                            context,
                        )

                    else:

                        status = result.get("status", "FAILED")

                        task["status"] = status
                        task_statuses[task_id] = status

                    results.append(result)
                    continue

            # ------------------------------------------
            # SPECIALIST EXECUTION
            # ------------------------------------------

            task["status"] = "RUNNING"

            try:

                if task["intent"] in BILL_INTENTS:

                    result = handle_bill_task(
                        task=task,
                        context=context,
                    )

                else:

                    result = {
                        "status": "NEEDS_INTEGRATION",
                        "task_id": task_id,
                        "message": (
                            "No specialist integration is connected "
                            f"for task type: {task['intent']}."
                        ),
                    }

                if not isinstance(result, dict):
                    raise ValueError(
                        "Specialist returned an invalid result."
                    )

                result.setdefault("task_id", task_id)

            except Exception as exc:

                result = {
                    "status": "FAILED",
                    "task_id": task_id,
                    "message": str(exc),
                }

            # ------------------------------------------
            # PERSIST TASK RESULT
            # ------------------------------------------

            successfully_completed = (
                is_task_successfully_completed(task, result)
            )

            if journal_enabled:

                if successfully_completed:

                    # If this write fails, do not mark the task
                    # failed. The side effect may already exist.
                    # Leave the journal RUNNING for reconciliation.
                    complete_task_execution(
                        workflow_id=workflow_id,
                        task_id=task_id,
                        result=result,
                    )

                else:

                    fail_task_execution(
                        workflow_id=workflow_id,
                        task_id=task_id,
                        error=result.get(
                            "message",
                            "Task did not complete successfully.",
                        ),
                    )

            # ------------------------------------------
            # UPDATE EXECUTION STATE
            # ------------------------------------------

            if successfully_completed:

                task["status"] = "COMPLETED"

                if task_id not in completed_tasks:
                    completed_tasks.append(task_id)

                _update_completed_context(
                    task_id,
                    result,
                    context,
                )

            else:

                task["status"] = result.get(
                    "status",
                    "FAILED",
                )

            task_statuses[task_id] = task["status"]

            results.append(result)

    # ----------------------------------------------
    # OVERALL WORKFLOW STATUS
    # ----------------------------------------------

    statuses = [
        task_lookup[result.get("task_id")].get("status")
        if result.get("task_id") in task_lookup
        else result.get("status")
        for result in results
    ]

    if statuses and all(
        status == "COMPLETED"
        for status in statuses
    ):
        overall_status = "COMPLETED"

    elif "NEEDS_RECONCILIATION" in statuses:
        overall_status = "NEEDS_RECONCILIATION"

    elif "FAILED" in statuses:
        overall_status = "FAILED"

    elif "NEEDS_USER_INPUT" in statuses:
        overall_status = "NEEDS_USER_INPUT"

    elif "NEEDS_APPROVAL" in statuses:
        overall_status = "NEEDS_APPROVAL"

    elif "BLOCKED" in statuses:
        overall_status = "BLOCKED"

    elif "NEEDS_INTEGRATION" in statuses:
        overall_status = "NEEDS_INTEGRATION"

    elif "IN_PROGRESS" in statuses or "RUNNING" in statuses:
        overall_status = "IN_PROGRESS"

    else:
        overall_status = "IN_PROGRESS"

    return {
        "status": overall_status,
        "summary": plan.get("summary", ""),
        "completed_tasks": completed_tasks,
        "results": results,
    }


def resume_workflow(
    plan: dict[str, Any],
    task_id: str,
    user_answer: str,
    initial_context: dict[str, Any] | None = None,
    workflow_id: str | None = None,
) -> dict[str, Any]:
    """
    Resume a workflow after the user answers a clarification.

    The answered task is explicitly allowed to retry.
    Other failed tasks are not automatically retried.
    """

    if not isinstance(plan, dict):
        raise ValueError("Invalid workflow plan.")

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

    if target_task is None:
        raise ValueError("Task not found.")

    if target_task.get("intent") != "bill_status":
        raise ValueError(
            "This task does not support this clarification answer."
        )

    target_task.setdefault("entities", {})
    target_task["entities"]["provider"] = user_answer.strip()

    return run_execution_plan(
        plan=plan,
        initial_context=initial_context,
        workflow_id=workflow_id,
        retry_task_ids={task_id} if workflow_id else set(),
    )
