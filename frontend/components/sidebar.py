"""Clean, accessible WhatsApp Web-style left sidebar."""

from __future__ import annotations

from typing import Any

import streamlit as st

from api_client import APIError, LifeAdminAPIClient
from components.auth_view import perform_logout
from components.utils import escape_html, format_time_short, render_html, robot_avatar_data_uri


def _chat_badge_icon(title: str, status: str | None) -> str:
    t = title.lower()
    if status == "AWAITING_PLAN_ACCEPTANCE":
        return "⏳"
    if status == "COMPLETED" or "task" in t or "organize" in t:
        return "✅"
    if "reminder" in t:
        return "📅"
    if "setting" in t or "help" in t:
        return "⚙️"
    return "⚡"


def _truncate(text: str, max_len: int = 36) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1].rstrip() + "…"


def render_sidebar(
    api_client: LifeAdminAPIClient,
    user_id: str,
    display_name: str,
    conversations: list[dict[str, Any]],
    pending_workflows_count: int,
    upcoming_reminders_count: int,
) -> None:
    """Render branding header, accessible navigation tabs, search, + New Chat, and clean chat rows."""
    with st.sidebar:
        robot_uri = robot_avatar_data_uri()
        avatar_img = (
            f'<img src="{robot_uri}" alt="LifeAdmin AI mascot" width="42" height="42" '
            'style="border-radius:50%;flex-shrink:0;background:#fff;" />'
            if robot_uri
            else '<div style="width:42px;height:42px;border-radius:50%;background:#fff;color:#115E48;'
            'display:flex;align-items:center;justify-content:center;font-weight:700;">LA</div>'
        )

        st.markdown(
            render_html(f"""
            <div class="la-sidebar-banner" role="banner">
              {avatar_img}
              <div>
                <div class="la-banner-title">LifeAdmin AI</div>
                <div class="la-banner-tagline">Ask • Plan • Get It Done</div>
              </div>
            </div>
            """),
            unsafe_allow_html=True,
        )

        active_view = st.session_state.get("active_view", "Chat")

        # Accessible 2-row navigation pills at top so workspace views are always 1 click away
        n1, n2 = st.columns(2)
        with n1:
            if st.button(
                "💬 Chats",
                key="nav_chat",
                type="primary" if active_view == "Chat" else "secondary",
                use_container_width=True,
            ):
                st.session_state["active_view"] = "Chat"
                st.rerun()
        with n2:
            rem_label = f"🔔 Reminders ({upcoming_reminders_count})" if upcoming_reminders_count else "🔔 Reminders"
            if st.button(
                rem_label,
                key="nav_reminders",
                type="primary" if active_view == "Reminders" else "secondary",
                use_container_width=True,
            ):
                st.session_state["active_view"] = "Reminders"
                st.rerun()

        n3, n4 = st.columns(2)
        with n3:
            wf_label = f"⚡ Workflows ({pending_workflows_count})" if pending_workflows_count else "⚡ Workflows"
            if st.button(
                wf_label,
                key="nav_workflows",
                type="primary" if active_view == "Workflows" else "secondary",
                use_container_width=True,
            ):
                st.session_state["active_view"] = "Workflows"
                st.rerun()
        with n4:
            if st.button(
                "🎛️ Preferences",
                key="nav_preferences",
                type="primary" if active_view == "Preferences" else "secondary",
                use_container_width=True,
            ):
                st.session_state["active_view"] = "Preferences"
                st.rerun()

        n5, _ = st.columns(2)
        with n5:
            if st.button(
                "📋 Tasks",
                key="nav_tasks",
                type="primary" if active_view == "Tasks" else "secondary",
                use_container_width=True,
            ):
                st.session_state["active_view"] = "Tasks"
                st.rerun()

        st.markdown('<div style="height:2px"></div>', unsafe_allow_html=True)

        # Search + New Chat
        search_query = st.text_input(
            "Search conversations",
            value=st.session_state.get("conv_search", ""),
            placeholder="🔍 Search conversations...",
            label_visibility="collapsed",
            key="sidebar_search_input",
        )
        st.session_state["conv_search"] = search_query

        if st.button("💬＋  New Chat", key="btn_new_conv", type="primary", use_container_width=True):
            try:
                created = api_client.create_conversation(user_id=user_id)
                new_conv = created.get("conversation") or {}
                st.session_state["active_conversation_id"] = new_conv.get("conversation_id")
                st.session_state["active_view"] = "Chat"
                st.rerun()
            except APIError as err:
                st.error(f"Could not create chat: {err.message}")

        filtered = conversations
        if search_query.strip():
            q = search_query.strip().lower()
            filtered = [
                c
                for c in conversations
                if q in (c.get("title") or "").lower()
                or q in (c.get("last_message_preview") or "").lower()
            ]

        st.markdown(
            f'<div class="la-section-label">Chats ({len(filtered)})</div>',
            unsafe_allow_html=True,
        )

        if not filtered:
            st.caption("No conversations found. Click New Chat to start.")
        else:
            active_conv_id = st.session_state.get("active_conversation_id")
            with st.container(height=245, border=False, key="sidebar_chat_list"):
                for conv in filtered[:25]:
                    cid = conv["conversation_id"]
                    is_active = cid == active_conv_id and active_view == "Chat"
                    title = _truncate(conv.get("title") or "New Conversation", 24)
                    preview = _truncate(conv.get("last_message_preview") or "Tap to start chatting", 34)
                    time_str = format_time_short(conv.get("last_activity_at"))
                    unread = int(conv.get("unread_count") or 0)
                    icon = _chat_badge_icon(title, conv.get("active_workflow_status"))

                    unread_tag = f"  •  🔵 {unread}" if unread > 0 else ""
                    time_tag = f"  ·  {time_str}" if time_str else ""
                    label = f"{icon} **{title}**{time_tag}{unread_tag}\n{preview}"

                    if st.button(
                        label,
                        key=f"select_conv_{cid}",
                        type="primary" if is_active else "secondary",
                        use_container_width=True,
                    ):
                        st.session_state["active_conversation_id"] = cid
                        st.session_state["active_view"] = "Chat"
                        try:
                            api_client.mark_conversation_read(cid, user_id)
                        except APIError:
                            pass
                        st.rerun()

        st.divider()

        f1, f2 = st.columns(2)
        with f1:
            if st.button(
                "⚙️ Settings",
                key="nav_settings",
                type="primary" if active_view == "Settings" else "secondary",
                use_container_width=True,
            ):
                st.session_state["active_view"] = "Settings"
                st.rerun()
        with f2:
            if st.button(
                "ℹ️ About",
                key="nav_about",
                type="primary" if active_view == "About" else "secondary",
                use_container_width=True,
            ):
                st.session_state["active_view"] = "About"
                st.rerun()

        auth_user = st.session_state.get("auth_user") or {}
        username = auth_user.get("username") or user_id
        st.markdown(
            render_html(f"""
            <div style="margin-top:6px;padding:8px 10px;border-radius:10px;
                        background:#F4F6F8;border:1px solid #E5E7EB;
                        display:flex;align-items:center;justify-content:space-between;gap:8px;">
              <div style="min-width:0;">
                <div style="font-size:0.82rem;font-weight:600;color:#111B21;
                            white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
                  👤 {escape_html(display_name)}
                </div>
                <div style="font-size:0.72rem;color:#4B5563;">@{escape_html(username)}</div>
              </div>
              <span style="font-size:0.70rem;background:#E7F8EE;color:#0E7C5B;
                           padding:2px 7px;border-radius:999px;font-weight:600;">Signed in</span>
            </div>
            """),
            unsafe_allow_html=True,
        )
        if st.button("🚪 Logout", key="sidebar_logout_btn", use_container_width=True):
            perform_logout(api_client)

        st.caption(f"Signed in as **{display_name}** (`{user_id}`)")
