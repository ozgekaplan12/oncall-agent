from typing import Any

from oncall.common.schemas import AgentTask

from .base import Agent, AgentContext, dumps, finding


class PostmortemAgent(Agent):
    name = "postmortem"
    role = (
        "After the incident is closed, write a blameless postmortem: summary, impact, timeline, "
        "root cause, applied fix, action items. In Markdown."
    )

    async def run(self, task: AgentTask, ctx: AgentContext) -> dict[str, Any]:
        findings = task.context.get("findings") or {}
        approval = task.context.get("approval") or {}

        text = await ctx.llm(
            self.name,
            self.system_prompt,
            f"Alert:\n{dumps(task.alert.model_dump(mode='json'))}\n\nAgent findings:\n"
            f"{dumps({k: v.get('output') for k, v in findings.items()})}\n\nHuman approval:\n{dumps(approval)}",
        )
        if text:
            return {"markdown": text, "method": "llm"}
        return {"markdown": self._template(task, approval), "method": "template"}

    @staticmethod
    def _template(task: AgentTask, approval: dict) -> str:
        a = task.alert
        triage = finding(task, "triage")
        rc = finding(task, "root_cause")
        rem = finding(task, "remediation")
        metrics = finding(task, "metric_analysis")
        logs = finding(task, "log_analysis")
        ml = rc.get("most_likely") or {}

        lines = [
            f"# Postmortem: {a.name} — {a.service}",
            "",
            "## Summary",
            triage.get("summary") or a.summary or a.name,
            "",
            "## Impact",
            f"- Severity: {triage.get('severity', a.severity)}",
            *[f"- {x}" for x in metrics.get("anomalies", [])],
            f"- Error log lines in the last 15 min: {logs.get('error_line_count', '?')}",
            "",
            "## Root cause",
            f"{ml.get('hypothesis', 'Undetermined')} (confidence: {ml.get('confidence', '?')})",
            *[f"- {e}" for e in ml.get("evidence", [])],
            "",
            "## Applied fix",
            *[f"- {x.get('title')} (`{x.get('command', '')}`)" for x in rem.get("actions", [])],
            f"\nApproved by: {approval.get('by', '?')} {('— ' + approval['comment']) if approval.get('comment') else ''}",
            "",
            "## Action items",
            "- [ ] Plan a fix that removes the root cause permanently",
            "- [ ] Review alert thresholds and the runbook for this scenario",
        ]
        return "\n".join(lines)
