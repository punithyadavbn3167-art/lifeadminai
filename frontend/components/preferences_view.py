"""User preferences, preferred reminder time, and notification consent settings."""

from __future__ import annotations

import streamlit as st

from api_client import APIError, LifeAdminAPIClient
from components.utils import format_datetime_full


def render_preferences_view(api_client: LifeAdminAPIClient, user_id: str) -> None:
    """Render saved user preferences, pending proposals, and notification preferences."""
    st.subheader("🎛️ Preferences & Memory")
    st.caption(f"Persisted in SQLite `user_memories`, `preference_proposals`, and `notification_recipients` for `{user_id}`.")

    if st.session_state.get("pref_flash"):
        st.success(st.session_state.pop("pref_flash"))

    try:
        pref_data = api_client.get_preferences(user_id)
    except APIError as err:
        st.error(f"Unable to load preferences: {err.message}")
        return

    memories = pref_data.get("memories") or []
    pending_proposal = pref_data.get("pending_proposal")

    # Pending preference confirmation proposal (if any)
    if pending_proposal:
        st.warning(
            f"Pending preference confirmation: set **{pending_proposal.get('memory_key')}** "
            f"to `{pending_proposal.get('proposed_value')}`?"
        )
        c_yes, c_no, _ = st.columns([1, 1, 4])
        with c_yes:
            if st.button("✓ Confirm", key="pref_prop_yes", type="primary", use_container_width=True):
                try:
                    api_client.resolve_preference_proposal(user_id, "yes")
                    st.session_state["pref_flash"] = "Preference confirmed and saved."
                    st.rerun()
                except APIError as err:
                    st.error(err.message)
        with c_no:
            if st.button("✕ Reject", key="pref_prop_no", use_container_width=True):
                try:
                    api_client.resolve_preference_proposal(user_id, "no")
                    st.session_state["pref_flash"] = "Preference proposal rejected."
                    st.rerun()
                except APIError as err:
                    st.error(err.message)

    # 1. Preferred Reminder Time
    current_time = "09:00"
    for m in memories:
        if m.get("category") == "preferences" and m.get("memory_key") == "notification_time":
            current_time = m.get("memory_value") or "09:00"
            break

    col_left, col_right = st.columns(2)

    with col_left:
        st.markdown('<div class="la-panel-surface">', unsafe_allow_html=True)
        st.markdown("#### ⏰ Preferred Reminder Time")
        st.caption("Used by the Bill Management Agent when scheduling reminders.")
        with st.form("preferred_time_form"):
            time_val = st.text_input(
                "Preferred Time (24h HH:MM or e.g. 8:00 AM)",
                value=current_time,
            )
            if st.form_submit_button("Save Preferred Time", type="primary"):
                try:
                    saved = api_client.save_preference(
                        user_id=user_id,
                        category="preferences",
                        memory_key="notification_time",
                        memory_value=time_val.strip(),
                    )
                    st.session_state["pref_flash"] = (
                        f"Preferred reminder time saved as `{saved.get('memory_value')}`."
                    )
                    st.rerun()
                except APIError as err:
                    st.error(f"Could not save time: {err.message}")
        st.markdown("</div>", unsafe_allow_html=True)

    # 2. Notification Recipient Preferences
    with col_right:
        st.markdown('<div class="la-panel-surface">', unsafe_allow_html=True)
        st.markdown("#### 📲 Notification Preferences")
        st.caption("Simulated / dry-run notification recipient & explicit consent registry.")
        try:
            rec_resp = api_client.get_notification_recipient(user_id)
            recipient = rec_resp.get("recipient")
            eligibility = rec_resp.get("eligibility") or {}
        except APIError as err:
            recipient = None
            eligibility = {}
            st.error(f"Could not load recipient settings: {err.message}")

        if recipient:
            st.markdown(
                f"- **Phone:** `{recipient.get('phone_number')}`\n"
                f"- **Consent given:** `{bool(recipient.get('consent_given'))}`\n"
                f"- **Active:** `{bool(recipient.get('active'))}`\n"
                f"- **Verified (live WhatsApp):** `{bool(recipient.get('verified'))}`\n"
                f"- **Eligibility:** `{eligibility.get('reason', 'ELIGIBLE' if eligibility.get('eligible') else 'UNKNOWN')}`"
            )
            if recipient.get("consent_given") and recipient.get("active"):
                if st.button("Revoke Notification Consent", key="revoke_consent_btn"):
                    try:
                        api_client.revoke_notification_consent(user_id)
                        st.session_state["pref_flash"] = "Notification consent revoked."
                        st.rerun()
                    except APIError as err:
                        st.error(err.message)
        else:
            st.info("No notification recipient registered for this user yet.")

        with st.form("register_recipient_form"):
            phone = st.text_input(
                "Phone Number (E.164 format)",
                value=(recipient or {}).get("phone_number", "+919999999999"),
                placeholder="+919999999999",
            )
            consent = st.checkbox(
                "I explicitly consent to simulated/scheduled LifeAdmin notifications",
                value=bool((recipient or {}).get("consent_given", False)),
            )
            if st.form_submit_button("Save Notification Recipient", type="primary"):
                if not consent:
                    st.error("Explicit consent checkbox is required by the backend.")
                else:
                    try:
                        api_client.register_notification_recipient(
                            user_id=user_id,
                            phone_number=phone.strip(),
                            consent_given=True,
                            consent_source="WEB_UI",
                        )
                        st.session_state["pref_flash"] = "Notification recipient saved."
                        st.rerun()
                    except APIError as err:
                        st.error(f"Failed to register recipient: {err.message}")
        st.markdown("</div>", unsafe_allow_html=True)

    # 3. Saved User Memories / Preferences
    st.markdown('<div class="la-panel-surface">', unsafe_allow_html=True)
    st.markdown(f"#### 🧠 Saved User Preferences & Memory ({len(memories)})")
    if not memories:
        st.caption("No saved user preferences yet.")
    else:
        for mem in memories:
            c1, c2, c3 = st.columns([2.2, 3.2, 1])
            with c1:
                st.markdown(f"**`{mem.get('category')}` / `{mem.get('memory_key')}`**")
                st.caption(f"Source: {mem.get('source')}")
            with c2:
                st.write(mem.get("memory_value"))
                st.caption(f"Updated: {format_datetime_full(mem.get('updated_at'))}")
            with c3:
                if st.button("🗑 Delete", key=f"del_mem_{mem['memory_id']}", use_container_width=True):
                    try:
                        api_client.delete_preference(user_id, mem["memory_id"])
                        st.session_state["pref_flash"] = "Preference deleted."
                        st.rerun()
                    except APIError as err:
                        st.error(err.message)
            st.divider()

    with st.form("add_custom_pref_form"):
        st.markdown("**Add or Update Preference**")
        p_col1, p_col2, p_col3 = st.columns(3)
        with p_col1:
            cat = st.text_input("Category", value="preferences")
        with p_col2:
            m_key = st.text_input("Key", placeholder="e.g. default_bill_provider")
        with p_col3:
            m_val = st.text_input("Value", placeholder="e.g. BESCOM")

        if st.form_submit_button("Save Preference"):
            if not m_key.strip() or not m_val.strip():
                st.error("Both key and value are required.")
            else:
                try:
                    api_client.save_preference(user_id, cat.strip(), m_key.strip(), m_val.strip())
                    st.session_state["pref_flash"] = f"Saved `{m_key.strip()}`."
                    st.rerun()
                except APIError as err:
                    st.error(err.message)
    st.markdown("</div>", unsafe_allow_html=True)
