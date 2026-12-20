# Worker Consumer Lag & Dead-Letter Queue Spike

## Symptoms
- `opsbridge_queue_depth` grows continuously while processed incident rate drops.
- Surge of new items in `dlq_items` table or `opsbridge:dlq` stream.
- Alerts appear stale relative to webhook `received_at`.

## Likely Root Causes
- Worker deployment stalled or crashed silently without restarting.
- Poison payload schema mismatch triggering permanent validation failures.
- Downstream LLM latency spiking from ~1s to >15s per job.

## Immediate Mitigation
1. Check worker logs for repeating `error_type` in `job_routed_to_dlq` entries.
2. Scale worker replicas horizontally; Redis consumer group distributes load automatically.
3. Group DLQ items by `error_type`—fix root cause before running bulk replay.
4. Use atomic UI replay once the fix is live; verify `audit_logs` records each replay actor.

## Severity & Escalation
- Default severity: **P1** if queue age exceeds 10 minutes; **P2** for isolated poison payload.
