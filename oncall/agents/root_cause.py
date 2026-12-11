from typing import Any

from oncall.common.schemas import AgentTask

from .base import Agent, AgentContext, dumps, finding


class RootCauseAgent(Agent):
    name = "root_cause"
    role = (
        "Combine the log, metric and deploy findings with the relevant runbooks to produce root-cause hypotheses. "
        "Give each hypothesis a 0-1 confidence score and the evidence it rests on."
    )

    async def run(self, task: AgentTask, ctx: AgentContext) -> dict[str, Any]:
        triage = finding(task, "triage")
        logs = finding(task, "log_analysis")
        metrics = finding(task, "metric_analysis")
        deploys = finding(task, "deploy_analysis")

        runbooks = await ctx.knowledge(f"{task.alert.name} {triage.get('category', '')} {task.alert.summary}")
        hypotheses = self._heuristic(logs, metrics, deploys)

        llm = await self.ask_json(
            ctx,
            f"Alert:\n{dumps(task.alert.model_dump(mode='json'))}\n\n"
            f"Triage:\n{dumps(triage)}\n\nLog analysis:\n{dumps(logs)}\n\n"
            f"Metric analysis:\n{dumps(metrics)}\n\nDeploy analysis:\n{dumps(deploys)}\n\n"
            f"Relevant runbooks:\n" + "\n---\n".join(rb["content"] for rb in runbooks) + "\n\n"
            'Return JSON in this shape: {"hypotheses": [{"hypothesis": str, "confidence": float, '
            '"evidence": [str]}]} (most likely first, at most 3).',
        )
        method = "heuristic"
        if llm and isinstance(llm.get("hypotheses"), list) and llm["hypotheses"]:
            hypotheses = llm["hypotheses"]
            method = "llm"

        return {
            "hypotheses": hypotheses,
            "most_likely": hypotheses[0] if hypotheses else None,
            "runbooks": [{"id": rb["id"], "title": rb["title"]} for rb in runbooks],
            "method": method,
        }

    @staticmethod
    def _heuristic(logs: dict, metrics: dict, deploys: dict) -> list[dict[str, Any]]:
        hyps: list[dict[str, Any]] = []
        anomalies = metrics.get("anomalies", [])
        if deploys.get("suspicious"):
            d = deploys["suspicious"][0]
            evidence = [f"Version {d['version']} was deployed {d['minutes_before_alert']} min before the alert"]
            evidence += anomalies[:2]
            hyps.append({
                "hypothesis": f"The deploy of version {d['version']} caused a regression",
                "confidence": 0.75 if anomalies else 0.6,
                "evidence": evidence,
            })
        if logs.get("top_patterns"):
            top = logs["top_patterns"][0]
            hyps.append({
                "hypothesis": f"Application error: {top['pattern']}",
                "confidence": 0.5,
                "evidence": [f"{logs.get('error_line_count')} error lines in the last 15 min; most frequent: {top['count']} times"],
            })
        is_latency = [a for a in anomalies if "latency" in a.lower()]
        if is_latency and not any("error rate" in a.lower() for a in anomalies):
            hyps.append({
                "hypothesis": "Resource saturation or a slow dependency (no errors, high latency)",
                "confidence": 0.4,
                "evidence": is_latency,
            })
        if not hyps:
            hyps.append({"hypothesis": "Not enough evidence; manual investigation needed", "confidence": 0.1, "evidence": []})
        hyps.sort(key=lambda h: h["confidence"], reverse=True)
        return hyps
