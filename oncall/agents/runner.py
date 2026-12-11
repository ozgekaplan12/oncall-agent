"""Agent runner: `python -m oncall.agents.runner <agent>`

Each agent runs in its own container and subscribes to the `agent.task.<agent>` subject with a queue group,
so it scales horizontally by adding replicas.
"""

import asyncio
import sys
import time

import httpx
from prometheus_client import Counter, Histogram

from oncall.common.bus import Bus
from oncall.common.config import settings
from oncall.common.schemas import AgentResult, AgentTask, Subjects
from oncall.common.service import run_worker, setup_logging

from .base import Agent, AgentContext
from .deploy_analysis import DeployAnalysisAgent
from .log_analysis import LogAnalysisAgent
from .metric_analysis import MetricAnalysisAgent
from .postmortem import PostmortemAgent
from .remediation import RemediationAgent
from .root_cause import RootCauseAgent
from .triage import TriageAgent

REGISTRY: dict[str, type[Agent]] = {
    cls.name: cls
    for cls in (
        TriageAgent,
        LogAnalysisAgent,
        MetricAnalysisAgent,
        DeployAnalysisAgent,
        RootCauseAgent,
        RemediationAgent,
        PostmortemAgent,
    )
}

TASKS = Counter("oncall_agent_tasks_total", "Agent tasks processed", ["agent", "ok", "llm_used"])
DURATION = Histogram("oncall_agent_task_seconds", "Agent task duration", ["agent"])


async def serve(name: str) -> None:
    log = setup_logging(f"agent-{name}")
    agent = REGISTRY[name]()
    bus = Bus(f"agent-{name}")
    await bus.connect()
    http = httpx.AsyncClient()
    sem = asyncio.Semaphore(settings.agent_concurrency)
    inflight: set[asyncio.Task] = set()

    async def process(data: dict) -> None:
        async with sem:
            task = AgentTask.model_validate(data)
            ctx = AgentContext(http, log)
            started = time.monotonic()
            try:
                output, ok, error = await agent.run(task, ctx), True, None
            except Exception as exc:  # noqa: BLE001 - the failure is reported to the orchestrator
                log.exception("Task failed: %s", task.incident_id)
                output, ok, error = {}, False, f"{type(exc).__name__}: {exc}"
            elapsed = time.monotonic() - started
            DURATION.labels(name).observe(elapsed)
            TASKS.labels(name, str(ok), str(ctx.llm_used)).inc()
            await bus.publish(
                Subjects.AGENT_RESULT,
                AgentResult(
                    task_id=task.task_id,
                    incident_id=task.incident_id,
                    agent=name,
                    ok=ok,
                    output=output,
                    error=error,
                    llm_used=ctx.llm_used,
                    duration_ms=int(elapsed * 1000),
                ),
            )
            log.info("Task done: incident=%s ok=%s llm=%s %.1fs", task.incident_id, ok, ctx.llm_used, elapsed)

    async def on_task(_subject: str, data: dict) -> None:
        t = asyncio.create_task(process(data))
        inflight.add(t)
        t.add_done_callback(inflight.discard)

    await bus.subscribe(Subjects.agent_task(name), on_task, queue=f"agents.{name}")
    log.info("Agent ready: %s", name)
    await asyncio.Event().wait()


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in REGISTRY:
        print(f"Usage: python -m oncall.agents.runner <{'|'.join(REGISTRY)}>", file=sys.stderr)
        sys.exit(2)
    name = sys.argv[1]
    run_worker(f"agent-{name}", lambda: serve(name))


if __name__ == "__main__":
    main()
