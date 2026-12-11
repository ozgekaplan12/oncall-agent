"""Ingestion: receives Alertmanager (and generic) webhooks, normalises them and publishes to NATS."""

import hashlib
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from pydantic import BaseModel

from oncall.common.bus import Bus
from oncall.common.schemas import Alert, Subjects
from oncall.common.service import create_app, setup_logging

log = setup_logging("ingestion")
bus = Bus("ingestion")


@asynccontextmanager
async def lifespan(_app):
    await bus.connect()
    yield
    await bus.close()


app = create_app("ingestion", lifespan=lifespan)


class AMAlert(BaseModel):
    status: str
    labels: dict[str, str] = {}
    annotations: dict[str, str] = {}
    startsAt: datetime | None = None
    fingerprint: str | None = None


class AMPayload(BaseModel):
    """Alertmanager webhook v4 body (only the fields we use)."""

    alerts: list[AMAlert] = []


def _fingerprint(labels: dict[str, str]) -> str:
    raw = ",".join(f"{k}={v}" for k, v in sorted(labels.items()))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def normalize(a: AMAlert) -> Alert:
    labels = a.labels
    return Alert(
        fingerprint=a.fingerprint or _fingerprint(labels),
        name=labels.get("alertname", "unknown"),
        status=a.status,
        severity=labels.get("severity", "warning"),
        service=labels.get("service") or labels.get("job") or "unknown",
        summary=a.annotations.get("summary", ""),
        description=a.annotations.get("description", ""),
        labels=labels,
        annotations=a.annotations,
        starts_at=a.startsAt,
        source="alertmanager",
    )


async def _publish(alert: Alert) -> None:
    subject = Subjects.ALERTS_RESOLVED if alert.status == "resolved" else Subjects.ALERTS_RECEIVED
    await bus.publish(subject, alert)
    log.info("%s -> %s (%s, %s)", alert.name, subject, alert.service, alert.fingerprint)


@app.post("/webhooks/alertmanager")
async def alertmanager_webhook(payload: AMPayload) -> dict[str, Any]:
    for a in payload.alerts:
        await _publish(normalize(a))
    return {"accepted": len(payload.alerts)}


@app.post("/webhooks/generic")
async def generic_webhook(alert: Alert) -> dict[str, Any]:
    """For sources other than Alertmanager: an already normalised Alert body."""
    await _publish(alert)
    return {"accepted": 1}
