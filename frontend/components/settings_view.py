"""User profile, application settings, and live backend integration status."""

from __future__ import annotations

from typing import Any

import streamlit as st

from api_client import APIError, DEFAULT_BACKEND_URL, LifeAdminAPIClient
from components.auth_view import perform_logout


def render_settings_view(
    api_client: LifeAdminAPIClient,
    cached_status: dict[str, Any] | None = None,
) -> None:
    """Render User Profile, Application Settings, and Backend Integration Status."""
    st.subheader("⚙️ Settings & Integration Status")

    col_profile, col_app = st.columns(2)

    with col_profile:
        st.markdown('<div class="la-panel-surface">', unsafe_allow_html=True)
        st.markdown("#### 👤 Account & Profile")
        auth_user = st.session_state.get("auth_user") or {}
        auth_uid = auth_user.get("user_id") or st.session_state.get("user_id", "")
        auth_username = auth_user.get("username") or auth_uid
        st.caption(
            f"Signed in as **@{auth_username}** (`{auth_uid}`). "
            "Your conversations, bills, workflows, and reminders are isolated to this account."
        )
        with st.form("profile_form"):
            new_display_name = st.text_input(
                "Display Name",
                value=st.session_state.get("display_name", "LifeAdmin User"),
            )
            st.text_input(
                "Authenticated User ID",
                value=auth_uid,
                disabled=True,
                help="Derived strictly from your verified sign-in session.",
            )
            if st.form_submit_button("Save Display Name", type="primary"):
                clean_name = new_display_name.strip()
                if not clean_name:
                    st.error("Display name cannot be empty.")
                else:
                    try:
                        res = api_client.update_profile(clean_name)
                        updated_user = res.get("user") or {}
                        st.session_state["auth_user"] = {**auth_user, **updated_user}
                        st.session_state["display_name"] = updated_user.get("display_name") or clean_name
                        st.success("Profile updated.")
                        st.rerun()
                    except APIError as err:
                        st.error(f"Could not update profile: {err.message}")
        if st.button("🚪 Sign Out", key="settings_logout_btn", use_container_width=True):
            perform_logout(api_client)
        st.markdown("</div>", unsafe_allow_html=True)

    with col_app:
        st.markdown('<div class="la-panel-surface">', unsafe_allow_html=True)
        st.markdown("#### 🛠️ Application Settings")
        with st.form("app_settings_form"):
            backend_url = st.text_input(
                "FastAPI Backend URL",
                value=st.session_state.get("backend_url", DEFAULT_BACKEND_URL),
            )
            timeout_sec = st.number_input(
                "Request Timeout (seconds)",
                min_value=5,
                max_value=120,
                value=int(st.session_state.get("api_timeout", 15)),
                step=5,
            )
            if st.form_submit_button("Save Settings"):
                st.session_state["backend_url"] = backend_url.strip().rstrip("/") or DEFAULT_BACKEND_URL
                st.session_state["api_timeout"] = int(timeout_sec)
                st.success("Application settings saved.")
                st.rerun()

        docs_url = f"{api_client.base_url}/docs"
        st.markdown(f"API Docs: [{docs_url}]({docs_url})")
        st.caption("Timezone: `Asia/Kolkata` (configured in backend reminder scheduler)")
        st.markdown("</div>", unsafe_allow_html=True)

    st.markdown('<div class="la-panel-surface">', unsafe_allow_html=True)
    st.markdown("#### 🔌 Integration & Module Status")

    try:
        sys_status = cached_status or api_client.get_status()
        integ = api_client.get_integrations_status()

        c1, c2, c3 = st.columns(3)
        c1.metric("Backend API", sys_status.get("backend", "unknown").upper())
        c2.metric("Reminder Worker", sys_status.get("reminder_worker", "unknown").upper())
        c3.metric(
            "Intent Detector",
            (integ.get("intent_detector") or {}).get("mode", "UNKNOWN"),
        )

        st.markdown("**Registered FastAPI Modules:**")
        st.json(sys_status)

        st.markdown("**Provider & Delivery Capabilities:**")
        voice_info = integ.get("voice") or {}
        if voice_info.get("stt_ready") and voice_info.get("tts_ready"):
            st.success(
                f"Gemini Voice Ready — STT: `{voice_info.get('audio_model')}` • "
                f"TTS: `{voice_info.get('tts_model')}` (default voice: `{voice_info.get('tts_voice')}`)"
            )
            voices = voice_info.get("supported_tts_voices") or ["Kore", "Puck", "Charon", "Fenrir", "Aoede"]
            current_voice = st.session_state.get("tts_voice") or voice_info.get("tts_voice") or voices[0]
            if current_voice not in voices:
                voices = [current_voice, *voices]
            selected_voice = st.selectbox(
                "Preferred Voice Playback (Gemini TTS)",
                options=voices,
                index=voices.index(current_voice),
                key="settings_tts_voice_select",
            )
            st.session_state["tts_voice"] = selected_voice
        else:
            st.info(
                voice_info.get("setup_message")
                or "Gemini Voice is disabled until GEMINI_API_KEY is configured."
            )

        notif = integ.get("notification_delivery") or {}
        st.warning(
            f"Notification Provider: `{notif.get('provider')}` — "
            "Simulated / dry-run only (`real_messages_sent: false`). "
            "WhatsApp Cloud API is NOT required for this web interface."
        )
        st.json(integ)

    except APIError as err:
        st.error(f"Could not fetch live integration status: {err.message}")

    st.markdown("</div>", unsafe_allow_html=True)
