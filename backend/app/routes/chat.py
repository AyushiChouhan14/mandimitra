"""POST /chat — farmer questions through the tool-using agent."""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.agent.provider import LLMBusyError, LLMError, busy_message
from app.agent.runner import normalize_ui_language, run_chat
from app.db import get_db
from app.schemas import ChatRequest, ChatResponse, ChatToolCall
from app.services.chat_protection import (
    CachedChat,
    allow_chat_request,
    chat_response_cache,
    market_data_date,
)

router = APIRouter(tags=["chat"])

_DISCLAIMER = {
    "en": "This is guidance based on past data, not a guarantee.",
    "hi": "यह पुराने आँकड़ों पर आधारित सलाह है, कोई गारंटी नहीं।",
}

_RATE_LIMIT = {
    "en": "Too many questions from this device. Please wait a minute and try again.",
    "hi": "इस डिवाइस से बहुत सवाल आ गए हैं। एक मिनट बाद फिर कोशिश करें।",
}


@router.post("/chat", response_model=ChatResponse)
def post_chat(
    body: ChatRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> ChatResponse:
    """Answer a farmer question using price / weather / signal tools only."""
    message = body.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="message must not be empty.")

    # Prefer explicit UI ``language``; fall back to deprecated ``locale``.
    language = normalize_ui_language(body.language or body.locale or "en")
    if not allow_chat_request(request):
        raise HTTPException(status_code=429, detail=_RATE_LIMIT[language])

    data_date = market_data_date(db)
    cached = chat_response_cache.get(message=message, language=language, data_date=data_date)
    if cached is not None:
        return ChatResponse(
            answer=cached.answer,
            tools_used=[ChatToolCall(**item) for item in cached.tools_used],
            log_id=cached.log_id,
            language=cached.language,
            disclaimer=cached.disclaimer,
        )

    try:
        result = run_chat(db, message, language=language)
    except LLMBusyError as exc:
        raise HTTPException(status_code=503, detail=busy_message(language)) from exc
    except LLMError as exc:
        # Config / non-retryable provider errors — still no keys or raw upstream bodies.
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    response = ChatResponse(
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
    chat_response_cache.put(
        message=message,
        language=language,
        data_date=data_date,
        value=CachedChat(
            answer=response.answer,
            tools_used=[item.model_dump() for item in response.tools_used],
            log_id=response.log_id,
            language=response.language,
            disclaimer=response.disclaimer,
        ),
    )
    return response
