from datetime import datetime, timezone
from typing import Any

from oncall.common.schemas import AgentTask, utcnow

from .base import Agent, AgentContext

SUSPICIOUS_WINDOW_MIN = 60


class DeployAnalysisAgent(Agent):
    name = "deploy_analysis"
    role = "Find the deploys before the alert and assess their timing relative to the incident."

    async def run(self, task: AgentTask, ctx: AgentContext) -> dict[str, Any]:
        alert_at = task.alert.starts_at or utcnow()
        if alert_at.tzinfo is None:
            alert_at = alert_at.replace(tzinfo=timezone.utc)
        res = await ctx.tool("deploys.recent", service=task.alert.service, hours=6)
        if not res.get("ok"):
            return {"source_ok": False, "source_error": res.get("error"), "deploys": [], "suspicious": []}

        deploys = []
        for d in res.get("deploys", []):
            at = datetime.fromisoformat(str(d["at"]).replace("Z", "+00:00"))
            minutes_before = round((alert_at - at).total_seconds() / 60, 1)
            deploys.append({**d, "minutes_before_alert": minutes_before})
        deploys.sort(key=lambda d: d["minutes_before_alert"])

        suspicious = [d for d in deploys if 0 <= d["minutes_before_alert"] <= SUSPICIOUS_WINDOW_MIN]
        return {
            "source_ok": True,
            "source": res.get("source"),
            "deploys": deploys,
            "suspicious": suspicious,
            "summary": (
                f"{len(suspicious)} deploy(s) in the {SUSPICIOUS_WINDOW_MIN} min before the alert: "
                + ", ".join(f"{d['version']} ({d['minutes_before_alert']} min before)" for d in suspicious)
                if suspicious
                else "No recent deploys before the alert."
            ),
        }
