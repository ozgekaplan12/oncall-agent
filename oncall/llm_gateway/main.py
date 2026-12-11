"""LLM gateway: the single LLM door for all agents. Budget (daily tokens), cache (Redis), model routing."""

import hashlib
import json
from contextlib import asynccontextmanager
from datetime import date

import redis.asyncio as redis
from prometheus_client import Counter
from pydantic import BaseModel

from oncall.common.config import settings
from oncall.common.service import create_app, setup_logging

from .claude_client import ClaudeClient, ClaudeError

log = setup_logging("llm-gateway")

LLM_CALLS = Counter("oncall_llm_calls_total", "LLM calls", ["agent", "outcome"])
LLM_TOKENS = Counter("oncall_llm_tokens_total", "LLM token usage", ["agent", "kind"])

claude = ClaudeClient(settings.anthropic_api_key, settings.llm_model, settings.llm_effort)
state: dict = {}


@asynccontextmanager
async def lifespan(_app):
    state["redis"] = redis.from_url(settings.redis_url, decode_responses=True)
    yield
    await state["redis"].aclose()


app = create_app("llm-gateway", lifespan=lifespan)


class CompleteRequest(BaseModel):
    agent: str = "unknown"
    system: str = ""
    prompt: str
    max_tokens: int | None = None
    effort: str | None = None
    use_cache: bool = True


class CompleteResponse(BaseModel):
    enabled: bool
    text: str = ""
    model: str | None = None
    cached: bool = False
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None


def _budget_key() -> str:
    return f"llm:budget:{date.today().isoformat()}"


@app.get("/v1/status")
async def status():
    used = int(await state["redis"].get(_budget_key()) or 0)
    return {
        "enabled": claude.enabled,
        "model": settings.llm_model,
        "effort": settings.llm_effort,
        "budget": {"daily_tokens": settings.llm_daily_token_budget, "used_today": used},
    }


@app.post("/v1/complete", response_model=CompleteResponse)
async def complete(req: CompleteRequest) -> CompleteResponse:
    if not claude.enabled:
        LLM_CALLS.labels(req.agent, "disabled").inc()
        return CompleteResponse(enabled=False, error="LLM disabled: ANTHROPIC_API_KEY not set")

    r = state["redis"]
    effort = req.effort or settings.llm_effort
    cache_key = "llm:cache:" + hashlib.sha256(
        json.dumps([settings.llm_model, effort, req.system, req.prompt]).encode()
    ).hexdigest()

    if req.use_cache and (hit := await r.get(cache_key)):
        LLM_CALLS.labels(req.agent, "cache_hit").inc()
        return CompleteResponse(**json.loads(hit), cached=True)

    used = int(await r.get(_budget_key()) or 0)
    if used >= settings.llm_daily_token_budget:
        LLM_CALLS.labels(req.agent, "budget_exceeded").inc()
        return CompleteResponse(enabled=True, error=f"Daily token budget exceeded ({used})")

    try:
        c = await claude.complete(req.system, req.prompt, req.max_tokens or settings.llm_max_tokens, effort)
    except ClaudeError as exc:
        log.error("Claude call failed (%s): %s", req.agent, exc)
        LLM_CALLS.labels(req.agent, "error").inc()
        return CompleteResponse(enabled=True, error=str(exc))

    total = c.input_tokens + c.output_tokens
    await r.incrby(_budget_key(), total)
    await r.expire(_budget_key(), 60 * 60 * 48)
    LLM_CALLS.labels(req.agent, "ok").inc()
    LLM_TOKENS.labels(req.agent, "input").inc(c.input_tokens)
    LLM_TOKENS.labels(req.agent, "output").inc(c.output_tokens)

    resp = CompleteResponse(
        enabled=True, text=c.text, model=c.model, input_tokens=c.input_tokens, output_tokens=c.output_tokens
    )
    if req.use_cache:
        await r.set(cache_key, resp.model_dump_json(), ex=settings.llm_cache_ttl_seconds)
    return resp
