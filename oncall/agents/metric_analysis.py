from typing import Any

from oncall.common.schemas import AgentTask

from .base import Agent, AgentContext, dumps


def queries(svc: str) -> dict[str, str]:
    sel = f'service="{svc}"'
    err = (
        f'sum(rate(http_requests_total{{{sel},status=~"5.."}}[5m]{{off}})) '
        f"/ clamp_min(sum(rate(http_requests_total{{{sel}}}[5m]{{off}})), 1e-9)"
    )
    return {
        "error_ratio": err.replace("{off}", ""),
        "error_ratio_30m_ago": err.replace("{off}", " offset 30m"),
        "p95_latency_s": f"histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket{{{sel}}}[5m])))",
        "rps": f"sum(rate(http_requests_total{{{sel}}}[5m]))",
        "up": f"min(up{{{sel}}})",
    }


def first_value(result: list[dict[str, Any]]) -> float | None:
    try:
        value = float(result[0]["value"][1])
    except (IndexError, KeyError, TypeError, ValueError):
        return None
    return None if value != value else value  # NaN -> None


class MetricAnalysisAgent(Agent):
    name = "metric_analysis"
    role = "Inspect the service's error rate, latency and traffic metrics; identify anomalies."

    async def run(self, task: AgentTask, ctx: AgentContext) -> dict[str, Any]:
        values: dict[str, float | None] = {}
        errors: dict[str, str] = {}
        for key, q in queries(task.alert.service).items():
            res = await ctx.tool("prometheus.query", query=q)
            if res.get("ok"):
                values[key] = first_value(res["result"])
            else:
                values[key] = None
                errors[key] = res.get("error", "")

        anomalies = []
        if (v := values.get("error_ratio")) is not None and v > 0.05:
            anomalies.append(f"High error rate: {v * 100:.1f}%")
            before = values.get("error_ratio_30m_ago")
            if before is not None and before < 0.01:
                anomalies.append(f"Error rate was low 30 min ago ({before * 100:.1f}%): sudden onset")
        if (v := values.get("p95_latency_s")) is not None and v > 0.5:
            anomalies.append(f"High p95 latency: {v * 1000:.0f} ms")
        if values.get("up") == 0:
            anomalies.append("Service cannot be scraped (up == 0)")

        out: dict[str, Any] = {"values": values, "anomalies": anomalies}
        if errors:
            out["source_errors"] = errors

        summary = await ctx.llm(
            self.name,
            self.system_prompt,
            f"Alert: {task.alert.name} ({task.alert.service})\nMetrics:\n{dumps(out)}\n\n"
            "What do the metrics say about the incident? At most 3 sentences.",
            max_tokens=1500,
        )
        if summary:
            out["summary"] = summary
        return out
