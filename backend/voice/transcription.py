"""Speech-to-text transcription helper backed by Google Gemini audio understanding."""

from __future__ import annotations

from integrations.gemini_voice_provider import GeminiVoiceProvider


def get_voice_provider(client_factory=None) -> GeminiVoiceProvider:
    """Create a GeminiVoiceProvider configured from environment variables."""
    return GeminiVoiceProvider(client_factory=client_factory)


async def transcribe_audio(
    audio_bytes: bytes,
    mime_type: str = "audio/wav",
    filename: str | None = None,
) -> str:
    """Transcribe uploaded audio bytes using the configured Gemini audio provider."""
    provider = get_voice_provider()
    return await provider.transcribe_audio(
        audio_bytes=audio_bytes,
        mime_type=mime_type,
        filename=filename,
    )
