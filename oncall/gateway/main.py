"""API gateway: REST + WebSocket + web UI (human approval)."""

import json
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import asyncpg
import httpx
from fastapi import HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel

from oncall.common.bus import Bus
from oncall.common.config import settings
from oncall.common.db import connect_pool, init_schema, row_to_dict
from oncall.common.schemas import Alert, Approval, Status, Subjects
from oncall.common.service import create_app, setup_logging

log = setup_logging("gateway")
bus = Bus("gateway")
STATIC = Path(__file__).parent / "static"


class Hub:
    """Broadcast incident updates to connected WebSocket clients."""

    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()

    async def broadcast(self, subject: str, data: dict[str, Any]) -> None:
        msg = json.dumps({"subject": subject, "data": data}, default=str)
        dead = []
        for ws in self.clients:
            try:
                await ws.send_text(msg)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)


hub = Hub()
state: dict[str, Any] = {}


@asynccontextmanager
async def lifespan(_app):
    state["pool"] = await connect_pool()
    await init_schema(state["pool"])
    state["http"] = httpx.AsyncClient(timeout=10)
    await bus.connect()
    await bus.subscribe("incident.>", hub.broadcast)
    yield
    await bus.close()
    await state["http"].aclose()
    await state["pool"].close()


app = create_app("gateway", lifespan=lifespan)


def pool() -> asyncpg.Pool:
    return state["pool"]


# ---------------------------------------------------------------- REST


@app.get("/api/incidents")
async def list_incidents(limit: int = 50) -> list[dict[str, Any]]:
    rows = await pool().fetch(
        """SELECT id, title, service, severity, status, alert_count, created_at, updated_at, resolved_at
           FROM incidents ORDER BY created_at DESC LIMIT $1""",
        limit,
    )
    return [row_to_dict(r) for r in rows]


@app.get("/api/incidents/{incident_id}")
async def get_incident(incident_id: uuid.UUID) -> dict[str, Any]:
    row = await pool().fetchrow("SELECT * FROM incidents WHERE id=$1", incident_id)
    if row is None:
        raise HTTPException(404, "Incident not found")
    events = await pool().fetch(
        "SELECT id, kind, payload, created_at FROM incident_events WHERE incident_id=$1 ORDER BY id",
        incident_id,
    )
    incident = row_to_dict(row)
    incident["events"] = [dict(e) for e in events]
    return incident


class Decision(BaseModel):
    by: str = "web"
    comment: str = ""


async def _decide(incident_id: uuid.UUID, approved: bool, body: Decision) -> dict[str, Any]:
    status = await pool().fetchval("SELECT status FROM incidents WHERE id=$1", incident_id)
    if status is None:
        raise HTTPException(404, "Incident not found")
    if status != Status.AWAITING_APPROVAL.value:
        raise HTTPException(409, f"Incident is not awaiting approval (status: {status})")
    await bus.publish(
        Subjects.INCIDENT_APPROVAL,
        Approval(incident_id=str(incident_id), approved=approved, by=body.by, comment=body.comment),
    )
    return {"accepted": True}


@app.post("/api/incidents/{incident_id}/approve")
async def approve(incident_id: uuid.UUID, body: Decision | None = None):
    return await _decide(incident_id, True, body or Decision())


@app.post("/api/incidents/{incident_id}/reject")
async def reject(incident_id: uuid.UUID, body: Decision | None = None):
    return await _decide(incident_id, False, body or Decision())


@app.post("/api/test-alert")
async def test_alert() -> dict[str, Any]:
    """Publish a fake alert to try the end-to-end flow."""
    alert = Alert(
        fingerprint=f"test-{uuid.uuid4().hex[:8]}",
        name="HighErrorRate",
        severity="critical",
        service="demo-app",
        summary="demo-app error rate above 30% (test alert)",
        source="test",
    )
    await bus.publish(Subjects.ALERTS_RECEIVED, alert)
    return {"published": alert.fingerprint}


@app.post("/api/demo/{action}")
async def demo_chaos(action: str, rate: float | None = None, ms: int | None = None, version: str | None = None):
    """Forward a chaos command to the demo app (errors | latency | deploy | reset)."""
    params = {k: v for k, v in {"rate": rate, "ms": ms, "version": version}.items() if v is not None}
    try:
        r = await state["http"].post(f"{settings.demo_app_url}/chaos/{action}", params=params)
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Demo app unreachable: {exc}") from exc
    return r.json()


@app.get("/api/llm/status")
async def llm_status() -> dict[str, Any]:
    try:
        r = await state["http"].get(f"{settings.llm_gateway_url}/v1/status")
        return r.json()
    except httpx.HTTPError as exc:
        return {"enabled": False, "error": str(exc)}


# ---------------------------------------------------------------- WebSocket


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    hub.clients.add(ws)
    try:
        while True:
            await ws.receive_text()  # ignore client messages; keep the connection alive
    except WebSocketDisconnect:
        pass
    finally:
        hub.clients.discard(ws)


# ---------------------------------------------------------------- Web UI


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")
