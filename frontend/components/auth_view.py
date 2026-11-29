"""WhatsApp Web-themed authentication (Sign In & Create Account) view."""

from __future__ import annotations

from typing import Any

import streamlit as st

from api_client import APIError, LifeAdminAPIClient, sanitize_backend_url
from components.utils import escape_html, render_html, robot_avatar_data_uri


def _apply_authenticated_session(auth_payload: dict[str, Any]) -> None:
    """Populate Streamlit session state and trigger browser cookie persistence."""
    user = auth_payload.get("user") or {}
    token = auth_payload.get("access_token") or ""
    st.session_state["auth_token"] = token
    st.session_state["auth_user"] = user
    st.session_state["user_id"] = user.get("user_id")
    st.session_state["display_name"] = user.get("display_name") or user.get("username") or "LifeAdmin User"
    st.session_state["active_conversation_id"] = None
    st.session_state["active_view"] = "Chat"
    st.session_state["_logged_out_just_now"] = False
    st.session_state["_cookie_op"] = ("set", token)


def perform_logout(api_client: LifeAdminAPIClient) -> None:
    """Revoke server session, clear Streamlit auth state, clear cookie, and rerun."""
    try:
        api_client.logout()
    except APIError:
        api_client.set_auth_token(None)

    for key in (
        "auth_token",
        "auth_user",
        "user_id",
        "display_name",
        "active_conversation_id",
        "conv_search",
        "flash_success",
        "flash_info",
        "chat_error",
    ):
        st.session_state.pop(key, None)

    st.session_state["active_view"] = "Chat"
    st.session_state["_logged_out_just_now"] = True
    st.session_state["_cookie_op"] = ("clear", "")
    st.rerun()


def render_auth_view(
    api_client: LifeAdminAPIClient | None,
    backend_online: bool,
    auth_notice: str | None = None,
    config_error: str | None = None,
) -> None:
    """Render the Sign In / Create Account gate for unauthenticated visitors."""
    # Hide the sidebar completely on the login screen so unauthenticated users only see auth UI.
    st.markdown(
        "<style>section[data-testid='stSidebar']{display:none !important;}</style>",
        unsafe_allow_html=True,
    )

    robot_uri = robot_avatar_data_uri()
    avatar_html = (
        f'<img src="{robot_uri}" alt="LifeAdmin AI mascot" width="52" height="52" '
        'style="border-radius:50%;flex-shrink:0;background:#fff;" />'
        if robot_uri
        else '<div style="width:52px;height:52px;border-radius:50%;background:#fff;color:#115E48;'
        'display:flex;align-items:center;justify-content:center;font-weight:700;font-size:1.1rem;">LA</div>'
    )

    _, center_col, _ = st.columns([1.0, 2.0, 1.0])
    with center_col:
        status_dot = "la-dot-online" if backend_online else "la-dot-offline"
        status_label = "Backend Online" if backend_online else "Backend Offline"

        st.markdown(
            render_html(f"""
            <div style="background:linear-gradient(135deg,#115E48 0%,#0B4635 100%);
                        color:#FFFFFF;padding:18px 22px;border-radius:14px 14px 0 0;
                        display:flex;align-items:center;justify-content:space-between;
                        box-shadow:0 2px 8px rgba(17,94,72,0.18);">
              <div style="display:flex;align-items:center;gap:14px;">
                {avatar_html}
                <div>
                  <div style="font-size:1.25rem;font-weight:700;color:#FFFFFF;line-height:1.2;">LifeAdmin AI</div>
                  <div style="font-size:0.82rem;color:#D1FAE5;margin-top:2px;">Ask • Plan • Get It Done</div>
                </div>
              </div>
              <div style="background:rgba(255,255,255,0.14);padding:5px 11px;border-radius:999px;
                          font-size:0.78rem;color:#FFFFFF;display:inline-flex;align-items:center;gap:6px;">
                <span class="la-dot {status_dot}" aria-hidden="true"></span>
                <span>{escape_html(status_label)}</span>
              </div>
            </div>
            <div style="background:#FFFFFF;border:1px solid #D1D5DB;border-top:none;
                        border-radius:0 0 14px 14px;padding:14px 22px 10px 22px;margin-bottom:14px;">
              <div style="font-size:0.95rem;color:#111B21;font-weight:600;">Welcome back</div>
              <div style="font-size:0.84rem;color:#4B5563;margin-top:2px;">
                Sign in or create an account to access your private bills, reminders, workflows, and chat history.
              </div>
            </div>
            """),
            unsafe_allow_html=True,
        )

        if config_error:
            st.error(config_error)
        elif not backend_online and api_client is not None:
            safe_endpoint = sanitize_backend_url(api_client.base_url)
            st.error(
                f"Cannot reach FastAPI backend at `{safe_endpoint}`. "
                "Verify the FastAPI server is running and LIFEADMIN_API_URL is reachable."
            )

        if auth_notice:
            st.warning(auth_notice)

        tab_login, tab_register = st.tabs(["Sign In", "Create Account"])

        with tab_login:
            with st.form("login_form"):
                username = st.text_input(
                    "Username",
                    placeholder="Enter your username",
                    key="login_username",
                )
                password = st.text_input(
                    "Password",
                    type="password",
                    placeholder="Enter your password",
                    key="login_password",
                )
                submitted = st.form_submit_button(
                    "Sign In",
                    type="primary",
                    use_container_width=True,
                    disabled=not backend_online,
                )
                if submitted and api_client is not None:
                    clean_user = username.strip()
                    if not clean_user or not password:
                        st.error("Please enter both username and password.")
                    else:
                        try:
                            res = api_client.login(clean_user, password)
                            _apply_authenticated_session(res)
                            st.rerun()
                        except APIError as err:
                            st.error(err.message)

        with tab_register:
            with st.form("register_form"):
                reg_username = st.text_input(
                    "Username",
                    placeholder="e.g. punith or alex.m",
                    help="3–40 characters: letters, numbers, ., _, or -",
                    key="reg_username",
                )
                reg_display = st.text_input(
                    "Display Name (optional)",
                    placeholder="e.g. Punith",
                    key="reg_display_name",
                )
                reg_password = st.text_input(
                    "Password",
                    type="password",
                    placeholder="At least 8 characters",
                    key="reg_password",
                )
                reg_confirm = st.text_input(
                    "Confirm Password",
                    type="password",
                    placeholder="Re-enter password",
                    key="reg_confirm_password",
                )
                reg_submitted = st.form_submit_button(
                    "Create Account",
                    type="primary",
                    use_container_width=True,
                    disabled=not backend_online,
                )
                if reg_submitted and api_client is not None:
                    clean_reg_user = reg_username.strip()
                    if not clean_reg_user or not reg_password:
                        st.error("Username and password are required.")
                    elif len(reg_password) < 8:
                        st.error("Password must be at least 8 characters long.")
                    elif reg_password != reg_confirm:
                        st.error("Passwords do not match.")
                    else:
                        try:
                            res = api_client.register(
                                username=clean_reg_user,
                                password=reg_password,
                                display_name=reg_display.strip() or None,
                            )
                            _apply_authenticated_session(res)
                            st.rerun()
                        except APIError as err:
                            st.error(err.message)
