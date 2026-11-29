
from typing import Any


AGENT_ROUTING = {
    "manual_bill_entry": "bill_agent",
    "bill_query": "bill_agent",
    "bill_status": "bill_agent",
    "bill_reminder": "bill_agent",
    "bill_payment": "bill_agent",
    "delete_bill": "bill_agent",
    "cancel_reminder": "reminder_agent",
    "create_task": "task_agent",
    "add_task": "task_agent",
    "create_reminder": "task_agent",
    "delete_task": "task_agent",
    "travel_planning": "travel_agent",
    "travel_booking": "travel_agent",
    "calendar_management": "calendar_agent",
    "grocery_management": "grocery_agent",
    "document_management": "document_agent",
    "general_question": "general_agent",
    "unknown": "general_agent",
}


APPROVAL_REQUIRED_INTENTS = {
    "bill_payment",
    "travel_booking",
}

PLAN_APPROVAL_INTENTS = {
    "create_task",
    "add_task",
    "create_reminder",
    "delete_bill",
    "cancel_reminder",
    "delete_task",
}


def normalize_task_entities(task: dict[str, Any]) -> dict[str, Any]:
    details = task.get("details", {})
    entities = task.get("entities", {})

    if not isinstance(details, dict):
        details = {}

    if not isinstance(entities, dict):
        entities = {}

    normalized = {**details, **entities}

    if (
        "reminder_interval" not in normalized
        and "remind_before_days" in normalized
    ):
        normalized["reminder_interval"] = normalized["remind_before_days"]

    if (
        "bill_type" not in normalized
        and "category" in normalized
    ):
        normalized["bill_type"] = normalized["category"]

    if "title" not in normalized and "task_title" in normalized:
        normalized["title"] = normalized["task_title"]
    elif "task_title" not in normalized and "title" in normalized:
        normalized["task_title"] = normalized["title"]

    return normalized


def normalize_dependency(
    dependency: Any,
    current_index: int,
    total_tasks: int,
) -> str:
    if isinstance(dependency, dict):
        if "task_id" not in dependency:
            raise ValueError(
                f"Dependency dictionary is missing task_id: {dependency}"
            )
        dependency = dependency["task_id"]

    if isinstance(dependency, bool):
        raise ValueError("Boolean dependency references are invalid.")

    if isinstance(dependency, int):
        if dependency < 0 or dependency >= total_tasks:
            raise ValueError(f"Invalid dependency index: {dependency}")

        if dependency == current_index:
            raise ValueError("A task cannot depend on itself.")

        return f"task_{dependency + 1}"

    if isinstance(dependency, str):
        dependency = dependency.strip()

        if not dependency.startswith("task_"):
            raise ValueError(f"Invalid dependency task ID: {dependency}")

        try:
            task_number = int(dependency.replace("task_", "", 1))
        except ValueError:
            raise ValueError(f"Invalid dependency task ID: {dependency}")

        if task_number < 1 or task_number > total_tasks:
            raise ValueError(f"Unknown dependency task ID: {dependency}")

        if task_number == current_index + 1:
            raise ValueError("A task cannot depend on itself.")

        return dependency

    raise ValueError(f"Invalid dependency reference: {dependency}")


def build_execution_plan(
    analysis: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(analysis, dict):
        raise ValueError("Analysis must be a dictionary.")

    tasks = analysis.get("tasks")

    if not isinstance(tasks, list):
        raise ValueError("Analysis must contain a tasks list.")

    if analysis.get("needs_clarification", False):
        return {
            "status": "NEEDS_CLARIFICATION",
            "summary": analysis.get("summary", ""),
            "clarification_question": analysis.get("clarification_question"),
            "tasks": [],
            "execution_groups": [],
        }

    normalized_tasks = []

    for index, task in enumerate(tasks):
        if not isinstance(task, dict):
            raise ValueError(f"Task {index} is invalid.")

        intent = task.get("intent", "unknown")

        if intent not in AGENT_ROUTING:
            intent = "unknown"

        normalized_tasks.append({
            "original_index": index,
            "intent": intent,
            "entities": normalize_task_entities(task),
            "original_task": task,
        })

    total_original_tasks = len(normalized_tasks)

    # Skip an external bill_status lookup only when a matching reminder already
    # has a usable, explicitly supplied due date. Never skip manual_bill_entry.
    skipped_original_indexes = set()

    for reminder in normalized_tasks:
        if reminder["intent"] != "bill_reminder":
            continue

        reminder_entities = reminder["entities"]

        for bill in normalized_tasks:
            if bill["intent"] != "bill_status":
                continue

            bill_entities = bill["entities"]

            reminder_bill_type = reminder_entities.get("bill_type")
            bill_bill_type = bill_entities.get("bill_type")

            same_bill = (
                reminder_bill_type
                and bill_bill_type
                and reminder_bill_type == bill_bill_type
            )

            if not same_bill:
                continue

            supplied_due_date = (
                reminder_entities.get("due_date")
                or bill_entities.get("due_date")
            )

            if (
                isinstance(supplied_due_date, str)
                and supplied_due_date.strip()
            ):
                reminder_entities["due_date"] = supplied_due_date.strip()
                skipped_original_indexes.add(bill["original_index"])

    skipped_original_task_ids = {
        f"task_{index + 1}"
        for index in skipped_original_indexes
    }

    # Build the final task list and preserve original task ID mapping.
    planned_tasks = []
    original_to_new_id = {}

    for item in normalized_tasks:
        original_index = item["original_index"]

        if original_index in skipped_original_indexes:
            continue

        new_task_id = f"task_{len(planned_tasks) + 1}"

        original_to_new_id[f"task_{original_index + 1}"] = new_task_id

        intent = item["intent"]
        original_task = item["original_task"]

        requires_approval = (
            intent in APPROVAL_REQUIRED_INTENTS
            or intent in PLAN_APPROVAL_INTENTS
            or original_task.get("requires_approval") is True
        )

        planned_tasks.append({
            "task_id": new_task_id,
            "intent": intent,
            "specialist_agent": AGENT_ROUTING[intent],
            "entities": item["entities"],
            "depends_on": [],
            "requires_approval": requires_approval,
            "status": "PENDING",
            "original_index": original_index,
        })

    # Remap dependencies after skipped tasks have been removed.
    for planned_task in planned_tasks:
        original_index = planned_task.pop("original_index")
        original_task = tasks[original_index]

        dependencies = original_task.get("depends_on", [])

        if dependencies is None:
            dependencies = []

        if not isinstance(dependencies, list):
            raise ValueError(
                f"Dependencies for task {original_index} must be a list."
            )

        for dependency in dependencies:
            original_dependency_id = normalize_dependency(
                dependency,
                original_index,
                total_original_tasks,
            )

            # A skipped bill lookup is no longer a prerequisite.
            if original_dependency_id in skipped_original_task_ids:
                continue

            new_dependency_id = original_to_new_id.get(
                original_dependency_id
            )

            if new_dependency_id is None:
                raise ValueError(
                    "Unknown dependency after plan normalization: "
                    f"{original_dependency_id}"
                )

            if new_dependency_id not in planned_task["depends_on"]:
                planned_task["depends_on"].append(new_dependency_id)

    # Ensure bill_reminder depends on manual_bill_entry (so the bill is persisted first)
    # and on bill_status when no due date is supplied.
    for reminder in planned_tasks:
        if reminder["intent"] != "bill_reminder":
            continue

        for bill in planned_tasks:
            if bill["task_id"] == reminder["task_id"]:
                continue

            if bill["intent"] == "manual_bill_entry":
                if bill["task_id"] not in reminder["depends_on"]:
                    reminder["depends_on"].append(bill["task_id"])
                continue

            if bill["intent"] == "bill_status" and not reminder["entities"].get("due_date"):
                same_bill = (
                    bill["entities"].get("bill_type")
                    and bill["entities"].get("bill_type")
                    == reminder["entities"].get("bill_type")
                )

                if same_bill and bill["task_id"] not in reminder["depends_on"]:
                    reminder["depends_on"].append(bill["task_id"])

    # When delete_bill accompanies cancel_reminder / delete_task for linked cleanup,
    # ensure destructive subtasks order cleanly after bill resolution/deletion.
    delete_bill_tasks = [t for t in planned_tasks if t["intent"] == "delete_bill"]
    if len(delete_bill_tasks) == 1:
        bill_del_id = delete_bill_tasks[0]["task_id"]
        for t in planned_tasks:
            if t["intent"] in {"cancel_reminder", "delete_task"} and t["entities"].get("linked_to_bill", True):
                if bill_del_id != t["task_id"] and bill_del_id not in t["depends_on"]:
                    t["depends_on"].append(bill_del_id)

    # Build execution groups and detect circular dependencies.
    total_tasks = len(planned_tasks)
    completed = set()
    execution_groups = []

    while len(completed) < total_tasks:
        ready_tasks = [
            task["task_id"]
            for task in planned_tasks
            if task["task_id"] not in completed
            and all(
                dependency in completed
                for dependency in task["depends_on"]
            )
        ]

        if not ready_tasks:
            raise ValueError(
                "Circular dependency detected in execution plan."
            )

        execution_groups.append(ready_tasks)
        completed.update(ready_tasks)

    return {
        "status": "PLAN_READY",
        "summary": analysis.get("summary", ""),
        "clarification_question": None,
        "tasks": planned_tasks,
        "execution_groups": execution_groups,
    }
