"""Thin router: parse, call the service, map the result.

These requests are not traced themselves (`core/tracing.instrument`): reading traces, and a
console page that refreshes its list, would otherwise fill the list with its own reads.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status

from lotse.core import db
from lotse.core.auth import Principal, get_principal
from lotse.core.resources import Resources
from lotse.modules.traces import service
from lotse.modules.traces.detectors import FailureCode
from lotse.modules.traces.schemas import CandidateOut, PromoteIn, TraceOut, TracePage

router = APIRouter(tags=["traces"])

PrincipalDep = Annotated[Principal, Depends(get_principal)]
SessionDep = db.TenantSession


def get_threshold(request: Request) -> float | None:
    """The abstention threshold in force now, which the retrieval-miss rule applies."""
    resources: Resources = request.app.state.resources
    return resources.settings.rag_abstain_threshold


ThresholdDep = Annotated[float | None, Depends(get_threshold)]


@router.get("/traces", response_model=TracePage)
async def list_traces(
    principal: PrincipalDep,
    session: SessionDep,
    threshold: ThresholdDep,
    purpose: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_.]{0,63}$")] = None,
    failure: FailureCode | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
) -> TracePage:
    """The tenant's traces of the last 7 days, newest first, with their failures. Filter by
    a model call's purpose, a failure code, or the time the trace started. Pass
    `next_cursor` back as `cursor` for the next page."""
    filters = service.Filters(purpose=purpose, failure=failure, since=since, until=until)
    return await service.list_traces(
        session, principal, filters, limit=limit, cursor=cursor, threshold=threshold
    )


TraceIdPath = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]


@router.get("/traces/{trace_id}", response_model=TraceOut)
async def get_trace(
    principal: PrincipalDep, session: SessionDep, threshold: ThresholdDep, trace_id: TraceIdPath
) -> TraceOut:
    """One trace: its spans with tokens, cost and failure codes, and the first failing span."""
    return await service.get_trace(session, principal, trace_id, threshold=threshold)


@router.post(
    "/traces/{trace_id}/promote",
    response_model=CandidateOut,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"model": CandidateOut, "description": "Promoted before: that candidate"}},
)
async def promote(
    body: PromoteIn,
    response: Response,
    principal: PrincipalDep,
    session: SessionDep,
    threshold: ThresholdDep,
    trace_id: TraceIdPath,
) -> CandidateOut:
    """A failed chat turn as a candidate test case: its question, the passages its answer
    cited, the failure and a note. The candidate stays in the database (a real tenant's
    trace holds its content). Promoting the same trace again returns its candidate."""
    candidate, created = await service.promote(
        session, principal, trace_id, body, threshold=threshold
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return candidate
