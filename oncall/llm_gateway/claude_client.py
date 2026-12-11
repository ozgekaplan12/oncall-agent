"""Claude (Anthropic Messages API) client.

With an empty ANTHROPIC_API_KEY the client is disabled (`enabled=False`) and makes no calls;
agents then fall back to heuristic mode.
"""

import logging
from dataclasses import dataclass

import anthropic

log = logging.getLogger("claude")


@dataclass
class Completion:
    text: str
    model: str
    stop_reason: str | None
    input_tokens: int
    output_tokens: int


class ClaudeError(Exception):
    pass


class ClaudeClient:
    def __init__(self, api_key: str, model: str, default_effort: str):
        self.model = model
        self.default_effort = default_effort
        self.enabled = bool(api_key)
        self._client = anthropic.AsyncAnthropic(api_key=api_key, timeout=180.0) if self.enabled else None
        if not self.enabled:
            log.warning("ANTHROPIC_API_KEY not set: LLM calls disabled")

    async def complete(self, system: str, prompt: str, max_tokens: int, effort: str | None = None) -> Completion:
        if self._client is None:
            raise ClaudeError("LLM disabled (ANTHROPIC_API_KEY empty)")
        # On Opus 5.5 thinking is always on (adaptive); depth is controlled with effort.
        # fallbacks="default": if the safety classifier refuses, the API routes the same request
        # to a suitable fallback model.
        params = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": {"effort": effort or self.default_effort},
            "betas": ["server-side-fallback-2026-07-01"],
            "fallbacks": "default",
        }
        if system:
            params["system"] = system
        try:
            response = await self._client.beta.messages.create(**params)
        except anthropic.RateLimitError as exc:
            raise ClaudeError(f"rate_limited: {exc}") from exc
        except anthropic.APIStatusError as exc:
            raise ClaudeError(f"api_error {exc.status_code}: {exc}") from exc
        except anthropic.APIConnectionError as exc:
            raise ClaudeError(f"connection_error: {exc}") from exc

        if response.stop_reason == "refusal":
            raise ClaudeError("refusal: the model declined the request")

        text = "".join(block.text for block in response.content if block.type == "text")
        return Completion(
            text=text,
            model=response.model,
            stop_reason=response.stop_reason,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        )
