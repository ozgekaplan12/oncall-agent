"""Service skeleton: logging, FastAPI app factory (/healthz + /metrics), worker runner."""

import asyncio
import logging
import sys
from typing import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest, start_http_server

from .config import settings

HTTP_REQUESTS = Counter(
    "oncall_http_requests_total", "HTTP requests to platform services", ["service", "method", "status"]
)


def setup_logging(service: str) -> logging.Logger:
    logging.basicConfig(
        level=settings.log_level.upper(),
        format=f"%(asctime)s %(levelname)s [{service}] %(name)s: %(message)s",
        stream=sys.stdout,
        force=True,
    )
    for noisy in ("httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return logging.getLogger(service)


def create_app(service: str, **kwargs) -> FastAPI:
    app = FastAPI(title=f"oncall-{service}", **kwargs)

    @app.middleware("http")
    async def _count(request: Request, call_next):
        response = await call_next(request)
        if request.url.path != "/metrics":
            HTTP_REQUESTS.labels(service, request.method, str(response.status_code)).inc()
        return response

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "service": service}

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


def run_worker(service: str, main: Callable[[], Awaitable[None]]) -> None:
    """For services without an HTTP server: open the /metrics port and run the main loop."""
    log = setup_logging(service)
    start_http_server(settings.metrics_port)
    log.info("Metrics on :%d/metrics", settings.metrics_port)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Shutting down")
