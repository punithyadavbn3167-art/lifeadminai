"""Reminders management view: Upcoming, Overdue, Completed, Delivery History, and Creation."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import streamlit as st

from api_client import APIError, LifeAdminAPIClient
from components.utils import (
    DISPLAY_TZ,
    escape_html,
    format_datetime_full,
    parse_iso_datetime,
    render_html,
    status_badge_class,
)


def _classify_reminder(reminder: dict[str, Any], now: datetime) -> str:
    status = (reminder.get("status") or "").upper()
    if status in {"COMPLETED", "CANCELLED"}:
        return "COMPLETED"

    scheduled_dt = parse_iso_datetime(reminder.get("scheduled_at"))
    if status in {"READY_TO_NOTIFY", "RETRY_WAIT", "FAILED", "BLOCKED"}:
        return "OVERDUE"
    if scheduled_dt is not None and scheduled_dt <= now:
        return "OVERDUE"
    return "UPCOMING"


def _render_reminder_card(
    rem: dict[str, Any],
    api_client: LifeAdminAPIClient,
    key_prefix: str,
) -> None:
    rem_id = rem["reminder_id"]
    status = rem.get("status", "UNKNOWN")
    badge_cls = status_badge_class(status)
    provider = rem.get("provider", "Provider")
    due_date = rem.get("due_date", "—")
    scheduled_at = format_datetime_full(rem.get("scheduled_at"))
    remind_days = rem.get("remind_before_days", "—")
    attempts = rem.get("delivery_attempts", 0)
    last_error = rem.get("last_error")

    title_text = (
        f"🔔 {escape_html(provider)}"
        if not rem.get("bill_id") and remind_days == 0
        else f"🔔 {escape_html(provider)} Bill Reminder"
    )
    st.markdown(
        render_html(f"""
        <div class="la-wf-card">
          <div class="la-wf-header">
            <div>
              <div class="la-wf-title">{title_text}</div>
              <div class="la-wf-sub">
                Due: <strong>{escape_html(due_date)}</strong> • Scheduled: <strong>{escape_html(scheduled_at)}</strong>
                • Lead time: {escape_html(remind_days)} day(s) • Attempts: {escape_html(attempts)}
              </div>
              {f'<div class="la-wf-sub" style="color:#991B1B;">Last note: {escape_html(last_error)}</div>' if last_error else ''}
            </div>
            <span class="la-badge {badge_cls}">{escape_html(status)}</span>
          </div>
          <div class="la-task-meta">
            Reminder ID: <code>{escape_html(rem_id[:12])}</code> • User: <code>{escape_html(rem.get("user_id"))}</code>
            • Notification channel: <strong>Simulated / Local Queue (no real WhatsApp message sent)</strong>
          </div>
        </div>
        """),
        unsafe_allow_html=True,
    )

    c1, c2, c3 = st.columns([1.4, 1.4, 3.2])
    with c1:
        if status != "COMPLETED":
            if st.button("✓ Mark Completed", key=f"{key_prefix}_done_{rem_id}", use_container_width=True):
                try:
                    api_client.complete_reminder(rem_id)
                    st.session_state["rem_flash"] = f"Reminder `{rem_id[:8]}` marked COMPLETED."
                    st.rerun()
                except APIError as err:
                    st.error(f"Could not complete reminder: {err.message}")
    with c2:
        show_hist = st.button("📜 Delivery History", key=f"{key_prefix}_hist_{rem_id}", use_container_width=True)

    if show_hist:
        try:
            hist = api_client.get_reminder_history(rem_id)
            attempts_list = hist.get("history") or []
            if not attempts_list:
                st.caption("No notification delivery attempts recorded yet (status: NOT_SENT).")
            else:
                for item in attempts_list:
                    st.markdown(
                        f"- Attempt #{item.get('attempt_number')} • Provider: `{item.get('provider')}` "
                        f"• Status: `{item.get('status')}` • {item.get('message') or item.get('error') or ''}"
                    )
        except APIError as err:
            st.error(f"Could not load history: {err.message}")


def render_reminders_view(api_client: LifeAdminAPIClient, user_id: str) -> None:
    """Render Upcoming, Overdue, Completed reminders and Create Reminder form."""
    top_col, worker_col, refresh_col = st.columns([4, 1.8, 1])
    with top_col:
        st.subheader("🔔 Reminders")
        st.caption("Scheduled in Asia/Kolkata • Backed by SQLite reminder queue & worker")
    with worker_col:
        if st.button("▶ Run Due Worker", key="rem_run_worker", use_container_width=True):
            try:
                worker_res = api_client.process_due_reminders()
                delivery = worker_res.get("delivery") or {}
                st.session_state["rem_worker_res"] = (
                    f"Worker checked at {worker_res.get('checked_at')}: "
                    f"newly ready={worker_res.get('newly_ready_count', 0)}, "
                    f"simulated={delivery.get('simulated_count', 0)}, "
                    f"blocked={delivery.get('blocked_count', 0)}, "
                    f"failed={delivery.get('failed_count', 0)}, "
                    f"real_notifications_sent={delivery.get('real_notifications_sent', 0)}"
                )
                st.rerun()
            except APIError as err:
                st.error(f"Worker run failed: {err.message}")
    with refresh_col:
        if st.button("↻ Refresh", key="rem_refresh", use_container_width=True):
            st.rerun()

    st.markdown(
        render_html("""
        <div class="la-notice-sim">
          <strong>Simulated Notification Delivery Mode:</strong> Reminders are persisted in SQLite and processed by the
          background worker. Delivery attempts are <strong>simulated / dry-run only</strong> — zero real WhatsApp or SMS messages are sent.
        </div>
        """),
        unsafe_allow_html=True,
    )

    if st.session_state.get("rem_flash"):
        st.success(st.session_state.pop("rem_flash"))
    if st.session_state.get("rem_worker_res"):
        st.info(st.session_state.pop("rem_worker_res"))

    try:
        resp = api_client.list_reminders(
            user_id=user_id,
            limit=100,
        )
        reminders = resp.get("reminders") or []
    except APIError as err:
        st.error(f"Unable to load reminders: {err.message}")
        return

    now = datetime.now(DISPLAY_TZ)
    upcoming = [r for r in reminders if _classify_reminder(r, now) == "UPCOMING"]
    overdue = [r for r in reminders if _classify_reminder(r, now) == "OVERDUE"]
    completed = [r for r in reminders if _classify_reminder(r, now) == "COMPLETED"]

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Upcoming", len(upcoming))
    m2.metric("Overdue / Due", len(overdue))
    m3.metric("Completed", len(completed))
    m4.metric("Total", len(reminders))

    tab_up, tab_over, tab_comp, tab_create = st.tabs([
        f"Upcoming ({len(upcoming)})",
        f"Overdue ({len(overdue)})",
        f"Completed ({len(completed)})",
        "＋ Create Reminder",
    ])

    with tab_up:
        if not upcoming:
            st.info("No upcoming reminders scheduled.")
        else:
            for r in upcoming:
                _render_reminder_card(r, api_client, "up")

    with tab_over:
        if not overdue:
            st.info("No overdue or pending-delivery reminders.")
        else:
            for r in overdue:
                _render_reminder_card(r, api_client, "over")

    with tab_comp:
        if not completed:
            st.info("No completed reminders yet.")
        else:
            for r in completed:
                _render_reminder_card(r, api_client, "comp")

    with tab_create:
        st.markdown('<div class="la-panel-surface">', unsafe_allow_html=True)
        st.markdown("#### Schedule a Bill Reminder")
        st.caption("Uses the backend `schedule_bill_reminder` service and respects your saved notification time preference.")

        default_time = "09:00"
        try:
            prefs = api_client.get_preferences(user_id)
            for mem in prefs.get("memories") or []:
                if mem.get("category") == "preferences" and mem.get("memory_key") == "notification_time":
                    default_time = mem.get("memory_value") or "09:00"
                    break
        except APIError:
            pass

        with st.form("create_reminder_form"):
            col_a, col_b = st.columns(2)
            with col_a:
                provider = st.text_input("Provider", value="BESCOM", placeholder="e.g. BESCOM, TNEB")
                due_dt = st.date_input(
                    "Bill Due Date",
                    value=date.today() + timedelta(days=10),
                    min_value=date.today(),
                )
            with col_b:
                lead_days = st.number_input("Remind Days Before", min_value=1, max_value=90, value=3, step=1)
                notif_time = st.text_input(
                    "Notification Time (HH:MM or 8:00 AM)",
                    value=default_time,
                )

            submitted = st.form_submit_button("Schedule Reminder", type="primary")
            if submitted:
                if not provider.strip():
                    st.error("Provider name is required.")
                else:
                    try:
                        created = api_client.create_reminder(
                            user_id=user_id,
                            provider=provider.strip(),
                            due_date=due_dt.isoformat(),
                            remind_before_days=int(lead_days),
                            notification_time=notif_time.strip() or None,
                        )
                        st.session_state["rem_flash"] = (
                            f"Reminder queued ({created.get('reminder_id', '')[:8]}) for "
                            f"{created.get('scheduled_at')} • Notification status: "
                            f"{created.get('notification_status', 'NOT_SENT')} (simulated/local queue)"
                        )
                        st.rerun()
                    except APIError as err:
                        st.error(f"Could not create reminder: {err.message}")
        st.markdown("</div>", unsafe_allow_html=True)
