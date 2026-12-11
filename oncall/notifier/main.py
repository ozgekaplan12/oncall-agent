"""Notifier: forwards incident events to Slack / Telegram. Without configuration it only logs."""

import asyncio
from typing import Any

import httpx

from oncall.common.bus import Bus
from oncall.common.config import settings
from oncall.common.schemas import Subjects
from oncall.common.service import run_worker, setup_logging

log = setup_logging("notifier")

ICONS = {
    Subjects.INCIDENT_CREATED: "🚨",
    Subjects.INCIDENT_AWAITING_APPROVAL: "🙋",
    Subjects.INCIDENT_CLOSED: "✅",
    Subjects.INCIDENT_ESCALATED: "📟",
}
HEADLINES = {
    Subjects.INCIDENT_CREATED: "New incident",
    Subjects.INCIDENT_AWAITING_APPROVAL: "Waiting for human approval",
    Subjects.INCIDENT_CLOSED: "Incident closed",
    Subjects.INCIDENT_ESCALATED: "Incident escalated (proposal rejected)",
}


def format_message(subject: str, inc: dict[str, Any]) -> str:
    lines = [
        f"{ICONS.get(subject, '')} *{HEADLINES.get(subject, subject)}* — {inc['title']}",
        f"Service: {inc['service']} · Severity: {inc['severity']} · Status: {inc['status']}",
    ]
    findings = inc.get("findings") or {}
    if subject == Subjects.INCIDENT_AWAITING_APPROVAL:
        rc = (findings.get("root_cause") or {}).get("output", {})
        if rc.get("most_likely"):
            lines.append(f"Root-cause hypothesis: {rc['most_likely'].get('hypothesis')}")
        for action in (findings.get("remediation") or {}).get("output", {}).get("actions", [])[:3]:
            lines.append(f"• {action.get('title')} (risk: {action.get('risk')})")
    lines.append(inc.get("url", ""))
    return "\n".join(lines)


class Notifier:
    def __init__(self) -> None:
        self.bus = Bus("notifier")
        self.http = httpx.AsyncClient(timeout=10)

    async def start(self) -> None:
        await self.bus.connect()
        for subject in HEADLINES:
            await self.bus.subscribe(subject, self.on_event, queue="notifier")
        channels = [n for n, on in (("slack", settings.slack_webhook_url), ("telegram", settings.telegram_bot_token)) if on]
        log.info("Notifier ready; channels: %s", channels or "none (log only)")
        await asyncio.Event().wait()

    async def on_event(self, subject: str, inc: dict[str, Any]) -> None:
        text = format_message(subject, inc)
        log.info("Notification:\n%s", text)
        if settings.slack_webhook_url:
            await self._send("slack", settings.slack_webhook_url, {"text": text})
        if settings.telegram_bot_token and settings.telegram_chat_id:
            url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
            await self._send("telegram", url, {"chat_id": settings.telegram_chat_id, "text": text})

    async def _send(self, channel: str, url: str, body: dict[str, Any]) -> None:
        try:
            r = await self.http.post(url, json=body)
            r.raise_for_status()
        except httpx.HTTPError as exc:
            log.error("%s notification failed: %s", channel, exc)


async def main() -> None:
    await Notifier().start()


if __name__ == "__main__":
    run_worker("notifier", main)
