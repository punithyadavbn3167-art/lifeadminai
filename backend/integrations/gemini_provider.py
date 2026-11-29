"""Google Gemini API provider for structured intent detection and reasoning."""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Callable, Literal
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from integrations.base import (
    IntegrationProviderError,
    redact_sensitive_text,
    sanitize_conversation_history,
)

TIMEZONE = ZoneInfo("Asia/Kolkata")

SUPPORTED_DECISIONS = {
    "NEW_REQUEST",
    "ANSWER_CLARIFICATION",
    "ACCEPT_PLAN",
    "REJECT_PLAN",
    "MODIFY_PLAN",
    "REMOVE_TASK",
    "CANCEL_WORKFLOW",
    "APPROVE_ACTION",
    "UNKNOWN",
}

SUPPORTED_INTENTS = {
    "manual_bill_entry",
    "bill_query",
    "bill_status",
    "bill_reminder",
    "bill_payment",
    "delete_bill",
    "cancel_reminder",
    "create_task",
    "create_reminder",
    "delete_task",
    "travel_planning",
    "travel_booking",
    "calendar_management",
    "grocery_management",
    "document_management",
    "general_question",
    "unknown",
}

PROTECTED_INTENTS = {"bill_payment", "travel_booking"}

_INTENT_ALIASES = {
    "create_task": "create_task",
    "add_task": "create_task",
    "task_creation": "create_task",
    "create_reminder": "create_reminder",
    "add_reminder": "create_reminder",
    "delete_bill": "delete_bill",
    "remove_bill": "delete_bill",
    "cancel_reminder": "cancel_reminder",
    "delete_reminder": "cancel_reminder",
    "remove_reminder": "cancel_reminder",
    "delete_task": "delete_task",
    "remove_task": "delete_task",
    "cancel_task": "delete_task",
}


class IntentTaskDetailsSchema(BaseModel):
    """Structured task parameters extracted from user natural language."""

    model_config = ConfigDict(extra="allow")

    bill_id: str | None = None
    reminder_id: str | None = None
    target_task_id: str | None = None
    is_old: bool = False
    linked_to_bill: bool = False
    title_query: str | None = None
    title: str | None = None
    task_title: str | None = None
    due_date: str | None = None
    scheduled_date: str | None = None
    date_range_start: str | None = None
    date_range_end: str | None = None
    relative_date_label: str | None = None
    bill_amount: float | None = None
    amount: float | None = None
    currency: str | None = None
    bill_category: str | None = None
    category: str | None = None
    bill_type: str | None = None
    provider: str | None = None
    reminder_date: str | None = None
    remind_before_days: int | None = None
    reminder_interval: int | None = None
    reminder_time: str | None = None
    notification_time: str | None = None
    requested_action: str | None = None
    missing_information: list[str] = Field(default_factory=list)
    source: str | None = None
    allow_missing_amount: bool = False
    description: str | None = None
    query_type: str | None = None
    bill_query_type: str | None = None

    @field_validator("amount", "bill_amount", mode="before")
    @classmethod
    def _coerce_amount(cls, value: Any) -> float | None:
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            raise ValueError("Bill amount cannot be a boolean.")
        if isinstance(value, str):
            cleaned = value.replace(",", "").replace("₹", "").replace("$", "").strip()
            if not cleaned:
                return None
            value = float(cleaned)
        num = float(value)
        if num <= 0:
            raise ValueError("Bill amount must be greater than zero.")
        return round(num, 2)

    @field_validator(
        "due_date",
        "scheduled_date",
        "reminder_date",
        "date_range_start",
        "date_range_end",
        mode="before",
    )
    @classmethod
    def _validate_iso_date(cls, value: Any) -> str | None:
        if value is None or value == "":
            return None
        raw = str(value).strip()
        if not raw:
            return None
        return date.fromisoformat(raw[:10]).isoformat()

    @field_validator("remind_before_days", "reminder_interval", mode="before")
    @classmethod
    def _coerce_days(cls, value: Any) -> int | None:
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            raise ValueError("Reminder days cannot be boolean.")
        val = int(value)
        if val < 0:
            raise ValueError("Reminder days cannot be negative.")
        return val


class IntentTaskSchema(BaseModel):
    """Single planned specialist task emitted by Gemini intent detection."""

    model_config = ConfigDict(extra="allow")

    intent: Literal[
        "manual_bill_entry",
        "bill_query",
        "bill_status",
        "bill_reminder",
        "bill_payment",
        "delete_bill",
        "cancel_reminder",
        "create_task",
        "create_reminder",
        "delete_task",
        "travel_planning",
        "travel_booking",
        "calendar_management",
        "grocery_management",
        "document_management",
        "general_question",
        "unknown",
    ]
    depends_on: list[int | str] = Field(default_factory=list)
    requires_approval: bool = False
    details: IntentTaskDetailsSchema = Field(default_factory=IntentTaskDetailsSchema)

    @field_validator("intent", mode="before")
    @classmethod
    def _normalize_intent_name(cls, value: Any) -> str:
        raw = str(value or "unknown").strip().lower()
        return _INTENT_ALIASES.get(raw, raw)


class GeminiIntentResponse(BaseModel):
    """Top-level Pydantic schema validating Gemini JSON intent responses."""

    model_config = ConfigDict(extra="allow")

    decision: Literal[
        "NEW_REQUEST",
        "ANSWER_CLARIFICATION",
        "ACCEPT_PLAN",
        "REJECT_PLAN",
        "MODIFY_PLAN",
        "REMOVE_TASK",
        "CANCEL_WORKFLOW",
        "APPROVE_ACTION",
        "UNKNOWN",
    ] = "UNKNOWN"
    decision_target: str | None = None
    modifications: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""
    requested_action: str | None = None
    missing_information: list[str] = Field(default_factory=list)
    tasks: list[IntentTaskSchema] = Field(default_factory=list)
    needs_clarification: bool = False
    clarification_question: str | None = None


@dataclass(frozen=True)
class GeminiConfig:
    """Environment-backed Gemini provider configuration."""

    api_key: str
    model: str
    development_mode: bool
    timeout_seconds: float
    max_retries: int
    retry_backoff_seconds: float

    @classmethod
    def from_env(cls) -> "GeminiConfig":
        load_dotenv()
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
        dev_mode = os.getenv("DEVELOPMENT_MODE", "false").strip().lower() == "true"

        try:
            timeout_s = max(1.0, float(os.getenv("GEMINI_TIMEOUT_SECONDS", "20")))
        except ValueError:
            timeout_s = 20.0

        try:
            max_retries = max(0, min(5, int(os.getenv("GEMINI_MAX_RETRIES", "2"))))
        except ValueError:
            max_retries = 2

        try:
            backoff_s = max(0.0, float(os.getenv("GEMINI_RETRY_BACKOFF_SECONDS", "0.5")))
        except ValueError:
            backoff_s = 0.5

        return cls(
            api_key=api_key,
            model=model,
            development_mode=dev_mode,
            timeout_seconds=timeout_s,
            max_retries=max_retries,
            retry_backoff_seconds=backoff_s,
        )


SYSTEM_INTENT_PROMPT = """
You are the structured intent-detection engine for LifeAdmin AI.

Understand the latest user message in context of conversation history.
Do NOT execute actions, payments, bookings, or claim tasks are completed.
All execution is strictly controlled by the Supervisor and requires user approval.

SUPPORTED TASK INTENTS:
- manual_bill_entry: user provides bill amount/due date or asks to save/record their bill.
- bill_query: read-only question about the user's own saved local bills (e.g. "Which of my bills is due first?", "Show my upcoming bills", "Which bill should I pay next?", "List my overdue bills", "What is my total pending/unpaid bill amount?").
- bill_status: user asks to check, find, or fetch an external bill from a named utility provider without giving an amount (e.g. "Check my BESCOM bill").
- bill_reminder: user wants to schedule a bill payment reminder.
- bill_payment: user wants to pay a bill (NEVER execute directly; always set requires_approval=true).
- create_task: user wants to add, create, or track a personal to-do task (e.g. "Add a task to renew my driving licence next week.", "I need to clean my room this weekend.", "Create a task to pay my electricity bill on December 20.", "I have to renew my insurance next month."). Extract clean imperative `title` without date words. Set `requires_approval=true`.
- create_reminder: user wants a general non-bill reminder (e.g. "Remind me to submit my application tomorrow."). Extract `title` and `due_date`/`reminder_date`. Set `requires_approval=true`.
- delete_bill: user wants to delete/remove an existing saved bill (e.g. "Delete my old electricity bill"). Set `is_old=true` if "old"/"previous" is mentioned, plus `category`/`provider`, and `requires_approval=true`.
- cancel_reminder: user wants to cancel/remove an existing reminder (e.g. "cancel its reminder", "cancel my electricity bill reminder"). Set `linked_to_bill=true` if linked to a bill being deleted in the same message, and `requires_approval=true`.
- delete_task: user wants to delete/remove a saved personal task (e.g. "remove the related payment task", "delete my driving licence task"). Set `linked_to_bill=true` if linked to a bill, `title_query`, and `requires_approval=true`.
- calendar_management: user asks to view or organize appointments/events (e.g. "Help me organize my appointments").
- document_management: user asks to organize or inspect documents/files.
- grocery_management: user asks about groceries/shopping lists.
- travel_planning: user asks to plan a trip.
- travel_booking: user asks to book travel (always set requires_approval=true).
- general_question: general informational query.
- unknown: intent cannot be determined.

SUPPORTED DECISIONS:
- NEW_REQUEST
- ANSWER_CLARIFICATION
- ACCEPT_PLAN
- REJECT_PLAN
- MODIFY_PLAN
- REMOVE_TASK
- CANCEL_WORKFLOW
- APPROVE_ACTION
- UNKNOWN

CRITICAL RULES:
1. Explicit Commands & Intentions vs. Ambiguous/Casual Statements vs. Questions:
   - Explicit task creation ("Add a task to renew my driving licence next week.", "I need to clean my room this weekend.", "Create a task to pay my electricity bill on December 20.", "I have to renew my insurance next month."): emit `create_task` with clean `details.title` (e.g. "Renew my driving licence", "Clean my room", "Pay my electricity bill", "Renew my insurance"). Never route "Create a task to ..." to `bill_status`.
   - General non-bill reminders ("Remind me to submit my application tomorrow."): emit `create_reminder` (or `bill_reminder` ONLY when referring to a utility bill due date).
   - Relative date ranges ("next week", "this weekend", "next month"): compute exact `date_range_start` and `date_range_end` in `YYYY-MM-DD`, set `relative_date_label`, leave `due_date: null`, set `needs_clarification: true`, and ask which specific day within that range the user wants! NEVER invent a single date inside a vague range like "next week". Only resolve exact single-day dates like "tomorrow" or "December 20" into `due_date`.
   - Explicit bill creation/intentions ("Add my electricity bill", "I want to add a new water bill", "Save my ₹2,500 electricity bill due December 20"): emit `manual_bill_entry` (with `source: "MANUAL"`), NEVER `bill_status`. Only set `needs_clarification=true` asking for missing due_date/amount AFTER confirming bill creation intent.
   - Uncertain, hedged, or casual statements ("I think my electricity bill is coming soon.", "My water bill is usually high.", "I may need to pay my internet bill next week.", "Can you help me with my bills?"): do NOT assume bill creation, payment, or external lookup! Emit `decision: "UNKNOWN"`, `tasks: []`, `needs_clarification: true`, and ask a helpful `clarification_question` asking what the user wants to do (e.g. add a new bill, check saved bills, or set a reminder). NEVER ask for a provider or due date until the intended action is clear.
   - Local saved-bill questions ("Which of my bills is due first?", "Show my upcoming bills", "Which bills are overdue?", "What is my total unpaid bill amount?", "What is the due date of my electricity bill?", "When is my electricity bill due?"): emit `bill_query` with `details.query_type` (`"next_due"`, `"upcoming"`, `"overdue"`, `"due_today"`, `"total_pending"`, `"due_date"`) and optional `details.category`. NEVER emit `bill_status` and NEVER set `provider` to the user's question.
   - External provider lookup ("Check my BESCOM bill" or "Find my latest electricity bill"): emit `bill_status`. Include `"provider"` in `missing_information` if omitted.
   - If the user provides a bill AND asks to remind them, emit task 0 `manual_bill_entry` and task 1 `bill_reminder` with `"depends_on": [0]`.
2. Reminder extraction & conversation context:
   - Use conversation history to resolve contextual references like "Remind me about it", "Move that to tomorrow", or "Cancel the previous one".
   - When the user says "Remind me three days before my electricity bill is due" WITHOUT giving the due date, emit `bill_reminder` with `bill_type: "electricity"`, `remind_before_days: 3`, and `due_date: null` (do NOT emit `bill_status` and do NOT invent a due date) so the backend can resolve their saved bill or ask if none exists.
   - When the user says "Schedule a reminder for tomorrow at 9 AM" (non-bill or general time-based reminder/appointment), resolve relative dates using CURRENT LOCAL CONTEXT below into `YYYY-MM-DD`, set `reminder_time` to `"09:00"`, and use `calendar_management` (or `bill_reminder` only when a specific bill due date is known).
   - When the user says "Help me organize my appointments", emit `calendar_management` with `requested_action: "organize_appointments"`.
3. Never interpret a clarification answer as ACCEPT_PLAN.
4. Never interpret ACCEPT_PLAN as payment/booking execution approval (`bill_payment` and `travel_booking` always require `requires_approval: true`).
5. Never invent missing amounts, due dates, or providers. Put missing required fields into `missing_information`.

Return VALID JSON ONLY matching this exact schema:
{
  "decision": "NEW_REQUEST",
  "decision_target": null,
  "modifications": {},
  "summary": "Short summary",
  "requested_action": "snake_case_action_name",
  "missing_information": [],
  "tasks": [
    {
      "intent": "manual_bill_entry",
      "depends_on": [],
      "requires_approval": false,
      "details": {
        "bill_amount": 2500.0,
        "amount": 2500.0,
        "currency": "INR",
        "bill_category": "electricity",
        "category": "electricity",
        "bill_type": "electricity",
        "provider": "ELECTRICITY",
        "due_date": "2026-12-20",
        "reminder_date": null,
        "remind_before_days": null,
        "reminder_time": null,
        "requested_action": "save_manual_bill",
        "missing_information": [],
        "source": "MANUAL",
        "description": null
      }
    }
  ],
  "needs_clarification": false,
  "clarification_question": null
}
"""


def _normalize_time_hhmm(value: str | None) -> str | None:
    if not value or not isinstance(value, str):
        return None
    raw = value.strip().upper()
    if not raw:
        return None
    for fmt in ("%H:%M", "%I:%M %p", "%I %p", "%I:%M%p", "%I%p"):
        try:
            return datetime.strptime(raw, fmt).strftime("%H:%M")
        except ValueError:
            continue
    return raw


def normalize_intent_payload(validated: GeminiIntentResponse) -> dict[str, Any]:
    """Convert a validated Gemini Pydantic model into the canonical LifeAdmin analysis dict."""
    raw = validated.model_dump()
    tasks_out: list[dict[str, Any]] = []
    aggregated_missing: list[str] = list(validated.missing_information or [])

    for task in validated.tasks:
        details = dict(task.details.model_dump(exclude_none=True))

        amt = details.get("amount") if details.get("amount") is not None else details.get("bill_amount")
        if amt is not None:
            details["amount"] = amt
            details["bill_amount"] = amt

        cat = (
            details.get("category")
            or details.get("bill_category")
            or details.get("bill_type")
        )
        if isinstance(cat, str) and cat.strip():
            clean_cat = cat.strip().lower()
            details["category"] = clean_cat
            details["bill_category"] = clean_cat
            details["bill_type"] = clean_cat

        raw_currency = details.get("currency")
        if isinstance(raw_currency, str) and raw_currency.strip():
            currency_map = {
                "₹": "INR",
                "RS": "INR",
                "RS.": "INR",
                "RUPEES": "INR",
                "$": "USD",
                "€": "EUR",
                "£": "GBP",
            }
            upper_curr = raw_currency.strip().upper()
            details["currency"] = currency_map.get(upper_curr, upper_curr)
        elif amt is not None:
            details["currency"] = "INR"

        if isinstance(details.get("provider"), str) and details["provider"].strip():
            details["provider"] = details["provider"].strip()
        elif task.intent == "manual_bill_entry" and cat:
            details["provider"] = str(cat).strip().upper()

        days = details.get("remind_before_days")
        if days is None:
            days = details.get("reminder_interval")
        if days is not None:
            details["remind_before_days"] = days
            details["reminder_interval"] = days

        rem_time = (
            details.get("reminder_time")
            or details.get("notification_time")
            or details.get("time")
        )
        norm_time = _normalize_time_hhmm(rem_time)
        if norm_time:
            details["reminder_time"] = norm_time
            details["notification_time"] = norm_time

        if not details.get("reminder_date") and isinstance(details.get("date"), str):
            try:
                details["reminder_date"] = date.fromisoformat(details["date"].strip()[:10]).isoformat()
            except ValueError:
                pass

        if task.intent == "manual_bill_entry":
            details.setdefault("source", "MANUAL")
        elif task.intent == "bill_query":
            qtype = details.get("query_type") or details.get("bill_query_type") or "upcoming"
            details["query_type"] = str(qtype).strip().lower()
            details["bill_query_type"] = details["query_type"]
            details.pop("provider", None)
        elif task.intent in {"create_task", "create_reminder"}:
            title = details.get("title") or details.get("task_title") or details.get("description")
            if isinstance(title, str) and title.strip():
                clean_title = " ".join(title.strip().split())
                details["title"] = clean_title
                details["task_title"] = clean_title
            if not details.get("due_date") and details.get("scheduled_date"):
                details["due_date"] = details["scheduled_date"]
            if task.intent == "create_reminder" and details.get("due_date") and not details.get("reminder_date"):
                details["reminder_date"] = details["due_date"]

        for item in details.get("missing_information") or []:
            if item not in aggregated_missing:
                aggregated_missing.append(item)

        requires_approval = (
            bool(task.requires_approval)
            or (task.intent in PROTECTED_INTENTS)
            or (task.intent in {"create_task", "create_reminder", "delete_bill", "cancel_reminder", "delete_task"})
        )

        tasks_out.append(
            {
                "intent": task.intent,
                "depends_on": list(task.depends_on),
                "requires_approval": requires_approval,
                "details": details,
            }
        )

    requested_action = validated.requested_action
    if not requested_action and tasks_out:
        requested_action = tasks_out[0]["details"].get("requested_action") or tasks_out[0]["intent"]

    return {
        "decision": validated.decision,
        "decision_target": validated.decision_target,
        "modifications": raw.get("modifications") or {},
        "summary": validated.summary or "",
        "requested_action": requested_action,
        "missing_information": aggregated_missing,
        "tasks": tasks_out,
        "needs_clarification": bool(validated.needs_clarification),
        "clarification_question": validated.clarification_question,
    }


def _strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def classify_genai_error(exc: Exception, timeout_seconds: float) -> IntegrationProviderError:
    """Map Google Gen AI SDK and network exceptions into safe IntegrationProviderError objects."""
    if isinstance(exc, IntegrationProviderError):
        return exc

    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return IntegrationProviderError(
            f"Gemini API request timed out after {timeout_seconds:.0f}s.",
            provider="gemini",
            error_code="TIMEOUT",
            http_status=504,
            retryable=True,
        )

    msg = str(exc) or exc.__class__.__name__
    lower_msg = msg.lower()

    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        if code in (401, 403) or "api_key" in lower_msg or "permission_denied" in lower_msg or "unauthenticated" in lower_msg:
            return IntegrationProviderError(
                "Gemini API authentication failed. Verify GEMINI_API_KEY configuration.",
                provider="gemini",
                error_code="AUTH_ERROR",
                http_status=502,
                retryable=False,
            )
        if code == 429 or "rate limit" in lower_msg or "quota" in lower_msg or "resource_exhausted" in lower_msg:
            return IntegrationProviderError(
                "Gemini API rate limit reached. Please retry shortly.",
                provider="gemini",
                error_code="RATE_LIMIT",
                http_status=429,
                retryable=True,
            )
        if code == 408 or code == 504 or "timeout" in lower_msg or "deadline" in lower_msg:
            return IntegrationProviderError(
                f"Gemini API request timed out after {timeout_seconds:.0f}s.",
                provider="gemini",
                error_code="TIMEOUT",
                http_status=504,
                retryable=True,
            )
        if code == 404 or "not_found" in lower_msg:
            return IntegrationProviderError(
                f"Configured Gemini model is unavailable ({redact_sensitive_text(msg)}).",
                provider="gemini",
                error_code="CONFIGURATION_ERROR",
                http_status=502,
                retryable=False,
            )
        if isinstance(code, int) and code >= 500:
            return IntegrationProviderError(
                "Gemini service is temporarily unavailable.",
                provider="gemini",
                error_code="PROVIDER_UNAVAILABLE",
                http_status=503,
                retryable=True,
            )
        return IntegrationProviderError(
            f"Gemini API returned an error: {redact_sensitive_text(msg)}",
            provider="gemini",
            error_code="INVALID_RESPONSE",
            http_status=502,
            retryable=False,
        )

    if "timeout" in lower_msg or "timed out" in lower_msg:
        return IntegrationProviderError(
            f"Gemini API request timed out after {timeout_seconds:.0f}s.",
            provider="gemini",
            error_code="TIMEOUT",
            http_status=504,
            retryable=True,
        )

    if "rate limit" in lower_msg or "429" in lower_msg:
        return IntegrationProviderError(
            "Gemini API rate limit reached. Please retry shortly.",
            provider="gemini",
            error_code="RATE_LIMIT",
            http_status=429,
            retryable=True,
        )

    if "api key" in lower_msg or "unauthorized" in lower_msg or "401" in lower_msg or "403" in lower_msg:
        return IntegrationProviderError(
            "Gemini API authentication failed. Verify GEMINI_API_KEY configuration.",
            provider="gemini",
            error_code="AUTH_ERROR",
            http_status=502,
            retryable=False,
        )

    return IntegrationProviderError(
        f"Gemini provider error: {redact_sensitive_text(msg)}",
        provider="gemini",
        error_code="PROVIDER_UNAVAILABLE",
        http_status=503,
        retryable=True,
    )


class GeminiIntentProvider:
    """Official google-genai SDK provider for structured intent detection."""

    def __init__(
        self,
        config: GeminiConfig | None = None,
        client_factory: Callable[[GeminiConfig], Any] | None = None,
    ) -> None:
        self.config = config or GeminiConfig.from_env()
        self._client_factory = client_factory

    def _build_client(self) -> Any:
        if not self.config.api_key:
            raise IntegrationProviderError(
                "GEMINI_API_KEY is not configured.",
                provider="gemini",
                error_code="CONFIGURATION_ERROR",
                http_status=503,
                retryable=False,
            )
        if self._client_factory is not None:
            return self._client_factory(self.config)
        timeout_ms = max(1000, int(self.config.timeout_seconds * 1000))
        return genai.Client(
            api_key=self.config.api_key,
            http_options=types.HttpOptions(timeout=timeout_ms),
        )

    def _build_prompt(
        self,
        user_text: str,
        conversation_history: list[dict[str, Any]] | None,
    ) -> str:
        now_local = datetime.now(TIMEZONE)
        sanitized_history = sanitize_conversation_history(conversation_history)
        if sanitized_history:
            history_text = "\n".join(
                f"{item['role'].upper()}: {item['content']}"
                for item in sanitized_history
            )
        else:
            history_text = "No previous conversation."

        safe_user_text = redact_sensitive_text(user_text.strip())
        return (
            f"CURRENT LOCAL CONTEXT:\n"
            f"- Today's date: {now_local.date().isoformat()} ({now_local.strftime('%A')})\n"
            f"- Current local time: {now_local.strftime('%H:%M')} (Asia/Kolkata)\n\n"
            f"CONVERSATION HISTORY:\n{history_text}\n\n"
            f"LATEST USER MESSAGE:\n{safe_user_text}\n\n"
            "Analyze the latest message using the conversation history and return valid JSON only."
        )

    def _call_once_sync(self, prompt_content: str) -> dict[str, Any]:
        client = self._build_client()
        response = client.models.generate_content(
            model=self.config.model,
            contents=[SYSTEM_INTENT_PROMPT, prompt_content],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )
        raw_text = getattr(response, "text", None)
        if not raw_text or not str(raw_text).strip():
            raise IntegrationProviderError(
                "Gemini returned an empty response.",
                provider="gemini",
                error_code="INVALID_RESPONSE",
                http_status=502,
                retryable=False,
            )

        cleaned = _strip_json_fences(str(raw_text))
        try:
            parsed_json = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise IntegrationProviderError(
                "Gemini returned invalid JSON.",
                provider="gemini",
                error_code="INVALID_RESPONSE",
                http_status=502,
                retryable=False,
            ) from exc

        try:
            validated = GeminiIntentResponse.model_validate(parsed_json)
        except ValidationError as exc:
            raise IntegrationProviderError(
                f"Gemini response failed schema validation: {exc.errors()[0].get('msg', 'invalid schema')}",
                provider="gemini",
                error_code="INVALID_RESPONSE",
                http_status=502,
                retryable=False,
            ) from exc

        return normalize_intent_payload(validated)

    async def detect_intent(
        self,
        user_text: str,
        conversation_history: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Call Gemini with bounded timeout, retries, PII/secret redaction, and Pydantic validation."""
        prompt_content = self._build_prompt(user_text, conversation_history)
        attempts = self.config.max_retries + 1
        last_error: IntegrationProviderError | None = None

        for attempt in range(attempts):
            try:
                per_call_timeout = self.config.timeout_seconds + 2.0
                return await asyncio.wait_for(
                    asyncio.to_thread(self._call_once_sync, prompt_content),
                    timeout=per_call_timeout,
                )
            except Exception as exc:
                mapped = classify_genai_error(exc, self.config.timeout_seconds)
                last_error = mapped
                if not mapped.retryable or attempt >= attempts - 1:
                    raise mapped from exc
                sleep_seconds = self.config.retry_backoff_seconds * (2 ** attempt)
                if sleep_seconds > 0:
                    await asyncio.sleep(sleep_seconds)

        assert last_error is not None
        raise last_error

    def get_status(self) -> dict[str, Any]:
        """Return non-secret Gemini integration status."""
        configured = bool(self.config.api_key)
        return {
            "provider": "google-genai",
            "mode": "LOCAL_DETERMINISTIC" if self.config.development_mode else "GEMINI",
            "development_mode": self.config.development_mode,
            "model": self.config.model,
            "api_key_configured": configured,
            "timeout_seconds": self.config.timeout_seconds,
            "max_retries": self.config.max_retries,
            "ready": True if self.config.development_mode else configured,
            "status": (
                "DEVELOPMENT_FALLBACK"
                if self.config.development_mode
                else ("READY" if configured else "NEEDS_CONFIGURATION")
            ),
        }
