"""Saved personal tasks view: Pending, Completed, and mark-complete actions."""

from __future__ import annotations

from typing import Any

import streamlit as st

from api_client import APIError, LifeAdminAPIClient
from components.utils import (
    escape_html,
    format_datetime_full,
    format_due_date_pretty,
    render_html,
    status_badge_class,
)


def _render_task_card(
    item: dict[str, Any],
    api_client: LifeAdminAPIClient,
    key_prefix: str,
) -> None:
    task_id = item["task_id"]
    title = item.get("title") or "Untitled task"
    status = (item.get("status") or "PENDING").upper()
    badge_cls = status_badge_class(status)
    due_date = item.get("due_date")
    due_pretty = format_due_date_pretty(due_date) if due_date else "—"
    created_label = format_datetime_full(item.get("created_at"))
    range_note = ""
    if item.get("relative_date_label") and item.get("date_range_start") and item.get("date_range_end"):
        range_note = (
            f" • Requested window: {escape_html(item['relative_date_label'])} "
            f"({escape_html(item['date_range_start'])} to {escape_html(item['date_range_end'])})"
        )

    st.markdown(
        render_html(f"""
        <div class="la-wf-card">
          <div class="la-wf-header">
            <div>
              <div class="la-wf-title">📋 {escape_html(title)}</div>
              <div class="la-wf-sub">
                Due Date: <strong>{escape_html(due_pretty)}</strong>
                {f' (<code>{escape_html(due_date)}</code>)' if due_date else ''}
                {range_note}
              </div>
            </div>
            <span class="la-badge {badge_cls}">{escape_html(status)}</span>
          </div>
          <div class="la-task-meta">
            Task ID: <code>{escape_html(task_id)}</code> • Created: {escape_html(created_label)}
            • User: <code>{escape_html(item.get("user_id"))}</code>
          </div>
        </div>
        """),
        unsafe_allow_html=True,
    )

    if status == "PENDING":
        if st.button(
            "✓ Mark Completed",
            key=f"complete_task_{key_prefix}_{task_id}",
            type="secondary",
        ):
            try:
                api_client.complete_task(task_id)
                st.session_state["task_flash"] = f'Marked "{title}" as completed.'
                st.rerun()
            except APIError as err:
                st.error(f"Could not complete task: {err.message}")


def render_tasks_view(api_client: LifeAdminAPIClient, user_id: str) -> None:
    col_head, col_ref = st.columns([6, 1.5])
    with col_head:
        st.subheader("📋 Saved Tasks")
        st.caption(
            "Personal tasks saved after your approval, scoped strictly to your account."
        )
    with col_ref:
        if st.button("🔄 Refresh", key="tasks_refresh_btn", use_container_width=True):
            st.rerun()

    flash = st.session_state.pop("task_flash", None)
    if flash:
        st.success(flash)

    try:
        data = api_client.list_tasks(limit=200)
        tasks = data.get("tasks") or []
    except APIError as err:
        st.error(f"Unable to load tasks: {err.message}")
        return

    pending = [t for t in tasks if (t.get("status") or "").upper() == "PENDING"]
    completed = [t for t in tasks if (t.get("status") or "").upper() == "COMPLETED"]

    m1, m2, m3 = st.columns(3)
    m1.metric("Pending", len(pending))
    m2.metric("Completed", len(completed))
    m3.metric("Total", len(tasks))

    tab_pending, tab_done = st.tabs([
        f"Pending ({len(pending)})",
        f"Completed ({len(completed)})",
    ])

    with tab_pending:
        if not pending:
            st.info(
                'No pending tasks saved yet. Ask in chat, e.g. "Add a task to renew my driving licence next week."'
            )
        else:
            for item in pending:
                _render_task_card(item, api_client, "pending")

    with tab_done:
        if not completed:
            st.info("No completed tasks yet.")
        else:
            for item in completed:
                _render_task_card(item, api_client, "done")
