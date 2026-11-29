
from typing import Any

from agents.bill_agent import handle_bill_task
from agents.bill_store import (
    find_bills_for_deletion,
    get_connection as get_db_connection,
    soft_delete_bill,
)
from agents.reminder_scheduler import (
    cancel_reminder_record,
    find_matching_reminders_for_cancel,
    handle_reminder_task,
)
from agents.task_agent import handle_task_agent_task
from agents.task_store import (
    delete_user_task_record,
    find_matching_tasks_for_deletion,
)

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
    "delete_bill",
}

REMINDER_INTENTS = {
    "cancel_reminder",
}

TASK_INTENTS = {
    "create_task",
    "add_task",
    "create_reminder",
    "delete_task",
}

DESTRUCTIVE_INTENTS = {
    "delete_bill",
    "cancel_reminder",
    "delete_task",
}


def is_task_successfully_completed(
    task: dict[str, Any],
    result: dict[str, Any],
) -> bool:
    """
    Determine whether the specialist operation is complete.

    A manual bill entry is complete only when a bill_id is returned
    after SQLite persistence.

    A task entry is complete only when a task_record_id is returned
    after SQLite persistence.

    A bill reminder or task reminder is complete when it has been
    successfully saved to the local reminder queue.
    Notification delivery remains a separate process.
    """

    status = result.get("status")

    if task.get("intent") == "manual_bill_entry":
        return status == "COMPLETED" and bool(result.get("bill_id"))

    if task.get("intent") in {"create_task", "add_task"}:
        return status == "COMPLETED" and bool(
            result.get("task_record_id") or result.get("user_task_id")
        )

    if status == "COMPLETED":
        return True

    if (
        task.get("intent") in {"bill_reminder", "create_reminder"}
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

    if result.get("deleted_bill_id"):
        context["last_deleted_bill_id"] = result["deleted_bill_id"]

    if result.get("due_date"):
        context["due_date"] = result["due_date"]
        if result.get("deleted_bill_id"):
            context["last_deleted_bill_due_date"] = result["due_date"]

    if result.get("bill_id"):
        context["bill_id"] = result["bill_id"]

    if result.get("provider"):
        context["provider"] = result["provider"]


def _execute_destructive_workflow_atomically(
    *,
    plan: dict[str, Any],
    task_lookup: dict[str, dict[str, Any]],
    execution_groups: list[list[str]],
    context: dict[str, Any],
    workflow_id: str | None,
) -> dict[str, Any]:
    """
    Execute multi-agent delete/cancel/remove steps inside a single SQLite
    transaction so partial execution never leaves related records inconsistent.
    """
    user_id = str(context.get("user_id") or "").strip()
    if not user_id:
        raise ValueError("Authenticated user identity is required.")

    journal_enabled = workflow_id is not None
    ordered_tasks = [task_lookup[tid] for group in execution_groups for tid in group]

    results_by_tid: dict[str, dict[str, Any]] = {}
    claims_to_complete: list[str] = []

    if journal_enabled:
        for t in ordered_tasks:
            tid = t["task_id"]
            claim = claim_task_execution(
                workflow_id=workflow_id,
                task_id=tid,
                input_data=_journal_task_input(t),
                allow_failed_retry=False,
            )
            if not claim["claimed"]:
                block_res = _get_journal_block_result(tid, claim)
                if claim.get("reason") == "ALREADY_COMPLETED":
                    t["status"] = "COMPLETED"
                    results_by_tid[tid] = block_res
                    _update_completed_context(tid, block_res, context)
                else:
                    status = block_res.get("status", "FAILED")
                    t["status"] = status
                    return {
                        "status": status,
                        "summary": plan.get("summary", ""),
                        "completed_tasks": [k for k in results_by_tid],
                        "results": [block_res],
                    }
            else:
                claims_to_complete.append(tid)

    pending_tasks = [t for t in ordered_tasks if t["task_id"] not in results_by_tid]
    if pending_tasks:
        conn = get_db_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for t in pending_tasks:
                tid = t["task_id"]
                intent = t["intent"]
                entities = dict(t.get("entities") or t.get("details") or {})

                if intent == "delete_bill":
                    bid = entities.get("bill_id")
                    if not bid:
                        matches = find_bills_for_deletion(
                            user_id=user_id,
                            category=entities.get("category") or entities.get("bill_type"),
                            provider=entities.get("provider"),
                            due_date=entities.get("due_date"),
                            amount=entities.get("amount"),
                            is_old=bool(entities.get("is_old")),
                        )
                        if len(matches) != 1:
                            raise ValueError(
                                "Bill selection is missing or ambiguous; cannot delete safely."
                            )
                        bid = matches[0]["bill_id"]
                    deleted = soft_delete_bill(user_id=user_id, bill_id=bid, conn=conn)
                    res = {
                        "status": "COMPLETED",
                        "task_id": tid,
                        "bill_id": deleted["bill_id"],
                        "deleted_bill_id": deleted["bill_id"],
                        "category": deleted.get("category"),
                        "provider": deleted.get("provider"),
                        "amount": deleted.get("amount"),
                        "currency": deleted.get("currency"),
                        "due_date": deleted.get("due_date"),
                        "bill_status": deleted.get("status", "DELETED"),
                        "already_deleted": deleted.get("already_deleted", False),
                        "message": f"Deleted bill {deleted['bill_id']} ({deleted.get('category')}, due {deleted.get('due_date')}).",
                    }
                    results_by_tid[tid] = res
                    _update_completed_context(tid, res, context)

                elif intent == "cancel_reminder":
                    if entities.get("record_found") is False:
                        results_by_tid[tid] = {
                            "status": "COMPLETED",
                            "task_id": tid,
                            "skipped_not_found": True,
                            "reminder_id": None,
                            "message": entities.get("not_found_reason") or "No matching active reminder was found; nothing to cancel.",
                        }
                        continue

                    rid = entities.get("reminder_id")
                    if not rid:
                        linked_bid = entities.get("bill_id") or context.get("last_deleted_bill_id")
                        matches = find_matching_reminders_for_cancel(
                            user_id=user_id,
                            bill_id=linked_bid,
                            bill_due_date=entities.get("due_date") or context.get("last_deleted_bill_due_date"),
                            category=entities.get("category") or entities.get("bill_type"),
                            provider=entities.get("provider"),
                            title_query=entities.get("title_query") or entities.get("title"),
                        )
                        if not matches:
                            results_by_tid[tid] = {
                                "status": "COMPLETED",
                                "task_id": tid,
                                "skipped_not_found": True,
                                "reminder_id": None,
                                "message": "No linked active reminder was found; nothing to cancel.",
                            }
                            continue
                        if len(matches) > 1 and not linked_bid:
                            raise ValueError("Reminder selection is ambiguous.")
                        rid = matches[0]["reminder_id"]

                    cancelled = cancel_reminder_record(user_id=user_id, reminder_id=rid, conn=conn)
                    results_by_tid[tid] = {
                        "status": "COMPLETED",
                        "task_id": tid,
                        "reminder_id": cancelled["reminder_id"],
                        "bill_id": cancelled.get("bill_id"),
                        "provider": cancelled.get("provider"),
                        "due_date": cancelled.get("due_date"),
                        "reminder_status": cancelled.get("status", "CANCELLED"),
                        "already_cancelled": cancelled.get("already_cancelled", False),
                        "message": f"Cancelled reminder {cancelled['reminder_id']} ({cancelled.get('provider')}).",
                    }

                elif intent == "delete_task":
                    if entities.get("record_found") is False:
                        results_by_tid[tid] = {
                            "status": "COMPLETED",
                            "task_id": tid,
                            "skipped_not_found": True,
                            "deleted_task_id": None,
                            "message": entities.get("not_found_reason") or "No related payment task was found; nothing to remove.",
                        }
                        continue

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
                            title_query=entities.get("title_query") or entities.get("title"),
                        )
                        if not matches:
                            results_by_tid[tid] = {
                                "status": "COMPLETED",
                                "task_id": tid,
                                "skipped_not_found": True,
                                "deleted_task_id": None,
                                "message": "No related payment task was found; nothing to remove.",
                            }
                            continue
                        if len(matches) > 1 and linked_bill is None:
                            raise ValueError("Task selection is ambiguous.")
                        target_tid = matches[0]["task_id"]

                    deleted = delete_user_task_record(user_id=user_id, task_id=target_tid, conn=conn)
                    results_by_tid[tid] = {
                        "status": "COMPLETED",
                        "task_id": tid,
                        "task_record_id": deleted["task_id"],
                        "deleted_task_id": deleted["task_id"],
                        "title": deleted.get("title"),
                        "due_date": deleted.get("due_date"),
                        "task_status": deleted.get("status", "DELETED"),
                        "already_deleted": deleted.get("already_deleted", False),
                        "message": f'Removed task "{deleted.get("title")}" ({deleted["task_id"]}).',
                    }

            conn.commit()
        except Exception as exc:
            conn.rollback()
            err_msg = str(exc)
            failed_results = []
            for t in pending_tasks:
                tid = t["task_id"]
                t["status"] = "FAILED"
                if journal_enabled and tid in claims_to_complete:
                    fail_task_execution(
                        workflow_id=workflow_id,
                        task_id=tid,
                        error=err_msg,
                    )
                failed_results.append({
                    "status": "FAILED",
                    "task_id": tid,
                    "rolled_back": True,
                    "message": f"Atomic transaction rolled back: {err_msg}",
                })
            return {
                "status": "FAILED",
                "summary": plan.get("summary", ""),
                "completed_tasks": [],
                "results": failed_results,
            }
        finally:
            conn.close()

    completed_tasks = []
    final_results = []
    for t in ordered_tasks:
        tid = t["task_id"]
        res = results_by_tid[tid]
        t["status"] = "COMPLETED"
        completed_tasks.append(tid)
        if journal_enabled and tid in claims_to_complete:
            complete_task_execution(
                workflow_id=workflow_id,
                task_id=tid,
                result=res,
            )
        final_results.append(res)

    return {
        "status": "COMPLETED",
        "summary": plan.get("summary", ""),
        "completed_tasks": completed_tasks,
        "results": final_results,
    }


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

    # When multiple destructive actions run together cleanly, execute them inside
    # one SQLite transaction so partial failure leaves zero inconsistent changes.
    if (
        len(tasks) > 1
        and all(t.get("intent") in DESTRUCTIVE_INTENTS for t in tasks)
        and not retry_task_ids
        and not preclaimed_retry_task_ids
    ):
        return _execute_destructive_workflow_atomically(
            plan=plan,
            task_lookup=task_lookup,
            execution_groups=execution_groups,
            context=context,
            workflow_id=workflow_id,
        )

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

                elif task["intent"] in REMINDER_INTENTS:

                    result = handle_reminder_task(
                        task=task,
                        context=context,
                    )

                elif task["intent"] in TASK_INTENTS:

                    result = handle_task_agent_task(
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
