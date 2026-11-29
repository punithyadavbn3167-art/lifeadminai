"""Google Gemini audio understanding (STT) and text-to-speech (TTS) provider."""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
import re
import wave
from dataclasses import dataclass
from typing import Any, Callable

from dotenv import load_dotenv
from google import genai
from google.genai import types

from integrations.base import IntegrationProviderError, redact_sensitive_text
from integrations.gemini_provider import classify_genai_error

logger = logging.getLogger("lifeadmin.voice")

ALLOWED_AUDIO_EXTENSIONS: dict[str, str] = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".webm": "audio/webm",
    ".flac": "audio/flac",
    ".mp4": "audio/mp4",
    ".mpeg": "audio/mpeg",
    ".mpga": "audio/mpeg",
}

ALLOWED_AUDIO_MIME_TYPES: dict[str, str] = {
    "audio/wav": "audio/wav",
    "audio/x-wav": "audio/wav",
    "audio/wave": "audio/wav",
    "audio/mpeg": "audio/mpeg",
    "audio/mp3": "audio/mpeg",
    "audio/mp4": "audio/mp4",
    "audio/m4a": "audio/mp4",
    "audio/x-m4a": "audio/mp4",
    "audio/ogg": "audio/ogg",
    "audio/webm": "audio/webm",
    "audio/flac": "audio/flac",
}

SUPPORTED_TTS_VOICES = (
    "Kore",
    "Puck",
    "Charon",
    "Fenrir",
    "Aoede",
    "Zephyr",
    "Leda",
    "Orus",
)

_VOICE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,31}$")
_PCM_RATE_RE = re.compile(r"rate=(\d{4,6})", re.IGNORECASE)

STT_PROMPT = (
    "Transcribe this audio accurately. "
    "Preserve the language and currency/numbers spoken by the user. "
    "Do not translate it and do not add commentary. "
    "Return only the spoken words."
)


@dataclass(frozen=True)
class GeminiVoiceConfig:
    """Environment-backed configuration for Gemini voice input (STT) and output (TTS)."""

    api_key: str
    audio_model: str
    tts_model: str
    tts_voice: str
    timeout_seconds: float
    max_upload_mb: float
    max_retries: int
    retry_backoff_seconds: float

    @property
    def max_upload_bytes(self) -> int:
        return int(self.max_upload_mb * 1024 * 1024)

    @classmethod
    def from_env(cls) -> "GeminiVoiceConfig":
        load_dotenv()
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        audio_model = (
            os.getenv("GEMINI_AUDIO_MODEL", "").strip()
            or os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
            or "gemini-2.5-flash"
        )
        tts_model = (
            os.getenv("GEMINI_TTS_MODEL", "gemini-2.5-flash-preview-tts").strip()
            or "gemini-2.5-flash-preview-tts"
        )
        tts_voice = os.getenv("GEMINI_TTS_VOICE", "Kore").strip() or "Kore"

        try:
            timeout_s = max(
                1.0,
                float(
                    os.getenv("GEMINI_AUDIO_TIMEOUT_SECONDS")
                    or os.getenv("GEMINI_TIMEOUT_SECONDS")
                    or "30"
                ),
            )
        except ValueError:
            timeout_s = 30.0

        try:
            max_mb = max(1.0, min(50.0, float(os.getenv("MAX_AUDIO_UPLOAD_MB", "15"))))
        except ValueError:
            max_mb = 15.0

        try:
            max_retries = max(0, min(4, int(os.getenv("GEMINI_MAX_RETRIES", "2"))))
        except ValueError:
            max_retries = 2

        try:
            backoff_s = max(0.0, float(os.getenv("GEMINI_RETRY_BACKOFF_SECONDS", "0.5")))
        except ValueError:
            backoff_s = 0.5

        return cls(
            api_key=api_key,
            audio_model=audio_model,
            tts_model=tts_model,
            tts_voice=tts_voice,
            timeout_seconds=timeout_s,
            max_upload_mb=max_mb,
            max_retries=max_retries,
            retry_backoff_seconds=backoff_s,
        )


def resolve_audio_mime_type(
    filename: str | None = None,
    mime_type: str | None = None,
) -> str:
    """Resolve and validate supported audio MIME type from filename or MIME header."""
    if isinstance(mime_type, str) and mime_type.strip():
        base_mime = mime_type.split(";", 1)[0].strip().lower()
        if base_mime in ALLOWED_AUDIO_MIME_TYPES:
            return ALLOWED_AUDIO_MIME_TYPES[base_mime]
        if base_mime and base_mime != "application/octet-stream":
            raise IntegrationProviderError(
                f"Unsupported audio MIME type: {base_mime}.",
                provider="gemini_voice",
                error_code="UNSUPPORTED_FORMAT",
                http_status=400,
                retryable=False,
            )

    if isinstance(filename, str) and "." in filename:
        ext = "." + filename.rsplit(".", 1)[-1].strip().lower()
        if ext in ALLOWED_AUDIO_EXTENSIONS:
            return ALLOWED_AUDIO_EXTENSIONS[ext]

    raise IntegrationProviderError(
        "Unsupported audio format. Allowed formats: WAV, MP3, M4A, OGG, WebM, FLAC.",
        provider="gemini_voice",
        error_code="UNSUPPORTED_FORMAT",
        http_status=400,
        retryable=False,
    )


def validate_audio_bytes(
    audio_bytes: bytes,
    mime_type: str,
    max_upload_bytes: int,
) -> None:
    """Validate non-empty size bounds and container magic header for uploaded audio."""
    if not isinstance(audio_bytes, (bytes, bytearray)) or len(audio_bytes) == 0:
        raise IntegrationProviderError(
            "Audio file is empty.",
            provider="gemini_voice",
            error_code="INVALID_AUDIO",
            http_status=400,
            retryable=False,
        )

    if len(audio_bytes) > max_upload_bytes:
        max_mb = max_upload_bytes / (1024 * 1024)
        raise IntegrationProviderError(
            f"Audio file exceeds the {max_mb:g} MB upload limit.",
            provider="gemini_voice",
            error_code="PAYLOAD_TOO_LARGE",
            http_status=413,
            retryable=False,
        )

    head = bytes(audio_bytes[:16])
    valid_magic = True
    if mime_type == "audio/wav":
        valid_magic = len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    elif mime_type == "audio/ogg":
        valid_magic = head.startswith(b"OggS")
    elif mime_type == "audio/flac":
        valid_magic = head.startswith(b"fLaC")
    elif mime_type == "audio/webm":
        valid_magic = head.startswith(b"\x1a\x45\xdf\xa3")
    elif mime_type == "audio/mp4":
        valid_magic = len(head) >= 8 and b"ftyp" in head[4:12]
    elif mime_type == "audio/mpeg":
        valid_magic = head.startswith(b"ID3") or (
            len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0
        )

    if not valid_magic:
        raise IntegrationProviderError(
            f"Invalid or corrupted {mime_type} audio payload.",
            provider="gemini_voice",
            error_code="INVALID_AUDIO",
            http_status=422,
            retryable=False,
        )


def _pcm_to_wav(pcm_bytes: bytes, sample_rate: int = 24000) -> bytes:
    """Wrap raw 16-bit mono PCM bytes from Gemini TTS into a playable RIFF WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _normalize_tts_output(raw_data: bytes | str, raw_mime: str | None) -> tuple[bytes, str]:
    """Validate returned Gemini TTS audio and convert raw PCM into browser-playable WAV."""
    if isinstance(raw_data, str):
        try:
            audio_bytes = base64.b64decode(raw_data, validate=True)
        except Exception as exc:
            raise IntegrationProviderError(
                "Gemini TTS returned malformed base64 audio.",
                provider="gemini_voice",
                error_code="INVALID_RESPONSE",
                http_status=502,
                retryable=False,
            ) from exc
    elif isinstance(raw_data, (bytes, bytearray)):
        audio_bytes = bytes(raw_data)
    else:
        raise IntegrationProviderError(
            "Gemini TTS returned an unsupported audio payload type.",
            provider="gemini_voice",
            error_code="INVALID_RESPONSE",
            http_status=502,
            retryable=False,
        )

    if not audio_bytes:
        raise IntegrationProviderError(
            "Gemini TTS returned empty audio.",
            provider="gemini_voice",
            error_code="INVALID_RESPONSE",
            http_status=502,
            retryable=False,
        )

    mime_full = (raw_mime or "").strip().lower()
    mime_base = mime_full.split(";", 1)[0].strip()

    if mime_base in {"audio/l16", "audio/pcm", "audio/raw"} or "codec=pcm" in mime_full:
        rate_match = _PCM_RATE_RE.search(mime_full)
        sample_rate = int(rate_match.group(1)) if rate_match else 24000
        if sample_rate < 8000 or sample_rate > 96000:
            sample_rate = 24000
        return _pcm_to_wav(audio_bytes, sample_rate=sample_rate), "audio/wav"

    if mime_base in ALLOWED_AUDIO_MIME_TYPES:
        out_mime = ALLOWED_AUDIO_MIME_TYPES[mime_base]
        validate_audio_bytes(audio_bytes, out_mime, max_upload_bytes=50 * 1024 * 1024)
        return audio_bytes, out_mime

    raise IntegrationProviderError(
        f"Gemini TTS returned unsupported audio format: {mime_base or 'unknown'}.",
        provider="gemini_voice",
        error_code="INVALID_RESPONSE",
        http_status=502,
        retryable=False,
    )


class GeminiVoiceProvider:
    """Official google-genai SDK provider for audio transcription (STT) and TTS."""

    def __init__(
        self,
        config: GeminiVoiceConfig | None = None,
        client_factory: Callable[[GeminiVoiceConfig], Any] | None = None,
    ) -> None:
        self.config = config or GeminiVoiceConfig.from_env()
        self._client_factory = client_factory

    def _build_client(self) -> Any:
        if not self.config.api_key:
            raise IntegrationProviderError(
                "Gemini voice integration is unavailable because GEMINI_API_KEY is not configured.",
                provider="gemini_voice",
                error_code="CONFIGURATION_ERROR",
                http_status=503,
                retryable=False,
            )
        if self._client_factory is not None:
            return self._client_factory(self.config)
        timeout_ms = max(1000, int(self.config.timeout_seconds * 1000))
        return genai.Client(
            api_key=self.config.api_key,
            http_options=types.HttpOptions(timeout=timeout_ms),
        )

    async def _run_with_retries(self, fn: Callable[[], Any]) -> Any:
        attempts = self.config.max_retries + 1
        last_error: IntegrationProviderError | None = None

        for attempt in range(attempts):
            try:
                per_call_timeout = self.config.timeout_seconds + 2.0
                return await asyncio.wait_for(
                    asyncio.to_thread(fn),
                    timeout=per_call_timeout,
                )
            except Exception as exc:
                mapped = classify_genai_error(exc, self.config.timeout_seconds)
                mapped = IntegrationProviderError(
                    mapped.message,
                    provider="gemini_voice",
                    error_code=mapped.error_code,
                    http_status=mapped.http_status,
                    retryable=mapped.retryable,
                )
                last_error = mapped
                if not mapped.retryable or attempt >= attempts - 1:
                    raise mapped from exc
                sleep_seconds = self.config.retry_backoff_seconds * (2 ** attempt)
                if sleep_seconds > 0:
                    await asyncio.sleep(sleep_seconds)

        assert last_error is not None
        raise last_error

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str | None = "audio/wav",
        filename: str | None = None,
    ) -> str:
        """Transcribe validated audio bytes into text via Gemini audio understanding."""
        resolved_mime = resolve_audio_mime_type(filename=filename, mime_type=mime_type)
        validate_audio_bytes(audio_bytes, resolved_mime, self.config.max_upload_bytes)

        def _call_stt() -> str:
            client = self._build_client()
            response = client.models.generate_content(
                model=self.config.audio_model,
                contents=[
                    STT_PROMPT,
                    types.Part.from_bytes(data=audio_bytes, mime_type=resolved_mime),
                ],
                config=types.GenerateContentConfig(temperature=0.0),
            )
            text = getattr(response, "text", None)
            if not text or not str(text).strip():
                raise IntegrationProviderError(
                    "Gemini returned an empty transcription.",
                    provider="gemini_voice",
                    error_code="INVALID_RESPONSE",
                    http_status=502,
                    retryable=False,
                )
            return str(text).strip()

        logger.info("Running Gemini STT (model=%s, mime=%s, bytes=%d)", self.config.audio_model, resolved_mime, len(audio_bytes))
        return await self._run_with_retries(_call_stt)

    async def synthesize_speech(
        self,
        text: str,
        *,
        voice_name: str | None = None,
    ) -> dict[str, Any]:
        """Generate playable WAV audio for an assistant reply via Gemini TTS."""
        if not isinstance(text, str) or not text.strip():
            raise IntegrationProviderError(
                "Text is required for speech synthesis.",
                provider="gemini_voice",
                error_code="INVALID_INPUT",
                http_status=400,
                retryable=False,
            )

        clean_text = redact_sensitive_text(text.strip())
        if len(clean_text) > 4000:
            clean_text = clean_text[:4000]

        chosen_voice = (voice_name or self.config.tts_voice or "Kore").strip()
        if not _VOICE_NAME_RE.match(chosen_voice):
            raise IntegrationProviderError(
                "Invalid Gemini TTS voice name.",
                provider="gemini_voice",
                error_code="INVALID_INPUT",
                http_status=400,
                retryable=False,
            )

        def _call_tts() -> dict[str, Any]:
            client = self._build_client()
            response = client.models.generate_content(
                model=self.config.tts_model,
                contents=clean_text,
                config=types.GenerateContentConfig(
                    response_modalities=["AUDIO"],
                    speech_config=types.SpeechConfig(
                        voice_config=types.VoiceConfig(
                            prebuilt_voice_config=types.PrebuiltVoiceConfig(
                                voice_name=chosen_voice,
                            )
                        )
                    ),
                ),
            )

            candidates = getattr(response, "candidates", None) or []
            inline_part = None
            for cand in candidates:
                content = getattr(cand, "content", None)
                parts = getattr(content, "parts", None) or []
                for part in parts:
                    inline = getattr(part, "inline_data", None)
                    if inline is not None and getattr(inline, "data", None):
                        inline_part = inline
                        break
                if inline_part is not None:
                    break

            if inline_part is None:
                raise IntegrationProviderError(
                    "Gemini TTS returned no audio data.",
                    provider="gemini_voice",
                    error_code="INVALID_RESPONSE",
                    http_status=502,
                    retryable=False,
                )

            audio_bytes, out_mime = _normalize_tts_output(
                inline_part.data,
                getattr(inline_part, "mime_type", None),
            )
            return {
                "audio_bytes": audio_bytes,
                "mime_type": out_mime,
                "voice": chosen_voice,
                "model": self.config.tts_model,
            }

        logger.info("Running Gemini TTS (model=%s, voice=%s, chars=%d)", self.config.tts_model, chosen_voice, len(clean_text))
        return await self._run_with_retries(_call_tts)

    def get_status(self) -> dict[str, Any]:
        """Return non-secret Gemini voice capability status."""
        configured = bool(self.config.api_key)
        return {
            "provider": "google-genai",
            "api_key_configured": configured,
            "audio_model": self.config.audio_model,
            "tts_model": self.config.tts_model,
            "tts_voice": self.config.tts_voice,
            "supported_tts_voices": list(SUPPORTED_TTS_VOICES),
            "max_audio_upload_mb": self.config.max_upload_mb,
            "timeout_seconds": self.config.timeout_seconds,
            "stt_ready": configured,
            "tts_ready": configured,
            "status": "READY" if configured else "NEEDS_CONFIGURATION",
            "setup_message": (
                None
                if configured
                else "Set GEMINI_API_KEY in backend/.env to enable Gemini voice transcription and playback."
            ),
        }
