"""Demo app: generates fake traffic, exposes Prometheus metrics and pushes its logs to Loki.

Chaos endpoints inject errors/latency and play out the "bad deploy" scenario:
  POST /chaos/errors?rate=0.3   POST /chaos/latency?ms=800
  POST /chaos/deploy?version=1.4.0   (bad version: raises the error rate to 30%)
  POST /chaos/reset
"""

import asyncio
import json
import random
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

import httpx
from prometheus_client import Counter, Histogram

from oncall.common.config import settings
from oncall.common.service import create_app, setup_logging

SERVICE = "demo-app"
log = setup_logging(SERVICE)

REQUESTS = Counter("http_requests_total", "HTTP requests", ["service", "route", "status"])
LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration",
    ["service", "route"],
    buckets=(0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)

ROUTES = ["/api/orders", "/api/payments", "/api/users"]
ERRORS = [
    "ERROR db: connection pool exhausted (active={n}, max=20)",
    "ERROR payments: upstream timeout after {n}ms calling bank-gateway",
    "ERROR orders: NullPointerException in OrderService.calculateTotal order_id={id}",
]

chaos: dict[str, Any] = {"error_rate": 0.01, "latency_ms": 0, "version": "1.3.2"}
log_buffer: list[tuple[str, str, str]] = []  # (ts_ns, level, line)
state: dict[str, Any] = {}


def emit(level: str, line: str) -> None:
    log_buffer.append((str(time.time_ns()), level, line))


async def traffic_loop() -> None:
    while True:
        route = random.choice(ROUTES)
        latency = random.uniform(0.02, 0.08) + chaos["latency_ms"] / 1000 * random.uniform(0.7, 1.3)
        failed = random.random() < chaos["error_rate"]
        status = "500" if failed else "200"
        REQUESTS.labels(SERVICE, route, status).inc()
        LATENCY.labels(SERVICE, route).observe(latency)
        if failed:
            template = ERRORS[ROUTES.index(route)]
            emit("error", template.format(n=random.randint(100, 9000), id=uuid.uuid4()))
        elif random.random() < 0.05:
            emit("info", f"INFO {route} 200 {latency * 1000:.0f}ms version={chaos['version']}")
        await asyncio.sleep(0.05)


async def loki_shipper() -> None:
    """Send logs to the Loki push API every ~2 s."""
    while True:
        await asyncio.sleep(2)
        if not log_buffer:
            continue
        batch = log_buffer[:]
        log_buffer.clear()
        streams: dict[str, list[list[str]]] = {}
        for ts, level, line in batch:
            streams.setdefault(level, []).append([ts, line])
        payload = {
            "streams": [
                {"stream": {"service": SERVICE, "level": level}, "values": values}
                for level, values in streams.items()
            ]
        }
        try:
            r = await state["http"].post(
                f"{settings.loki_url}/loki/api/v1/push",
                content=json.dumps(payload),
                headers={"Content-Type": "application/json"},
            )
            r.raise_for_status()
        except httpx.HTTPError as exc:
            log.warning("Could not push logs to Loki: %s", exc)


@asynccontextmanager
async def lifespan(_app):
    state["http"] = httpx.AsyncClient(timeout=10)
    tasks = [asyncio.create_task(traffic_loop()), asyncio.create_task(loki_shipper())]
    yield
    for t in tasks:
        t.cancel()
    await state["http"].aclose()


app = create_app(SERVICE, lifespan=lifespan)


@app.get("/")
async def root():
    return {"service": SERVICE, **chaos}


@app.post("/chaos/errors")
async def chaos_errors(rate: float = 0.3):
    chaos["error_rate"] = max(0.0, min(rate, 1.0))
    log.info("Chaos: error rate = %s", chaos["error_rate"])
    return chaos


@app.post("/chaos/latency")
async def chaos_latency(ms: int = 800):
    chaos["latency_ms"] = max(0, ms)
    log.info("Chaos: extra latency = %sms", ms)
    return chaos


@app.post("/chaos/deploy")
async def chaos_deploy(version: str = "1.4.0"):
    """Play out a bad deploy: record a deploy and raise the error rate."""
    previous = chaos["version"]
    chaos["version"] = version
    chaos["error_rate"] = 0.3
    emit("info", f"INFO deploy: {previous} -> {version}")
    try:
        await state["http"].post(
            f"{settings.tool_gateway_url}/tools/deploys.record",
            json={
                "service": SERVICE,
                "version": version,
                "sha": uuid.uuid4().hex[:7],
                "author": "demo-bot",
                "message": f"Release {version}: new retry logic in the payment flow",
            },
        )
    except httpx.HTTPError as exc:
        log.warning("Could not record the deploy: %s", exc)
    return chaos


@app.post("/chaos/reset")
async def chaos_reset():
    chaos.update({"error_rate": 0.01, "latency_ms": 0})
    return chaos
