"""Reusable HTTPX client for communicating with the LifeAdmin AI FastAPI backend."""

from __future__ import annotations

import os
from typing import Any

import httpx


DEFAULT_BACKEND_URL = os.getenv("LIFEADMIN_API_URL", "http://127.0.0.1:8000")


class APIError(Exception):
    """Structured error raised when backend communication or API response fails."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        detail: Any = None,
        is_connection_error: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.detail = detail
        self.is_connection_error = is_connection_error


class LifeAdminAPIClient:
    """HTTPX client with connection pooling around LifeAdmin AI FastAPI endpoints."""

    def __init__(
        self,
        base_url: str = DEFAULT_BACKEND_URL,
        timeout: float = 15.0,
        auth_token: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.auth_token = auth_token
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=self.timeout,
            headers={"Connection": "keep-alive"},
        )

    def set_auth_token(self, token: str | None) -> None:
        self.auth_token = token

    def close(self) -> None:
        self._client.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        cleaned_params = (
            {k: v for k, v in params.items() if v is not None}
            if params
            else None
        )

        if self._client.is_closed:
            self._client = httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout,
                headers={"Connection": "keep-alive"},
            )

        headers: dict[str, str] = {}
        if self.auth_token:
            headers["Authorization"] = f"Bearer {self.auth_token}"

        try:
            response = self._client.request(
                method=method,
                url=path,
                params=cleaned_params,
                json=json_body,
                headers=headers or None,
                timeout=timeout or self.timeout,
            )
        except httpx.ConnectError as exc:
            raise APIError(
                f"Cannot reach LifeAdmin backend at {self.base_url}. "
                "Verify the FastAPI server is running.",
                is_connection_error=True,
            ) from exc
        except httpx.TimeoutException as exc:
            raise APIError(
                f"Request to {path} timed out after {timeout or self.timeout:.0f}s.",
                is_connection_error=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise APIError(
                f"HTTP client error while calling {path}: {exc}",
                is_connection_error=True,
            ) from exc

        if response.status_code >= 400:
            detail: Any = None
            try:
                payload = response.json()
                detail = payload.get("detail", payload) if isinstance(payload, dict) else payload
            except ValueError:
                detail = response.text

            message = (
                str(detail)
                if detail
                else f"Backend returned HTTP {response.status_code} for {path}."
            )
            raise APIError(
                message=message,
                status_code=response.status_code,
                detail=detail,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise APIError(
                f"Backend returned non-JSON response for {path}.",
                status_code=response.status_code,
            ) from exc

        if not isinstance(data, dict):
            return {"data": data}
        return data

    # --------------------------------------------------
    # AUTHENTICATION & PROFILE
    # --------------------------------------------------

    def register(
        self,
        username: str,
        password: str,
        display_name: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"username": username, "password": password}
        if display_name:
            payload["display_name"] = display_name
        res = self._request("POST", "/auth/register", json_body=payload)
        if res.get("access_token"):
            self.set_auth_token(res["access_token"])
        return res

    def login(self, username: str, password: str) -> dict[str, Any]:
        res = self._request(
            "POST",
            "/auth/login",
            json_body={"username": username, "password": password},
        )
        if res.get("access_token"):
            self.set_auth_token(res["access_token"])
        return res

    def logout(self) -> dict[str, Any]:
        try:
            return self._request("POST", "/auth/logout")
        finally:
            self.set_auth_token(None)

    def get_me(self) -> dict[str, Any]:
        return self._request("GET", "/auth/me", timeout=5.0)

    def update_profile(self, display_name: str) -> dict[str, Any]:
        return self._request(
            "PATCH",
            "/auth/me",
            json_body={"display_name": display_name},
        )

    # --------------------------------------------------
    # HEALTH & STATUS
    # --------------------------------------------------

    def get_health(self) -> dict[str, Any]:
        return self._request("GET", "/health", timeout=3.5)

    def get_status(self) -> dict[str, Any]:
        return self._request("GET", "/status", timeout=4.0)

    def get_integrations_status(self) -> dict[str, Any]:
        return self._request("GET", "/integrations/status", timeout=4.0)

    def get_voice_status(self) -> dict[str, Any]:
        return self._request("GET", "/voice/status", timeout=4.0)

    def _raw_request(
        self,
        method: str,
        path: str,
        *,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float = 45.0,
    ) -> httpx.Response:
        if self._client.is_closed:
            self._client = httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout,
                headers={"Connection": "keep-alive"},
            )
        headers: dict[str, str] = {}
        if self.auth_token:
            headers["Authorization"] = f"Bearer {self.auth_token}"
        try:
            response = self._client.request(
                method=method,
                url=path,
                data=data,
                files=files,
                json=json_body,
                headers=headers or None,
                timeout=timeout,
            )
        except httpx.ConnectError as exc:
            raise APIError(
                f"Cannot reach LifeAdmin backend at {self.base_url}. Verify the FastAPI server is running.",
                is_connection_error=True,
            ) from exc
        except httpx.TimeoutException as exc:
            raise APIError(
                f"Request to {path} timed out after {timeout:.0f}s.",
                is_connection_error=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise APIError(f"HTTP error while calling {path}: {exc}", is_connection_error=True) from exc

        if response.status_code >= 400:
            try:
                err_payload = response.json()
                detail = err_payload.get("detail", err_payload) if isinstance(err_payload, dict) else err_payload
            except ValueError:
                detail = response.text
            raise APIError(
                message=str(detail) if detail else f"Backend returned HTTP {response.status_code} for {path}.",
                status_code=response.status_code,
                detail=detail,
            )
        return response

    def transcribe_voice(
        self,
        audio_bytes: bytes,
        filename: str = "voice.wav",
        mime_type: str = "audio/wav",
    ) -> dict[str, Any]:
        response = self._raw_request(
            "POST",
            "/voice/transcribe",
            files={"file": (filename, audio_bytes, mime_type)},
            timeout=45.0,
        )
        return response.json()

    def voice_to_chat(
        self,
        conversation_id: str,
        audio_bytes: bytes,
        filename: str = "voice.wav",
        mime_type: str = "audio/wav",
        client_message_id: str | None = None,
    ) -> dict[str, Any]:
        data = {"conversation_id": conversation_id}
        if client_message_id:
            data["client_message_id"] = client_message_id
        response = self._raw_request(
            "POST",
            "/voice/chat",
            data=data,
            files={"file": (filename, audio_bytes, mime_type)},
            timeout=45.0,
        )
        return response.json()

    def synthesize_speech(
        self,
        text: str,
        voice: str | None = None,
        conversation_id: str | None = None,
    ) -> tuple[bytes, str, dict[str, str]]:
        payload: dict[str, Any] = {"text": text}
        if voice:
            payload["voice"] = voice
        if conversation_id:
            payload["conversation_id"] = conversation_id
        response = self._raw_request(
            "POST",
            "/voice/speak",
            json_body=payload,
            timeout=45.0,
        )
        content_type = response.headers.get("content-type", "audio/wav").split(";", 1)[0].strip()
        meta = {
            "model": response.headers.get("x-voice-model", ""),
            "voice": response.headers.get("x-voice-name", ""),
        }
        return response.content, content_type, meta

    # --------------------------------------------------
    # CONVERSATIONS & CHAT
    # --------------------------------------------------

    def list_conversations(
        self,
        user_id: str,
        search: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/conversations",
            params={"user_id": user_id, "search": search, "limit": limit},
        )

    def create_conversation(
        self,
        user_id: str,
        title: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"user_id": user_id}
        if title:
            body["title"] = title
        return self._request("POST", "/conversations", json_body=body)

    def rename_conversation(self, conversation_id: str, title: str) -> dict[str, Any]:
        return self._request(
            "PATCH",
            f"/conversations/{conversation_id}",
            json_body={"title": title},
        )

    def delete_conversation(self, conversation_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"/conversations/{conversation_id}")

    def get_conversation(
        self,
        conversation_id: str,
        user_id: str,
        limit: int = 100,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/conversations/{conversation_id}",
            params={"user_id": user_id, "limit": limit},
        )

    def mark_conversation_read(
        self,
        conversation_id: str,
        user_id: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/conversations/{conversation_id}/read",
            json_body={"user_id": user_id},
        )

    def send_message(
        self,
        conversation_id: str,
        user_id: str,
        content: str,
        client_message_id: str | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/conversations/{conversation_id}/messages",
            json_body={
                "user_id": user_id,
                "content": content,
                "client_message_id": client_message_id,
            },
            timeout=30.0,
        )

    def sync_workflow_event(
        self,
        conversation_id: str,
        user_id: str,
        workflow_id: str,
        client_message_id: str | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/conversations/{conversation_id}/workflow-sync",
            json_body={
                "user_id": user_id,
                "workflow_id": workflow_id,
                "client_message_id": client_message_id,
            },
        )

    # --------------------------------------------------
    # WORKFLOWS (EXISTING FASTAPI ROUTES + LISTING)
    # --------------------------------------------------

    def list_workflows(
        self,
        user_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/workflows",
            params={"user_id": user_id, "status": status, "limit": limit},
        )

    def get_workflow(self, workflow_id: str) -> dict[str, Any]:
        return self._request("GET", f"/workflows/{workflow_id}")

    def start_workflow(
        self,
        user_id: str,
        request_text: str,
        conversation_history: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/workflows/start",
            json_body={
                "user_id": user_id,
                "request_text": request_text,
                "conversation_history": conversation_history or [],
            },
            timeout=30.0,
        )

    def submit_workflow_decision(
        self,
        workflow_id: str,
        decision: str,
        decision_target: str | None = None,
        modifications: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/workflows/{workflow_id}/decision",
            json_body={
                "decision": decision,
                "decision_target": decision_target,
                "modifications": modifications or {},
            },
            timeout=30.0,
        )

    def answer_workflow(
        self,
        workflow_id: str,
        task_id: str,
        answer: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/workflows/{workflow_id}/answer",
            json_body={"task_id": task_id, "answer": answer},
            timeout=30.0,
        )

    # --------------------------------------------------
    # REMINDERS & NOTIFICATIONS
    # --------------------------------------------------

    def list_reminders(
        self,
        status: str | None = None,
        user_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/notifications/reminders",
            params={
                "status": status,
                "user_id": user_id,
                "limit": limit,
                "offset": offset,
            },
        )

    def get_reminder(self, reminder_id: str) -> dict[str, Any]:
        return self._request("GET", f"/notifications/reminders/{reminder_id}")

    def get_reminder_history(self, reminder_id: str) -> dict[str, Any]:
        return self._request(
            "GET", f"/notifications/reminders/{reminder_id}/history"
        )

    def create_reminder(
        self,
        user_id: str,
        provider: str,
        due_date: str,
        remind_before_days: int = 3,
        notification_time: str | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/notifications/reminders",
            json_body={
                "user_id": user_id,
                "provider": provider,
                "due_date": due_date,
                "remind_before_days": remind_before_days,
                "notification_time": notification_time,
            },
        )

    def complete_reminder(self, reminder_id: str) -> dict[str, Any]:
        return self._request(
            "POST", f"/notifications/reminders/{reminder_id}/complete"
        )

    # --------------------------------------------------
    # USER TASKS
    # --------------------------------------------------

    def list_tasks(
        self,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/tasks",
            params={"status": status, "limit": limit, "offset": offset},
        )

    def complete_task(self, task_id: str) -> dict[str, Any]:
        return self._request("POST", f"/tasks/{task_id}/complete")

    def process_due_reminders(self) -> dict[str, Any]:
        return self._request("POST", "/notifications/process-due")

    # --------------------------------------------------
    # PREFERENCES & RECIPIENT SETTINGS
    # --------------------------------------------------

    def get_preferences(self, user_id: str) -> dict[str, Any]:
        return self._request("GET", f"/preferences/{user_id}")

    def save_preference(
        self,
        user_id: str,
        category: str,
        memory_key: str,
        memory_value: str,
    ) -> dict[str, Any]:
        return self._request(
            "PUT",
            f"/preferences/{user_id}",
            json_body={
                "category": category,
                "memory_key": memory_key,
                "memory_value": memory_value,
            },
        )

    def delete_preference(self, user_id: str, memory_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"/preferences/{user_id}/{memory_id}")

    def resolve_preference_proposal(
        self,
        user_id: str,
        decision: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/preferences/{user_id}/proposal/resolve",
            json_body={"decision": decision},
        )

    def get_notification_recipient(self, user_id: str) -> dict[str, Any]:
        return self._request("GET", f"/notifications/recipients/{user_id}")

    def register_notification_recipient(
        self,
        user_id: str,
        phone_number: str,
        consent_given: bool,
        consent_source: str = "WEB_UI",
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/notifications/recipients/{user_id}",
            json_body={
                "phone_number": phone_number,
                "consent_given": consent_given,
                "consent_source": consent_source,
            },
        )

    def revoke_notification_consent(self, user_id: str) -> dict[str, Any]:
        return self._request("POST", f"/notifications/recipients/{user_id}/revoke")
