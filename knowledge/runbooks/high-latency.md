# High latency (HighLatency)
tags: latency, slow, p95, HighLatency

## Symptoms
- p95 latency above 500 ms, error rate normal

## Checklist
1. Is CPU / memory saturated? Are there enough pods?
2. Did database query times go up?
3. Is an external dependency slowing down?

## Fix
- Scale out: `kubectl scale deployment/<service> --replicas=<n>`
- For a slow dependency, review timeout and cache settings.
