"""POST /chat — farmer questions through the tool-using agent."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.agent.provider import BUSY_MESSAGE, LLMBusyError, LLMError
from app.agent.runner import normalize_ui_language, run_chat
from app.db import get_db
from app.schemas import ChatRequest, ChatResponse, ChatToolCall

router = APIRouter(tags=["chat"])

_DISCLAIMER = {
    "en": "This is guidance based on past data, not a guarantee.",
    "hi": "यह पुराने आँकड़ों पर आधारित सलाह है, कोई गारंटी नहीं।",
}


@router.post("/chat", response_model=ChatResponse)
def post_chat(body: ChatRequest, db: Session = Depends(get_db)) -> ChatResponse:
    """Answer a farmer question using price / weather / signal tools only."""
    message = body.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="message must not be empty.")

    # Prefer explicit UI ``language``; fall back to deprecated ``locale``.
    language = normalize_ui_language(body.language or body.locale or "en")
    try:
        result = run_chat(db, message, language=language)
    except LLMBusyError as exc:
        raise HTTPException(status_code=503, detail=BUSY_MESSAGE) from exc
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return ChatResponse(
        answer=result.answer,
        tools_used=[
            ChatToolCall(
                name=call.name,
                arguments=call.arguments,
                result=call.result,
            )
            for call in result.tool_calls
        ],
        log_id=result.log_id,
        language=language,
        disclaimer=_DISCLAIMER[language],
    )
