"""Thin wrapper around the NATS event bus (JSON publish/subscribe, queue groups)."""

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable

import nats
from nats.aio.client import Client
from pydantic import BaseModel

from .config import settings

log = logging.getLogger("bus")

Handler = Callable[[str, dict[str, Any]], Awaitable[None]]


class Bus:
    def __init__(self, name: str):
        self.name = name
        self.nc: Client | None = None

    async def connect(self) -> None:
        delay = 1.0
        while True:
            try:
                self.nc = await nats.connect(
                    settings.nats_url,
                    name=self.name,
                    max_reconnect_attempts=-1,
                    reconnect_time_wait=2,
                )
                log.info("Connected to NATS: %s", settings.nats_url)
                return
            except Exception as exc:  # noqa: BLE001 - retry the first connection
                log.warning("NATS connection failed (%s), retrying in %.0fs", exc, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 15)

    async def publish(self, subject: str, payload: BaseModel | dict[str, Any]) -> None:
        assert self.nc is not None, "connect() was not called"
        if isinstance(payload, BaseModel):
            data = payload.model_dump_json()
        else:
            data = json.dumps(payload, default=str)
        await self.nc.publish(subject, data.encode())

    async def subscribe(self, subject: str, handler: Handler, queue: str = ""):
        assert self.nc is not None, "connect() was not called"

        async def _cb(msg):
            try:
                data = json.loads(msg.data)
            except json.JSONDecodeError:
                log.error("Invalid JSON (%s): %r", msg.subject, msg.data[:200])
                return
            try:
                await handler(msg.subject, data)
            except Exception:  # noqa: BLE001 - one bad message must not kill the subscription
                log.exception("Handler error (%s)", msg.subject)

        return await self.nc.subscribe(subject, queue=queue, cb=_cb)

    async def close(self) -> None:
        if self.nc and not self.nc.is_closed:
            await self.nc.drain()
