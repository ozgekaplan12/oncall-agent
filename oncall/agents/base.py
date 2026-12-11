"""Agent base class and context (access to the LLM, tools and the knowledge service)."""

import json
import logging
import re
from abc import ABC, abstractmethod
from typing import Any, ClassVar

import httpx

from oncall.common.config import settings
from oncall.common.schemas import AgentTask


class AgentContext:
    """Created per task; the agents' single door to the outside world."""

    def __init__(self, http: httpx.AsyncClient, log: logging.Logger):
        self.http = http
        self.log = log
        self.llm_used = False

    async def llm(self, agent: str, system: str, prompt: str, max_tokens: int | None = None) -> str | None:
        """Ask the LLM gateway. Returns None if the LLM is disabled or fails -> the agent falls back to heuristics."""
        try:
            r = await self.http.post(
                f"{settings.llm_gateway_url}/v1/complete",
                json={"agent": agent, "system": system, "prompt": prompt, "max_tokens": max_tokens},
                timeout=240,
            )
            r.raise_for_status()
            data = r.json()
        except httpx.HTTPError as exc:
            self.log.warning("LLM gateway unreachable: %s", exc)
            return None
        if not data.get("enabled") or data.get("error"):
            if data.get("enabled"):
                self.log.warning("LLM error: %s", data.get("error"))
            return None
        self.llm_used = True
        return data.get("text") or None

    async def tool(self, name: str, **args: Any) -> dict[str, Any]:
        try:
            r = await self.http.post(f"{settings.tool_gateway_url}/tools/{name}", json=args, timeout=30)
            r.raise_for_status()
            return r.json()
        except httpx.HTTPError as exc:
            return {"ok": False, "error": f"tool gateway: {exc}"}

    async def knowledge(self, query: str, k: int = 3) -> list[dict[str, Any]]:
        try:
            r = await self.http.post(f"{settings.knowledge_url}/search", json={"query": query, "k": k}, timeout=15)
            r.raise_for_status()
            return r.json()
        except httpx.HTTPError as exc:
            self.log.warning("Knowledge service unreachable: %s", exc)
            return []


def parse_json(text: str | None) -> dict[str, Any] | None:
    """Extract the first JSON object from a model reply (including ```json blocks)."""
    if not text:
        return None
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        value = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def finding(task: AgentTask, agent: str) -> dict[str, Any]:
    """Return an earlier agent's output (empty dict if missing)."""
    return ((task.context.get("findings") or {}).get(agent) or {}).get("output") or {}


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


SYSTEM_BASE = (
    "You are an expert SRE agent working inside OnCall Agent, an incident response platform. "
    "You analyse production alerts briefly, clearly and based on evidence. If there is no evidence you do not "
    "make things up; you state uncertainty openly. Answer in English."
)


class Agent(ABC):
    name: ClassVar[str]
    role: ClassVar[str] = ""

    @property
    def system_prompt(self) -> str:
        return f"{SYSTEM_BASE}\n\nYour task: {self.role}"

    @abstractmethod
    async def run(self, task: AgentTask, ctx: AgentContext) -> dict[str, Any]:
        """Handle the task and return the output sent to the orchestrator."""

    async def ask_json(self, ctx: AgentContext, prompt: str, max_tokens: int | None = None) -> dict[str, Any] | None:
        prompt += "\n\nReply with a single JSON object only, no other text."
        return parse_json(await ctx.llm(self.name, self.system_prompt, prompt, max_tokens))
