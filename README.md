# OnCall Agent

**Multi-agent incident response (AIOps) platform: alerts in, evidence-based root cause and a fix proposal out, with a human approving every action.**

![Incident awaiting approval](docs/screenshots/02-incident-approval.png)

When an alert fires in production, a team of agents takes over: they classify the alert, inspect logs and
metrics, correlate it with recent deploys, produce a root-cause hypothesis, propose a fix and **wait for a
human to approve it**. The platform also monitors its own microservices and ships a demo app that
generates its own test environment.

## Screenshots

| Root cause and remediation | The alert that started it (Prometheus) |
|---|---|
| ![Root cause and remediation](docs/screenshots/03-root-cause-remediation.png) | ![Prometheus alerts](docs/screenshots/04-prometheus-alerts.png) |

## Architecture

![Architecture](docs/architecture.svg)

```
Alertmanager ──► Ingestion ───┐                         ┌──► Notifier (Slack / Telegram)
Web UI      ◄──► API gateway ─┤                         │
                              ▼                         │
                    NATS event bus  ◄──► Orchestrator ──┴──► Postgres (incident DB)
    alerts.* · incident.* · agent.task.* · agent.result
                              ▲
                              ▼ task / result (scales with queue groups)
  Triage · Log analysis · Metric analysis · Deploy analysis · Root cause · Remediation · Postmortem
                              │ sync HTTP
                              ▼
     LLM gateway (Claude)     Tool gateway                  Knowledge service
     budget + Redis cache     Prometheus · Loki · GitHub    runbook search
```

### Incident state machine (orchestrator)

```
new → triage → investigating (log + metric + deploy in parallel) → root_cause → remediation
    → awaiting_approval ──approve──► postmortem → closed
                        └─reject───► escalated
if triage says "no action needed" → suppressed
```

State lives in Postgres; transitions use `SELECT … FOR UPDATE`. An agent that does not answer within
`AGENT_TIMEOUT_SECONDS` is closed with an error result, so the flow never gets stuck.

## Project layout

| Path | Contents |
|---|---|
| `oncall/common/` | settings, NATS bus, Postgres schema, message schemas, service skeleton |
| `oncall/ingestion/` | Alertmanager + generic webhook → `alerts.received` |
| `oncall/gateway/` | REST + WebSocket + web UI (`static/index.html`) |
| `oncall/orchestrator/` | incident state machine |
| `oncall/notifier/` | Slack / Telegram notifications |
| `oncall/agents/` | 7 agents + `runner.py` (each agent in its own container) |
| `oncall/llm_gateway/` | Claude client, daily token budget, cache |
| `oncall/tool_gateway/` | Prometheus, Loki, deploy history, K8s (catalogue ready for MCP) |
| `oncall/knowledge/` | runbook search (`knowledge/runbooks/*.md`) |
| `oncall/demo_app/` | test app that generates traffic and accepts chaos injection |
| `infra/` | Prometheus, alert rules, Alertmanager |

## Running

```bash
cp .env.example .env      # ANTHROPIC_API_KEY may stay empty
docker compose up --build
```

| Address | What |
|---|---|
| http://localhost:8080 | Web UI (incidents, approval) |
| http://localhost:9090 | Prometheus |
| http://localhost:9093 | Alertmanager |
| http://localhost:8222 | NATS monitoring |

### Scenario: bad deploy

1. Click **Demo: bad deploy** in the web UI (or `curl -X POST "localhost:8090/chaos/deploy?version=1.4.0"`).
   The demo app records a deploy and its error rate jumps to 30%.
2. Within ~1 min Prometheus sends the `HighErrorRate` alert to ingestion through Alertmanager.
3. The agents run; deploy analysis flags 1.4.0 as suspicious, the root-cause agent makes it the most
   likely hypothesis, and the remediation agent proposes a rollback to 1.3.2.
4. The incident waits in `awaiting_approval`. Approve it and a postmortem is written and the incident closes.
5. Click **Demo: reset** to go back to normal.

To try it without waiting, the **Test alert** button publishes a fake alert straight to `alerts.received`.

## LLM (Claude)

`llm-gateway` is the single LLM door for all agents; it calls the `claude-opus-5-5` model with the
Anthropic Python SDK.

- **If `ANTHROPIC_API_KEY` is empty** the gateway returns `enabled: false` and makes no calls; the agents
  run end to end in **heuristic mode** (rule-based). The UI shows "LLM / heuristic" for every finding.
- Put the key in `.env` and restart with `docker compose up -d llm-gateway`.
- Settings: `LLM_MODEL`, `LLM_EFFORT` (low…max, default medium), `LLM_DAILY_TOKEN_BUDGET`.
- Identical requests are served from Redis for `LLM_CACHE_TTL_SECONDS`; once the daily token budget is
  spent, no more calls are made.
- If the safety classifier refuses a request, it is routed server-side to a fallback model
  (`fallbacks: "default"`).

## Self-monitoring

Prometheus also scrapes every platform service (`/metrics`, `:9100` for workers).
The `OnCallServiceDown` and `OnCallAgentFailures` alerts go through the same flow: OnCall Agent handles its
own incidents too.

## Adding an agent

1. Write a class under `oncall/agents/` that extends `Agent` (`name`, `role`, `run`).
2. Add it to `REGISTRY` in `runner.py`.
3. Put it in the right stage in `STAGE_AGENTS` in `orchestrator/main.py`.
4. Add a service to `docker-compose.yml` with the command `python -m oncall.agents.runner <name>`.

## Roadmap

- [ ] Expose the tool gateway's tools as MCP servers
- [ ] Knowledge service: embeddings of runbooks and past incidents, RAG with pgvector
- [ ] OpenTelemetry traces → Jaeger; Langfuse for LLM calls
- [ ] NATS JetStream (durable messages, replay)
- [ ] Automatically apply an approved fix (K8s), with authorization
- [ ] Authentication for the web UI
