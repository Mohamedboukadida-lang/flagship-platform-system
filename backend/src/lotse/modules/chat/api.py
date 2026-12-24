"""Thin router: parse, call the service, map the result."""

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from lotse.core import db, tracing
from lotse.core.auth import Principal, get_principal
from lotse.core.errors import Conflict, NotFound
from lotse.core.events import KEEP_ALIVE, START, EventStreams, lost_event, stream_id
from lotse.core.idempotency import KEY_MAX, KEY_MIN, request_hash
from lotse.core.ids import new_id
from lotse.core.resources import Resources
from lotse.modules.chat import service
from lotse.modules.chat.schemas import (
    FeedbackCreate,
    MessageCreate,
    MessagePage,
    ThreadCreate,
    ThreadOut,
    ThreadPage,
)

router = APIRouter(tags=["chat"])

PrincipalDep = Annotated[Principal, Depends(get_principal)]
# Committed before the response is sent, so a client that gets 201 can use what it made in
# its next request. (The default for a dependency with yield is after the response.)
SessionDep = Annotated[AsyncSession, Depends(db.tenant_session, scope="function")]
IdempotencyKey = Annotated[
    str, Header(alias="Idempotency-Key", min_length=KEY_MIN, max_length=KEY_MAX)
]
_IN_PROGRESS = "A request with this Idempotency-Key is still in progress"


def get_resources(request: Request) -> Resources:
    resources: Resources = request.app.state.resources
    return resources


ResourcesDep = Annotated[Resources, Depends(get_resources)]


@router.post("/chat/threads", response_model=ThreadOut, status_code=status.HTTP_201_CREATED)
async def create_thread(
    body: ThreadCreate, key: IdempotencyKey, principal: PrincipalDep, resources: ResourcesDep
) -> ThreadOut:
    principal.require("chat:use")
    keys, thread_id = resources.idempotency, new_id()
    claim = (principal.tenant_id, principal.user_id, "chat.thread", key)
    first = await keys.claim(*claim, request_hash(body.model_dump()), thread_id)
    sessions = resources.session_factory
    if first != thread_id:
        async with db.tenant_session_for(sessions, principal.tenant_id, principal.user_id) as s:
            try:
                return await service.get_thread(s, principal, first)
            except NotFound:
                raise Conflict(
                    "replayed thread not stored yet", public_detail=_IN_PROGRESS
                ) from None
    try:
        # Its own transaction, so a failed commit also releases the key.
        async with db.tenant_session_for(sessions, principal.tenant_id, principal.user_id) as s:
            return await service.create_thread(s, principal, thread_id, body)
    except BaseException:
        await keys.release(*claim, thread_id)
        raise


@router.get("/chat/threads", response_model=ThreadPage)
async def list_threads(
    principal: PrincipalDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
) -> ThreadPage:
    """The caller's threads, most recently active first. Pass `next_cursor` back as
    `cursor` for the next page."""
    return await service.list_threads(session, principal, limit=limit, cursor=cursor)


@router.post(
    "/chat/threads/{thread_id}/messages",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}, "description": "Answer events"}},
)
async def post_message(
    thread_id: UUID,
    body: MessageCreate,
    key: IdempotencyKey,
    principal: PrincipalDep,
    resources: ResourcesDep,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID", max_length=64)] = None,
) -> StreamingResponse:
    """Sends a message; the response streams the answer (`status`, `token`, `citations`,
    then `done` or `error`). To resume, repeat the request with the same Idempotency-Key and
    the last event id seen as `Last-Event-ID`: no second answer is made."""
    principal.require("chat:use")
    keys, message_id = resources.idempotency, new_id()
    claim = (principal.tenant_id, principal.user_id, f"chat.message:{thread_id}", key)
    first = await keys.claim(*claim, request_hash(body.model_dump()), message_id)
    sessions = resources.session_factory
    after = START
    if first == message_id:
        trace_id = tracing.current_trace_id()
        try:
            # Its own transaction, committed before the turn starts and the stream is sent.
            async with db.tenant_session_for(sessions, principal.tenant_id, principal.user_id) as s:
                await service.start_turn(
                    s, resources.events, principal, thread_id, message_id, body.content, trace_id
                )
        except BaseException:
            await keys.release(*claim, message_id)
            raise
        deps = service.TurnDeps(
            sessions=sessions,
            events=resources.events,
            gateway=resources.gateway,
            prompts=resources.prompts,
            embeddings=resources.embeddings,
            reranker=resources.reranker,
            config=service.TurnConfig.from_settings(resources.settings),
        )
        resources.spawn(
            service.run_turn(deps, principal, thread_id, message_id, body.content, trace_id)
        )
    else:
        async with db.tenant_session_for(sessions, principal.tenant_id, principal.user_id) as s:
            if not await service.turn_exists(s, principal, first):
                raise Conflict("replayed turn not stored yet", public_detail=_IN_PROGRESS)
        message_id, after = first, stream_id(last_event_id)
    settings = resources.settings
    return StreamingResponse(
        _stream(
            resources.events,
            service.stream_key(message_id),
            after,
            # Longer than a turn may take: a turn that times out says so itself first.
            idle_seconds=settings.chat_turn_seconds + 15,
            keep_alive_seconds=settings.chat_keep_alive_seconds,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


async def _stream(
    events: EventStreams, key: str, after: str, *, idle_seconds: float, keep_alive_seconds: float
) -> AsyncIterator[bytes]:
    # A client that disconnects cancels this generator; the turn goes on, and can be resumed.
    if not await events.exists(key):  # expired, or Redis lost it
        yield lost_event().sse()
        return
    async for event in events.read(
        key, after, idle_seconds=idle_seconds, keep_alive_seconds=keep_alive_seconds
    ):
        yield KEEP_ALIVE if event is None else event.sse()


@router.get("/chat/threads/{thread_id}/messages", response_model=MessagePage)
async def list_messages(
    thread_id: UUID,
    principal: PrincipalDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[UUID | None, Query()] = None,
) -> MessagePage:
    """The thread's messages, oldest first, with citations of sources still readable."""
    return await service.list_messages(session, principal, thread_id, limit=limit, cursor=cursor)


@router.post("/messages/{message_id}/feedback", status_code=status.HTTP_204_NO_CONTENT)
async def give_feedback(
    message_id: UUID, body: FeedbackCreate, principal: PrincipalDep, session: SessionDep
) -> Response:
    """Up or down on an answer, with an optional comment. Giving it again replaces it, so
    no Idempotency-Key is needed."""
    await service.give_feedback(session, principal, message_id, body)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
