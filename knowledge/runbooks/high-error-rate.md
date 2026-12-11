# High error rate (HighErrorRate)
tags: error, 5xx, errors, HighErrorRate, error_rate

## Symptoms
- 5xx ratio above the 5% threshold
- More `ERROR` lines in the logs

## Checklist
1. Was there a deploy in the last hour? If so, consider a rollback first.
2. Find the most frequent error pattern (log analysis). One endpoint, or all of them?
3. Are dependencies (DB, payment provider) healthy? Is the connection pool exhausted?

## Fix
- Caused by a deploy: `kubectl rollout undo deployment/<service>`
- Connection pool exhausted: raise the pool size temporarily, investigate slow queries.
- Upstream timeout: open the circuit breaker and notify the owning team.
