import re
from collections import Counter
from typing import Any

from oncall.common.schemas import AgentTask

from .base import Agent, AgentContext, dumps

VOLATILE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|0x[0-9a-f]+|\b\d+(\.\d+)?\b",
    re.IGNORECASE,
)


def normalize(line: str) -> str:
    """Mask the variable parts (ids, numbers) to reduce a log line to its pattern."""
    return VOLATILE.sub("<n>", line)[:200]


class LogAnalysisAgent(Agent):
    name = "log_analysis"
    role = "Extract error patterns from the service's recent logs and summarise how they relate to the incident."

    async def run(self, task: AgentTask, ctx: AgentContext) -> dict[str, Any]:
        svc = task.alert.service
        query = f'{{service="{svc}"}} |~ "(?i)(error|exception|timeout|fail|panic)"'
        res = await ctx.tool("loki.query", query=query, minutes=15, limit=500)

        lines = res.get("lines", []) if res.get("ok") else []
        patterns = Counter(normalize(l["line"]) for l in lines)
        out: dict[str, Any] = {
            "query": query,
            "source_ok": bool(res.get("ok")),
            "error_line_count": len(lines),
            "top_patterns": [{"pattern": p, "count": c} for p, c in patterns.most_common(5)],
            "samples": [l["line"] for l in lines[:5]],
        }
        if not res.get("ok"):
            out["source_error"] = res.get("error")

        if lines:
            summary = await ctx.llm(
                self.name,
                self.system_prompt,
                f"Alert: {task.alert.name} ({svc})\nLog analysis:\n{dumps(out)}\n\n"
                "What do these logs say about the incident? At most 4 sentences.",
                max_tokens=2000,
            )
            if summary:
                out["summary"] = summary
        return out
