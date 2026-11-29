"""LifeAdmin AI — WhatsApp Web-Style Streamlit Application."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

import streamlit as st
import streamlit.components.v1 as components

from api_client import (
    APIError,
    BackendURLConfig,
    LifeAdminAPIClient,
    resolve_backend_url_config,
)
from components.auth_view import perform_logout, render_auth_view
from components.chat_view import render_chat_view
from components.preferences_view import render_preferences_view
from components.reminders_view import render_reminders_view
from components.settings_view import render_settings_view
from components.sidebar import render_sidebar
from components.tasks_view import render_tasks_view
from components.utils import DISPLAY_TZ, parse_iso_datetime, render_html
from components.workflows_view import render_workflows_view


BASE_DIR = Path(__file__).resolve().parent
CSS_PATH = BASE_DIR / "styles" / "whatsapp_theme.css"
LOGO_PATH = BASE_DIR / "assets" / "lifeadmin_logo.svg"


st.set_page_config(
    page_title="LifeAdmin AI — Ask • Plan • Get It Done",
    page_icon=str(LOGO_PATH) if LOGO_PATH.exists() else "💬",
    layout="wide",
    initial_sidebar_state="expanded",
)


def _load_css() -> None:
    if CSS_PATH.exists():
        st.markdown(
            f"<style>{CSS_PATH.read_text(encoding='utf-8')}</style>",
            unsafe_allow_html=True,
        )


AUTH_COOKIE_NAME = "lifeadmin_auth_token"


def _read_cookie_token() -> str | None:
    """Safely read persisted session token from browser cookies via st.context."""
    try:
        cookies = getattr(getattr(st, "context", None), "cookies", None)
        if cookies:
            raw = cookies.get(AUTH_COOKIE_NAME)
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
    except Exception:
        pass
    return None


def _sync_auth_cookie() -> None:
    """Apply pending login/logout cookie update to the parent browser document."""
    op = st.session_state.pop("_cookie_op", None)
    if not op:
        return
    action, token = op
    if action == "set" and token:
        encoded = json.dumps(token)
        components.html(
            f"""<script>
            try {{
              var sec = window.parent.location.protocol === 'https:' ? '; Secure' : '';
              window.parent.document.cookie = '{AUTH_COOKIE_NAME}=' + encodeURIComponent({encoded})
                + '; path=/; SameSite=Lax; max-age=604800' + sec;
            }} catch (e) {{}}
            </script>""",
            height=0,
        )
    elif action == "clear":
        components.html(
            f"""<script>
            try {{
              window.parent.document.cookie = '{AUTH_COOKIE_NAME}=; path=/; SameSite=Lax; max-age=0';
            }} catch (e) {{}}
            </script>""",
            height=0,
        )


def _init_state(backend_cfg: BackendURLConfig) -> None:
    if not st.session_state.get("backend_url_custom"):
        st.session_state["backend_url"] = backend_cfg.url or ""
        st.session_state["backend_url_source"] = backend_cfg.source
    if "api_timeout" not in st.session_state:
        st.session_state["api_timeout"] = 15
    if "active_view" not in st.session_state:
        st.session_state["active_view"] = "Chat"
    if "active_conversation_id" not in st.session_state:
        st.session_state["active_conversation_id"] = None
    if "auth_token" not in st.session_state and not st.session_state.get("_logged_out_just_now"):
        cookie_token = _read_cookie_token()
        if cookie_token:
            st.session_state["auth_token"] = cookie_token


def _get_api_client(base_url: str, timeout: float, auth_token: str | None = None) -> LifeAdminAPIClient:
    cached = st.session_state.get("_api_client")
    if (
        isinstance(cached, LifeAdminAPIClient)
        and cached.base_url == base_url.rstrip("/")
        and cached.timeout == timeout
    ):
        cached.set_auth_token(auth_token)
        return cached
    if isinstance(cached, LifeAdminAPIClient):
        cached.close()
    client = LifeAdminAPIClient(base_url=base_url, timeout=timeout, auth_token=auth_token)
    st.session_state["_api_client"] = client
    return client


def _resolve_authenticated_user(api_client: LifeAdminAPIClient) -> tuple[bool, bool, str | None]:
    """Validate backend reachability and verify the user's active session token."""
    backend_online = False
    try:
        status = api_client.get_status()
        backend_online = status.get("backend") == "running"
    except APIError:
        return False, False, None

    token = st.session_state.get("auth_token")
    if not token:
        return backend_online, False, st.session_state.pop("auth_notice", None)

    if st.session_state.get("auth_user") and st.session_state.get("user_id"):
        return backend_online, True, None

    try:
        me_resp = api_client.get_me()
        user = me_resp.get("user") or {}
        if user.get("user_id"):
            st.session_state["auth_user"] = user
            st.session_state["user_id"] = user["user_id"]
            st.session_state["display_name"] = (
                user.get("display_name") or user.get("username") or "LifeAdmin User"
            )
            st.session_state["_logged_out_just_now"] = False
            return backend_online, True, None
    except APIError as err:
        st.session_state.pop("auth_token", None)
        st.session_state.pop("auth_user", None)
        st.session_state.pop("user_id", None)
        st.session_state.pop("display_name", None)
        api_client.set_auth_token(None)
        st.session_state["_cookie_op"] = ("clear", "")
        if err.status_code == 401:
            return backend_online, False, "Your session expired or was signed out. Please sign in again."
        return backend_online, False, err.message

    return backend_online, False, None


def main() -> None:
    _load_css()
    backend_cfg = resolve_backend_url_config()
    _init_state(backend_cfg)

    configured_url = str(st.session_state.get("backend_url") or "").strip()
    if (not backend_cfg.is_valid and not st.session_state.get("backend_url_custom")) or not configured_url:
        render_auth_view(
            api_client=None,
            backend_online=False,
            auth_notice=None,
            config_error=backend_cfg.error_message
            or "FastAPI backend URL is not configured.",
        )
        _sync_auth_cookie()
        return

    try:
        api_client = _get_api_client(
            base_url=configured_url,
            timeout=float(st.session_state["api_timeout"]),
            auth_token=st.session_state.get("auth_token"),
        )
    except APIError as err:
        render_auth_view(
            api_client=None,
            backend_online=False,
            auth_notice=None,
            config_error=err.message,
        )
        _sync_auth_cookie()
        return

    backend_online, is_authenticated, auth_notice = _resolve_authenticated_user(api_client)
    if not is_authenticated:
        render_auth_view(
            api_client=api_client,
            backend_online=backend_online,
            auth_notice=auth_notice,
        )
        _sync_auth_cookie()
        return

    user_id = st.session_state["user_id"]
    display_name = st.session_state["display_name"]

    backend_status: dict[str, Any] | None = None
    conversations: list[dict[str, Any]] = []
    pending_workflows_count = 0
    upcoming_reminders_count = 0

    try:
        backend_status = api_client.get_status()
        backend_online = backend_status.get("backend") == "running"

        conv_resp = api_client.list_conversations(user_id=user_id, limit=50)
        conversations = conv_resp.get("conversations") or []

        # Auto-select latest conversation or create one on first visit
        active_cid = st.session_state.get("active_conversation_id")
        valid_ids = {c["conversation_id"] for c in conversations}
        if not active_cid or active_cid not in valid_ids:
            if conversations:
                st.session_state["active_conversation_id"] = conversations[0]["conversation_id"]
            else:
                created = api_client.create_conversation(user_id=user_id)
                new_conv = created.get("conversation") or {}
                if new_conv.get("conversation_id"):
                    st.session_state["active_conversation_id"] = new_conv["conversation_id"]
                    conversations = api_client.list_conversations(user_id=user_id, limit=50).get(
                        "conversations"
                    ) or []

        wf_resp = api_client.list_workflows(
            user_id=user_id, status="AWAITING_PLAN_ACCEPTANCE", limit=50
        )
        pending_workflows_count = int(wf_resp.get("total") or 0)

        rem_resp = api_client.list_reminders(user_id=user_id, limit=100)
        now = datetime.now(DISPLAY_TZ)
        for rem in rem_resp.get("reminders") or []:
            if (rem.get("status") or "").upper() == "QUEUED":
                sched = parse_iso_datetime(rem.get("scheduled_at"))
                if sched is None or sched > now:
                    upcoming_reminders_count += 1
    except APIError as err:
        if err.status_code == 401:
            st.session_state.pop("auth_token", None)
            st.session_state.pop("auth_user", None)
            st.session_state.pop("user_id", None)
            st.session_state.pop("display_name", None)
            st.session_state["_cookie_op"] = ("clear", "")
            st.session_state["auth_notice"] = "Your session expired. Please sign in again."
            st.rerun()
        backend_online = False

    render_sidebar(
        api_client=api_client,
        user_id=user_id,
        display_name=display_name,
        conversations=conversations,
        pending_workflows_count=pending_workflows_count,
        upcoming_reminders_count=upcoming_reminders_count,
    )

    active_view = st.session_state.get("active_view", "Chat")
    if active_view == "Chat":
        render_chat_view(
            api_client=api_client,
            user_id=user_id,
            conversation_id=st.session_state.get("active_conversation_id"),
            backend_online=backend_online,
            backend_status=backend_status,
        )
    elif active_view == "Workflows":
        render_workflows_view(api_client=api_client, user_id=user_id)
    elif active_view == "Tasks":
        render_tasks_view(api_client=api_client, user_id=user_id)
    elif active_view == "Reminders":
        render_reminders_view(api_client=api_client, user_id=user_id)
    elif active_view == "Preferences":
        render_preferences_view(api_client=api_client, user_id=user_id)
    elif active_view == "Settings":
        render_settings_view(api_client=api_client, cached_status=backend_status)
    elif active_view == "About":
        st.subheader("ℹ️ About LifeAdmin AI")
        st.markdown(
            render_html("""
            <div class="la-panel-surface">
              <h4>LifeAdmin AI — Ask • Plan • Get It Done</h4>
              <p>An independent WhatsApp Web-inspired personal AI assistant interface powered by your local FastAPI backend and SQLite persistence.</p>
              <ul>
                <li><strong>Permission-First Agent:</strong> Plans workflows and asks explicit <strong>Approve / Reject</strong> confirmation before running tasks.</li>
                <li><strong>No WhatsApp Cloud API Required:</strong> Communicates directly with the FastAPI backend over HTTPX.</li>
                <li><strong>Simulated Notifications:</strong> Scheduled reminders are queued in SQLite and processed by the background worker in simulated/dry-run mode (<code>real_notifications_sent = 0</code>).</li>
              </ul>
            </div>
            """),
            unsafe_allow_html=True,
        )
    else:
        render_chat_view(
            api_client=api_client,
            user_id=user_id,
            conversation_id=st.session_state.get("active_conversation_id"),
            backend_online=backend_online,
            backend_status=backend_status,
        )

    _sync_auth_cookie()


if __name__ == "__main__":
    main()
