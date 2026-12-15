"""Run one farmer question through the LLM + tool loop and log it."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.agent.prompt import SYSTEM_PROMPT, language_instruction
from app.agent.provider import ChatMessage, LLMProvider, get_llm_provider
from app.agent.tools import TOOL_SPECS, execute_tool, tool_result_json
from app.models import ChatLog

MAX_TOOL_ROUNDS = 5


@dataclass
class ToolCallRecord:
    name: str
    arguments: dict[str, Any]
    result: dict[str, Any]


@dataclass
class ChatResult:
    answer: str
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    log_id: int | None = None
    language: str = "en"


def normalize_ui_language(language: str | None) -> str:
    """Map UI language codes to en|hi (default en)."""
    code = (language or "en").strip().casefold()
    if code.startswith("hi"):
        return "hi"
    return "en"


def run_chat(
    db: Session,
    question: str,
    *,
    provider: LLMProvider | None = None,
    language: str = "en",
    locale_hint: str | None = None,
) -> ChatResult:
    text = question.strip()
    if not text:
        raise ValueError("question must not be empty")

    # ``language`` is the UI setting; ``locale_hint`` kept as a deprecated alias.
    ui_language = normalize_ui_language(language or locale_hint or "en")
    llm = provider or get_llm_provider()
    messages: list[ChatMessage] = [ChatMessage(role="user", content=text)]
    recorded: list[ToolCallRecord] = []

    system = f"{SYSTEM_PROMPT}\n\n{language_instruction(ui_language)}"

    for _ in range(MAX_TOOL_ROUNDS):
        turn = llm.complete(system=system, messages=messages, tools=TOOL_SPECS)
        if turn.tool_calls:
            # Keep the model's original Content (all parts, including thought_signature).
            # Do not rebuild functionCall parts — required by Gemini thought signatures.
            messages.append(
                ChatMessage(
                    role="assistant",
                    content=None,
                    tool_calls=turn.tool_calls,
                    raw_content=turn.raw_content,
                )
            )
            # Execute parallel calls in order; responses are later sent as one tool turn.
            for call in turn.tool_calls:
                result = execute_tool(db, call.name, call.arguments)
                recorded.append(
                    ToolCallRecord(
                        name=call.name,
                        arguments=dict(call.arguments),
                        result=result,
                    )
                )
                messages.append(
                    ChatMessage(
                        role="tool",
                        content=tool_result_json(result),
                        tool_name=call.name,
                        tool_call_id=call.id,
                    )
                )
            continue

        answer = (turn.text or "").strip()
        if not answer:
            answer = (
                "I could not form an answer from the tools. "
                "Please try again with a crop and mandi name."
                if ui_language == "en"
                else "उपकरणों से जवाब नहीं बन सका। फसल और मंडी का नाम लिखकर फिर पूछें।"
            )
        log_id = _persist_log(db, question=text, answer=answer, tool_calls=recorded)
        return ChatResult(
            answer=answer,
            tool_calls=recorded,
            log_id=log_id,
            language=ui_language,
        )

    # Safety stop after too many tool rounds.
    answer = (
        "I looked up several tools but could not finish a clear answer. "
        "Please ask again with one crop and one mandi."
        if ui_language == "en"
        else "कई उपकरण देखे, पर साफ़ जवाब नहीं बन सका। एक फसल और एक मंडी लिखकर फिर पूछें।"
    )
    log_id = _persist_log(db, question=text, answer=answer, tool_calls=recorded)
    return ChatResult(
        answer=answer,
        tool_calls=recorded,
        log_id=log_id,
        language=ui_language,
    )


def _persist_log(
    db: Session,
    *,
    question: str,
    answer: str,
    tool_calls: list[ToolCallRecord],
) -> int:
    payload = [
        {
            "name": call.name,
            "arguments": call.arguments,
            "result": call.result,
        }
        for call in tool_calls
    ]
    row = ChatLog(
        created_at=dt.datetime.now(dt.timezone.utc),
        question=question,
        answer=answer,
        tool_calls=payload,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return int(row.id)
