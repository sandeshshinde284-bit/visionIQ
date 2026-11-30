"""Typed view of the shared event envelope and the event payloads this service handles (S03-06).

The JSON Schemas are the source of truth; these models only give handlers typed access after an
event has passed schema validation.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import structlog
from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, StringConstraints, model_validator

PRODUCER = "VisionIQ.Intelligence"


class EventEnvelope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: uuid.UUID
    event_type: str
    schema_version: int
    occurred_at: datetime
    producer: str
    tenant_id: str
    correlation_id: str
    trace_id: str
    run_id: uuid.UUID | None
    source_revision: str | None
    data: dict[str, Any]

    def to_json_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    @contextmanager
    def logging_scope(self) -> Iterator[None]:
        """Bind the correlation fields so every log line of this event carries them."""
        with structlog.contextvars.bound_contextvars(
            trace_id=self.trace_id,
            correlation_id=self.correlation_id,
            run_id=str(self.run_id) if self.run_id else None,
            event_id=str(self.event_id),
            event_type=self.event_type,
        ):
            yield


def _no_parent_steps(value: str) -> str:
    if ".." in value:
        raise ValueError("a branch name may not contain '..'")
    return value


TargetBranch = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$"),
    AfterValidator(_no_parent_steps),
]


class AnalysisRequestedV1(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    project_id: str
    ticket_id: str
    ticket_revision: int
    repository_id: str
    base_commit_sha: str
    analysis_mode: Literal["brief", "deep"]
    security_scope_id: str
    # ENH-01: what the pickup policy classed the ticket as. Optional: a request without it
    # (an older producer, or one in flight during an upgrade) is a defect, as before.
    ticket_kind: Literal["defect", "enhancement"] = "defect"
    # Pickup branch; older events have none.
    target_branch: TargetBranch | None = None
    history_cutoff: AwareDatetime | None = None
    parent_brief_run_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _historical_parent(self) -> "AnalysisRequestedV1":
        if self.parent_brief_run_id is not None and (
            self.history_cutoff is None
            or self.analysis_mode != "deep"
            or self.parent_brief_run_id.int == 0
        ):
            raise ValueError("historical parent requires a cutoff and a deep request")
        return self


class AnalysisCompletedV1(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    result_id: uuid.UUID
    result_state: Literal["PUBLISHED", "PARTIAL", "BLOCKED"]
    evidence_ids: list[str]
    advice_ids: list[str]
    reason_codes: list[str]


def follow_up(cause: EventEnvelope, event_type: str, data: BaseModel) -> EventEnvelope:
    """A new event caused by ``cause``: same tenant, correlation, trace, run and source revision."""
    return EventEnvelope(
        event_id=uuid.uuid4(),
        event_type=event_type,
        schema_version=1,
        occurred_at=datetime.now(UTC),
        producer=PRODUCER,
        tenant_id=cause.tenant_id,
        correlation_id=cause.correlation_id,
        trace_id=cause.trace_id,
        run_id=cause.run_id,
        source_revision=cause.source_revision,
        data=data.model_dump(mode="json"),
    )
