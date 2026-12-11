"""Postgres access (asyncpg) and schema."""

import asyncio
import json
import logging
from typing import Any

import asyncpg

from .config import settings

log = logging.getLogger("db")

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS incidents (
    id               UUID PRIMARY KEY,
    fingerprint      TEXT NOT NULL,
    title            TEXT NOT NULL,
    service          TEXT NOT NULL,
    severity         TEXT NOT NULL,
    status           TEXT NOT NULL,
    alert            JSONB NOT NULL,
    findings         JSONB NOT NULL DEFAULT '{}',
    pending          JSONB NOT NULL DEFAULT '[]',
    approval         JSONB,
    alert_count      INT NOT NULL DEFAULT 1,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    stage_started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at      TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS incidents_fingerprint_idx ON incidents (fingerprint);
CREATE INDEX IF NOT EXISTS incidents_created_idx ON incidents (created_at DESC);

CREATE TABLE IF NOT EXISTS incident_events (
    id          BIGSERIAL PRIMARY KEY,
    incident_id UUID NOT NULL REFERENCES incidents (id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,
    payload     JSONB NOT NULL DEFAULT '{}',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS incident_events_incident_idx ON incident_events (incident_id, id);
"""


async def _init_conn(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec(
        "jsonb",
        encoder=lambda v: json.dumps(v, default=str),
        decoder=json.loads,
        schema="pg_catalog",
    )


async def connect_pool() -> asyncpg.Pool:
    delay = 1.0
    while True:
        try:
            pool = await asyncpg.create_pool(settings.database_url, init=_init_conn, min_size=1, max_size=10)
            log.info("Connected to Postgres")
            return pool
        except (OSError, asyncpg.PostgresError) as exc:
            log.warning("Postgres connection failed (%s), retrying in %.0fs", exc, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 15)


async def init_schema(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        # Keep CREATE from racing when several services start at once
        await conn.execute("SELECT pg_advisory_lock(424242)")
        try:
            await conn.execute(SCHEMA)
        finally:
            await conn.execute("SELECT pg_advisory_unlock(424242)")


async def add_event(conn: asyncpg.Connection, incident_id: Any, kind: str, payload: dict | None = None) -> None:
    await conn.execute(
        "INSERT INTO incident_events (incident_id, kind, payload) VALUES ($1, $2, $3)",
        incident_id,
        kind,
        payload or {},
    )


def row_to_dict(row: asyncpg.Record | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: (str(v) if k in ("id", "incident_id") else v) for k, v in dict(row).items()}
