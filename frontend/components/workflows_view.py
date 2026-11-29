"""Workflows management and inspection view."""

from __future__ import annotations

from typing import Any

import streamlit as st

from api_client import APIError, LifeAdminAPIClient
from components.utils import format_datetime_full
from components.workflow_card import render_workflow_card


PENDING_STATUSES = {"AWAITING_PLAN_ACCEPTANCE"}
ACTIVE_STATUSES = {"EXECUTING", "IN_PROGRESS", "RUNNING", "NEEDS_USER_INPUT", "NEEDS_APPROVAL"}
COMPLETED_STATUSES = {"COMPLETED"}
FAILED_STATUSES = {"FAILED", "BLOCKED", "NEEDS_INTEGRATION", "NEEDS_RECONCILIATION", "REJECTED", "CANCELLED"}


def render_workflows_view(api_client: LifeAdminAPIClient, user_id: str) -> None:
    """Render Active, Pending Approval, Completed, Failed workflows and Workflow Details."""
    top_col, btn_col = st.columns([5, 1])
    with top_col:
        st.subheader("⚡ Workflows")
        st.caption(f"Showing workflows for user `{user_id}`")
    with btn_col:
        if st.button("↻ Refresh", key="wf_view_refresh", use_container_width=True):
            st.rerun()

    if st.session_state.get("flash_success"):
        st.success(st.session_state.pop("flash_success"))
    if st.session_state.get("flash_info"):
        st.info(st.session_state.pop("flash_info"))

    try:
        resp = api_client.list_workflows(
            user_id=user_id,
            limit=100,
        )
        workflows = resp.get("workflows") or []
    except APIError as err:
        st.error(f"Unable to load workflows: {err.message}")
        return

    pending_list = [w for w in workflows if w.get("status") in PENDING_STATUSES]
    active_list = [w for w in workflows if w.get("status") in ACTIVE_STATUSES]
    completed_list = [w for w in workflows if w.get("status") in COMPLETED_STATUSES]
    failed_list = [w for w in workflows if w.get("status") in FAILED_STATUSES]

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Pending Approval", len(pending_list))
    m2.metric("Active", len(active_list))
    m3.metric("Completed", len(completed_list))
    m4.metric("Failed / Blocked / Closed", len(failed_list))

    tab_pending, tab_active, tab_completed, tab_failed, tab_all = st.tabs([
        f"Pending Approval ({len(pending_list)})",
        f"Active ({len(active_list)})",
        f"Completed ({len(completed_list)})",
        f"Failed / Blocked ({len(failed_list)})",
        f"All ({len(workflows)})",
    ])

    def _render_bucket(items: list[dict[str, Any]], tab_key: str) -> None:
        if not items:
            st.info("No workflows in this category.")
            return
        for wf in items:
            wf_id = wf["workflow_id"]
            render_workflow_card(
                workflow=wf,
                api_client=api_client,
                user_id=wf.get("user_id") or user_id,
                conversation_id=None,
                key_prefix=f"wf_tab_{tab_key}",
                allow_actions=True,
            )
            with st.expander(f"Inspect raw details • {wf_id[:8]}", expanded=False):
                st.write(f"**Workflow ID:** `{wf_id}`")
                st.write(f"**User ID:** `{wf.get('user_id')}`")
                st.write(f"**Request:** {wf.get('request_text')}")
                st.write(f"**Created:** {format_datetime_full(wf.get('created_at'))}")
                st.write(f"**Updated:** {format_datetime_full(wf.get('updated_at'))}")
                st.json(wf.get("plan") or {})

    with tab_pending:
        _render_bucket(pending_list, "pending")
    with tab_active:
        _render_bucket(active_list, "active")
    with tab_completed:
        _render_bucket(completed_list, "completed")
    with tab_failed:
        _render_bucket(failed_list, "failed")
    with tab_all:
        _render_bucket(workflows, "all")
