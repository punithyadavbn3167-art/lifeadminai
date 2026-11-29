"""Shared integration provider infrastructure for LifeAdmin AI."""

from integrations.base import (
    IntegrationProviderError,
    redact_sensitive_text,
    sanitize_conversation_history,
)
from integrations.gemini_provider import (
    GeminiConfig,
    GeminiIntentProvider,
    GeminiIntentResponse,
    IntentTaskDetailsSchema,
    IntentTaskSchema,
    classify_genai_error,
    normalize_intent_payload,
)
from integrations.gemini_voice_provider import (
    ALLOWED_AUDIO_EXTENSIONS,
    ALLOWED_AUDIO_MIME_TYPES,
    SUPPORTED_TTS_VOICES,
    GeminiVoiceConfig,
    GeminiVoiceProvider,
    resolve_audio_mime_type,
    validate_audio_bytes,
)

__all__ = [
    "ALLOWED_AUDIO_EXTENSIONS",
    "ALLOWED_AUDIO_MIME_TYPES",
    "GeminiConfig",
    "GeminiIntentProvider",
    "GeminiIntentResponse",
    "GeminiVoiceConfig",
    "GeminiVoiceProvider",
    "IntegrationProviderError",
    "IntentTaskDetailsSchema",
    "IntentTaskSchema",
    "SUPPORTED_TTS_VOICES",
    "classify_genai_error",
    "normalize_intent_payload",
    "redact_sensitive_text",
    "resolve_audio_mime_type",
    "sanitize_conversation_history",
    "validate_audio_bytes",
]
