"""Orchestrator: the incident state machine.

NEW -> TRIAGE -> INVESTIGATING (log + metric + deploy in parallel) -> ROOT_CAUSE -> REMEDIATION
    -> AWAITING_APPROVAL --(approve)--> POSTMORTEM -> CLOSED
                         --(reject)---> ESCALATED
If TRIAGE says "no action needed" -> SUPPRESSED

State lives in Postgres; every transition uses SELECT ... FOR UPDATE, so parallel agent
results and multiple orchestrator replicas are safe.
"""

import asyncio
import uuid
from typing import Any

import asyncpg
from prometheus_client import Counter

from oncall.common.bus import Bus
from oncall.common.config import settings
from oncall.common.db import add_event, connect_pool, init_schema
from oncall.common.schemas import (
    TERMINAL_STATUSES,
    AgentResult,
    AgentTask,
    Alert,
    Approval,
    Status,
    Subjects,
)
from oncall.common.service import run_worker, setup_logging

log = setup_logging("orchestrator")

TRANSITIONS = Counter("oncall_incident_transitions_total", "Incident status transitions", ["status"])

# Agents that run in parallel at each stage
STAGE_AGENTS: dict[Status, list[str]] = {
    Status.TRIAGE: ["triage"],
    Status.INVESTIGATING: ["log_analysis", "metric_analysis", "deploy_analysis"],
    Status.ROOT_CAUSE: ["root_cause"],
    Status.REMEDIATION: ["remediation"],
    Status.POSTMORTEM: ["postmortem"],
}

NEXT_STATUS: dict[Status, Status] = {
    Status.TRIAGE: Status.INVESTIGATING,
    Status.INVESTIGATING: Status.ROOT_CAUSE,
    Status.ROOT_CAUSE: Status.REMEDIATION,
    Status.REMEDIATION: Status.AWAITING_APPROVAL,
    Status.POSTMORTEM: Status.CLOSED,
}

STATUS_SUBJECT: dict[Status, str] = {
    Status.AWAITING_APPROVAL: Subjects.INCIDENT_AWAITING_APPROVAL,
    Status.CLOSED: Subjects.INCIDENT_CLOSED,
    Status.SUPPRESSED: Subjects.INCIDENT_CLOSED,
    Status.ESCALATED: Subjects.INCIDENT_ESCALATED,
}


def _summary(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "title": row["title"],
        "service": row["service"],
        "severity": row["severity"],
        "status": row["status"],
        "findings": row["findings"],
        "url": f"{settings.public_web_url}/#/incidents/{row['id']}",
    }


class Orchestrator:
    def __init__(self) -> None:
        self.bus = Bus("orchestrator")
        self.pool: asyncpg.Pool | None = None

    async def start(self) -> None:
        self.pool = await connect_pool()
        await init_schema(self.pool)
        await self.bus.connect()
        q = "orchestrator"
        await self.bus.subscribe(Subjects.ALERTS_RECEIVED, self.on_alert, queue=q)
        await self.bus.subscribe(Subjects.ALERTS_RESOLVED, self.on_alert_resolved, queue=q)
        await self.bus.subscribe(Subjects.AGENT_RESULT, self.on_agent_result, queue=q)
        await self.bus.subscribe(Subjects.INCIDENT_APPROVAL, self.on_approval, queue=q)
        log.info("Orchestrator ready")
        await self.watchdog()

    # ------------------------------------------------------------------ transitions

    async def _set_status(self, conn: asyncpg.Connection, row: dict[str, Any], status: Status) -> list[AgentTask]:
        """Change the status inside the transaction; return the agent tasks to publish after commit."""
        agents = STAGE_AGENTS.get(status, [])
        terminal = status in TERMINAL_STATUSES
        await conn.execute(
            """UPDATE incidents SET status=$2, pending=$3, stage_started_at=now(), updated_at=now(),
                   resolved_at = CASE WHEN $4 THEN now() ELSE resolved_at END
               WHERE id=$1""",
            row["id"], status.value, agents, terminal,
        )
        await add_event(conn, row["id"], "status.changed", {"from": row["status"], "to": status.value})
        row["status"] = status.value
        TRANSITIONS.labels(status.value).inc()
        alert = Alert.model_validate(row["alert"])
        context = {"findings": row["findings"], "approval": row.get("approval")}
        return [AgentTask(incident_id=str(row["id"]), agent=a, alert=alert, context=context) for a in agents]

    async def _after_commit(self, row: dict[str, Any], tasks: list[AgentTask]) -> None:
        for task in tasks:
            await self.bus.publish(Subjects.agent_task(task.agent), task)
        summary = _summary(row)
        await self.bus.publish(Subjects.INCIDENT_UPDATED, summary)
        subject = STATUS_SUBJECT.get(Status(row["status"]))
        if subject:
            await self.bus.publish(subject, summary)
        log.info("Incident %s -> %s (%d tasks)", row["id"], row["status"], len(tasks))

    # ------------------------------------------------------------------ handlers

    async def on_alert(self, _subject: str, data: dict[str, Any]) -> None:
        alert = Alert.model_validate(data)
        assert self.pool
        async with self.pool.acquire() as conn, conn.transaction():
            existing = await conn.fetchrow(
                """SELECT id FROM incidents WHERE fingerprint=$1 AND status <> ALL($2::text[])
                   ORDER BY created_at DESC LIMIT 1 FOR UPDATE""",
                alert.fingerprint, [s.value for s in TERMINAL_STATUSES],
            )
            if existing:
                await conn.execute(
                    "UPDATE incidents SET alert_count = alert_count + 1, updated_at=now() WHERE id=$1",
                    existing["id"],
                )
                await add_event(conn, existing["id"], "alert.repeated", alert.model_dump(mode="json"))
                log.info("Repeated alert, added to existing incident: %s", existing["id"])
                return

            incident_id = uuid.uuid4()
            title = alert.summary or f"{alert.name} ({alert.service})"
            await conn.execute(
                """INSERT INTO incidents (id, fingerprint, title, service, severity, status, alert)
                   VALUES ($1, $2, $3, $4, $5, $6, $7)""",
                incident_id, alert.fingerprint, title, alert.service, alert.severity,
                Status.NEW.value, alert.model_dump(mode="json"),
            )
            await add_event(conn, incident_id, "incident.created", alert.model_dump(mode="json"))
            row = dict(await conn.fetchrow("SELECT * FROM incidents WHERE id=$1", incident_id))
            tasks = await self._set_status(conn, row, Status.TRIAGE)

        await self.bus.publish(Subjects.INCIDENT_CREATED, _summary(row))
        await self._after_commit(row, tasks)

    async def on_alert_resolved(self, _subject: str, data: dict[str, Any]) -> None:
        alert = Alert.model_validate(data)
        assert self.pool
        async with self.pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                """SELECT id FROM incidents WHERE fingerprint=$1 AND status <> ALL($2::text[])
                   ORDER BY created_at DESC LIMIT 1""",
                alert.fingerprint, [s.value for s in TERMINAL_STATUSES],
            )
            if row:
                await add_event(conn, row["id"], "alert.resolved", alert.model_dump(mode="json"))
                log.info("Alert resolved on its own (incident %s); the flow continues until human approval", row["id"])

    async def on_agent_result(self, _subject: str, data: dict[str, Any]) -> None:
        await self._apply_result(AgentResult.model_validate(data))

    async def _apply_result(self, res: AgentResult) -> None:
        assert self.pool
        tasks: list[AgentTask] = []
        async with self.pool.acquire() as conn, conn.transaction():
            rec = await conn.fetchrow("SELECT * FROM incidents WHERE id=$1 FOR UPDATE", uuid.UUID(res.incident_id))
            if rec is None:
                return
            row = dict(rec)
            pending: list[str] = row["pending"]
            if res.agent not in pending:
                log.debug("Stale result ignored: %s/%s", res.incident_id, res.agent)
                return

            row["findings"][res.agent] = {
                "ok": res.ok,
                "output": res.output,
                "error": res.error,
                "llm_used": res.llm_used,
                "duration_ms": res.duration_ms,
            }
            pending.remove(res.agent)
            await conn.execute(
                "UPDATE incidents SET findings=$2, pending=$3, updated_at=now() WHERE id=$1",
                row["id"], row["findings"], pending,
            )
            await add_event(conn, row["id"], "agent.result", res.model_dump(mode="json"))

            if not pending:
                tasks = await self._set_status(conn, row, self._next(row))
            changed = not pending

        if changed:
            await self._after_commit(row, tasks)
        else:
            await self.bus.publish(Subjects.INCIDENT_UPDATED, _summary(row))

    def _next(self, row: dict[str, Any]) -> Status:
        status = Status(row["status"])
        if status == Status.TRIAGE:
            triage = row["findings"].get("triage", {})
            if triage.get("ok") and triage.get("output", {}).get("actionable") is False:
                return Status.SUPPRESSED
        return NEXT_STATUS[status]

    async def on_approval(self, _subject: str, data: dict[str, Any]) -> None:
        approval = Approval.model_validate(data)
        assert self.pool
        async with self.pool.acquire() as conn, conn.transaction():
            rec = await conn.fetchrow(
                "SELECT * FROM incidents WHERE id=$1 FOR UPDATE", uuid.UUID(approval.incident_id)
            )
            if rec is None or rec["status"] != Status.AWAITING_APPROVAL.value:
                log.warning("Approval ignored (no incident or not awaiting approval): %s", approval.incident_id)
                return
            row = dict(rec)
            row["approval"] = approval.model_dump(mode="json")
            await conn.execute("UPDATE incidents SET approval=$2 WHERE id=$1", row["id"], row["approval"])
            await add_event(conn, row["id"], "approval", row["approval"])
            tasks = await self._set_status(conn, row, Status.POSTMORTEM if approval.approved else Status.ESCALATED)
        await self._after_commit(row, tasks)

    # ------------------------------------------------------------------ timeouts

    async def watchdog(self) -> None:
        """Close agents that do not answer in time with an error result so the flow never gets stuck."""
        assert self.pool
        while True:
            await asyncio.sleep(15)
            try:
                rows = await self.pool.fetch(
                    """SELECT id, pending FROM incidents
                       WHERE jsonb_array_length(pending) > 0
                         AND stage_started_at < now() - make_interval(secs => $1)""",
                    settings.agent_timeout_seconds,
                )
                for row in rows:
                    for agent in list(row["pending"]):
                        log.warning("Timeout: %s/%s", row["id"], agent)
                        await self._apply_result(
                            AgentResult(
                                task_id="timeout",
                                incident_id=str(row["id"]),
                                agent=agent,
                                ok=False,
                                error=f"No reply within {settings.agent_timeout_seconds}s",
                            )
                        )
            except Exception:  # noqa: BLE001
                log.exception("Watchdog error")


async def main() -> None:
    await Orchestrator().start()


if __name__ == "__main__":
    run_worker("orchestrator", main)
