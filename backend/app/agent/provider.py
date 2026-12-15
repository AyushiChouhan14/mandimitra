"""LLM provider abstraction. Gemini implements tool calling."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.config import get_settings

# Google retires model ids periodically; override with LLM_MODEL when needed.
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
MAX_ATTEMPTS = 3
# On HTTP 429: one retry of the same model, then LLM_FALLBACK_MODEL (if set).
MAX_429_RETRIES = 1
BACKOFF_SECONDS = (1.0, 2.0, 4.0)
BUSY_MESSAGE = "The assistant is busy, try again in a minute."
BUSY_MESSAGE_HI = "सहायक व्यस्त है, एक मिनट बाद फिर कोशिश करें।"

_logger = logging.getLogger("mandimitra.llm")


def busy_message(language: str | None = "en") -> str:
    """User-facing busy copy; never includes status codes or model ids."""
    code = (language or "en").strip().casefold()
    if code.startswith("hi"):
        return BUSY_MESSAGE_HI
    return BUSY_MESSAGE


class LLMError(Exception):
    """Provider configuration or API failure."""


class LLMBusyError(LLMError):
    """Gemini stayed unavailable / rate-limited after retries (and optional fallback)."""


@dataclass
class ChatMessage:
    role: str  # system | user | assistant | tool
    content: str | None = None
    tool_calls: list["ToolCall"] = field(default_factory=list)
    tool_name: str | None = None
    tool_call_id: str | None = None
    # Exact model Content from Gemini (keeps thought_signature on functionCall parts).
    raw_content: Any | None = None


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass
class LLMTurn:
    text: str | None
    tool_calls: list[ToolCall]
    # Pass through response.candidates[0].content unchanged for the next request.
    raw_content: Any | None = None


class LLMProvider(Protocol):
    def complete(
        self,
        *,
        system: str,
        messages: list[ChatMessage],
        tools: list[ToolSpec],
    ) -> LLMTurn: ...


def get_llm_provider() -> LLMProvider:
    settings = get_settings()
    key = settings.llm_api_key.get_secret_value().strip()
    if not key:
        raise LLMError("LLM_API_KEY is not configured.")
    provider = (settings.llm_provider or "gemini").strip().casefold()
    if provider == "gemini":
        model = (settings.llm_model or "").strip() or DEFAULT_GEMINI_MODEL
        fallback = (settings.llm_fallback_model or "").strip() or None
        return GeminiProvider(api_key=key, model=model, fallback_model=fallback)
    raise LLMError(f"Unsupported LLM provider: {settings.llm_provider}")


class GeminiProvider:
    """Google Gemini via the google-genai SDK with manual tool calling."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        fallback_model: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] | None = None,
        generate: Callable[..., Any] | None = None,
    ) -> None:
        self._api_key = api_key
        # Model ids change over time; LLM_MODEL overrides the default.
        self._model = (model or "").strip() or DEFAULT_GEMINI_MODEL
        fallback = (fallback_model or "").strip()
        self._fallback_model = fallback if fallback and fallback != self._model else None
        self._sleep = sleep
        self._jitter = jitter or (lambda: random.uniform(0.0, 0.25))
        # Optional inject for tests; live path uses the google-genai client.
        self._generate = generate

    def complete(
        self,
        *,
        system: str,
        messages: list[ChatMessage],
        tools: list[ToolSpec],
    ) -> LLMTurn:
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise LLMError(
                "google-genai is not installed. Run: pip install google-genai"
            ) from exc

        declarations = [
            types.FunctionDeclaration(
                name=tool.name,
                description=tool.description,
                parameters_json_schema=tool.parameters,
            )
            for tool in tools
        ]
        tool_config = types.Tool(function_declarations=declarations)
        contents = _to_gemini_contents(messages, types)
        request_config = types.GenerateContentConfig(
            system_instruction=system,
            tools=[tool_config],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                disable=True
            ),
            temperature=0.2,
        )

        def call_model(model_name: str) -> Any:
            if self._generate is not None:
                return self._generate(model=model_name, contents=contents, config=request_config)
            client = genai.Client(api_key=self._api_key)
            return client.models.generate_content(
                model=model_name,
                contents=contents,
                config=request_config,
            )

        last_retryable: BaseException | None = None
        retries_429 = 0
        attempt = 0
        while attempt < MAX_ATTEMPTS:
            attempt += 1
            try:
                response = call_model(self._model)
                return _turn_from_response(response)
            except Exception as exc:  # noqa: BLE001
                mapped = _map_gemini_exception(exc, model=self._model)
                if isinstance(mapped, LLMError) and not isinstance(mapped, LLMBusyError):
                    # 400 / 404 / config errors — do not retry.
                    raise mapped from exc
                if not _is_retryable_error(exc):
                    raise mapped from exc

                last_retryable = exc
                status = _http_status(exc)
                label = _error_label(exc)
                if status == 429:
                    if retries_429 >= MAX_429_RETRIES:
                        _logger.warning(
                            "Gemini %s on model=%s; primary 429 retries exhausted",
                            label,
                            self._model,
                        )
                        break
                    retries_429 += 1
                    delay = BACKOFF_SECONDS[0] + self._jitter()
                    _logger.warning(
                        "Gemini %s on model=%s; retrying same model once in %.2fs",
                        label,
                        self._model,
                        delay,
                    )
                    self._sleep(delay)
                    continue

                if attempt >= MAX_ATTEMPTS:
                    break
                delay = BACKOFF_SECONDS[min(attempt - 1, len(BACKOFF_SECONDS) - 1)] + self._jitter()
                _logger.warning(
                    "Gemini %s on model=%s (attempt %s/%s); retrying in %.2fs",
                    label,
                    self._model,
                    attempt,
                    MAX_ATTEMPTS,
                    delay,
                )
                self._sleep(delay)

        if self._fallback_model:
            delay = BACKOFF_SECONDS[min(2, len(BACKOFF_SECONDS) - 1)] + self._jitter()
            _logger.warning(
                "Gemini primary model=%s exhausted; "
                "waiting %.2fs then trying fallback model=%s once",
                self._model,
                delay,
                self._fallback_model,
            )
            self._sleep(delay)
            try:
                response = call_model(self._fallback_model)
                return _turn_from_response(response)
            except Exception as exc:  # noqa: BLE001
                mapped = _map_gemini_exception(exc, model=self._fallback_model)
                if isinstance(mapped, LLMError) and not isinstance(mapped, LLMBusyError):
                    raise mapped from exc
                if not _is_retryable_error(exc):
                    raise mapped from exc
                last_retryable = exc
                _logger.warning(
                    "Gemini fallback model=%s also failed with %s",
                    self._fallback_model,
                    _error_label(exc),
                )

        _logger.error(
            "Gemini unavailable after retries (model=%s fallback=%s last=%s)",
            self._model,
            self._fallback_model or "-",
            _error_label(last_retryable) if last_retryable else "unknown",
        )
        raise LLMBusyError(BUSY_MESSAGE) from last_retryable


def _turn_from_response(response: Any) -> LLMTurn:
    """Build an LLMTurn, keeping the original candidate Content (thought signatures)."""
    raw_content = _original_model_content(response)
    tool_calls = _tool_calls_from_content(raw_content)
    if not tool_calls:
        # Fallback when the SDK exposes calls only on response.function_calls.
        for index, call in enumerate(response.function_calls or []):
            fc = getattr(call, "function_call", None) or call
            name = getattr(fc, "name", None) or getattr(call, "name", None)
            args = getattr(fc, "args", None) or getattr(call, "args", None) or {}
            if not name:
                continue
            tool_calls.append(
                ToolCall(
                    id=getattr(fc, "id", None)
                    or getattr(call, "id", None)
                    or f"call_{index}_{name}",
                    name=str(name),
                    arguments=dict(args),
                )
            )

    if tool_calls:
        return LLMTurn(text=None, tool_calls=tool_calls, raw_content=raw_content)

    text = ""
    try:
        text = (response.text or "").strip()
    except Exception:  # noqa: BLE001 — some mocked responses omit .text
        text = _text_from_content(raw_content)
    return LLMTurn(text=text or "", tool_calls=[], raw_content=raw_content)


def _original_model_content(response: Any) -> Any | None:
    """Return candidates[0].content exactly as received — do not rebuild parts."""
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return None
    return getattr(candidates[0], "content", None)


def _tool_calls_from_content(content: Any | None) -> list[ToolCall]:
    """Extract function calls in part order (matches parallel call / response order)."""
    tool_calls: list[ToolCall] = []
    parts = getattr(content, "parts", None) or []
    for index, part in enumerate(parts):
        fc = getattr(part, "function_call", None)
        if fc is None:
            continue
        name = getattr(fc, "name", None)
        if not name:
            continue
        tool_calls.append(
            ToolCall(
                id=getattr(fc, "id", None) or f"call_{index}_{name}",
                name=str(name),
                arguments=dict(getattr(fc, "args", None) or {}),
            )
        )
    return tool_calls


def _text_from_content(content: Any | None) -> str:
    parts = getattr(content, "parts", None) or []
    chunks: list[str] = []
    for part in parts:
        text = getattr(part, "text", None)
        if text:
            chunks.append(text)
    return "".join(chunks).strip()


def _to_gemini_contents(messages: list[ChatMessage], types: Any) -> list[Any]:
    """Build Gemini contents; never rebuild model functionCall parts (keeps thought_signature)."""
    contents: list[Any] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        if message.role == "user":
            contents.append(
                types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=message.content or "")],
                )
            )
            index += 1
        elif message.role == "assistant":
            # Official tool-loop pattern: append the model's original Content as-is.
            # https://ai.google.dev/gemini-api/docs/function-calling
            # Thought signatures live on functionCall parts and must not be stripped.
            if message.raw_content is not None:
                contents.append(message.raw_content)
            else:
                # Test / non-Gemini providers only — live Gemini always sets raw_content.
                parts: list[Any] = []
                if message.content:
                    parts.append(types.Part.from_text(text=message.content))
                for call in message.tool_calls:
                    parts.append(
                        types.Part.from_function_call(
                            name=call.name,
                            args=call.arguments,
                        )
                    )
                if parts:
                    contents.append(types.Content(role="model", parts=parts))
            index += 1
        elif message.role == "tool":
            # Internal role stays "tool"; Gemini only accepts user|model for this API.
            # Parallel calls: one model turn → one user turn with all function_response parts, in order.
            tool_parts: list[Any] = []
            while index < len(messages) and messages[index].role == "tool":
                tool_message = messages[index]
                tool_parts.append(
                    types.Part.from_function_response(
                        name=tool_message.tool_name or "tool",
                        response={"result": _parse_tool_payload(tool_message.content)},
                    )
                )
                index += 1
            contents.append(types.Content(role="user", parts=tool_parts))
        else:
            index += 1
    return contents


def _parse_tool_payload(content: str | None) -> Any:
    if content is None:
        return {"ok": False, "error": "empty tool result"}
    import json

    try:
        return json.loads(content)
    except json.JSONDecodeError:
        return {"raw": content}


def _http_status(exc: BaseException) -> int | None:
    for attr in ("code", "status_code", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.isdigit():
            return int(value)
    text = str(exc).casefold()
    # Prefer explicit labels over bare digits buried in other text.
    if "503" in text or "unavailable" in text:
        return 503
    if "429" in text or "resource_exhausted" in text or "rate limit" in text:
        return 429
    if "404" in text or "not_found" in text:
        return 404
    if "400" in text or "invalid_argument" in text or "bad request" in text:
        return 400
    return None


def _error_label(exc: BaseException | None) -> str:
    if exc is None:
        return "unknown"
    status = _http_status(exc)
    if status == 503:
        return "503 UNAVAILABLE"
    if status == 429:
        return "429 RATE_LIMIT"
    if status == 404:
        return "404 NOT_FOUND"
    if status == 400:
        return "400 BAD_REQUEST"
    return type(exc).__name__


def _is_retryable_error(exc: BaseException) -> bool:
    """Retry only transient capacity / rate-limit failures — never 400 or 404."""
    if _is_client_error_no_retry(exc):
        return False
    status = _http_status(exc)
    if status in {503, 429}:
        return True
    text = str(exc).casefold()
    if "unavailable" in text or "high demand" in text or "resource_exhausted" in text:
        return True
    if "rate limit" in text or "too many requests" in text:
        return True
    return False


def _is_client_error_no_retry(exc: BaseException) -> bool:
    status = _http_status(exc)
    if status in {400, 404}:
        return True
    if _is_model_not_found_error(exc):
        return True
    text = str(exc).casefold()
    if "400" in text and ("invalid" in text or "bad request" in text):
        return True
    return False


def _is_model_not_found_error(exc: BaseException) -> bool:
    """True for Gemini 404 / NOT_FOUND responses about a missing model id."""
    text = str(exc).casefold()
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 404:
        return True
    if "404" in text and (
        "not found" in text
        or "not_found" in text
        or "models/" in text
        or "is not found" in text
    ):
        return True
    if "not_found" in text and "model" in text:
        return True
    return False


def _map_gemini_exception(exc: BaseException, *, model: str) -> LLMError:
    if _is_model_not_found_error(exc):
        return LLMError(
            f"Gemini model '{model}' was not found (404). "
            f"Set LLM_MODEL in .env to a current model id "
            f"(for example {DEFAULT_GEMINI_MODEL}). "
            "Model names change over time."
        )
    if _is_retryable_error(exc):
        return LLMBusyError(BUSY_MESSAGE)
    return LLMError(f"Gemini request failed: {exc}")
