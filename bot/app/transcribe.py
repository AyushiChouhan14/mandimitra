"""Voice-note transcription via the same Gemini ``LLM_API_KEY`` as the API."""

from __future__ import annotations

import logging
from typing import Protocol

_logger = logging.getLogger("mandimitra.bot")

_PROMPT = (
    "Transcribe this farmer voice note into plain text only. "
    "Keep the original language (Hindi, English, or Hinglish). "
    "Do not translate. Do not add commentary."
)


class Transcriber(Protocol):
    async def transcribe(self, audio_bytes: bytes, mime_type: str) -> str: ...


class GeminiTranscriber:
    """Uses google-genai with the repo ``LLM_API_KEY`` (simplest path we already have)."""

    def __init__(self, api_key: str, model: str) -> None:
        self._api_key = api_key
        self._model = model

    async def transcribe(self, audio_bytes: bytes, mime_type: str) -> str:
        if not self._api_key:
            raise TranscriptionError("missing_llm_key")
        if not audio_bytes:
            raise TranscriptionError("empty_audio")

        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise TranscriptionError("google-genai is not installed") from exc

        # Sync SDK call off the hot path is fine for a single voice note.
        def _run() -> str:
            client = genai.Client(api_key=self._api_key)
            response = client.models.generate_content(
                model=self._model,
                contents=[
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
                            types.Part.from_text(text=_PROMPT),
                        ],
                    )
                ],
            )
            text = (getattr(response, "text", None) or "").strip()
            if not text:
                raise TranscriptionError("empty_transcript")
            return text

        try:
            import asyncio

            return await asyncio.to_thread(_run)
        except TranscriptionError:
            raise
        except Exception as exc:  # noqa: BLE001
            # Do not log the API key or raw audio.
            _logger.warning("transcription failed: %s", type(exc).__name__)
            raise TranscriptionError("gemini_failed") from exc


class TranscriptionError(RuntimeError):
    pass
