import calendar
import os
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from pydantic import ValidationError

from integrations.base import IntegrationProviderError
from integrations.gemini_provider import (
    GeminiConfig,
    GeminiIntentProvider,
    GeminiIntentResponse,
    normalize_intent_payload,
)

load_dotenv()

_INITIAL_DEVELOPMENT_MODE = (
    os.getenv("DEVELOPMENT_MODE", "false").lower() == "true"
)
DEVELOPMENT_MODE = _INITIAL_DEVELOPMENT_MODE

GEMINI_MODEL = os.getenv(
    "GEMINI_MODEL",
    "gemini-2.5-flash"
)

TIMEZONE = ZoneInfo("Asia/Kolkata")


def get_gemini_provider(client_factory=None) -> GeminiIntentProvider:
    """Create a GeminiIntentProvider using current environment settings."""
    cfg = GeminiConfig.from_env()
    if GEMINI_MODEL != os.getenv("GEMINI_MODEL", "gemini-2.5-flash") and GEMINI_MODEL:
        cfg = GeminiConfig(
            api_key=cfg.api_key,
            model=GEMINI_MODEL,
            development_mode=cfg.development_mode,
            timeout_seconds=cfg.timeout_seconds,
            max_retries=cfg.max_retries,
            retry_backoff_seconds=cfg.retry_backoff_seconds,
        )
    return GeminiIntentProvider(config=cfg, client_factory=client_factory)


INTENT_PROMPT = """
You are the intent detection engine for LifeAdmin AI.

Understand the latest user message using conversation history.
Do not execute tasks or claim that actions are completed.

SUPPORTED TASK INTENTS:
- manual_bill_entry
- bill_query
- bill_status
- bill_reminder
- bill_payment
- delete_bill
- cancel_reminder
- create_task
- create_reminder
- delete_task
- travel_planning
- travel_booking
- calendar_management
- grocery_management
- document_management
- general_question
- unknown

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

Return valid JSON only using this structure:

{
  "decision": "NEW_REQUEST",
  "decision_target": null,
  "modifications": {},
  "summary": "Short summary",
  "tasks": [],
  "needs_clarification": false,
  "clarification_question": null
}

DECISION RULES:
- NEW_REQUEST: User starts a new request.
- ANSWER_CLARIFICATION: User answers a pending question.
- ACCEPT_PLAN: User explicitly accepts a proposed plan.
- REJECT_PLAN: User explicitly rejects a proposed plan.
- MODIFY_PLAN: User requests a change to an existing plan.
- REMOVE_TASK: User requests removal of a task.
- CANCEL_WORKFLOW: User cancels the entire workflow.
- APPROVE_ACTION: User explicitly approves a specific protected action.
- UNKNOWN: The intended action cannot be determined.

BILL ENTRY VS LOCAL QUERY VS EXTERNAL LOOKUP RULES:
- Use bill_query when the user asks about their saved personal bills (e.g. "Which of my bills is due first?", "Show my upcoming bills", "Which bill should I pay next?", "List my overdue bills", "What is my total pending bill amount?"). Do NOT emit bill_status and never set provider to the user's question.
- Use manual_bill_entry when the user provides their own bill details (amount, due date, or asks to save/record a bill). Do NOT emit bill_status for manual bills.
- Use bill_status ONLY when the user asks to check, fetch, or look up an external bill from a provider without providing the amount.
- When the user provides a bill and asks to save/record it AND set a reminder, emit manual_bill_entry first (task 0) and bill_reminder second with "depends_on": [0].

IMPORTANT:
- Use conversation history to identify the active plan.
- Never interpret a clarification answer as plan acceptance.
- Never interpret plan acceptance as payment or booking approval.
- Do not invent missing information.
- Do not execute any decision.
- Identify all separate tasks for NEW_REQUEST.
- Payment and booking tasks require separate approval.

Return JSON only.
"""


NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}

BILL_CATEGORY_KEYWORDS = {
    "electricity": ("electricity", "power", "electric", "bescom", "tneb", "tata power", "msedcl", "adani"),
    "internet": ("internet", "wifi", "broadband", "fiber", "jiofiber", "act"),
    "water": ("water", "bwssb"),
    "gas": ("gas", "lpg", "png"),
    "phone": ("phone", "mobile", "postpaid", "recharge"),
    "rent": ("rent",),
    "credit_card": ("credit card", "card bill"),
}

KNOWN_PROVIDERS = {
    "bescom": "BESCOM",
    "tneb": "TNEB",
    "tata power": "TATA POWER",
    "msedcl": "MSEDCL",
    "adani": "ADANI",
    "bwssb": "BWSSB",
    "airtel": "AIRTEL",
    "jio": "JIO",
}


def empty_result(decision="UNKNOWN"):
    return {
        "decision": decision,
        "decision_target": None,
        "modifications": {},
        "summary": "",
        "tasks": [],
        "needs_clarification": False,
        "clarification_question": None
    }


def extract_reminder_days(text):
    match = re.search(
        r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
        r"\s+days?\s+before\b",
        text.lower()
    )

    if not match:
        return None


    value = match.group(1)

    return int(value) if value.isdigit() else NUMBER_WORDS[value]


def parse_due_date(text):
    text = text.strip()

    formats = [
        "%Y-%m-%d",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%m/%d/%Y",
        "%B %d, %Y",
        "%b %d, %Y",
        "%d %B %Y",
        "%d %b %Y",
    ]

    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue

    return None



def _resolve_month_day(month_str: str, day_num: int, year_str: str | None) -> str | None:
    """Resolve natural month-day strings relative to the current date in TIMEZONE."""
    today = datetime.now(TIMEZONE).date()
    year_num = int(year_str) if year_str else today.year
    month_token = month_str[:3].title()

    try:
        parsed = datetime.strptime(f"{month_token} {day_num} {year_num}", "%b %d %Y").date()
    except ValueError:
        return None


    if not year_str and parsed < today:
        try:
            parsed = parsed.replace(year=year_num + 1)
        except ValueError:
            pass

    return parsed.isoformat()


def extract_all_dates(text: str) -> list[dict]:
    """Extract ISO and natural month-day dates in order of appearance with span info."""
    matches: list[dict] = []

    for m in re.finditer(r"\b(\d{4}-\d{2}-\d{2})\b", text):
        try:
            iso_val = date.fromisoformat(m.group(1)).isoformat()
            matches.append({"start": m.start(), "end": m.end(), "date": iso_val})
        except ValueError:
            continue

    month_pattern = (
        r"\b("
        r"january|jan|february|feb|march|mar|april|apr|may|june|jun|"
        r"july|jul|august|aug|september|sep|sept|october|oct|"
        r"november|nov|december|dec"
        r")\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(\d{4}))?\b"
    )
    for m in re.finditer(month_pattern, text, flags=re.IGNORECASE):
        iso_val = _resolve_month_day(m.group(1), int(m.group(2)), m.group(3))
        if iso_val:
            # Avoid overlapping with an already matched ISO token
            if not any(existing["start"] <= m.start() < existing["end"] for existing in matches):
                matches.append({"start": m.start(), "end": m.end(), "date": iso_val})

    matches.sort(key=lambda item: item["start"])
    return matches


def extract_amount_and_currency(text: str) -> tuple[float | None, str]:
    """Extract currency symbol/code and numeric bill amount."""
    patterns = [
        (r"(₹|rs\.?|inr)\s*([0-9][0-9,]*(?:\.\d{1,2})?)", "INR"),
        (r"(\$|usd)\s*([0-9][0-9,]*(?:\.\d{1,2})?)", "USD"),
        (r"(€|eur)\s*([0-9][0-9,]*(?:\.\d{1,2})?)", "EUR"),
        (r"(£|gbp)\s*([0-9][0-9,]*(?:\.\d{1,2})?)", "GBP"),
        (r"([0-9][0-9,]*(?:\.\d{1,2})?)\s*(rupees|inr|rs\.?)", "INR"),
        (r"([0-9][0-9,]*(?:\.\d{1,2})?)\s*(dollars|usd)", "USD"),
    ]

    for pattern, default_curr in patterns:
        m = re.search(pattern, text, flags=re.IGNORECASE)
        if m:
            raw_num = m.group(2) if m.group(1) and not m.group(1)[0].isdigit() else m.group(1)
            try:
                val = float(raw_num.replace(",", ""))
                if val > 0:
                    return round(val, 2), default_curr
            except ValueError:
                pass

    # Fallback: "bill of 800", "amount 800", "is 999"
    m_plain = re.search(
        r"\b(?:bill\s+of|amount\s+(?:is\s+)?|bill\s+is)\s*([0-9][0-9,]*(?:\.\d{1,2})?)\b",
        text,
        flags=re.IGNORECASE,
    )
    if m_plain:
        try:
            val = float(m_plain.group(1).replace(",", ""))
            if val > 0:
                return round(val, 2), "INR"
        except ValueError:
            pass

    return None, "INR"


def extract_bill_category(text: str) -> str:
    lower = text.lower()
    for category, keywords in BILL_CATEGORY_KEYWORDS.items():
        if any(kw in lower for kw in keywords):
            return category
    return "utility"


def extract_bill_provider(text: str) -> str | None:
    lower = text.lower()
    for kw, canonical in KNOWN_PROVIDERS.items():
        if re.search(r"\b" + re.escape(kw) + r"\b", lower):
            return canonical
    return None



def extract_local_bill_query(text: str) -> tuple[str, str | None] | None:
    """
    Classify read-only questions about the user's locally persisted bills.

    Returns (query_type, category_filter) where query_type is one of
    ("overdue", "total_pending", "due_today", "next_due", "due_date", "upcoming")
    or None when the input is an external lookup, manual entry, reminder, or casual remark.
    """
    lower = " ".join((text or "").strip().lower().split())
    if not lower or not re.search(r"\bbills?\b", lower):
        return None


    # Exclude reminder creation, manual bill recording, and open-ended help questions.
    if any(w in lower for w in ("remind", "reminder")):
        return None

    if any(
        phrase in lower
        for phrase in (
            "can you help",
            "help me with",
            "save ",
            "save it",
            "save this",
            "record ",
            "add my ",
            "add a ",
            "log my ",
            "i have a ",
            "i have an ",
            "i got a ",
        )
    ):
        return None


    is_total_question = any(
        phrase in lower
        for phrase in ("total", "how much", "sum of", "combined amount")
    ) and any(
        word in lower
        for word in ("bill", "bills", "pending", "unpaid", "due", "owe", "amount")
    )
    if is_total_question:
        return "total_pending", None

    # Never swallow manual bill statements containing an amount (except total questions handled above).
    amt, _ = extract_amount_and_currency(text)
    if amt is not None:
        return None


    # Exclude standalone direct bill payment commands ("Pay my electricity bill").
    is_question = lower.endswith("?") or any(
        lower.startswith(prefix)
        for prefix in ("which ", "what ", "when ", "show ", "list ", "do i ", "are there ", "any ", "is my ", "tell me ")
    )
    if "pay my" in lower and not is_question:
        return None


    if "overdue" in lower or "past due" in lower:
        return "overdue", None

    if "due today" in lower or ("today" in lower and re.search(r"\bbills?\b", lower)):
        return "due_today", None

    if any(
        phrase in lower
        for phrase in (
            "due first",
            "first due",
            "pay next",
            "due next",
            "earliest",
            "soonest",
            "next bill",
            "which of my bills",
            "which bill is due",
            "which bill should i",
            "what bill is due",
        )
    ):
        return "next_due", None

    explicit_external = any(
        phrase in lower
        for phrase in ("check ", "check my bescom", "fetch ", "find my outstanding", "latest ")
    )
    if not explicit_external and is_question and (
        "due date" in lower
        or re.search(r"\bwhen(?:'s|\s+is|\s+are)\b", lower)
    ):
        cat = extract_bill_category(text)
        return "due_date", (cat if cat != "utility" else None)

    if any(
        phrase in lower
        for phrase in (
            "upcoming bills",
            "pending bills",
            "unpaid bills",
            "all my bills",
            "all bills",
            "my saved bills",
            "saved bills",
            "show my bills",
            "show all bills",
            "list my bills",
            "list bills",
            "what bills",
            "which bills",
            "do i have any bills",
            "bills do i have",
            "check my bills",
            "what are my bills",
        )
    ):
        return "upcoming", None

    return None



def classify_local_bill_query(text: str) -> str | None:
    """Compatibility wrapper returning only the local bill query_type string."""
    matched = extract_local_bill_query(text)
    return matched[0] if matched else None


def _has_uncertainty_hedge(lower: str) -> bool:
    return bool(
        re.search(
            r"\b(?:i think|think my|maybe|might|i may|may need|probably|perhaps|not sure|guess|possibly|seems like|feel like)\b",
            lower,
        )
    )


def _has_casual_bill_observation(lower: str) -> bool:
    return bool(
        re.search(
            r"\b(?:usually|normally|typically|always|expensive|so high|too high|very high|is high|costs a lot|costly|went up|coming soon|due soon)\b",
            lower,
        )
    )


def analyze_ambiguous_bill_statement(text: str) -> dict | None:
    """
    Detect uncertain, casual, or open-ended bill statements and return structured
    ambiguity metadata (category, is_help_request, is_upcoming_uncertainty, clarification_question).
    """
    lower = " ".join((text or "").strip().lower().split())
    if not lower or not re.search(r"\bbills?\b", lower):
        return None


    if any(
        phrase in lower
        for phrase in (
            "can you help me with",
            "help me with my bills",
            "help with my bills",
            "what can you do with bills",
        )
    ):
        return {
            "category": "utility",
            "is_help_request": True,
            "is_upcoming_uncertainty": False,
            "clarification_question": (
                "I can help manage your bills. What would you like me to do? "
                "For example, I can add a new bill, check your saved or overdue bills, "
                "calculate your total unpaid amount, or set a payment reminder."
            ),
        }

    has_hedge = _has_uncertainty_hedge(lower)
    has_casual = _has_casual_bill_observation(lower)

    # Do not intercept clear, unhedged commands or local questions with explicit details.
    if extract_local_bill_query(text) is not None:
        return None


    has_clear_add_intent = bool(
        re.search(
            r"\b(?:add|save|record|log|enter|create)\s+"
            r"(?:(?:my|a|an|the|this|new)\s+){0,3}"
            r"(?:[\w]+\s+)?bills?\b",
            lower,
        )
        or (
            not has_hedge
            and re.search(
                r"\b(?:want|would like|'d like|need)\s+to\s+(?:add|save|record|log|enter|create)\b",
                lower,
            )
        )
    )
    has_clear_lookup = any(
        p in lower for p in ("check ", "fetch ", "find my outstanding", "latest ")
    )
    has_clear_reminder = any(w in lower for w in ("remind", "reminder"))
    amt, _ = extract_amount_and_currency(text)
    dates = extract_all_dates(text)

    if has_hedge or (
        has_casual
        and not has_clear_add_intent
        and not has_clear_lookup
        and not has_clear_reminder
        and amt is None
        and not dates
    ):
        cat = extract_bill_category(text)
        bill_label = f"{cat} bill" if cat != "utility" else "bill"
        is_upcoming_uncertainty = bool(
            has_hedge or any(p in lower for p in ("coming soon", "due soon", "next week", "next month"))
        )
        if is_upcoming_uncertainty:
            question = (
                f"It sounds like your {bill_label} may be due soon. "
                "Would you like me to check your saved bill and due date, add a new bill, or set a reminder?"
            )
        else:
            question = (
                f"It sounds like you're talking about your {bill_label}, not asking for a specific action yet. "
                "Would you like me to check your saved bill and due date, add a new bill, or set a reminder?"
            )
        return {
            "category": cat,
            "is_help_request": False,
            "is_upcoming_uncertainty": is_upcoming_uncertainty,
            "clarification_question": question,
        }

    return None



def detect_ambiguous_bill_statement(text: str) -> str | None:
    """
    Detect uncertain, casual, or open-ended bill statements that must trigger
    action clarification rather than bill creation or external provider lookup.
    """
    analyzed = analyze_ambiguous_bill_statement(text)
    return analyzed["clarification_question"] if analyzed else None


def _resolve_bill_context_from_history(history: list[dict]) -> dict:
    """Recover the most recent bill category, provider, due_date, amount, and text from history."""
    resolved = {
        "category": "utility",
        "provider": None,
        "due_date": None,
        "reminder_date": None,
        "amount": None,
        "currency": "INR",
        "wants_reminder": False,
        "remind_before_days": None,
        "prior_user_text": "",
    }
    if not history:
        return resolved

    for msg in reversed(history[-15:]):
        content = str(msg.get("content") or "").strip()
        if not content:
            continue
        if msg.get("role") == "user":
            if re.search(r"\bbill|electricity|internet|water|gas|bescom|tneb\b", content, re.I) and not resolved["prior_user_text"]:
                resolved["prior_user_text"] = content
            if any(w in content.lower() for w in ("remind", "reminder")):
                resolved["wants_reminder"] = True
            if resolved["remind_before_days"] is None:
                resolved["remind_before_days"] = extract_reminder_days(content)

        if resolved["category"] == "utility":
            cat = extract_bill_category(content)
            if cat != "utility":
                resolved["category"] = cat
        if resolved["provider"] is None:
            prov = extract_bill_provider(content)
            if prov:
                resolved["provider"] = prov
        if resolved["due_date"] is None:
            dates = extract_all_dates(content)
            if dates:
                d_val, r_val = _assign_due_and_reminder_dates(content, dates)
                resolved["due_date"] = d_val
                if resolved["reminder_date"] is None:
                    resolved["reminder_date"] = r_val
        if resolved["amount"] is None:
            amt, curr = extract_amount_and_currency(content)
            if amt is not None:
                resolved["amount"] = amt
                resolved["currency"] = curr

        if (
            resolved["category"] != "utility"
            and resolved["due_date"] is not None
            and resolved["prior_user_text"]
        ):
            break

    return resolved


def is_valid_provider_clarification(text: str) -> bool:
    """Reject questions or local bill queries from being misread as an external provider name."""
    clean = " ".join((text or "").strip().split())
    if not clean or "?" in clean:
        return False
    if classify_local_bill_query(clean) is not None:
        return False
    lower = clean.lower()
    if any(
        lower.startswith(prefix)
        for prefix in (
            "which ",
            "what ",
            "who ",
            "when ",
            "where ",
            "how ",
            "show ",
            "list ",
            "remind ",
            "save ",
            "check ",
            "pay ",
        )
    ):
        return False
    return len(clean.split()) <= 4


def _assign_due_and_reminder_dates(text: str, dates: list[dict]) -> tuple[str | None, str | None]:
    """Identify which extracted date is the bill due date and which is an explicit reminder date."""
    if not dates:
        return None, None

    if len(dates) == 1:
        single_date = dates[0]["date"]
        prefix = text[:dates[0]["start"]].lower()
        # Check if single date explicitly follows "remind ... on" without a separate due date
        if re.search(r"\bremind(?:\s+me)?(?:\s+on)?\s*$", prefix) and "due" not in prefix:
            return single_date, None
        return single_date, None

    due_date = None
    reminder_date = None

    for item in dates:
        window_before = text[max(0, item["start"] - 35):item["start"]].lower()
        if "due" in window_before and due_date is None:
            due_date = item["date"]
        elif "remind" in window_before and reminder_date is None:
            reminder_date = item["date"]

    if due_date is None:
        due_date = dates[0]["date"]
    if reminder_date is None:
        for item in dates:
            if item["date"] != due_date:
                reminder_date = item["date"]
                break

    return due_date, reminder_date


def _build_manual_bill_response(
    *,
    category: str,
    provider: str | None,
    amount: float | None,
    currency: str,
    due_date: str | None,
    wants_reminder: bool,
    reminder_date: str | None,
    remind_before_days: int | None,
    allow_missing_amount: bool = False,
) -> dict:
    """Assemble a manual_bill_entry (plus optional dependent bill_reminder) analysis."""
    result = empty_result("NEW_REQUEST")
    resolved_provider = provider or category.upper()

    if not due_date:
        amt_label = f"{currency} {amount:g} " if amount is not None else ""
        result["needs_clarification"] = True
        result["clarification_question"] = (
            f"What is the due date for this {amt_label}{category} bill? "
            "Please provide a date (for example, December 20 or 2026-12-20)."
        )
        return result

    if amount is None and not allow_missing_amount:
        result["needs_clarification"] = True
        result["clarification_question"] = (
            f"What is the amount for your {category} bill due on {due_date}, "
            "or would you like me to save the bill without an amount?"
        )
        return result

    manual_task = {
        "intent": "manual_bill_entry",
        "details": {
            "bill_type": category,
            "category": category,
            "provider": resolved_provider,
            "amount": amount,
            "currency": currency,
            "due_date": due_date,
            "source": "MANUAL",
            "allow_missing_amount": allow_missing_amount,
        },
    }

    tasks = [manual_task]

    if wants_reminder:
        parsed_due = date.fromisoformat(due_date)
        computed_reminder_date = reminder_date
        effective_days = remind_before_days

        if computed_reminder_date is None:
            effective_days = effective_days if effective_days is not None else 3
            computed_reminder_date = (parsed_due - timedelta(days=effective_days)).isoformat()
        else:
            parsed_rem = date.fromisoformat(computed_reminder_date)
            if parsed_rem > parsed_due:
                result["needs_clarification"] = True
                result["clarification_question"] = (
                    f"The reminder date ({computed_reminder_date}) cannot be after the bill due date ({due_date}). "
                    "Please choose an earlier reminder date."
                )
                return result
            effective_days = (parsed_due - parsed_rem).days

        today = datetime.now(TIMEZONE).date()
        if date.fromisoformat(computed_reminder_date) < today:
            result["needs_clarification"] = True
            result["clarification_question"] = (
                f"The reminder date ({computed_reminder_date}) is in the past. "
                "Please choose a future reminder date."
            )
            return result

        tasks.append({
            "intent": "bill_reminder",
            "depends_on": [0],
            "details": {
                "bill_type": category,
                "provider": resolved_provider,
                "due_date": due_date,
                "reminder_date": computed_reminder_date,
                "remind_before_days": effective_days,
            },
        })

    result["summary"] = (
        f"Save {category} bill and schedule reminder"
        if wants_reminder
        else f"Save {category} bill"
    )
    result["tasks"] = tasks
    return result


WEEKDAY_MAP = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}

WEEKDAY_NAMES = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
]


def resolve_relative_date_expression(
    text: str,
    ref_date: date | None = None,
) -> dict:
    """
    Resolve explicit dates and relative date expressions in Asia/Kolkata.

    Exact dates ("tomorrow", "today", "December 20", "next Monday") set `due_date`
    with `is_range=False`. Vague ranges ("next week", "this weekend", "next month")
    NEVER invent a single due date; instead they return `date_range_start`,
    `date_range_end`, `relative_date_label`, and `is_range=True`.
    """
    today = ref_date or datetime.now(TIMEZONE).date()
    clean = text or ""

    # 1. Explicit ISO or Month-Day dates take precedence.
    explicit_dates = extract_all_dates(clean)
    if explicit_dates:
        first = explicit_dates[0]
        return {
            "due_date": first["date"],
            "date_range_start": None,
            "date_range_end": None,
            "relative_date_label": None,
            "matched_span": (first["start"], first["end"]),
            "is_range": False,
        }

    # 2. Numeric slash/dash dates like dd/mm/yyyy
    m_num = re.search(r"\b(\d{1,2}[/-]\d{1,2}[/-]\d{4})\b", clean)
    if m_num:
        parsed_num = parse_due_date(m_num.group(1))
        if parsed_num:
            return {
                "due_date": parsed_num,
                "date_range_start": None,
                "date_range_end": None,
                "relative_date_label": None,
                "matched_span": m_num.span(),
                "is_range": False,
            }

    # 3. Exact short relative days: day after tomorrow / tomorrow / today
    m_dat = re.search(r"\bday\s+after\s+tomorrow\b", clean, flags=re.IGNORECASE)
    if m_dat:
        return {
            "due_date": (today + timedelta(days=2)).isoformat(),
            "date_range_start": None,
            "date_range_end": None,
            "relative_date_label": "day after tomorrow",
            "matched_span": m_dat.span(),
            "is_range": False,
        }

    m_tom = re.search(r"\btomorrow\b", clean, flags=re.IGNORECASE)
    if m_tom:
        return {
            "due_date": (today + timedelta(days=1)).isoformat(),
            "date_range_start": None,
            "date_range_end": None,
            "relative_date_label": "tomorrow",
            "matched_span": m_tom.span(),
            "is_range": False,
        }

    m_tod = re.search(r"\btoday\b", clean, flags=re.IGNORECASE)
    if m_tod:
        return {
            "due_date": today.isoformat(),
            "date_range_start": None,
            "date_range_end": None,
            "relative_date_label": "today",
            "matched_span": m_tod.span(),
            "is_range": False,
        }

    # 4. Specific named weekday with "this" or "next" (e.g. "next Wednesday")
    weekday_alt = "|".join(sorted(WEEKDAY_MAP.keys(), key=len, reverse=True))
    m_wd = re.search(
        rf"\b(?:(this|next)\s+)?({weekday_alt})(?:\s+(next\s+week|this\s+week|this\s+weekend))?\b",
        clean,
        flags=re.IGNORECASE,
    )
    if m_wd:
        qualifier = (m_wd.group(1) or "").lower()
        target_wd = WEEKDAY_MAP[m_wd.group(2).lower()]
        suffix_scope = (m_wd.group(3) or "").lower()
        if "next week" in suffix_scope or qualifier == "next":
            next_mon = today + timedelta(days=(7 - today.weekday()))
            resolved = next_mon + timedelta(days=target_wd)
        else:
            delta = (target_wd - today.weekday()) % 7
            if delta == 0 and qualifier == "this":
                delta = 0
            resolved = today + timedelta(days=delta)
        return {
            "due_date": resolved.isoformat(),
            "date_range_start": None,
            "date_range_end": None,
            "relative_date_label": m_wd.group(0).strip().lower(),
            "matched_span": m_wd.span(),
            "is_range": False,
        }

    # 5. Relative date ranges (never invent a single date)
    m_nw = re.search(r"\bnext\s+week\b", clean, flags=re.IGNORECASE)
    if m_nw:
        next_mon = today + timedelta(days=(7 - today.weekday()))
        next_sun = next_mon + timedelta(days=6)
        return {
            "due_date": None,
            "date_range_start": next_mon.isoformat(),
            "date_range_end": next_sun.isoformat(),
            "relative_date_label": "next week",
            "matched_span": m_nw.span(),
            "is_range": True,
        }

    m_tw = re.search(r"\bthis\s+week\b", clean, flags=re.IGNORECASE)
    if m_tw:
        end_sun = today + timedelta(days=(6 - today.weekday()))
        return {
            "due_date": None,
            "date_range_start": today.isoformat(),
            "date_range_end": end_sun.isoformat(),
            "relative_date_label": "this week",
            "matched_span": m_tw.span(),
            "is_range": True,
        }

    m_wknd = re.search(r"\bthis\s+weekend\b", clean, flags=re.IGNORECASE)
    if m_wknd:
        if today.weekday() == 5:
            sat = today
        elif today.weekday() == 6:
            sat = today + timedelta(days=6)
        else:
            sat = today + timedelta(days=(5 - today.weekday()))
        sun = sat + timedelta(days=1)
        return {
            "due_date": None,
            "date_range_start": sat.isoformat(),
            "date_range_end": sun.isoformat(),
            "relative_date_label": "this weekend",
            "matched_span": m_wknd.span(),
            "is_range": True,
        }

    m_nm = re.search(r"\bnext\s+month\b", clean, flags=re.IGNORECASE)
    if m_nm:
        year, month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        last_day = calendar.monthrange(year, month)[1]
        start = date(year, month, 1)
        end = date(year, month, last_day)
        return {
            "due_date": None,
            "date_range_start": start.isoformat(),
            "date_range_end": end.isoformat(),
            "relative_date_label": "next month",
            "matched_span": m_nm.span(),
            "is_range": True,
        }

    return {
        "due_date": None,
        "date_range_start": None,
        "date_range_end": None,
        "relative_date_label": None,
        "matched_span": None,
        "is_range": False,
    }


def _clean_task_title(raw_title: str, matched_span: tuple[int, int] | None = None) -> str:
    """Remove trailing date expressions/prepositions and normalize capitalization."""
    text = raw_title or ""
    if matched_span is not None:
        start, end = matched_span
        before = text[:start]
        after = text[end:]
        before = re.sub(
            r"(?:\s+(?:by|on|for|in|during|before|around|at|due))+\s*$",
            "",
            before,
            flags=re.IGNORECASE,
        )
        text = f"{before} {after}"

    text = re.sub(
        r"^(?:to|for|that\s+i|about)\s+",
        "",
        text.strip(),
        flags=re.IGNORECASE,
    )
    text = re.sub(r"[\s.,!?;:]+$", "", text)
    text = " ".join(text.split())
    if not text:
        return ""
    return text[0].upper() + text[1:]


def _format_range_pretty(start_iso: str, end_iso: str) -> tuple[str, str]:
    try:
        s_pretty = date.fromisoformat(start_iso).strftime("%B %d, %Y")
    except ValueError:
        s_pretty = start_iso
    try:
        e_pretty = date.fromisoformat(end_iso).strftime("%B %d, %Y")
    except ValueError:
        e_pretty = end_iso
    return s_pretty, e_pretty


def _build_task_or_reminder_analysis(
    *,
    intent: str,
    title: str,
    date_info: dict,
) -> dict:
    """Construct canonical NEW_REQUEST analysis for create_task / create_reminder."""
    result = empty_result("NEW_REQUEST")
    due_date = date_info.get("due_date")
    range_start = date_info.get("date_range_start")
    range_end = date_info.get("date_range_end")
    rel_label = date_info.get("relative_date_label")

    details: dict = {
        "title": title,
        "task_title": title,
        "description": title,
    }
    if rel_label:
        details["relative_date_label"] = rel_label
    if range_start and range_end:
        details["date_range_start"] = range_start
        details["date_range_end"] = range_end

    if due_date:
        details["due_date"] = due_date
        if intent == "create_reminder":
            details["reminder_date"] = due_date
            result["summary"] = f"Schedule reminder: {title}"
        else:
            result["summary"] = f"Create task: {title}"
        result["tasks"] = [{
            "intent": intent,
            "requires_approval": True,
            "details": details,
        }]
        return result

    details["due_date"] = None
    result["summary"] = f"Create task: {title}"
    result["tasks"] = [{
        "intent": intent,
        "requires_approval": True,
        "details": details,
    }]

    if range_start and range_end and rel_label:
        result["needs_clarification"] = True
        s_pretty, e_pretty = _format_range_pretty(range_start, range_end)
        if rel_label == "this weekend":
            result["clarification_question"] = (
                f'This weekend runs from {s_pretty} ({range_start}) to {e_pretty} ({range_end}). '
                f'Which day this weekend would you like me to schedule "{title}" for (Saturday or Sunday)?'
            )
        elif rel_label == "next month":
            result["clarification_question"] = (
                f'Next month runs from {s_pretty} ({range_start}) to {e_pretty} ({range_end}). '
                f'Which date next month would you like me to schedule "{title}" for?'
            )
        else:
            result["clarification_question"] = (
                f'{rel_label.capitalize()} runs from {s_pretty} ({range_start}) to {e_pretty} ({range_end}). '
                f'Which day {rel_label} would you like me to schedule "{title}" for?'
            )
    elif intent == "create_reminder":
        result["needs_clarification"] = True
        result["clarification_question"] = (
            f'Which date would you like me to schedule the reminder "{title}" for? '
            "Please provide a day or date (for example, tomorrow or 2026-12-09)."
        )

    return result


def resolve_date_reply_within_range(
    user_text: str,
    range_start: str | None = None,
    range_end: str | None = None,
    ref_date: date | None = None,
) -> tuple[str | None, str | None]:
    """Resolve a user's day/date reply inside an optional date range."""
    today = ref_date or datetime.now(TIMEZONE).date()
    clean = " ".join((user_text or "").strip().split())
    lower = clean.lower()

    # Explicit full date takes direct precedence
    explicit = extract_all_dates(clean)
    if explicit:
        return explicit[0]["date"], None

    parsed_num = parse_due_date(clean)
    if parsed_num:
        return parsed_num, None

    if "day after tomorrow" in lower:
        return (today + timedelta(days=2)).isoformat(), None
    if "tomorrow" in lower:
        return (today + timedelta(days=1)).isoformat(), None
    if "today" in lower:
        return today.isoformat(), None

    # Weekday reply (e.g. "Wednesday", "Friday please", "Saturday")
    weekday_alt = "|".join(sorted(WEEKDAY_MAP.keys(), key=len, reverse=True))
    m_wd = re.search(rf"\b({weekday_alt})\b", lower)
    if m_wd:
        target_wd = WEEKDAY_MAP[m_wd.group(1)]
        if range_start and range_end:
            s_date = date.fromisoformat(range_start)
            e_date = date.fromisoformat(range_end)
            cursor = s_date
            while cursor <= e_date:
                if cursor.weekday() == target_wd:
                    return cursor.isoformat(), None
                cursor += timedelta(days=1)
            return None, (
                f'"{WEEKDAY_NAMES[target_wd]}" does not fall between '
                f"{range_start} and {range_end}. Please pick a day in that range or provide an exact date."
            )
        delta = (target_wd - today.weekday()) % 7
        return (today + timedelta(days=delta)).isoformat(), None

    # Bare day-of-month reply when a month range exists (e.g. "10th", "the 15th", "12")
    if range_start and range_end:
        m_dom = re.fullmatch(
            r"(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?(?:\s+of\s+(?:this|next)\s+month)?",
            lower,
        )
        if m_dom:
            day_num = int(m_dom.group(1))
            s_date = date.fromisoformat(range_start)
            e_date = date.fromisoformat(range_end)
            try:
                candidate = date(s_date.year, s_date.month, day_num)
                if s_date <= candidate <= e_date:
                    return candidate.isoformat(), None
            except ValueError:
                pass
            return None, (
                f"Day {day_num} is not a valid date between {range_start} and {range_end}. "
                "Please choose another date."
            )

    return None, None


def _recover_task_context_from_history(
    prior_history: list[dict],
    last_assistant_message: str,
) -> dict | None:
    """Recover task intent, title, and relative date range from prior turns."""
    # Extract title if quoted in assistant question: schedule "Renew my driving licence" for
    quoted_title = None
    m_q = re.search(r'schedule\s+"([^"]+)"\s+for', last_assistant_message, flags=re.IGNORECASE)
    if m_q:
        quoted_title = m_q.group(1).strip()

    # Extract range dates if present in assistant question: (2026-11-30) to ... (2026-12-06)
    iso_dates = re.findall(r"\b(\d{4}-\d{2}-\d{2})\b", last_assistant_message)
    range_start = iso_dates[0] if len(iso_dates) >= 2 else None
    range_end = iso_dates[1] if len(iso_dates) >= 2 else None

    rel_label = None
    for lbl in ("next week", "this weekend", "next month", "this week"):
        if lbl in last_assistant_message.lower():
            rel_label = lbl
            break

    prior_intent = "create_task"
    recovered_title = quoted_title

    for msg in reversed(prior_history):
        if msg.get("role") != "user":
            continue
        content = str(msg.get("content") or "").strip()
        if not content:
            continue
        parsed = _extract_explicit_task_or_reminder(content)
        if parsed is not None:
            prior_intent = parsed["intent"]
            recovered_title = recovered_title or parsed["title"]
            if not range_start:
                range_start = parsed["date_info"].get("date_range_start")
                range_end = parsed["date_info"].get("date_range_end")
            if not rel_label:
                rel_label = parsed["date_info"].get("relative_date_label")
            break

    if not recovered_title:
        return None


    return {
        "intent": prior_intent,
        "title": recovered_title,
        "date_range_start": range_start,
        "date_range_end": range_end,
        "relative_date_label": rel_label,
    }


def _extract_explicit_task_or_reminder(user_text: str) -> dict | None:
    """Detect natural-language task creation and non-bill reminders."""
    text = " ".join((user_text or "").strip().split())
    lower = text.lower()
    if not text:
        return None


    # 1. Explicit task phrasing ("Add a task to ...", "Create a task to ...")
    m_task = re.match(
        r"^(?:please\s+)?(?:add|create|make|schedule|set\s+up|log|record|save)\s+"
        r"(?:a|an|my|new|the)?\s*(?:to-?do\s+)?tasks?"
        r"(?:\s*[:\-]\s*|\s+(?:to|for|called|named|titled)\s+|\s+)(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if m_task:
        raw_tail = m_task.group(1).strip()
        date_info = resolve_relative_date_expression(raw_tail)
        title = _clean_task_title(raw_tail, date_info.get("matched_span"))
        if title:
            return {"intent": "create_task", "title": title, "date_info": date_info}

    has_hedge = _has_uncertainty_hedge(lower)
    has_bill_word = any(
        w in lower
        for w in (
            "bill",
            "electricity",
            "internet",
            "water",
            "gas",
            "bescom",
            "tneb",
            "bwssb",
        )
    )
    has_other_agent_domain = any(
        w in lower
        for w in (
            "document",
            "documents",
            "grocery",
            "groceries",
            "shopping list",
            "flight",
            "hotel",
            "trip",
            "travel",
            "appointment",
            "appointments",
        )
    )

    # 2. Non-bill general reminder ("Remind me to submit my application tomorrow.")
    if not has_bill_word and not has_hedge:
        m_rem = re.match(
            r"^(?:please\s+)?remind\s+me\s+(?:to\s+)?(.+)$",
            text,
            flags=re.IGNORECASE,
        )
        if m_rem:
            raw_tail = m_rem.group(1).strip()
            if not re.fullmatch(r"(?:about|for|on)?\s*(?:it|that|this)\.?!?", raw_tail.lower()):
                date_info = resolve_relative_date_expression(raw_tail)
                title = _clean_task_title(raw_tail, date_info.get("matched_span"))
                if title:
                    return {"intent": "create_reminder", "title": title, "date_info": date_info}

    # 3. Natural obligation task phrasing ("I need to clean my room this weekend.", "I have to renew my insurance next month.")
    if not has_hedge and not has_bill_word and not has_other_agent_domain:
        m_obl = re.match(
            r"^(?:i\s+(?:need|have|got|want|'d\s+like)\s+to|i\s+must)\s+(.+)$",
            text,
            flags=re.IGNORECASE,
        )
        if m_obl:
            raw_tail = m_obl.group(1).strip()
            date_info = resolve_relative_date_expression(raw_tail)
            title = _clean_task_title(raw_tail, date_info.get("matched_span"))
            if title:
                return {"intent": "create_task", "title": title, "date_info": date_info}

    return None


DELETION_ACTION_VERBS = (
    "delete",
    "remove",
    "cancel",
    "drop",
    "discard",
    "clear",
)


def _extract_deletion_cancellation_tasks(user_text: str) -> dict | None:
    """
    Detect single- or multi-action deletion, cancellation, and removal requests
    across bills (`delete_bill`), reminders (`cancel_reminder`), and tasks (`delete_task`).
    """
    text = " ".join((user_text or "").strip().split())
    lower = text.lower()
    if not text:
        return None

    # Never intercept workflow-level cancel phrases handled earlier.
    if lower in {
        "cancel everything",
        "cancel the workflow",
        "cancel this workflow",
        "cancel all tasks",
    }:
        return None

    has_action_verb = any(re.search(rf"\b{v}\b", lower) for v in DELETION_ACTION_VERBS)
    if not has_action_verb:
        return None

    has_target_noun = bool(re.search(r"\b(?:bills?|reminders?|tasks?)\b", lower))
    if not has_target_noun:
        return None

    # Split multi-action requests cleanly while preserving standalone clauses.
    raw_clauses = [
        part.strip(" ,;.")
        for part in re.split(r"\s*(?:,|;|\band\b|\bthen\b|\balso\b)\s*", text, flags=re.IGNORECASE)
        if part.strip(" ,;.")
    ]
    if not raw_clauses:
        return None

    # Inherit explicit bill context (category/provider) across clauses when e.g.
    # "Delete my old electricity bill, cancel its reminder, and remove the related payment task."
    global_category = extract_bill_category(text)
    global_provider = extract_bill_provider(text)
    if global_category == "utility":
        global_category = None

    tasks: list[dict] = []
    bill_task_index: int | None = None
    last_verb_seen: str | None = None

    for clause in raw_clauses:
        cl = clause.lower()
        clause_verb = next(
            (v for v in DELETION_ACTION_VERBS if re.search(rf"\b{v}\b", cl)),
            None,
        )
        if clause_verb:
            last_verb_seen = clause_verb
        elif last_verb_seen is None:
            continue

        # Target-noun precedence avoids misclassifying "electricity bill reminder" as delete_bill
        # or "electricity bill payment task" as delete_bill.
        has_reminder_noun = bool(re.search(r"\breminders?\b", cl))
        has_task_noun = bool(re.search(r"\btasks?\b", cl))
        has_bill_noun = bool(re.search(r"\bbills?\b", cl))

        cl_cat = extract_bill_category(clause)
        if cl_cat == "utility":
            cl_cat = None
        cl_prov = extract_bill_provider(clause)

        is_ref_link = bool(
            re.search(r"\b(?:its|related|linked|that|this|the|corresponding|associated)\b", cl)
        )

        if has_task_noun:
            clean_q = re.sub(
                r"\b(?:please|delete|remove|cancel|drop|discard|clear|my|the|a|an|this|that|its|related|linked|corresponding|associated|tasks?)\b",
                " ",
                cl,
                flags=re.IGNORECASE,
            )
            title_query = " ".join(clean_q.split()) or None
            eff_cat = cl_cat or (global_category if (bill_task_index is not None and is_ref_link) else None)
            eff_prov = cl_prov or (global_provider if (bill_task_index is not None and is_ref_link) else None)
            details: dict = {
                "linked_to_bill": bool(bill_task_index is not None and is_ref_link),
            }
            if title_query:
                details["title_query"] = title_query
            if eff_cat:
                details["category"] = eff_cat
                details["bill_type"] = eff_cat
            if eff_prov:
                details["provider"] = eff_prov
            task_entry: dict = {
                "intent": "delete_task",
                "requires_approval": True,
                "details": details,
            }
            if bill_task_index is not None and details["linked_to_bill"]:
                task_entry["depends_on"] = [bill_task_index]
            tasks.append(task_entry)
            continue

        if has_reminder_noun:
            clean_q = re.sub(
                r"\b(?:please|delete|remove|cancel|drop|discard|clear|my|the|a|an|this|that|its|related|linked|corresponding|associated|for|to|of|reminders?)\b",
                " ",
                cl,
                flags=re.IGNORECASE,
            )
            title_query = " ".join(clean_q.split()) or None
            eff_cat = cl_cat or (global_category if (bill_task_index is not None and is_ref_link) else None)
            eff_prov = cl_prov or (global_provider if (bill_task_index is not None and is_ref_link) else None)
            details = {
                "linked_to_bill": bool(bill_task_index is not None and is_ref_link),
            }
            if title_query:
                details["title_query"] = title_query
            if eff_cat:
                details["category"] = eff_cat
                details["bill_type"] = eff_cat
            if eff_prov:
                details["provider"] = eff_prov
            rem_entry: dict = {
                "intent": "cancel_reminder",
                "requires_approval": True,
                "details": details,
            }
            if bill_task_index is not None and details["linked_to_bill"]:
                rem_entry["depends_on"] = [bill_task_index]
            tasks.append(rem_entry)
            continue

        if has_bill_noun:
            amt, _ = extract_amount_and_currency(clause)
            dates = extract_all_dates(clause)
            due_val = dates[0]["date"] if dates else None
            is_old = bool(re.search(r"\b(?:old|older|previous|past|earlier|last)\b", cl))
            details = {
                "is_old": is_old,
            }
            eff_cat = cl_cat or global_category or "utility"
            details["category"] = eff_cat
            details["bill_type"] = eff_cat
            if cl_prov or global_provider:
                details["provider"] = cl_prov or global_provider
            if amt is not None:
                details["amount"] = amt
            if due_val:
                details["due_date"] = due_val

            if bill_task_index is None:
                bill_task_index = len(tasks)
            tasks.append({
                "intent": "delete_bill",
                "requires_approval": True,
                "details": details,
            })

    if not tasks:
        return None

    # Update any earlier task dependency if bill clause appeared after another clause cleanly.
    if bill_task_index is not None and bill_task_index > 0:
        for idx, item in enumerate(tasks):
            if idx != bill_task_index and item["details"].get("linked_to_bill") and not item.get("depends_on"):
                item["depends_on"] = [bill_task_index]

    intent_labels = {
        "delete_bill": "delete bill",
        "cancel_reminder": "cancel reminder",
        "delete_task": "remove task",
    }
    summary = ", ".join(intent_labels[t["intent"]] for t in tasks).capitalize()
    res = empty_result("NEW_REQUEST")
    res["summary"] = summary
    res["tasks"] = tasks
    return res


def _resolve_deletion_selection_reply(
    user_text: str,
    prior_history: list[dict],
    last_assistant_raw: str,
) -> dict | None:
    """Resolve numbered/date/amount/ID disambiguation replies during delete/cancel clarification."""
    if not last_assistant_raw:
        return None

    lines = last_assistant_raw.splitlines()
    candidates: list[dict] = []
    for line in lines:
        m = re.match(
            r"^\s*(\d+)\.\s+(.+?)\[(Bill ID|Reminder ID|Task ID):\s*([^\]]+)\]",
            line.strip(),
            flags=re.IGNORECASE,
        )
        if m:
            candidates.append({
                "index": int(m.group(1)),
                "line": line.strip(),
                "id_label": m.group(3).lower(),
                "record_id": m.group(4).strip(),
            })

    if not candidates:
        return None

    clean = " ".join((user_text or "").strip().split())
    lower = clean.lower()
    chosen = None

    # 1. Explicit ID substring match
    for cand in candidates:
        rid_l = cand["record_id"].lower()
        if rid_l in lower or rid_l[:8] in lower:
            chosen = cand
            break

    # 2. Numeric or ordinal pick ("1", "option 2", "first", "the second one")
    if chosen is None:
        ordinals = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}
        picked_idx = None
        m_num = re.fullmatch(r"(?:option\s+|number\s+|#)?(\d+)(?:\s+one)?\.?", lower)
        if m_num:
            picked_idx = int(m_num.group(1))
        else:
            for word, idx_val in ordinals.items():
                if re.search(rf"\b{word}\b", lower):
                    picked_idx = idx_val
                    break
        if picked_idx is not None:
            chosen = next((c for c in candidates if c["index"] == picked_idx), None)

    # 3. Date match ("October 10", "2026-10-10")
    if chosen is None:
        dates = extract_all_dates(clean)
        iso_pick = dates[0]["date"] if dates else parse_due_date(clean)
        if iso_pick:
            chosen = next((c for c in candidates if iso_pick in c["line"]), None)

    # 4. Amount match ("₹950", "950")
    if chosen is None:
        amt, _ = extract_amount_and_currency(clean)
        if amt is None:
            m_plain = re.fullmatch(r"[₹$]?\s*([0-9][0-9,]*(?:\.\d{1,2})?)\s*", lower)
            if m_plain:
                try:
                    amt = float(m_plain.group(1).replace(",", ""))
                except ValueError:
                    amt = None
        if amt is not None:
            amt_tokens = {f"{int(amt):,}", str(int(amt))} if amt.is_integer() else {f"{amt:,.2f}", str(amt)}
            hits = [c for c in candidates if any(tok in c["line"] for tok in amt_tokens)]
            if len(hits) == 1:
                chosen = hits[0]

    # 5. Provider/keyword match
    if chosen is None:
        words = [w for w in re.split(r"\W+", lower) if len(w) >= 3 and w not in {"the", "one", "bill", "reminder", "task", "select", "delete"}]
        if words:
            hits = [c for c in candidates if all(w in c["line"].lower() for w in words)]
            if len(hits) == 1:
                chosen = hits[0]

    if chosen is None:
        err = empty_result("UNKNOWN")
        err["needs_clarification"] = True
        err["clarification_question"] = (
            "Please reply with the number (for example, 1 or 2), due date, or ID from the list above so I select the right record."
        )
        return err

    # Recover originating multi-action (or single-action) delete/cancel request from history.
    base_plan = None
    for msg in reversed(prior_history):
        if msg.get("role") != "user":
            continue
        parsed = _extract_deletion_cancellation_tasks(str(msg.get("content") or ""))
        if parsed is not None:
            base_plan = parsed
            break

    if base_plan is None:
        base_plan = empty_result("NEW_REQUEST")
        if "bill" in chosen["id_label"]:
            base_plan["tasks"] = [{"intent": "delete_bill", "requires_approval": True, "details": {}}]
        elif "reminder" in chosen["id_label"]:
            base_plan["tasks"] = [{"intent": "cancel_reminder", "requires_approval": True, "details": {}}]
        else:
            base_plan["tasks"] = [{"intent": "delete_task", "requires_approval": True, "details": {}}]

    selected_id = chosen["record_id"]
    for t in base_plan["tasks"]:
        details = t.setdefault("details", {})
        if "bill" in chosen["id_label"]:
            if t["intent"] == "delete_bill" or details.get("linked_to_bill"):
                details["bill_id"] = selected_id
        elif "reminder" in chosen["id_label"] and t["intent"] == "cancel_reminder":
            details["reminder_id"] = selected_id
        elif "task" in chosen["id_label"] and t["intent"] == "delete_task":
            details["target_task_id"] = selected_id

    return base_plan


def local_detect_intent(user_text, conversation_history=None):
    """
    Deterministic intent detection for local development.
    Does not call Gemini.
    """

    text = user_text.strip()
    normalized = text.lower()
    history = conversation_history or []
    prior_history = (
        history[:-1]
        if history
        and history[-1].get("role") == "user"
        and str(history[-1].get("content", "")).strip() == text
        else history
    )

    previous_messages = [
        str(message.get("content", "")).lower()
        for message in prior_history
    ]

    last_assistant_message = ""
    last_assistant_raw = ""

    for message in reversed(prior_history):
        if message.get("role") == "assistant":
            last_assistant_raw = str(message.get("content", ""))
            last_assistant_message = last_assistant_raw.lower()
            break

    result = empty_result()

    # 1. Cancel workflow (explicit or contextual reference to previous one).
    if any(phrase in normalized for phrase in [
        "cancel everything",
        "cancel the workflow",
        "cancel this workflow",
        "cancel all tasks",
    ]):
        result["decision"] = "CANCEL_WORKFLOW"
        result["summary"] = "User requested workflow cancellation."
        return result

    if any(
        re.search(rf"\b{phrase}\b", normalized)
        for phrase in [
            r"cancel the previous one",
            r"cancel previous one",
            r"cancel the last one",
            r"cancel last one",
            r"cancel that",
            r"cancel it",
        ]
    ) and not re.search(r"\b(?:bill|reminder|task)\b", normalized):
        if prior_history:
            result["decision"] = "CANCEL_WORKFLOW"
            result["decision_target"] = "previous"
            result["summary"] = "User requested cancellation of the previous workflow or task."
        else:
            result["decision"] = "UNKNOWN"
            result["needs_clarification"] = True
            result["clarification_question"] = (
                "Which workflow, bill, or reminder would you like me to cancel?"
            )
        return result

    # 2. Explicit protected-action approval.
    if any(phrase in normalized for phrase in [
        "approve payment",
        "approve this payment",
        "authorize payment",
        "confirm payment",
        "approve booking",
        "confirm booking"
    ]):
        result["decision"] = "APPROVE_ACTION"
        result["decision_target"] = (
            "bill_payment"
            if "payment" in normalized
            else "travel_booking"
        )
        result["summary"] = "User explicitly approved a protected action."
        return result

    # 3. Reject proposed plan.
    if any(phrase in normalized for phrase in [
        "reject this plan",
        "reject the plan",
        "i reject",
        "don't proceed",
        "do not proceed"
    ]):
        result["decision"] = "REJECT_PLAN"
        result["summary"] = "User rejected the proposed plan."
        return result

    # 4. Accept proposed plan.
    plan_was_discussed = any(
        "plan" in message or "proceed" in message
        for message in previous_messages
    )

    if any(phrase in normalized for phrase in [
        "yes, proceed",
        "accept this plan",
        "accept the plan",
        "i accept",
        "proceed with the plan"
    ]):
        if plan_was_discussed:
            result["decision"] = "ACCEPT_PLAN"
            result["summary"] = "User accepted the proposed plan."
        else:
            result["decision"] = "UNKNOWN"
            result["needs_clarification"] = True
            result["clarification_question"] = (
                "There is no identifiable pending plan to accept."
            )
        return result

    # 5. Remove a task from a pending plan (only during active plan negotiation or explicit "from plan").
    plan_awaiting_decision = any(
        phrase in last_assistant_message
        for phrase in (
            "proposed plan",
            "accept this plan",
            "would you like to proceed",
            "waiting for your permission",
            "approve or reject",
        )
    )
    if (
        "remove" in normalized
        and ("reminder" in normalized or "task" in normalized)
        and (
            plan_awaiting_decision
            or any(p in normalized for p in ("from the plan", "from this plan", "from plan"))
        )
        and "delete " not in normalized
    ):
        result["decision"] = "REMOVE_TASK"
        result["decision_target"] = (
            "bill_reminder"
            if "reminder" in normalized
            else None
        )
        result["summary"] = "User requested task removal."
        return result

    # 6. Modify an existing plan (including contextual "Move that to tomorrow.").
    if re.search(r"\b(?:move|reschedule|push)\s+(?:that|it|the\s+reminder|this)\b", normalized):
        if not prior_history:
            result["decision"] = "UNKNOWN"
            result["needs_clarification"] = True
            result["clarification_question"] = (
                "Which reminder or task would you like me to move or reschedule?"
            )
            return result

        dates = extract_all_dates(text)
        target_date = dates[0]["date"] if dates else None
        if target_date is None and "tomorrow" in normalized:
            target_date = (datetime.now(TIMEZONE).date() + timedelta(days=1)).isoformat()

        if not target_date:
            result["decision"] = "UNKNOWN"
            result["needs_clarification"] = True
            result["clarification_question"] = "What date would you like me to move it to?"
            return result

        result["decision"] = "MODIFY_PLAN"
        result["decision_target"] = "bill_reminder"
        result["modifications"] = {
            "reminder_date": target_date,
            "target_date": target_date,
        }
        result["summary"] = f"User requested moving the reminder/task to {target_date}."
        return result

    if any(word in normalized for word in [
        "change",
        "modify",
        "update",
        "instead"
    ]):
        result["decision"] = "MODIFY_PLAN"

        if "reminder" in normalized:
            result["decision_target"] = "bill_reminder"
            days = extract_reminder_days(normalized) or 3
            result["modifications"] = {
                "reminder_offset": f"{days} days before"
            }

        result["summary"] = "User requested a plan modification."
        return result

    # 7. Multi-turn missing manual bill info clarifications (due date or amount).
    if "what is the due date for this" in last_assistant_message:
        dates = extract_all_dates(text)
        due_date = dates[0]["date"] if dates else parse_due_date(text)
        if due_date:
            hist_ctx = _resolve_bill_context_from_history(prior_history)
            category = hist_ctx["category"]
            if category == "utility":
                cat_from_q = extract_bill_category(last_assistant_message)
                if cat_from_q != "utility":
                    category = cat_from_q
            return _build_manual_bill_response(
                category=category,
                provider=hist_ctx["provider"],
                amount=hist_ctx["amount"],
                currency=hist_ctx["currency"],
                due_date=due_date,
                wants_reminder=hist_ctx["wants_reminder"],
                reminder_date=None,
                remind_before_days=hist_ctx["remind_before_days"],
            )

    if "save the bill without an amount" in last_assistant_message:
        hist_ctx = _resolve_bill_context_from_history(prior_history)
        amount, currency = extract_amount_and_currency(text)
        if amount is None:
            # Plain number reply like "2500"
            plain_num = re.fullmatch(r"\s*([0-9][0-9,]*(?:\.\d{1,2})?)\s*", text)
            if plain_num:
                val = float(plain_num.group(1).replace(",", ""))
                if val > 0:
                    amount = round(val, 2)
        allow_no_amount = any(
            p in normalized
            for p in ("without an amount", "without amount", "no amount", "skip", "yes")
        )
        if amount is not None or allow_no_amount:
            due_date = hist_ctx["due_date"]
            reminder_date = hist_ctx["reminder_date"]
            if not due_date:
                q_dates = extract_all_dates(last_assistant_message)
                due_date = q_dates[0]["date"] if q_dates else None
            category = hist_ctx["category"]
            if category == "utility":
                cat_from_q = extract_bill_category(last_assistant_message)
                if cat_from_q != "utility":
                    category = cat_from_q
            return _build_manual_bill_response(
                category=category,
                provider=hist_ctx["provider"],
                amount=amount,
                currency=currency,
                due_date=due_date,
                wants_reminder=hist_ctx["wants_reminder"],
                reminder_date=reminder_date,
                remind_before_days=hist_ctx["remind_before_days"],
                allow_missing_amount=allow_no_amount and amount is None,
            )

    # 7b. Multi-turn due-date follow-up for a reminder when no saved bill matched.
    if (
        "couldn't find a saved unpaid" in last_assistant_message
        or "what is the bill due date" in last_assistant_message
    ):
        dates = extract_all_dates(text)
        due_date = dates[0]["date"] if dates else parse_due_date(text)
        if due_date:
            hist_ctx = _resolve_bill_context_from_history(prior_history)
            category = hist_ctx["category"]
            provider = hist_ctx["provider"] or category.upper()
            eff_days = hist_ctx["remind_before_days"] or 3
            rem_date = (date.fromisoformat(due_date) - timedelta(days=eff_days)).isoformat()
            result["decision"] = "NEW_REQUEST"
            result["summary"] = f"Schedule {category} bill reminder"
            result["tasks"] = [{
                "intent": "bill_reminder",
                "details": {
                    "provider": provider,
                    "bill_type": category,
                    "due_date": due_date,
                    "reminder_date": rem_date,
                    "remind_before_days": eff_days,
                },
            }]
            return result

    # 7c. Multi-turn confirmation after an ambiguous-statement clarification or read-only lookup
    # ("Yes" to reminder offer, "Check saved bill", "Add it", "Save it", "Set a reminder").
    ambiguous_prompt_asked = any(
        phrase in last_assistant_message
        for phrase in (
            "what would you like me to do",
            "would you like me to check your saved bill",
            "would you like a reminder before the due date",
            "would you like to add it or set a reminder",
            "would you like to add a new bill or set a reminder",
            "would you like a reminder or to add a newer bill",
        )
    )
    if ambiguous_prompt_asked:
        hist_ctx = _resolve_bill_context_from_history(prior_history)
        cat = hist_ctx["category"]
        prov = hist_ctx["provider"]
        is_affirmative = bool(
            re.fullmatch(
                r"(?:yes(?:\s+please)?|yeah|yep|sure|ok|okay|please|yes,\s*please|yes\s+do\s+that)\.?!?",
                normalized,
            )
        )
        is_negative = bool(
            re.fullmatch(
                r"(?:no(?:\s+thanks)?|nope|not\s+now|no,\s*thanks)\.?!?",
                normalized,
            )
        )
        if is_negative:
            result["decision"] = "UNKNOWN"
            result["needs_clarification"] = True
            result["clarification_question"] = (
                "Okay, I won't schedule or add anything right now. Let me know if you need help with your bills later!"
            )
            return result
        if re.search(r"\b(?:add|save|record|log|enter)\b", normalized):
            amt, curr = extract_amount_and_currency(text)
            if amt is None:
                amt = hist_ctx["amount"]
                curr = hist_ctx["currency"]
            dates = extract_all_dates(text)
            due_date, rem_date = _assign_due_and_reminder_dates(text, dates)
            if not due_date and "you don't have any saved" not in last_assistant_message:
                due_date = hist_ctx["due_date"]
            return _build_manual_bill_response(
                category=cat,
                provider=prov,
                amount=amt,
                currency=curr,
                due_date=due_date,
                wants_reminder=any(w in normalized for w in ("remind", "reminder")),
                reminder_date=rem_date,
                remind_before_days=extract_reminder_days(normalized),
            )
        if re.search(r"\b(?:check|show|due\s+date|saved)\b", normalized) and (
            not extract_bill_provider(text) or "saved" in normalized
        ) and not re.search(r"\b(?:remind|reminder)\b", normalized):
            qtype = "due_date" if (cat != "utility" or "due" in normalized) else "upcoming"
            details: dict = {
                "query_type": qtype,
                "bill_query_type": qtype,
            }
            if cat != "utility":
                details["category"] = cat
                details["bill_type"] = cat
            result["decision"] = "NEW_REQUEST"
            result["summary"] = "Check saved bill and due date from local storage"
            result["tasks"] = [{
                "intent": "bill_query",
                "details": details,
            }]
            return result
        if re.search(r"\b(?:remind|reminder)\b", normalized) or (
            is_affirmative and "would you like a reminder" in last_assistant_message
        ):
            dates = extract_all_dates(text)
            due_date = dates[0]["date"] if dates else hist_ctx["due_date"]
            eff_days = extract_reminder_days(normalized) or 3
            rem_details: dict = {
                "bill_type": cat,
                "category": cat,
                "remind_before_days": eff_days,
            }
            if prov:
                rem_details["provider"] = prov
            if due_date:
                rem_details["due_date"] = due_date
            result["decision"] = "NEW_REQUEST"
            result["summary"] = f"Schedule reminder for {cat} bill"
            result["tasks"] = [{
                "intent": "bill_reminder",
                "details": rem_details,
            }]
            return result

    # 7d. Multi-turn date clarification for task creation / general reminders
    # (e.g. assistant asked "Which day next week would you like me to schedule ...").
    if (
        "would you like me to schedule \"" in last_assistant_message
        or any(
            phrase in last_assistant_message
            for phrase in (
                "which day next week",
                "which day this weekend",
                "which day this week",
                "which date next month",
            )
        )
    ):
        task_ctx = _recover_task_context_from_history(prior_history, last_assistant_raw)
        if task_ctx is not None:
            resolved_date, err_msg = resolve_date_reply_within_range(
                text,
                range_start=task_ctx.get("date_range_start"),
                range_end=task_ctx.get("date_range_end"),
            )
            if resolved_date:
                date_payload = {
                    "due_date": resolved_date,
                    "date_range_start": task_ctx.get("date_range_start"),
                    "date_range_end": task_ctx.get("date_range_end"),
                    "relative_date_label": task_ctx.get("relative_date_label"),
                }
                return _build_task_or_reminder_analysis(
                    intent=task_ctx["intent"],
                    title=task_ctx["title"],
                    date_info=date_payload,
                )
            if err_msg:
                result["decision"] = "UNKNOWN"
                result["needs_clarification"] = True
                result["clarification_question"] = err_msg
                return result

    # 7e. Multi-turn disambiguation selection for bill / reminder / task deletion & cancellation.
    if any(
        phrase in last_assistant_message
        for phrase in (
            "which bill would you like me to delete",
            "which reminder would you like me to cancel",
            "which task would you like me to remove",
            "which bill would you like to delete",
            "[bill id:",
            "[reminder id:",
            "[task id:",
        )
    ):
        resolved_sel = _resolve_deletion_selection_reply(text, prior_history, last_assistant_raw)
        if resolved_sel is not None:
            return resolved_sel

    # 8. Recognize local read-only bill queries BEFORE lookup/provider clarification fallbacks
    # so questions like "Which of my bills is due first?" are never treated as provider names.
    local_query = extract_local_bill_query(text)
    if local_query is not None:
        local_query_type, local_query_cat = local_query
        details = {
            "query_type": local_query_type,
            "bill_query_type": local_query_type,
        }
        if local_query_cat:
            details["category"] = local_query_cat
            details["bill_type"] = local_query_cat
        result["decision"] = "NEW_REQUEST"
        result["summary"] = "Retrieve user's persisted local bills"
        result["tasks"] = [{
            "intent": "bill_query",
            "details": details,
        }]
        return result

    # 8b. Resolve contextual pronoun reminders ("Remind me about it.") using conversation history.
    is_contextual_pronoun_reminder = (
        any(w in normalized for w in ("remind", "reminder"))
        and re.search(r"\b(?:it|that|this)\b", normalized)
        and extract_amount_and_currency(text)[0] is None
        and not re.search(r"\b(?:save|add|record|log|enter|create|check|fetch)\b", normalized)
        and (
            re.search(r"\b(?:about|regarding|for|on)\s+(?:it|that|this)\b", normalized)
            or extract_bill_category(text) == "utility"
        )
    )
    if is_contextual_pronoun_reminder:
        direct_cat = extract_bill_category(text)
        hist_ctx = _resolve_bill_context_from_history(prior_history)
        resolved_cat = direct_cat if direct_cat != "utility" else hist_ctx["category"]
        if resolved_cat != "utility" or hist_ctx["prior_user_text"] or hist_ctx["provider"]:
            resolved_prov = extract_bill_provider(text) or hist_ctx["provider"]
            dates = extract_all_dates(text)
            due_date = dates[0]["date"] if dates else hist_ctx["due_date"]
            eff_days = extract_reminder_days(normalized) or 3
            details = {
                "bill_type": resolved_cat,
                "category": resolved_cat,
                "remind_before_days": eff_days,
            }
            if resolved_prov:
                details["provider"] = resolved_prov
            if due_date:
                details["due_date"] = due_date
            result["decision"] = "NEW_REQUEST"
            result["summary"] = f"Schedule reminder for {resolved_cat} bill from conversation context"
            result["tasks"] = [{
                "intent": "bill_reminder",
                "details": details,
            }]
            return result
        if not prior_history:
            result["decision"] = "UNKNOWN"
            result["needs_clarification"] = True
            result["clarification_question"] = (
                "What would you like me to remind you about, and when is it due?"
            )
            return result

    # 9. Recognize a due-date reply after an unavailable external bill lookup.
    previous_lookup_blocked = any(
        "no dependent reminder was scheduled" in message
        for message in previous_messages
    )

    if previous_lookup_blocked:
        due_date = parse_due_date(text)
        if not due_date:
            dates = extract_all_dates(text)
            due_date = dates[0]["date"] if dates else None

        if due_date:
            original_request = ""

            for message in history:
                if message.get("role") == "user":
                    content = str(message.get("content", "")).lower()

                    if "bill" in content or "remind" in content:
                        original_request = content

            provider = extract_bill_provider(original_request)
            reminder_days = extract_reminder_days(original_request) or 3

            result["decision"] = "NEW_REQUEST"
            result["summary"] = "User supplied a bill due date."
            result["tasks"] = [{
                "intent": "bill_reminder",
                "details": {
                    "provider": provider,
                    "bill_type": "electricity",
                    "due_date": due_date,
                    "remind_before_days": reminder_days,
                }
            }]

            return result

    # 9. Existing provider clarification.
    clarification_expected = any(
        phrase in last_assistant_message
        for phrase in [
            "which provider",
            "electricity provider",
            "what provider",
            "please provide the provider",
            "which electricity company"
        ]
    )

    if clarification_expected and is_valid_provider_clarification(text):
        result["decision"] = "ANSWER_CLARIFICATION"
        result["summary"] = "User answered a pending clarification."
        result["tasks"] = [{
            "intent": "bill_status",
            "details": {
                "provider": text
            }
        }]
        return result

    # 9b. Detect multi-action or single-action deletion, cancellation & removal requests
    # BEFORE generic task/bill fallbacks so "Delete my old electricity bill, cancel its
    # reminder, and remove the related payment task." never falls through or calls BESCOM.
    deletion_match = _extract_deletion_cancellation_tasks(text)
    if deletion_match is not None:
        return deletion_match

    # 9c. Detect natural-language task creation & non-bill reminders BEFORE bill fallback
    # so "Create a task to pay my electricity bill on December 20." never triggers bill_status.
    task_match = _extract_explicit_task_or_reminder(text)
    if task_match is not None:
        return _build_task_or_reminder_analysis(
            intent=task_match["intent"],
            title=task_match["title"],
            date_info=task_match["date_info"],
        )

    # 10. Detect manual bill entry vs external bill lookup vs standalone reminder.
    bill_related = any(word in normalized for word in [
        "bill",
        "electricity",
        "internet",
        "water",
        "gas",
        "bescom",
        "tneb",
        "payment",
    ])

    if bill_related:
        ambiguous_prompt = detect_ambiguous_bill_statement(text)
        if ambiguous_prompt is not None:
            result["decision"] = "UNKNOWN"
            result["summary"] = "Ambiguous or conversational bill message requires user clarification."
            result["needs_clarification"] = True
            result["clarification_question"] = ambiguous_prompt
            return result

        amount, currency = extract_amount_and_currency(text)
        dates = extract_all_dates(text)
        due_date, reminder_date = _assign_due_and_reminder_dates(text, dates)
        category = extract_bill_category(text)
        provider = extract_bill_provider(text)
        wants_reminder = any(w in normalized for w in ("remind", "reminder"))
        reminder_days = extract_reminder_days(normalized)
        has_hedge = _has_uncertainty_hedge(normalized)

        explicit_lookup = any(
            phrase in normalized
            for phrase in (
                "check ",
                "check my",
                "fetch ",
                "find my outstanding",
                "outstanding bill",
                "bill status",
                "latest electricity bill",
                "latest bill",
            )
        )
        explicit_save_verb = bool(
            re.search(
                r"\b(?:add|save|record|log|enter|create)\s+"
                r"(?:(?:my|a|an|the|this|new)\s+){0,3}"
                r"(?:[\w]+\s+)?bills?\b",
                normalized,
            )
            or any(
                phrase in normalized
                for phrase in (
                    "save ",
                    "save it",
                    "save this",
                    "record ",
                    "add it",
                    "add this",
                    "add my ",
                    "log my ",
                    "i have a ",
                    "i have an ",
                )
            )
            or (
                not has_hedge
                and re.search(
                    r"\b(?:want|would like|'d like|need)\s+to\s+(?:add|save|record|log|enter|create)\b",
                    normalized,
                )
            )
        )
        # Only treat descriptive "bill is ..." phrasing as manual entry when an amount or due date
        # is also supplied (never for casual sentences like "my water bill is usually high").
        explicit_manual_phrase = explicit_save_verb or (
            (amount is not None or due_date is not None)
            and not re.search(r"\bbill is due\b", normalized)
            and any(
                phrase in normalized
                for phrase in (
                    "my electricity bill is",
                    "my internet bill is",
                    "my water bill is",
                    "my gas bill is",
                    "bill is ",
                    "bill of ",
                )
            )
        )

        # Manual bill entry whenever user provides an amount or explicitly expresses add/save intent
        # (and is not requesting an external lookup or hedging).
        is_manual_bill = (amount is not None or explicit_manual_phrase) and not explicit_lookup and not has_hedge

        if is_manual_bill:
            return _build_manual_bill_response(
                category=category,
                provider=provider,
                amount=amount,
                currency=currency,
                due_date=due_date,
                wants_reminder=wants_reminder,
                reminder_date=reminder_date,
                remind_before_days=reminder_days,
            )

        # Pure standalone reminder with explicit due date and no lookup verb (e.g. "Remind me to pay electricity bill on December 20.")
        if wants_reminder and due_date and not explicit_lookup:
            resolved_provider = provider or category.upper()
            eff_days = reminder_days if reminder_days is not None else 3
            rem_date = reminder_date or (
                date.fromisoformat(due_date) - timedelta(days=eff_days)
            ).isoformat()
            result["decision"] = "NEW_REQUEST"
            result["summary"] = f"Schedule {category} bill reminder"
            result["tasks"] = [{
                "intent": "bill_reminder",
                "details": {
                    "provider": resolved_provider,
                    "bill_type": category,
                    "due_date": due_date,
                    "reminder_date": rem_date,
                    "remind_before_days": eff_days,
                },
            }]
            return result

        # Reminder referencing a saved bill without restating due date (e.g. "Remind me three days before my electricity bill is due.")
        if wants_reminder and not due_date and not explicit_lookup:
            eff_days = reminder_days if reminder_days is not None else 3
            result["decision"] = "NEW_REQUEST"
            result["summary"] = f"Schedule reminder for saved {category} bill"
            details: dict = {
                "bill_type": category,
                "category": category,
                "remind_before_days": eff_days,
            }
            if provider:
                details["provider"] = provider
            result["tasks"] = [{
                "intent": "bill_reminder",
                "details": details,
            }]
            return result

        # External bill lookup path (e.g. "Check my BESCOM bill.", "Fetch my latest electricity bill.")
        tasks = []
        if explicit_lookup or any(w in normalized for w in ("check", "status", "due", "amount", "bill")):
            tasks.append({
                "intent": "bill_status",
                "details": {
                    "provider": provider,
                    "bill_type": category,
                }
            })

        if wants_reminder:
            tasks.append({
                "intent": "bill_reminder",
                "details": {
                    "provider": provider,
                    "bill_type": category,
                    "remind_before_days": reminder_days if reminder_days is not None else 3,
                }
            })

        if tasks:
            result["decision"] = "NEW_REQUEST"
            result["summary"] = f"User wants to manage their {category} bill."
            result["tasks"] = tasks

            if not provider:
                result["needs_clarification"] = True
                result["clarification_question"] = (
                    "Which electricity provider do you use?"
                )

            return result

    # 11. Unsupported or ambiguous request.
    result["decision"] = "UNKNOWN"
    result["summary"] = "Unable to determine the request locally."
    result["needs_clarification"] = True
    result["clarification_question"] = (
        "Could you explain what you would like LifeAdmin to do?"
    )

    return result


def validate_result(result):
    if not isinstance(result, dict):
        raise ValueError("Invalid intent response.")

    allowed_decisions = {
        "NEW_REQUEST",
        "ANSWER_CLARIFICATION",
        "ACCEPT_PLAN",
        "REJECT_PLAN",
        "MODIFY_PLAN",
        "REMOVE_TASK",
        "CANCEL_WORKFLOW",
        "APPROVE_ACTION",
        "UNKNOWN"
    }

    normalized = dict(result)
    if normalized.get("decision") not in allowed_decisions:
        normalized["decision"] = "UNKNOWN"

    if not isinstance(normalized.get("tasks"), list):
        raise ValueError("Invalid tasks structure.")

    if not isinstance(normalized.get("modifications"), dict):
        normalized["modifications"] = {}

    try:
        validated = GeminiIntentResponse.model_validate(normalized)
    except ValidationError as exc:
        raise ValueError(f"Intent response failed Pydantic validation: {exc}") from exc

    return normalize_intent_payload(validated)


def _is_development_mode() -> bool:
    if DEVELOPMENT_MODE != _INITIAL_DEVELOPMENT_MODE:
        return bool(DEVELOPMENT_MODE)
    return os.getenv("DEVELOPMENT_MODE", "false").strip().lower() == "true"


def _postprocess_task_dates(
    user_text: str,
    conversation_history: list[dict] | None,
    validated: dict,
) -> dict:
    """Enforce deterministic date-range safety & multi-turn day recovery on LLM results."""
    tasks = validated.get("tasks") or []
    task_items = [t for t in tasks if t.get("intent") in {"create_task", "create_reminder"}]

    date_info = resolve_relative_date_expression(user_text)
    if task_items and date_info.get("is_range"):
        first = task_items[0]
        details = first.get("details") or {}
        title = (
            details.get("title")
            or details.get("task_title")
            or details.get("description")
            or _clean_task_title(user_text, date_info.get("matched_span"))
        )
        return validate_result(
            _build_task_or_reminder_analysis(
                intent=first["intent"],
                title=title,
                date_info=date_info,
            )
        )

    history = conversation_history or []
    prior_history = (
        history[:-1]
        if history
        and history[-1].get("role") == "user"
        and str(history[-1].get("content", "")).strip() == user_text.strip()
        else history
    )
    last_assistant_raw = ""
    for msg in reversed(prior_history):
        if msg.get("role") == "assistant":
            last_assistant_raw = str(msg.get("content", ""))
            break

    last_l = last_assistant_raw.lower()
    if (
        (validated.get("decision") in {"ANSWER_CLARIFICATION", "UNKNOWN"} or not task_items)
        and (
            "would you like me to schedule \"" in last_l
            or any(
                p in last_l
                for p in (
                    "which day next week",
                    "which day this weekend",
                    "which day this week",
                    "which date next month",
                )
            )
        )
    ):
        ctx = _recover_task_context_from_history(prior_history, last_assistant_raw)
        if ctx is not None:
            resolved_date, err_msg = resolve_date_reply_within_range(
                user_text,
                range_start=ctx.get("date_range_start"),
                range_end=ctx.get("date_range_end"),
            )
            if resolved_date:
                return validate_result(
                    _build_task_or_reminder_analysis(
                        intent=ctx["intent"],
                        title=ctx["title"],
                        date_info={
                            "due_date": resolved_date,
                            "date_range_start": ctx.get("date_range_start"),
                            "date_range_end": ctx.get("date_range_end"),
                            "relative_date_label": ctx.get("relative_date_label"),
                        },
                    )
                )
            if err_msg:
                err_res = empty_result("UNKNOWN")
                err_res["needs_clarification"] = True
                err_res["clarification_question"] = err_msg
                return validate_result(err_res)

    if any(
        phrase in last_l
        for phrase in (
            "which bill would you like me to delete",
            "which reminder would you like me to cancel",
            "which task would you like me to remove",
            "[bill id:",
            "[reminder id:",
            "[task id:",
        )
    ):
        resolved_sel = _resolve_deletion_selection_reply(user_text, prior_history, last_assistant_raw)
        if resolved_sel is not None:
            return validate_result(resolved_sel)

    return validated


async def detect_intent(
    user_text: str,
    conversation_history: list[dict] | None = None
) -> dict:

    if not user_text or not user_text.strip():
        raise ValueError("User request cannot be empty.")

    if _is_development_mode():
        return validate_result(
            local_detect_intent(
                user_text,
                conversation_history
            )
        )

    provider = get_gemini_provider()
    result = await provider.detect_intent(
        user_text=user_text,
        conversation_history=conversation_history,
    )
    return _postprocess_task_dates(
        user_text,
        conversation_history,
        validate_result(result),
    )
