import uuid
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class Subjects:
    """NATS subjects."""

    ALERTS_RECEIVED = "alerts.received"
    ALERTS_RESOLVED = "alerts.resolved"

    INCIDENT_CREATED = "incident.created"
    INCIDENT_UPDATED = "incident.updated"
    INCIDENT_AWAITING_APPROVAL = "incident.awaiting_approval"
    INCIDENT_CLOSED = "incident.closed"
    INCIDENT_ESCALATED = "incident.escalated"
    INCIDENT_APPROVAL = "incident.approval"  # web UI -> orchestrator (command)

    AGENT_RESULT = "agent.result"

    @staticmethod
    def agent_task(agent: str) -> str:
        return f"agent.task.{agent}"


class Status(StrEnum):
    NEW = "new"
    TRIAGE = "triage"
    INVESTIGATING = "investigating"
    ROOT_CAUSE = "root_cause"
    REMEDIATION = "remediation"
    AWAITING_APPROVAL = "awaiting_approval"
    POSTMORTEM = "postmortem"
    CLOSED = "closed"
    SUPPRESSED = "suppressed"
    ESCALATED = "escalated"


TERMINAL_STATUSES = [Status.CLOSED, Status.SUPPRESSED, Status.ESCALATED]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Alert(BaseModel):
    fingerprint: str
    name: str
    status: str = "firing"  # firing | resolved
    severity: str = "warning"
    service: str = "unknown"
    summary: str = ""
    description: str = ""
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    starts_at: datetime | None = None
    source: str = "alertmanager"


class AgentTask(BaseModel):
    task_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    incident_id: str
    agent: str
    alert: Alert
    # {"findings": {agent: {ok, output, error, llm_used}}, "approval": {...}}
    context: dict[str, Any] = Field(default_factory=dict)


class AgentResult(BaseModel):
    task_id: str
    incident_id: str
    agent: str
    ok: bool
    output: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    llm_used: bool = False
    duration_ms: int = 0


class Approval(BaseModel):
    incident_id: str
    approved: bool
    by: str = "web"
    comment: str = ""
