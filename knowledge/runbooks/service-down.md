# Service unreachable (OnCallServiceDown)
tags: down, up, availability, unreachable, crash

## Checklist
1. Is the container/pod running? `docker compose ps` / `kubectl get pods`
2. Any panic / OOM in the recent logs?
3. Are the dependencies (NATS, Postgres, Redis) up?

## Fix
- Restart: `docker compose restart <service>` / `kubectl rollout restart deployment/<service>`
- If OOM: raise the memory limit and investigate the leak.
