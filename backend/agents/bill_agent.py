
import re
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from agents.bill_provider import get_bill_provider
from agents.bill_store import (
    find_bills_for_deletion,
    find_matching_user_bills,
    query_user_bills,
    save_manual_bill,
    soft_delete_bill,
)
from agents.reminder_scheduler import schedule_bill_reminder

TIMEZONE = ZoneInfo("Asia/Kolkata")


def _format_bill_amount(amount: Any, currency: str | None) -> str:
    if amount is None:
        return "Amount not specified"
    curr = (currency or "INR").strip().upper()
    symbol = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}.get(curr, f"{curr} ")
    val = float(amount)
    formatted = f"{int(val):,}" if val.is_integer() else f"{val:,.2f}"
    return f"{symbol}{formatted}"


def _format_bill_line(bill: dict[str, Any], *, ref_date: str | None = None) -> str:
    category = str(bill.get("category") or "utility").replace("_", " ").capitalize()
    provider = str(bill.get("provider") or category.upper())
    amt = _format_bill_amount(bill.get("amount"), bill.get("currency"))
    due_str = str(bill.get("due_date") or "")[:10]
    try:
        pretty_due = date.fromisoformat(due_str).strftime("%B %d, %Y")
    except ValueError:
        pretty_due = due_str

    status_tag = ""
    if ref_date and due_str:
        if due_str < ref_date:
            status_tag = " [OVERDUE]"
        elif due_str == ref_date:
            status_tag = " [DUE TODAY]"

    return (
        f"{category} ({provider}) — {amt}, due {pretty_due} ({due_str})"
        f"{status_tag} [Bill ID: {bill['bill_id']}]"
    )


def format_bill_query_response(
    query_result: dict[str, Any],
    query_type: str = "upcoming",
) -> str:
    """Format a local saved-bill query result strictly from persisted user bills."""
    cat = query_result.get("category")
    cat_label = str(cat).replace("_", " ") if cat and cat != "utility" else None

    if not query_result.get("has_any_bills"):
        if cat_label:
            return (
                f"No {cat_label} bills have been recorded for your account yet. "
                f"You can add your {cat_label} bill by sharing its amount and due date."
            )
        return (
            "No bills have been recorded for your account yet. "
            "You can add one by telling me the bill category, amount, and due date."
        )

    unpaid_count = int(query_result.get("unpaid_count") or 0)
    if unpaid_count == 0:
        if cat_label:
            return f"All of your recorded {cat_label} bills are paid. You have no pending {cat_label} bills."
        return "All of your recorded bills are paid. You have no pending, upcoming, or overdue bills."

    ref_date = query_result.get("reference_date")
    overdue = query_result.get("overdue") or []
    due_today = query_result.get("due_today") or []
    upcoming = query_result.get("upcoming") or []
    next_bill = query_result.get("next_bill")
    totals = query_result.get("totals_by_currency") or {}
    missing_amt_count = int(query_result.get("missing_amount_count") or 0)

    if query_type == "due_date":
        if upcoming:
            first = upcoming[0]
            lines = [f"Your saved bill is due next on: {_format_bill_line(first, ref_date=ref_date)}"]
            if len(upcoming) > 1:
                lines.append("")
                for i, bill in enumerate(upcoming[1:], start=2):
                    lines.append(f"{i}. {_format_bill_line(bill, ref_date=ref_date)}")
            if overdue:
                lines.append("")
                lines.append(f"Overdue ({len(overdue)}):")
                for bill in overdue:
                    lines.append(f"- {_format_bill_line(bill, ref_date=ref_date)}")
            return "\n".join(lines)
        return (
            f"Your saved bill is overdue (originally due {overdue[0].get('due_date')}): "
            f"{_format_bill_line(overdue[0], ref_date=ref_date)}"
        )

    if query_type == "overdue":
        if not overdue:
            return "You have no overdue bills."
        lines = [f"You have {len(overdue)} overdue bill(s):", ""]
        for i, bill in enumerate(overdue, start=1):
            lines.append(f"{i}. {_format_bill_line(bill, ref_date=ref_date)}")
        return "\n".join(lines)

    if query_type == "due_today":
        if not due_today:
            msg = "You have no bills due today."
            if upcoming:
                msg += f"\n\nNext upcoming bill: {_format_bill_line(upcoming[0], ref_date=ref_date)}"
            elif overdue:
                msg += f"\n\nYou also have {len(overdue)} overdue bill(s): {_format_bill_line(overdue[0], ref_date=ref_date)}"
            return msg
        lines = [f"You have {len(due_today)} bill(s) due today:", ""]
        for i, bill in enumerate(due_today, start=1):
            lines.append(f"{i}. {_format_bill_line(bill, ref_date=ref_date)}")
        return "\n".join(lines)

    if query_type == "total_pending":
        if totals:
            parts = [_format_bill_amount(val, curr) for curr, val in sorted(totals.items())]
            total_text = ", ".join(parts)
        else:
            total_text = "Not specified (amounts missing)"

        lines = [
            f"Your total unpaid pending bill amount across {unpaid_count} bill(s) is {total_text}.",
            "",
        ]
        for i, bill in enumerate(query_result.get("bills") or [], start=1):
            lines.append(f"{i}. {_format_bill_line(bill, ref_date=ref_date)}")
        if missing_amt_count:
            lines.append(f"\nNote: {missing_amt_count} unpaid bill(s) were saved without an amount.")
        return "\n".join(lines)

    if query_type == "next_due":
        if upcoming:
            first_bill = upcoming[0]
            lines = [
                f"Your bill due first is: {_format_bill_line(first_bill, ref_date=ref_date)}",
            ]
            if len(upcoming) > 1:
                lines.append("")
                lines.append("Other upcoming bills (sorted by due date):")
                for i, bill in enumerate(upcoming[1:], start=2):
                    lines.append(f"{i}. {_format_bill_line(bill, ref_date=ref_date)}")
            if overdue:
                lines.append("")
                lines.append(f"Note: You also have {len(overdue)} overdue bill(s):")
                for bill in overdue:
                    lines.append(f"- {_format_bill_line(bill, ref_date=ref_date)}")
            return "\n".join(lines)

        lines = [
            f"You have no future upcoming bills, but you have {len(overdue)} overdue bill(s). "
            f"The earliest overdue bill is: {_format_bill_line(next_bill, ref_date=ref_date)}"
        ]
        return "\n".join(lines)

    # Default: "upcoming" (show upcoming bills sorted ascending, noting overdue if any)
    if not upcoming:
        lines = [
            f"You have no upcoming bills due on or after today, and {len(overdue)} overdue bill(s):",
            "",
        ]
        for i, bill in enumerate(overdue, start=1):
            lines.append(f"{i}. {_format_bill_line(bill, ref_date=ref_date)}")
        return "\n".join(lines)

    lines = [f"Here are your upcoming bills ({len(upcoming)}), sorted by due date:", ""]
    for i, bill in enumerate(upcoming, start=1):
        lines.append(f"{i}. {_format_bill_line(bill, ref_date=ref_date)}")
    if overdue:
        lines.append("")
        lines.append(f"Overdue bills ({len(overdue)}):")
        for bill in overdue:
            lines.append(f"- {_format_bill_line(bill, ref_date=ref_date)}")
    return "\n".join(lines)


def _describe_bill_payment_status(bill: dict[str, Any], ref_date: str | None) -> str:
    raw_status = str(bill.get("status") or "SAVED").strip().upper()
    due_str = str(bill.get("due_date") or "")[:10]
    if ref_date and due_str:
        if due_str < ref_date:
            return f"unpaid / {raw_status} (overdue)"
        if due_str == ref_date:
            return f"unpaid / {raw_status} (due today)"
    return f"unpaid / {raw_status}"


def build_ambiguous_bill_lookup_reply(
    user_id: str,
    category: str | None,
    *,
    is_upcoming_uncertainty: bool = True,
) -> str:
    """
    Perform a strictly read-only SQLite lookup for ambiguous bill remarks and format
    an accurate, user-isolated response without creating bills, reminders, or workflows.
    """
    cat_arg = (
        category.strip().lower()
        if isinstance(category, str) and category.strip() and category.strip().lower() != "utility"
        else None
    )
    query_res = query_user_bills(
        user_id=user_id,
        query_type="due_date",
        category=cat_arg,
        include_paid=False,
    )

    cat_label = cat_arg.replace("_", " ") if cat_arg else ""
    bill_noun = f"{cat_label} bill" if cat_label else "bill"
    open_bills = query_res.get("bills") or []
    ref_date = query_res.get("reference_date")

    if len(open_bills) == 1:
        bill = open_bills[0]
        due_str = str(bill.get("due_date") or "")[:10]
        try:
            pretty_due = date.fromisoformat(due_str).strftime("%B %d, %Y")
        except ValueError:
            pretty_due = due_str

        status_desc = _describe_bill_payment_status(bill, ref_date)
        if bill.get("amount") is not None:
            amt_text = _format_bill_amount(bill.get("amount"), bill.get("currency"))
            amount_clause = f", for {amt_text}"
        else:
            amount_clause = " (amount not specified)"

        return (
            f"Your saved {bill_noun} is due on {pretty_due}{amount_clause} "
            f"(Status: {status_desc}). Would you like a reminder before the due date?"
        )

    if len(open_bills) > 1:
        upcoming = query_res.get("upcoming") or []
        overdue = query_res.get("overdue") or []
        ordered = upcoming + overdue
        earliest = ordered[0]
        earliest_due = str(earliest.get("due_date") or "")[:10]
        try:
            earliest_pretty = date.fromisoformat(earliest_due).strftime("%B %d, %Y")
        except ValueError:
            earliest_pretty = earliest_due

        lines = [f"You have {len(ordered)} saved unpaid {bill_noun}s:", ""]
        for i, bill in enumerate(ordered, start=1):
            due_str = str(bill.get("due_date") or "")[:10]
            try:
                pretty_due = date.fromisoformat(due_str).strftime("%B %d, %Y")
            except ValueError:
                pretty_due = due_str
            amt_text = _format_bill_amount(bill.get("amount"), bill.get("currency"))
            status_desc = _describe_bill_payment_status(bill, ref_date)
            lines.append(
                f"{i}. Due {pretty_due} ({due_str}) for {amt_text} "
                f"(Status: {status_desc}) [Bill ID: {bill['bill_id']}]"
            )
        lines.append("")
        if upcoming:
            lines.append(
                f"Your next {bill_noun} is due on {earliest_pretty}. "
                "Would you like a reminder before the due date?"
            )
        else:
            lines.append(
                f"The earliest overdue {bill_noun} was due on {earliest_pretty}. "
                "Would you like a reminder or to add a newer bill?"
            )
        return "\n".join(lines)

    # No open/unpaid bills of this category exist (either none at all or only paid/closed bills).
    if query_res.get("has_any_bills"):
        if is_upcoming_uncertainty:
            return (
                f"You don't have any saved unpaid {bill_noun} or upcoming due date at the moment "
                f"(only paid or closed records exist). Your upcoming {bill_noun} may be arriving soon. "
                "Would you like to add it or set a reminder to check it?"
            )
        return (
            f"You don't have any saved unpaid {bill_noun} or upcoming due date at the moment "
            "(only paid or closed records exist). Would you like to add a new bill or set a reminder to check it?"
        )

    if is_upcoming_uncertainty:
        return (
            f"You don't have any saved {bill_noun} or due date at the moment. "
            f"Your upcoming {bill_noun} may be arriving soon. "
            "Would you like to add it or set a reminder to check it?"
        )

    return (
        f"You don't have any saved {bill_noun} or due date at the moment. "
        "Would you like to add it or set a reminder to check it?"
    )


def extract_notification_time(value: Any) -> str | None:
    """Convert common time formats into HH:MM."""

    if not isinstance(value, str) or not value.strip():
        return None

    text = value.strip().upper()

    match = re.search(
        r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(AM|PM)\b",
        text,
    )

    if match:
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        period = match.group(3)

        if period == "AM":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12

        return f"{hour:02d}:{minute:02d}"

    match = re.search(
        r"\b([01]?\d|2[0-3]):([0-5]\d)\b",
        text,
    )

    if match:
        return f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"

    return None


def get_preferred_notification_time(
    context: dict[str, Any],
    entities: dict[str, Any],
) -> tuple[str | None, str]:

    for key in (
        "notification_time",
        "reminder_time",
        "preferred_notification_time",
    ):
        if key in entities:
            parsed = extract_notification_time(entities[key])
            if parsed is None:
                return None, "EXPLICIT_TIME_INVALID"
            return parsed, "USER_REQUEST"

    memories = context.get("user_memories", [])

    if not isinstance(memories, list):
        return None, "INVALID_MEMORY_CONTEXT"

    for memory in memories:
        if not isinstance(memory, dict):
            continue

        if (
            memory.get("category") == "preferences"
            and memory.get("memory_key") == "notification_time"
        ):
            parsed = extract_notification_time(
                memory.get("memory_value")
            )

            if parsed is None:
                return None, "SAVED_PREFERENCE_INVALID"

            return parsed, "SAVED_PREFERENCE"

    return "09:00", "DEFAULT"


def get_due_date(
    context: dict[str, Any],
    entities: dict[str, Any],
) -> str | None:
    """Use a user-provided date or a date retrieved from bill lookup/entry."""

    value = (
        entities.get("due_date")
        or context.get("due_date")
    )

    if not isinstance(value, str):
        return None

    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def handle_bill_task(
    task: dict[str, Any],
    context: dict[str, Any] | None = None
) -> dict[str, Any]:

    if not isinstance(task, dict):
        raise ValueError("Invalid bill task.")

    context = context or {}

    if not isinstance(context, dict):
        raise ValueError("Task context must be a dictionary.")

    intent = task.get("intent")
    entities = task.get("entities", {})
    task_id = task.get("task_id")

    if not isinstance(entities, dict):
        raise ValueError("Task entities must be a dictionary.")

    bill_type = entities.get("bill_type") or entities.get("category")

    if intent == "bill_query":
        user_id = context.get("user_id")
        if not user_id:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": task_id,
                "message": "The user identity is missing. Bills cannot be retrieved.",
            }
        query_type = (
            entities.get("query_type")
            or entities.get("bill_query_type")
            or "upcoming"
        )
        cat_filter = entities.get("category") or entities.get("bill_type")
        query_result = query_user_bills(
            user_id=user_id,
            query_type=str(query_type),
            category=str(cat_filter) if cat_filter else None,
        )
        return {
            "status": "COMPLETED",
            "task_id": task_id,
            "query_type": query_type,
            "bill_count": query_result["unpaid_count"],
            "has_any_bills": query_result["has_any_bills"],
            "bills": query_result["bills"],
            "upcoming": query_result["upcoming"],
            "overdue": query_result["overdue"],
            "due_today": query_result["due_today"],
            "next_bill": query_result["next_bill"],
            "totals_by_currency": query_result["totals_by_currency"],
            "message": format_bill_query_response(query_result, query_type=str(query_type)),
        }

    if intent == "delete_bill":
        user_id = context.get("user_id")
        if not user_id:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": task_id,
                "message": "The user identity is missing. Cannot delete bills without an authenticated user.",
            }

        target_bill_id = entities.get("bill_id")
        if not target_bill_id:
            matches = find_bills_for_deletion(
                user_id=user_id,
                category=entities.get("category") or entities.get("bill_type"),
                provider=entities.get("provider"),
                due_date=entities.get("due_date"),
                amount=entities.get("amount"),
                is_old=bool(entities.get("is_old")),
            )
            if not matches:
                return {
                    "status": "FAILED",
                    "task_id": task_id,
                    "message": "No matching saved bill was found in your account.",
                }
            if len(matches) > 1:
                return {
                    "status": "NEEDS_USER_INPUT",
                    "task_id": task_id,
                    "message": "Multiple matching bills were found.",
                    "question": "Multiple bills matched. Which bill would you like me to delete?",
                }
            target_bill_id = matches[0]["bill_id"]

        deleted = soft_delete_bill(user_id=user_id, bill_id=target_bill_id)
        amt_str = _format_bill_amount(deleted.get("amount"), deleted.get("currency"))
        return {
            "status": "COMPLETED",
            "task_id": task_id,
            "bill_id": deleted["bill_id"],
            "deleted_bill_id": deleted["bill_id"],
            "category": deleted.get("category"),
            "provider": deleted.get("provider"),
            "amount": deleted.get("amount"),
            "currency": deleted.get("currency"),
            "due_date": deleted.get("due_date"),
            "bill_status": deleted.get("status", "DELETED"),
            "already_deleted": deleted.get("already_deleted", False),
            "message": (
                f"Deleted {deleted.get('category', 'bill')} ({amt_str}, "
                f"due {deleted.get('due_date')}, Bill ID: {deleted['bill_id']})."
            ),
        }

    if intent == "manual_bill_entry":
        due_date = get_due_date(context, entities)
        if not due_date:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": task_id,
                "message": "A valid bill due date is required.",
                "question": "What is your bill due date? Please provide it as YYYY-MM-DD.",
            }

        user_id = context.get("user_id")
        if not user_id:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": task_id,
                "message": "The user identity is missing. The bill cannot be saved.",
            }

        category = (bill_type or "utility").strip().lower()
        provider_name = entities.get("provider") or category.upper()
        amount = entities.get("amount")
        currency = entities.get("currency") or "INR"
        allow_missing_amount = bool(entities.get("allow_missing_amount", False))

        if amount is None and not allow_missing_amount:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": task_id,
                "message": "Bill amount is missing.",
                "question": (
                    f"What is the amount for your {category} bill due on {due_date}, "
                    "or would you like me to save it without an amount?"
                ),
            }

        saved = save_manual_bill(
            user_id=user_id,
            category=category,
            due_date=due_date,
            amount=amount,
            currency=currency,
            provider=provider_name,
            task_id=task_id,
            workflow_id=context.get("workflow_id"),
            source_message_id=context.get("source_message_id"),
            allow_missing_amount=allow_missing_amount,
        )

        amt_str = (
            f"{saved['currency']} {saved['amount']:g} "
            if saved.get("amount") is not None
            else ""
        )

        return {
            "status": "COMPLETED",
            "task_id": task_id,
            "bill_id": saved["bill_id"],
            "category": saved["category"],
            "provider": saved["provider"],
            "amount": saved["amount"],
            "currency": saved["currency"],
            "due_date": saved["due_date"],
            "source": saved["source"],
            "created_at": saved["created_at"],
            "reused_existing": saved.get("reused_existing", False),
            "message": (
                f"Saved {amt_str}{saved['category']} bill due on {saved['due_date']} "
                f"(Bill ID: {saved['bill_id']}, source: MANUAL)."
            ),
        }

    if not bill_type:
        return {
            "status": "NEEDS_USER_INPUT",
            "task_id": task_id,
            "message": "The bill type is missing.",
            "question": "Which bill would you like me to check?"
        }

    if intent == "bill_status":

        provider_name = entities.get("provider")

        if not provider_name:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": task_id,
                "message": "The electricity provider is not specified.",
                "question": (
                    "Which electricity provider supplies your "
                    "connection? For example, BESCOM."
                )
            }

        provider = get_bill_provider(provider_name)

        if provider is None:
            return {
                "status": "NEEDS_INTEGRATION",
                "task_id": task_id,
                "message": (
                    f"No bill-data integration is registered "
                    f"for provider {provider_name}."
                ),
                "next_action": "REGISTER_BILL_PROVIDER"
            }

        result = provider.fetch_bill(
            entities=entities,
            context=context
        )

        if not isinstance(result, dict):
            raise ValueError("Invalid provider response.")

        result.setdefault("task_id", task_id)
        result.setdefault("provider", provider_name)

        return result

    if intent == "bill_reminder":

        user_id = context.get("user_id")
        due_date = get_due_date(context, entities)
        bill_id = entities.get("bill_id") or context.get("bill_id")
        resolved_bill_provider = None

        if user_id and (not due_date or not bill_id):
            matches = find_matching_user_bills(
                user_id=user_id,
                category=str(bill_type) if bill_type else None,
                provider=entities.get("provider"),
            )
            if matches:
                today_iso = datetime.now(TIMEZONE).date().isoformat()
                if not due_date:
                    upcoming_matches = [
                        m for m in matches if str(m.get("due_date") or "")[:10] >= today_iso
                    ]
                    chosen = upcoming_matches[0] if upcoming_matches else matches[0]
                    due_date = str(chosen["due_date"])[:10]
                    bill_id = bill_id or chosen["bill_id"]
                    resolved_bill_provider = chosen.get("provider")
                elif not bill_id:
                    exact_match = next(
                        (m for m in matches if str(m.get("due_date") or "")[:10] == due_date),
                        None,
                    )
                    if exact_match:
                        bill_id = exact_match["bill_id"]
                        resolved_bill_provider = exact_match.get("provider")

        if not due_date:
            label = str(bill_type or "utility").replace("_", " ")
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": task_id,
                "message": f"No saved unpaid {label} bill due date was found in your account.",
                "question": (
                    f"I couldn't find a saved unpaid {label} bill in your account. "
                    "What is the bill due date? Please provide it as YYYY-MM-DD."
                ),
            }

        explicit_reminder_date = entities.get("reminder_date")
        reminder_interval = entities.get("reminder_interval")

        if not explicit_reminder_date and (
            not isinstance(reminder_interval, int)
            or isinstance(reminder_interval, bool)
            or reminder_interval <= 0
        ):
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": task_id,
                "message": "The reminder interval is missing or invalid.",
                "question": (
                    "How many days before the due date "
                    "should I remind you?"
                )
            }

        provider_name = (
            entities.get("provider")
            or resolved_bill_provider
            or context.get("provider")
            or str(bill_type).upper()
        )

        if not provider_name:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": task_id,
                "message": "The bill provider is missing."
            }

        if not user_id:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": task_id,
                "message": (
                    "The user identity is missing. "
                    "The reminder cannot be associated with an account."
                )
            }

        notification_time, time_source = (
            get_preferred_notification_time(context, entities)
        )

        if notification_time is None:
            return {
                "status": "NEEDS_USER_INPUT",
                "task_id": task_id,
                "message": "The notification time could not be interpreted.",
                "question": "What time should I send this reminder?",
                "time_source": time_source
            }

        result = schedule_bill_reminder(
            due_date=due_date,
            remind_before_days=reminder_interval,
            task_id=task_id,
            provider=provider_name,
            user_id=user_id,
            notification_time=notification_time,
            bill_id=bill_id,
            reminder_date=explicit_reminder_date,
        )

        result["task_id"] = task_id
        result["notification_time"] = notification_time
        result["notification_time_source"] = time_source

        return result

    if intent == "bill_payment":
        return {
            "status": "NEEDS_APPROVAL",
            "task_id": task_id,
            "message": (
                "Bill payment requires separate explicit "
                "user approval before execution."
            ),
            "next_action": "REQUEST_PAYMENT_APPROVAL"
        }

    return {
        "status": "UNSUPPORTED",
        "task_id": task_id,
        "message": f"Unsupported bill intent: {intent}"
    }
