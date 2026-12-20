"""Local assistant conversations, consent and read-only delivery receipts."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from ..contracts import (
    AssistantConversation, AssistantDecisionInput, AssistantHistoryList, AssistantHistoryPage, AssistantHistoryResume,
    AssistantMessageInput, AssistantOpenInput,
    AssistantProcessing, AssistantReply, Error,
)
from ..deps import AuthContext, require_csrf, require_session
from .sync import _is_local_session

router = APIRouter(prefix="/api/assistant/conversations", tags=["助手"])
Uuid = Annotated[str, Path(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")]
_READ = (401, 404, 410, 422, 503)
_WRITE = (*_READ, 403, 409, 429)


def responses(codes, *, polling=False):
    result = {code: {"model": Error} for code in codes}
    if polling:
        result[202] = {"model": AssistantProcessing}
    return result


def _owner(auth):
    return (auth.user.id, auth.session.id)


def _deliver(value):
    return value if isinstance(value, AssistantReply) else JSONResponse(value, status_code=202)


@router.post("", status_code=201, response_model=AssistantConversation, responses=responses(_WRITE),
             operation_id="openAssistantConversation")
def open_conversation(payload: AssistantOpenInput, request: Request, auth: AuthContext = Depends(require_csrf)):
    return request.app.state.assistant.open(_owner(auth), auth.session.expires_at)


@router.get("/active/history", response_model=AssistantHistoryPage, responses=responses(_READ),
            operation_id="getAssistantActiveHistory")
def get_active_history(request: Request, limit: int = Query(50, ge=1, le=60),
                       before: int | None = Query(None, ge=1), auth: AuthContext = Depends(require_session)):
    return request.app.state.assistant.history_page(_owner(auth), limit=limit, before=before)


@router.post("/active/resume", response_model=AssistantHistoryResume, responses=responses(_WRITE),
             operation_id="resumeAssistantConversation")
def resume_conversation(payload: AssistantOpenInput, request: Request, auth: AuthContext = Depends(require_csrf)):
    return {"conversation": request.app.state.assistant.resume(_owner(auth), auth.session.expires_at)}


@router.get("/history", response_model=AssistantHistoryList, responses=responses(_READ),
            operation_id="listAssistantHistory")
def list_history(request: Request, limit: int = Query(20, ge=1, le=50),
                 auth: AuthContext = Depends(require_session)):
    return request.app.state.assistant.list_history(_owner(auth), limit=limit)


@router.get("/{conversation_id}/history", response_model=AssistantHistoryPage, responses=responses(_READ),
            operation_id="getAssistantHistory")
def get_history(conversation_id: Uuid, request: Request, limit: int = Query(50, ge=1, le=60),
                before: int | None = Query(None, ge=1), auth: AuthContext = Depends(require_session)):
    return request.app.state.assistant.history_page(_owner(auth), conversation_id, limit=limit, before=before)


@router.post("/{conversation_id}/context/clear", status_code=204, responses=responses(_WRITE),
             operation_id="clearAssistantCloudContext")
def clear_cloud_context(conversation_id: Uuid, payload: AssistantOpenInput, request: Request,
                        auth: AuthContext = Depends(require_csrf)):
    request.app.state.assistant.clear_public_context(_owner(auth), conversation_id)
    return Response(status_code=204)


@router.get("/{conversation_id}", response_model=AssistantConversation, responses=responses(_READ),
            operation_id="getAssistantConversation")
def get_conversation(conversation_id: Uuid, request: Request, auth: AuthContext = Depends(require_session)):
    return request.app.state.assistant.view(_owner(auth), conversation_id)


@router.post("/{conversation_id}/messages", response_model=AssistantReply, responses=responses(_WRITE, polling=True),
             operation_id="sendAssistantMessage")
def send_message(conversation_id: Uuid, payload: AssistantMessageInput, request: Request,
                 auth: AuthContext = Depends(require_csrf)):
    return _deliver(request.app.state.assistant.run(_owner(auth), conversation_id, payload, _is_local_session(request)))


@router.post("/{conversation_id}/actions/{action_id}/decision", response_model=AssistantReply,
             responses=responses(_WRITE, polling=True), operation_id="decideAssistantAction")
def decide_action(conversation_id: Uuid, action_id: Uuid, payload: AssistantDecisionInput, request: Request,
                  auth: AuthContext = Depends(require_csrf)):
    return _deliver(request.app.state.assistant.run(
        _owner(auth), conversation_id, payload, _is_local_session(request), action_id=action_id,
    ))


@router.get("/{conversation_id}/requests/{request_id}", response_model=AssistantReply,
            responses=responses(_READ, polling=True), operation_id="getAssistantReceipt")
def get_receipt(conversation_id: Uuid, request_id: Uuid, request: Request, auth: AuthContext = Depends(require_session)):
    return _deliver(request.app.state.assistant.receipt(_owner(auth), conversation_id, request_id))


@router.delete("/{conversation_id}", status_code=204, responses=responses(_WRITE),
               operation_id="closeAssistantConversation")
def close_conversation(conversation_id: Uuid, request: Request, auth: AuthContext = Depends(require_csrf)):
    request.app.state.assistant.close(_owner(auth), conversation_id)
    return Response(status_code=204)
