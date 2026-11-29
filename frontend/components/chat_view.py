"""Accessible WhatsApp Web-style main chat view with date dividers and live header."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import streamlit as st

from api_client import APIError, LifeAdminAPIClient, sanitize_backend_url
from components.utils import (
    DISPLAY_TZ,
    escape_html,
    format_time_short,
    parse_iso_datetime,
    render_html,
    robot_avatar_data_uri,
)
from components.workflow_card import render_chat_proposal_bubble


STARTER_CHIPS = [
    ("⚡ Electricity Bill (Dec 20)", "Remind me to pay electricity bill on December 20."),
    ("📄 Organize Documents", "Create a task to organize my documents."),
    ("🔔 Upcoming Reminders", "Show my upcoming reminders."),
    ("⏳ Pending Tasks", "What tasks are pending?"),
]


def _date_label(iso_str: str | None) -> str:
    dt = parse_iso_datetime(iso_str)
    if not dt:
        return ""
    today = datetime.now(DISPLAY_TZ).date()
    diff = (today - dt.date()).days
    if diff == 0:
        return "Today"
    if diff == 1:
        return "Yesterday"
    return dt.strftime("%B %d, %Y")


def _render_date_divider(label: str) -> None:
    st.markdown(
        f'<div class="la-date-divider"><span class="la-date-pill">{escape_html(label)}</span></div>',
        unsafe_allow_html=True,
    )


def _render_user_bubble(content: str, timestamp: str | None) -> None:
    time_label = format_time_short(timestamp)
    st.markdown(
        render_html(f"""
        <div class="la-msg-row la-msg-row-user" role="listitem">
          <div class="la-bubble la-bubble-user">
            <div class="la-msg-body">{escape_html(content)}</div>
            <div class="la-msg-inline-footer">
              <span>{escape_html(time_label)}</span>
              <span class="la-ticks" aria-label="Delivered">✓✓</span>
            </div>
          </div>
        </div>
        """),
        unsafe_allow_html=True,
    )


def _render_assistant_bubble(
    content: str,
    timestamp: str | None,
    workflow: dict[str, Any] | None = None,
    msg_type: str | None = None,
) -> None:
    time_label = format_time_short(timestamp)
    robot_uri = robot_avatar_data_uri()
    avatar_html = (
        f'<img src="{robot_uri}" class="la-msg-avatar" alt="LifeAdmin AI" />'
        if robot_uri
        else ""
    )

    reminder_pill_html = ""
    header_html = ""
    if msg_type == "workflow_execution" and workflow and workflow.get("status") == "COMPLETED":
        results = ((workflow.get("plan") or {}).get("last_execution") or {}).get("results") or []
        bill_item = next(
            (r for r in results if r.get("bill_id") and not r.get("deleted_bill_id")),
            None,
        )
        rem_item = next(
            (
                r
                for r in results
                if r.get("reminder_id") and r.get("reminder_status") != "CANCELLED"
            ),
            None,
        )
        is_destructive = any(
            r.get("deleted_bill_id")
            or r.get("reminder_status") == "CANCELLED"
            or r.get("deleted_task_id")
            for r in results
        )
        if bill_item or rem_item or is_destructive:
            lines = content.splitlines()
            headline = lines[0] if lines else "Completed successfully."
            subline = "\n".join(lines[1:]).strip()
            header_html = (
                f'<div style="display:flex;align-items:center;gap:7px;font-weight:700;color:#111B21;margin-bottom:4px;">'
                f'<span style="display:inline-flex;align-items:center;justify-content:center;width:20px;height:20px;border-radius:50%;background:#16A34A;color:#fff;font-size:0.72rem;" aria-hidden="true">✓</span>'
                f'<span>{escape_html(headline)}</span>'
                f"</div>"
            )
            content = subline
            pills: list[str] = []
            if bill_item and not is_destructive:
                pills.append(
                    f'<div class="la-success-pill">🧾 Bill ID: <code>{escape_html(bill_item["bill_id"][:12])}</code> '
                    f'<span style="font-weight:400;font-size:0.76rem;">(source: MANUAL)</span></div>'
                )
            if rem_item and not is_destructive:
                pills.append(
                    f'<div class="la-success-pill">📅 Reminder ID: <code>{escape_html(rem_item["reminder_id"][:12])}</code> '
                    f'<span style="font-weight:400;font-size:0.76rem;">(local queue • simulated delivery)</span></div>'
                )
            reminder_pill_html = "".join(pills)

    body_html = f'<div class="la-msg-body">{escape_html(content)}</div>' if content else ""
    footer_html = (
        f'<div class="la-msg-inline-footer"><span>{escape_html(time_label)}</span></div>'
        if time_label
        else ""
    )

    st.markdown(
        render_html(f"""
        <div class="la-msg-row la-msg-row-assistant" role="listitem">
          {avatar_html}
          <div class="la-bubble la-bubble-assistant">
            {header_html}
            {body_html}
            {reminder_pill_html}
            {footer_html}
          </div>
        </div>
        """),
        unsafe_allow_html=True,
    )


def _send_and_refresh(
    api_client: LifeAdminAPIClient,
    conversation_id: str,
    user_id: str,
    text: str,
) -> None:
    clean_text = text.strip()
    if not clean_text:
        return

    client_msg_id = f"web-{uuid.uuid4().hex}"
    with st.spinner("LifeAdmin AI is thinking..."):
        try:
            api_client.send_message(
                conversation_id=conversation_id,
                user_id=user_id,
                content=clean_text,
                client_message_id=client_msg_id,
            )
            st.rerun()
        except APIError as err:
            st.session_state["chat_error"] = err.message


def _render_tts_control(
    api_client: LifeAdminAPIClient,
    conversation_id: str,
    msg_key: str,
    text_to_speak: str,
) -> None:
    """Render an on-demand Listen (Gemini TTS) button and audio player beneath an assistant reply."""
    clean = (text_to_speak or "").strip()
    if not clean:
        return

    cache = st.session_state.setdefault("tts_audio_cache", {})
    cache_key = f"{conversation_id}:{msg_key}"
    cached = cache.get(cache_key)

    if cached:
        st.audio(cached["bytes"], format=cached["mime_type"])
        return

    btn_col, _ = st.columns([1.8, 5.2])
    with btn_col:
        if st.button("🔊 Listen", key=f"tts_btn_{cache_key}", help="Play response with Gemini TTS"):
            with st.spinner("Generating voice audio..."):
                try:
                    audio_bytes, mime_type, _meta = api_client.synthesize_speech(
                        text=clean,
                        voice=st.session_state.get("tts_voice"),
                        conversation_id=conversation_id,
                    )
                    cache[cache_key] = {"bytes": audio_bytes, "mime_type": mime_type}
                    st.rerun()
                except APIError as err:
                    st.session_state["chat_error"] = err.message
                    st.rerun()


def _render_voice_composer(
    api_client: LifeAdminAPIClient,
    conversation_id: str,
    user_id: str,
) -> None:
    """Render optional Gemini voice recording/upload transcription panel above chat input."""
    drafts = st.session_state.setdefault("voice_drafts", {})
    current_draft = drafts.get(conversation_id, "")

    with st.expander("🎤 Voice Input (Record or Upload Audio)", expanded=bool(current_draft)):
        if st.session_state.get("voice_error"):
            st.error(st.session_state.pop("voice_error"))

        c_mic, c_up = st.columns(2)
        with c_mic:
            mic_audio = st.audio_input(
                "Record voice message",
                key=f"voice_mic_{conversation_id}",
            )
        with c_up:
            uploaded_audio = st.file_uploader(
                "Or upload audio",
                type=["wav", "mp3", "m4a", "ogg", "webm", "flac"],
                key=f"voice_upload_{conversation_id}",
            )

        active_audio = mic_audio or uploaded_audio
        if active_audio is not None:
            if st.button(
                "📝 Transcribe Audio",
                key=f"voice_transcribe_{conversation_id}",
                type="primary",
            ):
                audio_bytes = active_audio.getvalue()
                filename = getattr(active_audio, "name", None) or "recording.wav"
                mime_type = getattr(active_audio, "type", None) or "audio/wav"
                with st.spinner("Transcribing voice with Gemini..."):
                    try:
                        res = api_client.transcribe_voice(
                            audio_bytes=audio_bytes,
                            filename=filename,
                            mime_type=mime_type,
                        )
                        drafts[conversation_id] = res.get("transcription", "")
                        st.rerun()
                    except APIError as err:
                        st.session_state["voice_error"] = err.message
                        st.rerun()

        if current_draft:
            edited = st.text_area(
                "Review transcription before sending",
                value=current_draft,
                height=72,
                key=f"voice_draft_text_{conversation_id}",
            )
            b1, b2, _ = st.columns([1.8, 1.2, 3.0])
            with b1:
                if st.button("➤ Send to Chat", key=f"voice_send_{conversation_id}", type="primary", use_container_width=True):
                    clean_msg = (edited or "").strip()
                    if clean_msg:
                        drafts.pop(conversation_id, None)
                        _send_and_refresh(api_client, conversation_id, user_id, clean_msg)
            with b2:
                if st.button("✕ Clear", key=f"voice_clear_{conversation_id}", use_container_width=True):
                    drafts.pop(conversation_id, None)
                    st.rerun()


def render_chat_view(
    api_client: LifeAdminAPIClient,
    user_id: str,
    conversation_id: str | None,
    backend_online: bool,
    backend_status: dict[str, Any] | None,
) -> None:
    """Render the clean, accessible WhatsApp Web-style chat view."""
    if st.session_state.get("flash_success"):
        st.success(st.session_state.pop("flash_success"))
    if st.session_state.get("flash_info"):
        st.info(st.session_state.pop("flash_info"))
    if st.session_state.get("chat_error"):
        st.error(st.session_state.pop("chat_error"))

    if not backend_online:
        st.error(
            "LifeAdmin FastAPI backend is offline or unreachable at "
            f"`{sanitize_backend_url(api_client.base_url)}`. "
            "Check that the backend server is running and LIFEADMIN_API_URL is reachable."
        )

    robot_uri = robot_avatar_data_uri()
    header_avatar = (
        f'<img src="{robot_uri}" alt="LifeAdmin AI avatar" width="40" height="40" style="border-radius:50%;flex-shrink:0;" />'
        if robot_uri
        else '<div style="width:40px;height:40px;border-radius:50%;background:#0E7C5B;color:#fff;display:flex;align-items:center;justify-content:center;font-weight:700;">LA</div>'
    )

    if not conversation_id:
        st.markdown(
            f"""
            <div class="la-chat-header" style="border-radius:12px;">
              <div class="la-chat-header-left">
                {header_avatar}
                <div>
                  <div class="la-chat-title">LifeAdmin AI</div>
                  <div class="la-status-row">No conversation selected</div>
                </div>
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        st.info("Click **New Chat** in the sidebar to begin.")
        return

    try:
        conv_payload = api_client.get_conversation(conversation_id, user_id=user_id)
    except APIError as err:
        st.error(f"Unable to load conversation: {err.message}")
        return

    conversation = conv_payload.get("conversation") or {}
    messages = conv_payload.get("messages") or []
    active_workflow = conv_payload.get("active_workflow")
    workflows_by_id = conv_payload.get("workflows_by_id") or {}

    title = conversation.get("title") or "LifeAdmin AI"
    dot_cls = "la-dot-online" if backend_online else "la-dot-offline"
    status_text = "Online • Ready" if backend_online else "Offline • Backend unreachable"

    # Top header with live status, rename/delete menu, and Refresh button
    hdr_col, menu_col, act_col = st.columns([5.1, 0.85, 1.35])
    with hdr_col:
        st.markdown(
            render_html(f"""
            <div class="la-chat-header" style="border-radius:12px 12px 0 0;">
              <div class="la-chat-header-left">
                {header_avatar}
                <div style="min-width:0;">
                  <div class="la-chat-title">{escape_html(title)}</div>
                  <div class="la-status-row">
                    <span class="la-dot {dot_cls}" aria-hidden="true"></span>
                    <span>{escape_html(status_text)}</span>
                  </div>
                </div>
              </div>
              <span style="font-size:0.78rem;color:#4B5563;">Ask • Plan • Get It Done</span>
            </div>
            """),
            unsafe_allow_html=True,
        )
    with menu_col:
        st.markdown('<div style="height:10px"></div>', unsafe_allow_html=True)
        with st.popover("⋮", help="Rename or delete this conversation", use_container_width=True):
            st.markdown("**Conversation Actions**")
            with st.form(f"rename_conv_form_{conversation_id}"):
                new_title_val = st.text_input(
                    "Rename chat",
                    value=title,
                    max_chars=80,
                    key=f"rename_input_{conversation_id}",
                )
                if st.form_submit_button("💾 Save Title", use_container_width=True):
                    clean_title = (new_title_val or "").strip()
                    if not clean_title:
                        st.error("Title cannot be empty.")
                    else:
                        try:
                            api_client.rename_conversation(conversation_id, clean_title)
                            st.session_state["flash_success"] = "Conversation renamed."
                            st.rerun()
                        except APIError as err:
                            st.error(f"Could not rename chat: {err.message}")
            st.divider()
            confirm_del = st.checkbox(
                "Confirm permanent delete",
                value=False,
                key=f"confirm_delete_conv_{conversation_id}",
            )
            if st.button(
                "🗑️ Delete Chat",
                key=f"delete_conv_btn_{conversation_id}",
                disabled=not confirm_del,
                use_container_width=True,
            ):
                try:
                    api_client.delete_conversation(conversation_id)
                    st.session_state["active_conversation_id"] = None
                    st.session_state["flash_info"] = "Conversation deleted."
                    st.rerun()
                except APIError as err:
                    st.error(f"Could not delete chat: {err.message}")
    with act_col:
        st.markdown('<div style="height:10px"></div>', unsafe_allow_html=True)
        if st.button("↻ Refresh", key="chat_refresh_btn", help="Refresh chat & workflow status", use_container_width=True):
            st.rerun()

    # Scrollable WhatsApp Doodle Wallpaper chat feed
    rendered_proposals: set[str] = set()
    last_date_str = ""

    with st.container(height=460, border=True, key="chat_feed_box", autoscroll=True):
        if not messages:
            _render_date_divider("Today")
            _render_assistant_bubble(
                "Hi! I'm LifeAdmin AI — Ask • Plan • Get It Done.\n"
                "Ask me to schedule a bill reminder, check pending tasks, or plan a workflow. "
                "I'll always show the plan and ask your permission before running anything.",
                None,
            )
        else:
            for idx, msg in enumerate(messages):
                msg_date = _date_label(msg.get("created_at"))
                if msg_date and msg_date != last_date_str:
                    _render_date_divider(msg_date)
                    last_date_str = msg_date

                role = msg.get("role", "assistant")
                content = msg.get("content", "")
                created_at = msg.get("created_at")
                metadata = msg.get("metadata") or {}
                wf_id = metadata.get("workflow_id")
                msg_type = metadata.get("type")

                if role == "user":
                    _render_user_bubble(content, created_at)
                elif role == "assistant":
                    if (
                        msg_type == "workflow_proposal"
                        and wf_id
                        and wf_id in workflows_by_id
                    ):
                        rendered_proposals.add(wf_id)
                        render_chat_proposal_bubble(
                            intro_text=content,
                            timestamp=created_at,
                            workflow=workflows_by_id[wf_id],
                            api_client=api_client,
                            user_id=user_id,
                            conversation_id=conversation_id,
                            key_prefix=f"chat_{msg.get('message_id', idx)}",
                        )
                    else:
                        linked_wf = workflows_by_id.get(wf_id) if wf_id else None
                        _render_assistant_bubble(
                            content,
                            created_at,
                            workflow=linked_wf,
                            msg_type=msg_type,
                        )
                        _render_tts_control(
                            api_client=api_client,
                            conversation_id=conversation_id,
                            msg_key=str(msg.get("message_id", idx)),
                            text_to_speak=content,
                        )

            if active_workflow and active_workflow.get("workflow_id") not in rendered_proposals:
                render_chat_proposal_bubble(
                    intro_text="Here is your current plan awaiting permission:",
                    timestamp=active_workflow.get("updated_at"),
                    workflow=active_workflow,
                    api_client=api_client,
                    user_id=user_id,
                    conversation_id=conversation_id,
                    key_prefix="chat_active",
                )

    # Compact 2x2 quick suggestion pills when conversation is new (no text truncation)
    if not messages:
        row1 = st.columns(2)
        row2 = st.columns(2)
        grid_cols = [row1[0], row1[1], row2[0], row2[1]]
        for idx, (label, prompt) in enumerate(STARTER_CHIPS):
            with grid_cols[idx]:
                if st.button(label, key=f"starter_{idx}", help=prompt, use_container_width=True):
                    _send_and_refresh(api_client, conversation_id, user_id, prompt)

    _render_voice_composer(api_client, conversation_id, user_id)

    # Bottom WhatsApp-style multiline composer
    user_input = st.chat_input(
        "Type your message...",
        key=f"composer_{conversation_id}",
    )
    if user_input:
        _send_and_refresh(api_client, conversation_id, user_id, user_input)
