"""Tool gateway: the agents' single access point to external systems (Prometheus, Loki, deploy history, K8s).

Plain HTTP for now; each tool is declared in the `TOOLS` catalogue so it can later be exposed
as an MCP server.
"""

import json
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import redis.asyncio as redis
from pydantic import BaseModel

from oncall.common.config import settings
from oncall.common.service import create_app, setup_logging

log = setup_logging("tool-gateway")
state: dict[str, Any] = {}
DEPLOYS_KEY = "oncall:deploys"

TOOLS = {
    "prometheus.query": "Run an instant PromQL query",
    "loki.query": "Fetch the last N minutes of logs with LogQL",
    "deploys.recent": "Fetch a service's recent deploys (GitHub or local record)",
    "deploys.record": "Add a local deploy record (for the demo / a CI webhook)",
    "k8s.pods": "Kubernetes pod status (not configured yet)",
}


@asynccontextmanager
async def lifespan(_app):
    state["http"] = httpx.AsyncClient(timeout=15)
    state["redis"] = redis.from_url(settings.redis_url, decode_responses=True)
    yield
    await state["http"].aclose()
    await state["redis"].aclose()


app = create_app("tool-gateway", lifespan=lifespan)


def fail(error: str) -> dict[str, Any]:
    return {"ok": False, "error": error}


@app.get("/tools")
async def list_tools():
    return [{"name": n, "description": d} for n, d in TOOLS.items()]


# ---------------------------------------------------------------- Prometheus


class PromQuery(BaseModel):
    query: str


@app.post("/tools/prometheus.query")
async def prometheus_query(body: PromQuery):
    try:
        r = await state["http"].get(f"{settings.prometheus_url}/api/v1/query", params={"query": body.query})
        data = r.json()
    except (httpx.HTTPError, json.JSONDecodeError) as exc:
        return fail(f"Prometheus unreachable: {exc}")
    if data.get("status") != "success":
        return fail(data.get("error", "unknown error"))
    return {"ok": True, "result": data["data"]["result"]}


# ---------------------------------------------------------------- Loki


class LokiQuery(BaseModel):
    query: str
    minutes: int = 15
    limit: int = 500


@app.post("/tools/loki.query")
async def loki_query(body: LokiQuery):
    now_ns = time.time_ns()
    params = {
        "query": body.query,
        "start": str(now_ns - body.minutes * 60 * 1_000_000_000),
        "end": str(now_ns),
        "limit": str(body.limit),
        "direction": "backward",
    }
    try:
        r = await state["http"].get(f"{settings.loki_url}/loki/api/v1/query_range", params=params)
        data = r.json()
    except (httpx.HTTPError, json.JSONDecodeError) as exc:
        return fail(f"Loki unreachable: {exc}")
    if data.get("status") != "success":
        return fail(str(data)[:300])
    lines = [
        {"ts": ts, "line": line, "labels": stream["stream"]}
        for stream in data["data"]["result"]
        for ts, line in stream["values"]
    ]
    lines.sort(key=lambda x: x["ts"], reverse=True)
    return {"ok": True, "lines": lines[: body.limit]}


# ---------------------------------------------------------------- Deploy history


class DeployQuery(BaseModel):
    service: str
    hours: int = 6


class DeployRecord(BaseModel):
    service: str
    version: str
    sha: str = ""
    author: str = "unknown"
    message: str = ""
    at: datetime | None = None


@app.post("/tools/deploys.recent")
async def deploys_recent(body: DeployQuery):
    since = datetime.now(timezone.utc) - timedelta(hours=body.hours)
    if settings.github_token and settings.github_repo:
        return await _github_deploys(body.service, since)

    raw = await state["redis"].lrange(DEPLOYS_KEY, 0, 200)
    deploys = []
    for item in raw:
        d = json.loads(item)
        if d["service"] == body.service and datetime.fromisoformat(d["at"]) >= since:
            deploys.append(d)
    return {"ok": True, "source": "local", "deploys": deploys}


@app.post("/tools/deploys.record")
async def deploys_record(body: DeployRecord):
    body.at = body.at or datetime.now(timezone.utc)
    await state["redis"].lpush(DEPLOYS_KEY, body.model_dump_json())
    await state["redis"].ltrim(DEPLOYS_KEY, 0, 999)
    return {"ok": True}


async def _github_deploys(service: str, since: datetime) -> dict[str, Any]:
    url = f"https://api.github.com/repos/{settings.github_repo}/deployments"
    headers = {"Authorization": f"Bearer {settings.github_token}", "Accept": "application/vnd.github+json"}
    try:
        r = await state["http"].get(url, headers=headers, params={"per_page": 30})
        r.raise_for_status()
    except httpx.HTTPError as exc:
        return fail(f"GitHub unreachable: {exc}")
    deploys = []
    for d in r.json():
        at = datetime.fromisoformat(d["created_at"].replace("Z", "+00:00"))
        if at >= since:
            deploys.append({
                "service": service,
                "version": d.get("ref"),
                "sha": d.get("sha"),
                "author": (d.get("creator") or {}).get("login", "unknown"),
                "message": d.get("description") or "",
                "at": at.isoformat(),
            })
    return {"ok": True, "source": "github", "deploys": deploys}


# ---------------------------------------------------------------- Kubernetes


@app.post("/tools/k8s.pods")
async def k8s_pods():
    return fail("Kubernetes connection not configured yet")
