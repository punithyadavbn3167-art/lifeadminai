"""Inline ChatApp permission prompt, workflow details, and execution card."""

from __future__ import annotations

from typing import Any

import streamlit as st

from api_client import APIError, LifeAdminAPIClient
from components.utils import (
    escape_html,
    format_datetime_full,
    format_due_date_pretty,
    format_task_description,
    format_time_short,
    render_html,
    robot_avatar_data_uri,
    status_badge_class,
)


def render_chat_proposal_bubble(
    intro_text: str,
    timestamp: str | None,
    workflow: dict[str, Any],
    api_client: LifeAdminAPIClient,
    user_id: str,
    conversation_id: str,
    key_prefix: str,
) -> None:
    """Render an AI bubble containing the inset Reminder/Plan Details box and Approve/Reject buttons inside it."""
    wf_id = workflow.get("workflow_id", "")
    wf_status = workflow.get("status", "UNKNOWN")
    plan = workflow.get("plan") or {}
    decision_status = plan.get("decision_status", "UNKNOWN")
    tasks = plan.get("tasks") or []
    is_pending = (
        decision_status == "PENDING_ACCEPTANCE"
        and wf_status == "AWAITING_PLAN_ACCEPTANCE"
    )

    robot_uri = robot_avatar_data_uri()
    first_task = tasks[0] if tasks else {}
    first_intent = first_task.get("intent")
    is_single_reminder = len(tasks) == 1 and first_intent in {"bill_reminder", "create_reminder"}
    is_single_task = len(tasks) == 1 and first_intent in {"create_task", "add_task"}
    time_label = format_time_short(timestamp)

    if is_single_task:
        entities = first_task.get("entities") or first_task.get("details") or {}
        title = entities.get("title") or entities.get("task_title") or format_task_description(first_task)
        due_pretty = format_due_date_pretty(entities.get("due_date"))
        detail_html = render_html(f"""
        <div class="la-detail-box">
          <div class="la-detail-header"><span>📋</span><span>Task Details</span></div>
          <div class="la-detail-row"><span>📝</span><span><strong>Task:</strong> {escape_html(title)}</span></div>
          <div class="la-detail-row"><span>📅</span><span><strong>Due Date:</strong> {escape_html(due_pretty)}</span></div>
        </div>
        """)
        ask_question = "Would you like to save this task?"
    elif is_single_reminder:
        entities = first_task.get("entities") or first_task.get("details") or {}
        task_name = format_task_description(first_task)
        due_pretty = format_due_date_pretty(entities.get("due_date") or entities.get("reminder_date"))
        if first_intent == "create_reminder":
            detail_html = render_html(f"""
            <div class="la-detail-box">
              <div class="la-detail-header"><span>🔔</span><span>Reminder Details</span></div>
              <div class="la-detail-row"><span>📋</span><span><strong>Task:</strong> {escape_html(entities.get("title") or task_name)}</span></div>
              <div class="la-detail-row"><span>📅</span><span><strong>Scheduled Date:</strong> {escape_html(due_pretty)}</span></div>
            </div>
            """)
        else:
            interval = entities.get("reminder_interval", entities.get("remind_before_days", 3))
            timing_str = f"{interval} days before due date"
            provider = entities.get("provider")
            provider_row = (
                f'<div class="la-detail-row"><span>🏢</span><span><strong>Provider:</strong> {escape_html(provider)}</span></div>'
                if provider and provider != "ELECTRICITY"
                else ""
            )
            detail_html = render_html(f"""
            <div class="la-detail-box">
              <div class="la-detail-header"><span>⚡</span><span>Reminder Details</span></div>
              <div class="la-detail-row"><span>📋</span><span><strong>Task:</strong> {escape_html(task_name)}</span></div>
              <div class="la-detail-row"><span>📅</span><span><strong>Due Date:</strong> {escape_html(due_pretty)}</span></div>
              <div class="la-detail-row"><span>⏱️</span><span><strong>Timing:</strong> {escape_html(timing_str)}</span></div>
              {provider_row}
            </div>
            """)
        ask_question = "Would you like to create this reminder?"
    else:
        rows_html = []
        for idx, t in enumerate(tasks, start=1):
            t_desc = format_task_description(t)
            t_agent = t.get("specialist_agent", "agent")
            deps = t.get("depends_on") or []
            dep_note = f" • after {', '.join(deps)}" if deps else ""
            rows_html.append(
                f'<div class="la-detail-row"><span>📋</span><span><strong>{idx}. {escape_html(t_desc)}</strong> '
                f'<span style="color:#6B7280;font-size:0.78rem;">({escape_html(t_agent)}{escape_html(dep_note)})</span></span></div>'
            )
        detail_html = render_html(f"""
        <div class="la-detail-box">
          <div class="la-detail-header"><span>⚡</span><span>Plan Details</span></div>
          {''.join(rows_html)}
        </div>
        """)
        has_destructive = any(
            t.get("intent") in {"delete_bill", "cancel_reminder", "delete_task"}
            for t in tasks
        )
        ask_question = (
            "Would you like to confirm and execute these changes?"
            if has_destructive
            else "Would you like to approve and run this plan?"
        )

    # Two-column layout: Robot avatar on left, white WhatsApp bubble (with inline Approve/Reject) on right
    col_av, col_bub = st.columns([0.75, 8.5])
    with col_av:
        if robot_uri:
            st.markdown(
                render_html(
                    f'<img src="{robot_uri}" class="la-msg-avatar" alt="LifeAdmin AI" />'
                ),
                unsafe_allow_html=True,
            )

    with col_bub:
        with st.container(key=f"ai_proposal_bubble_{key_prefix}_{wf_id}"):
            if is_pending:
                inner_top = render_html(f"""
                <div class="la-msg-body">{escape_html(intro_text)}</div>
                {detail_html}
                <div class="la-ask-line">{escape_html(ask_question)}</div>
                """)
                st.markdown(inner_top, unsafe_allow_html=True)

                b_app, b_rej, b_ts = st.columns([1.35, 1.25, 2.0])
                with b_app:
                    if st.button(
                        "✓ Approve",
                        key=f"{key_prefix}_approve_{wf_id}",
                        type="primary",
                        help="Approve and run this planned workflow",
                        use_container_width=True,
                    ):
                        with st.spinner("Running approved plan..."):
                            try:
                                result = api_client.submit_workflow_decision(
                                    workflow_id=wf_id,
                                    decision="ACCEPT_PLAN",
                                )
                                api_client.sync_workflow_event(
                                    conversation_id=conversation_id,
                                    user_id=user_id,
                                    workflow_id=wf_id,
                                    client_message_id=f"wf-sync:{wf_id}:ACCEPT:{result.get('status')}",
                                )
                                st.rerun()
                            except APIError as err:
                                st.error(f"Approval failed: {err.message}")
                with b_rej:
                    if st.button(
                        "✕ Reject",
                        key=f"{key_prefix}_reject_{wf_id}",
                        help="Reject this plan without running any tasks",
                        use_container_width=True,
                    ):
                        with st.spinner("Rejecting plan..."):
                            try:
                                result = api_client.submit_workflow_decision(
                                    workflow_id=wf_id,
                                    decision="REJECT_PLAN",
                                )
                                api_client.sync_workflow_event(
                                    conversation_id=conversation_id,
                                    user_id=user_id,
                                    workflow_id=wf_id,
                                    client_message_id=f"wf-sync:{wf_id}:REJECT:{result.get('status')}",
                                )
                                st.rerun()
                            except APIError as err:
                                st.error(f"Rejection failed: {err.message}")
                with b_ts:
                    if time_label:
                        st.markdown(
                            f'<div class="la-msg-inline-footer" style="margin-top:14px;"><span>{escape_html(time_label)}</span></div>',
                            unsafe_allow_html=True,
                        )
            else:
                badge_cls = status_badge_class(wf_status)
                inner_done = render_html(f"""
                <div class="la-msg-body">{escape_html(intro_text)}</div>
                {detail_html}
                <div style="display:flex;justify-content:space-between;align-items:center;margin-top:6px;">
                  <span class="la-badge {badge_cls}">Status: {escape_html(wf_status)}</span>
                  <span style="font-size:0.72rem;color:#4B5563;">{escape_html(time_label)}</span>
                </div>
                """)
                st.markdown(inner_done, unsafe_allow_html=True)


def render_workflow_card(
    workflow: dict[str, Any],
    api_client: LifeAdminAPIClient,
    user_id: str,
    *,
    conversation_id: str | None = None,
    key_prefix: str = "wf",
    allow_actions: bool = True,
) -> None:
    """Render structured workflow card in the Workflows management view."""
    wf_id = workflow.get("workflow_id", "")
    wf_status = workflow.get("status", "UNKNOWN")
    plan = workflow.get("plan") or {}
    decision_status = plan.get("decision_status", "UNKNOWN")
    summary = plan.get("summary") or workflow.get("request_text") or "Proposed Workflow"
    tasks = plan.get("tasks") or []
    last_execution = plan.get("last_execution") or {}

    is_pending = (
        decision_status == "PENDING_ACCEPTANCE"
        and wf_status == "AWAITING_PLAN_ACCEPTANCE"
    )
    badge_cls = status_badge_class(wf_status)

    tasks_html_parts: list[str] = []
    for idx, task in enumerate(tasks, start=1):
        t_id = task.get("task_id", f"task_{idx}")
        t_status = task.get("status", "PENDING")
        t_badge = status_badge_class(t_status)
        t_agent = task.get("specialist_agent", "agent")
        t_desc = format_task_description(task)
        deps = task.get("depends_on") or []
        dep_text = f" • after {', '.join(deps)}" if deps else ""

        tasks_html_parts.append(
            render_html(f"""
            <div class="la-task-row">
              <div>
                <div class="la-task-title">{idx}. {escape_html(t_desc)}</div>
                <div class="la-task-meta">
                  <code>{escape_html(t_id)}</code> • {escape_html(t_agent)}{escape_html(dep_text)}
                </div>
              </div>
              <span class="la-badge {t_badge}">{escape_html(t_status)}</span>
            </div>
            """)
        )

    st.markdown(
        render_html(f"""
        <div class="la-wf-card">
          <div class="la-wf-header">
            <div>
              <div class="la-wf-title">⚡ {escape_html(summary)}</div>
              <div class="la-wf-sub">
                Workflow <code>{escape_html(wf_id[:8])}</code> • Decision: <strong>{escape_html(decision_status)}</strong>
                • {escape_html(format_datetime_full(workflow.get("updated_at")))}
              </div>
            </div>
            <span class="la-badge {badge_cls}">{escape_html(wf_status)}</span>
          </div>
          {''.join(tasks_html_parts) if tasks_html_parts else '<div class="la-task-meta">No tasks in plan.</div>'}
        </div>
        """),
        unsafe_allow_html=True,
    )

    if allow_actions and is_pending:
        col_approve, col_reject, _ = st.columns([1.3, 1.2, 3.0])
        with col_approve:
            if st.button("✓ Approve", key=f"{key_prefix}_approve_{wf_id}", type="primary", use_container_width=True):
                try:
                    result = api_client.submit_workflow_decision(workflow_id=wf_id, decision="ACCEPT_PLAN")
                    if conversation_id:
                        api_client.sync_workflow_event(
                            conversation_id=conversation_id,
                            user_id=user_id,
                            workflow_id=wf_id,
                            client_message_id=f"wf-sync:{wf_id}:ACCEPT:{result.get('status')}",
                        )
                    st.session_state["flash_success"] = f"Workflow `{wf_id[:8]}` status: {result.get('status')}"
                    st.rerun()
                except APIError as err:
                    st.error(err.message)
        with col_reject:
            if st.button("✕ Reject", key=f"{key_prefix}_reject_{wf_id}", use_container_width=True):
                try:
                    result = api_client.submit_workflow_decision(workflow_id=wf_id, decision="REJECT_PLAN")
                    if conversation_id:
                        api_client.sync_workflow_event(
                            conversation_id=conversation_id,
                            user_id=user_id,
                            workflow_id=wf_id,
                            client_message_id=f"wf-sync:{wf_id}:REJECT:{result.get('status')}",
                        )
                    st.session_state["flash_info"] = "Plan rejected."
                    st.rerun()
                except APIError as err:
                    st.error(err.message)

    exec_results = last_execution.get("results") or []
    if exec_results:
        with st.expander(f"Execution Details ({wf_status})", expanded=False):
            for item in exec_results:
                st.markdown(f"- **`{item.get('task_id')}`** — `{item.get('status')}`: {item.get('message', '')}")
                if item.get("reminder_id"):
                    st.caption(
                        f"Reminder `{item['reminder_id'][:12]}` queued for {item.get('scheduled_at')} "
                        f"• Notification: `{item.get('notification_status', 'NOT_SENT')}` (simulated/local queue)"
                    )
