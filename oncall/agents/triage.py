from typing import Any

from oncall.common.schemas import AgentTask

from .base import Agent, AgentContext, dumps

CATEGORY_KEYWORDS = {
    "error": "error_rate",
    "5xx": "error_rate",
    "latency": "latency",
    "slow": "latency",
    "down": "availability",
    "unavailable": "availability",
    "cpu": "resource",
    "memory": "resource",
    "oom": "resource",
    "disk": "resource",
}
SEVERITIES = ("critical", "high", "warning", "info")


class TriageAgent(Agent):
    name = "triage"
    role = (
        "Classify the incoming alert: severity (critical/high/warning/info), category "
        "(error_rate/latency/availability/resource/other), whether it needs action, and a one-sentence summary."
    )

    async def run(self, task: AgentTask, ctx: AgentContext) -> dict[str, Any]:
        alert = task.alert
        name = alert.name.lower()
        severity = alert.severity.lower() if alert.severity.lower() in SEVERITIES else "warning"
        result: dict[str, Any] = {
            "severity": severity,
            "category": next((c for k, c in CATEGORY_KEYWORDS.items() if k in name), "other"),
            "actionable": alert.status == "firing" and severity != "info",
            "summary": alert.summary or alert.name,
            "method": "heuristic",
        }

        llm = await self.ask_json(
            ctx,
            f"Alert:\n{dumps(alert.model_dump(mode='json'))}\n\n"
            f"Heuristic pre-classification:\n{dumps(result)}\n\n"
            'Return JSON with these fields: {"severity", "category", "actionable" (bool), "summary"}',
            max_tokens=2000,
        )
        if llm:
            if llm.get("severity") in SEVERITIES:
                result["severity"] = llm["severity"]
            if isinstance(llm.get("category"), str):
                result["category"] = llm["category"]
            if isinstance(llm.get("actionable"), bool):
                result["actionable"] = llm["actionable"]
            if isinstance(llm.get("summary"), str):
                result["summary"] = llm["summary"]
            result["method"] = "llm"
        return result
