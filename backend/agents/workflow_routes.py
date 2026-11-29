
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from auth.dependencies import get_current_user
from integrations.base import IntegrationProviderError
from agents.intent_detector import detect_intent
from agents.workflow_service import (
    start_workflow,
    retrieve_workflow,
    answer_workflow,
    handle_workflow_decision,
    retry_workflow_task,
)
from agents.task_execution_store import (
    resolve_task_reconciliation,
    get_reconciliation_history,
)


router = APIRouter(
    prefix="/workflows",
    tags=["Workflows"]
)


def _assert_matching_user(supplied_user_id: str | None, auth_user_id: str) -> str:
    """Reject spoofed user_id values and return the authenticated user ID."""
    if supplied_user_id is not None and supplied_user_id.strip():
        if supplied_user_id.strip() != auth_user_id:
            raise HTTPException(
                status_code=403,
                detail="Cannot act on behalf of another user.",
            )
    return auth_user_id


def _get_owned_workflow(workflow_id: str, auth_user_id: str) -> dict[str, Any]:
    workflow = retrieve_workflow(workflow_id)
    if not workflow:
        raise HTTPException(
            status_code=404,
            detail="Workflow not found.",
        )
    if workflow.get("user_id") != auth_user_id:
        raise HTTPException(
            status_code=403,
            detail="Workflow does not belong to this user.",
        )
    return workflow


# --------------------------------------------------
# REQUEST MODELS
# --------------------------------------------------

class StartWorkflowRequest(BaseModel):
    user_id: str | None = None
    request_text: str = Field(min_length=1)
    conversation_history: list[dict[str, Any]] = Field(
        default_factory=list
    )


class WorkflowDecisionRequest(BaseModel):
    decision: str
    decision_target: str | None = None
    modifications: dict[str, Any] = Field(default_factory=dict)


class WorkflowAnswerRequest(BaseModel):
    task_id: str
    answer: str = Field(min_length=1)


class TaskReconciliationRequest(BaseModel):
    user_id: str | None = None
    outcome: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    verified_result: dict[str, Any] | None = None


class TaskRetryRequest(BaseModel):
    user_id: str | None = None
    reason: str = Field(min_length=1)


# --------------------------------------------------
# START WORKFLOW
# --------------------------------------------------

@router.post("/start")
async def create_workflow_endpoint(
    request: StartWorkflowRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Interpret a user request and prepare a workflow for the authenticated user.
    No task executes until the user accepts the plan.
    """
    auth_uid = _assert_matching_user(request.user_id, current_user["user_id"])

    try:
        analysis = await detect_intent(
            request.request_text,
            request.conversation_history
        )

        if analysis.get("decision") != "NEW_REQUEST":
            return {
                "status": "NEEDS_CLARIFICATION",
                "decision": analysis.get("decision"),
                "message": analysis.get("clarification_question")
                or "This message is not a new workflow request.",
                "analysis": analysis,
            }

        if analysis.get("needs_clarification"):
            return {
                "status": "NEEDS_CLARIFICATION",
                "message": analysis.get("clarification_question"),
                "analysis": analysis,
            }

        result = start_workflow(
            request_text=request.request_text,
            analysis=analysis,
            user_id=auth_uid,
        )

        return result

    except IntegrationProviderError as error:
        raise HTTPException(
            status_code=error.http_status,
            detail=error.message,
        ) from error

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error)
        ) from error

    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail="Unable to start workflow."
        ) from error


# --------------------------------------------------
# RETRIEVE WORKFLOW
# --------------------------------------------------

@router.get("/{workflow_id}")
def get_workflow_endpoint(
    workflow_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Retrieve a saved workflow owned by the authenticated user."""
    return _get_owned_workflow(workflow_id, current_user["user_id"])


# --------------------------------------------------
# HANDLE WORKFLOW DECISION
# --------------------------------------------------

@router.post("/{workflow_id}/decision")
def workflow_decision_endpoint(
    workflow_id: str,
    request: WorkflowDecisionRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Accept, reject, modify, remove tasks, or cancel
    a workflow owned by the authenticated user.

    Protected action approval remains separate.
    """
    _get_owned_workflow(workflow_id, current_user["user_id"])

    try:
        return handle_workflow_decision(
            workflow_id=workflow_id,
            decision=request.decision,
            decision_target=request.decision_target,
            modifications=request.modifications,
        )

    except ValueError as error:
        message = str(error)

        status_code = (
            404 if "not found" in message.lower()
            else 400
        )

        raise HTTPException(
            status_code=status_code,
            detail=message
        ) from error


# --------------------------------------------------
# ANSWER EXECUTION CLARIFICATION
# --------------------------------------------------

@router.post("/{workflow_id}/answer")
def answer_workflow_endpoint(
    workflow_id: str,
    request: WorkflowAnswerRequest,
    current_user: dict = Depends(get_current_user),
):
    """Answer a question raised during workflow execution."""
    _get_owned_workflow(workflow_id, current_user["user_id"])

    try:
        return answer_workflow(
            workflow_id=workflow_id,
            task_id=request.task_id,
            user_answer=request.answer,
        )

    except ValueError as error:
        message = str(error)

        status_code = (
            404 if "not found" in message.lower()
            else 400
        )

        raise HTTPException(
            status_code=status_code,
            detail=message
        ) from error


# --------------------------------------------------
# TASK RECONCILIATION
# --------------------------------------------------

@router.post("/{workflow_id}/tasks/{task_id}/reconciliation")
def reconcile_workflow_task_endpoint(
    workflow_id: str,
    task_id: str,
    request: TaskReconciliationRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Resolve an interrupted task after human verification.
    Ownership is enforced strictly from the verified authentication context.
    """
    auth_uid = _assert_matching_user(request.user_id, current_user["user_id"])

    try:
        workflow = _get_owned_workflow(workflow_id, auth_uid)

        plan = workflow.get("plan") or {}
        tasks = plan.get("tasks") or []

        if not isinstance(tasks, list):
            raise HTTPException(
                status_code=500,
                detail="Saved workflow task structure is invalid.",
            )

        matching_task = next(
            (
                task
                for task in tasks
                if isinstance(task, dict)
                and task.get("task_id") == task_id
            ),
            None,
        )

        if matching_task is None:
            raise HTTPException(
                status_code=404,
                detail="Task not found in this workflow.",
            )

        result = resolve_task_reconciliation(
            workflow_id=workflow_id,
            task_id=task_id,
            outcome=request.outcome.strip().upper(),
            actor_id=auth_uid,
            reason=request.reason,
            verified_result=request.verified_result,
        )

        return {
            "workflow_id": workflow_id,
            "task_id": task_id,
            "reconciliation": result,
        }

    except HTTPException:
        raise

    except ValueError as error:
        message = str(error)

        raise HTTPException(
            status_code=400,
            detail=message,
        ) from error

    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail="Unable to reconcile workflow task.",
        ) from error


# --------------------------------------------------
# TASK RECONCILIATION HISTORY
# --------------------------------------------------

@router.get(
    "/{workflow_id}/tasks/{task_id}/reconciliation"
)
def get_task_reconciliation_history_endpoint(
    workflow_id: str,
    task_id: str,
    user_id: str | None = Query(default=None),
    current_user: dict = Depends(get_current_user),
):
    """Retrieve the reconciliation audit history of a task owned by the user."""
    auth_uid = _assert_matching_user(user_id, current_user["user_id"])
    workflow = _get_owned_workflow(workflow_id, auth_uid)

    plan = workflow.get("plan") or {}
    tasks = plan.get("tasks") or []

    matching_task = next(
        (
            task
            for task in tasks
            if isinstance(task, dict)
            and task.get("task_id") == task_id
        ),
        None,
    )

    if matching_task is None:
        raise HTTPException(
            status_code=404,
            detail="Task not found in this workflow.",
        )

    return {
        "workflow_id": workflow_id,
        "task_id": task_id,
        "history": get_reconciliation_history(
            workflow_id,
            task_id,
        ),
    }


# --------------------------------------------------
# EXPLICIT AUTHORIZED TASK RETRY
# --------------------------------------------------

@router.post("/{workflow_id}/tasks/{task_id}/retry")
def retry_workflow_task_endpoint(
    workflow_id: str,
    task_id: str,
    request: TaskRetryRequest,
    current_user: dict = Depends(get_current_user),
):
    """Explicitly authorize and retry a single failed task owned by the user."""
    auth_uid = _assert_matching_user(request.user_id, current_user["user_id"])
    _get_owned_workflow(workflow_id, auth_uid)

    try:
        return retry_workflow_task(
            workflow_id=workflow_id,
            task_id=task_id,
            user_id=auth_uid,
            reason=request.reason,
        )
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
