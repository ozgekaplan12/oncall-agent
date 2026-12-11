from typing import Any

from oncall.common.schemas import AgentTask

from .base import Agent, AgentContext, dumps, finding


class RemediationAgent(Agent):
    name = "remediation"
    role = (
        "Based on the root-cause hypothesis, propose concrete, ordered remediation steps. Give each step a risk "
        "level (low/medium/high). Steps are applied after human approval; never apply anything yourself."
    )

    async def run(self, task: AgentTask, ctx: AgentContext) -> dict[str, Any]:
        rc = finding(task, "root_cause")
        deploys = finding(task, "deploy_analysis")
        most_likely = rc.get("most_likely") or {}
        actions = self._heuristic(task, most_likely, deploys)

        llm = await self.ask_json(
            ctx,
            f"Alert: {task.alert.name} ({task.alert.service})\n\nRoot-cause analysis:\n{dumps(rc)}\n\n"
            f"Deploy history:\n{dumps(deploys.get('deploys', [])[:5])}\n\n"
            'Return JSON in this shape: {"actions": [{"title": str, "command": str, "risk": "low|medium|high"}], '
            '"rationale": str}',
        )
        method, rationale = "heuristic", "Generated from the root-cause hypothesis and the runbooks."
        if llm and isinstance(llm.get("actions"), list) and llm["actions"]:
            actions = llm["actions"]
            rationale = llm.get("rationale", rationale)
            method = "llm"

        return {"actions": actions, "rationale": rationale, "requires_approval": True, "method": method}

    @staticmethod
    def _heuristic(task: AgentTask, most_likely: dict, deploys: dict) -> list[dict[str, Any]]:
        svc = task.alert.service
        actions: list[dict[str, Any]] = []
        if "deploy" in str(most_likely.get("hypothesis", "")).lower() and deploys.get("suspicious"):
            bad = deploys["suspicious"][0]
            previous = next(
                (d for d in deploys.get("deploys", []) if d["minutes_before_alert"] > bad["minutes_before_alert"]),
                None,
            )
            target = previous["version"] if previous else "the previous stable version"
            actions.append({
                "title": f"Roll back {svc} to {target}",
                "command": f"kubectl rollout undo deployment/{svc}",
                "risk": "medium",
            })
        actions.append({
            "title": "Watch error rate and latency for 10 min",
            "command": f'sum(rate(http_requests_total{{service="{svc}",status=~"5.."}}[1m]))',
            "risk": "low",
        })
        if len(actions) == 1:
            actions.insert(0, {
                "title": f"Restart the {svc} pods",
                "command": f"kubectl rollout restart deployment/{svc}",
                "risk": "medium",
            })
        return actions
