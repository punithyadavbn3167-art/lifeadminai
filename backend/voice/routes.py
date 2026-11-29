"""Authenticated Gemini voice input (STT), voice sessions, voice-to-chat, and TTS endpoints."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field

from agents.intent_detector import detect_intent
from auth.dependencies import get_current_user
from integrations.base import IntegrationProviderError
from integrations.gemini_voice_provider import (
    ALLOWED_AUDIO_EXTENSIONS,
    GeminiVoiceProvider,
    resolve_audio_mime_type,
    validate_audio_bytes,
)
from voice.session_manager import (
    append_text,
    confirm_session,
    create_session,
    get_session,
    update_transcription,
)
from voice.transcription import get_voice_provider, transcribe_audio
from web_chat.routes import _get_owned_conversation, process_authenticated_web_message

logger = logging.getLogger("lifeadmin.voice")

router = APIRouter(
    prefix="/voice",
    tags=["Voice"],
)

ALLOWED_TYPES = ALLOWED_AUDIO_EXTENSIONS


class CreateSessionRequest(BaseModel):
    user_id: str | None = None


class EditTranscriptionRequest(BaseModel):
    transcription: str


class AppendTextRequest(BaseModel):
    text: str


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    voice: str | None = None
    conversation_id: str | None = None


async def _read_and_validate_upload(
    file: UploadFile,
    provider: GeminiVoiceProvider,
) -> tuple[bytes, str, str]:
    filename = file.filename or "audio.wav"
    resolved_mime = resolve_audio_mime_type(
        filename=filename,
        mime_type=file.content_type,
    )
    max_bytes = provider.config.max_upload_bytes
    audio_bytes = await file.read(max_bytes + 1)
    validate_audio_bytes(audio_bytes, resolved_mime, max_bytes)
    return audio_bytes, resolved_mime, filename


@router.get("/status")
async def voice_status(
    current_user: dict = Depends(get_current_user),
):
    """Return non-secret Gemini STT and TTS configuration/readiness status."""
    _ = current_user
    return get_voice_provider().get_status()


@router.post("/transcribe")
async def transcribe_voice(
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """Transcribe an uploaded audio clip using Google Gemini audio understanding."""
    _ = current_user
    provider = get_voice_provider()

    try:
        audio_bytes, resolved_mime, filename = await _read_and_validate_upload(file, provider)
        transcription = await provider.transcribe_audio(
            audio_bytes=audio_bytes,
            mime_type=resolved_mime,
            filename=filename,
        )
        return {
            "status": "success",
            "filename": filename,
            "mime_type": resolved_mime,
            "model": provider.config.audio_model,
            "transcription": transcription,
            "needs_confirmation": True,
        }
    except IntegrationProviderError as err:
        raise HTTPException(status_code=err.http_status, detail=err.message) from err
    except HTTPException:
        raise
    except ValueError as err:
        raise HTTPException(status_code=422, detail=str(err)) from err
    except Exception as err:
        logger.warning("Unexpected Gemini transcription failure: %s", err.__class__.__name__)
        raise HTTPException(status_code=502, detail="Gemini transcription failed.") from err
    finally:
        await file.close()


@router.post("/chat")
async def voice_to_chat(
    conversation_id: str = Form(...),
    file: UploadFile = File(...),
    client_message_id: str | None = Form(default=None),
    current_user: dict = Depends(get_current_user),
):
    """Transcribe spoken audio and route it through the authenticated chat & approval pipeline."""
    auth_uid = current_user["user_id"]
    _get_owned_conversation(conversation_id, auth_uid)
    provider = get_voice_provider()

    try:
        audio_bytes, resolved_mime, filename = await _read_and_validate_upload(file, provider)
        transcription = await provider.transcribe_audio(
            audio_bytes=audio_bytes,
            mime_type=resolved_mime,
            filename=filename,
        )
    except IntegrationProviderError as err:
        raise HTTPException(status_code=err.http_status, detail=err.message) from err
    except HTTPException:
        raise
    except ValueError as err:
        raise HTTPException(status_code=422, detail=str(err)) from err
    finally:
        await file.close()

    chat_result = await process_authenticated_web_message(
        conversation_id=conversation_id,
        auth_uid=auth_uid,
        content=transcription,
        client_message_id=client_message_id,
        channel="VOICE",
    )
    return {
        **chat_result,
        "transcription": transcription,
        "filename": filename,
        "mime_type": resolved_mime,
        "audio_model": provider.config.audio_model,
    }


@router.post("/speak")
async def synthesize_voice_reply(
    request: SpeakRequest,
    current_user: dict = Depends(get_current_user),
):
    """Synthesize playable WAV speech from an assistant reply when requested by the user."""
    if request.conversation_id:
        _get_owned_conversation(request.conversation_id, current_user["user_id"])

    provider = get_voice_provider()
    try:
        result = await provider.synthesize_speech(
            text=request.text,
            voice_name=request.voice,
        )
        return Response(
            content=result["audio_bytes"],
            media_type=result["mime_type"],
            headers={
                "X-Voice-Model": result["model"],
                "X-Voice-Name": result["voice"],
                "Content-Disposition": 'inline; filename="lifeadmin_reply.wav"',
            },
        )
    except IntegrationProviderError as err:
        raise HTTPException(status_code=err.http_status, detail=err.message) from err
    except HTTPException:
        raise
    except Exception as err:
        logger.warning("Unexpected Gemini TTS failure: %s", err.__class__.__name__)
        raise HTTPException(status_code=502, detail="Gemini TTS failed.") from err


@router.post("/sessions")
async def start_voice_session(
    request: CreateSessionRequest,
    current_user: dict = Depends(get_current_user),
):
    auth_uid = current_user["user_id"]
    if request.user_id and request.user_id.strip() != auth_uid:
        raise HTTPException(status_code=403, detail="Cannot create voice session for another user.")
    session = create_session(auth_uid)
    return {"status": "success", "session": session}


def _require_owned_voice_session(session_id: str, current_user: dict) -> dict:
    session = get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Voice session not found.")
    if session.get("user_id") != current_user["user_id"]:
        raise HTTPException(status_code=403, detail="Voice session does not belong to this user.")
    return session


@router.get("/sessions/{session_id}")
async def read_voice_session(
    session_id: str,
    current_user: dict = Depends(get_current_user),
):
    return _require_owned_voice_session(session_id, current_user)


@router.patch("/sessions/{session_id}/edit")
async def edit_voice_session(
    session_id: str,
    request: EditTranscriptionRequest,
    current_user: dict = Depends(get_current_user),
):
    _require_owned_voice_session(session_id, current_user)
    session = update_transcription(session_id, request.transcription)
    if not session:
        raise HTTPException(status_code=404, detail="Voice session not found.")
    return {"status": "success", "session": session}


@router.post("/sessions/{session_id}/continue")
async def continue_voice_session(
    session_id: str,
    request: AppendTextRequest,
    current_user: dict = Depends(get_current_user),
):
    _require_owned_voice_session(session_id, current_user)
    session = append_text(session_id, request.text)
    if not session:
        raise HTTPException(status_code=404, detail="Voice session not found.")
    return {"status": "success", "session": session}


@router.post("/sessions/{session_id}/confirm")
async def confirm_voice_session(
    session_id: str,
    current_user: dict = Depends(get_current_user),
):
    _require_owned_voice_session(session_id, current_user)
    try:
        session = confirm_session(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="Voice session not found.")
        return {"status": "success", "message": "Voice request confirmed.", "session": session}
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err


@router.post("/sessions/{session_id}/transcribe")
async def transcribe_into_session(
    session_id: str,
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    _require_owned_voice_session(session_id, current_user)
    provider = get_voice_provider()

    try:
        audio_bytes, resolved_mime, filename = await _read_and_validate_upload(file, provider)
        transcription = await transcribe_audio(
            audio_bytes=audio_bytes,
            mime_type=resolved_mime,
            filename=filename,
        )
        updated_session = append_text(session_id, transcription)
        return {
            "status": "success",
            "message": "Audio transcribed and saved to session.",
            "transcription": transcription,
            "session": updated_session,
        }
    except IntegrationProviderError as err:
        raise HTTPException(status_code=err.http_status, detail=err.message) from err
    except HTTPException:
        raise
    except ValueError as err:
        raise HTTPException(status_code=422, detail=str(err)) from err
    except Exception as err:
        logger.warning("Unexpected session transcription failure: %s", err.__class__.__name__)
        raise HTTPException(status_code=502, detail="Gemini transcription failed.") from err
    finally:
        await file.close()


@router.post("/sessions/{session_id}/analyze")
async def analyze_voice_session(
    session_id: str,
    current_user: dict = Depends(get_current_user),
):
    session = _require_owned_voice_session(session_id, current_user)
    if session["status"] != "CONFIRMED":
        raise HTTPException(
            status_code=400,
            detail="Please confirm the voice request before analysis.",
        )

    try:
        result = await detect_intent(session["transcription"])
        return {
            "status": "success",
            "message": "Voice request analyzed successfully.",
            "session_id": session_id,
            "analysis": result,
        }
    except IntegrationProviderError as err:
        raise HTTPException(status_code=err.http_status, detail=err.message) from err
    except ValueError as err:
        raise HTTPException(status_code=422, detail=str(err)) from err
    except Exception as err:
        logger.warning("Intent detection error in voice analyze: %s", err.__class__.__name__)
        raise HTTPException(status_code=502, detail="Intent detection failed.") from err
