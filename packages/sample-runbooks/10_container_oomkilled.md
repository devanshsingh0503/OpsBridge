# Container `OOMKilled` Crash Loop (Exit Code 137)

## Symptoms
- Service container exits repeatedly with code `137` (`OOMKilled`).
- Memory RSS climbs monotonically until hitting container cgroup limit.
- API requests or worker jobs drop mid-flight; Redis `XAUTOCLAIM` reclaims abandoned messages.

## Likely Root Causes
- Unbounded in-memory caching or large webhook payload buffering without body size limits.
- Batch embedding job loading entire runbook corpus into memory at once.
- Memory leak from unclosed async HTTP clients or DB sessions.

## Immediate Mitigation
1. Verify `WEBHOOK_MAX_BODY_BYTES` (1 MiB default) is enforced before JSON parsing.
2. Inspect memory usage by worker task and reduce batch sizes (`worker_batch_size`, embedding batch size).
3. Temporarily raise container memory limit to stop crash loop while capturing heap profile.
4. Confirm `XAUTOCLAIM` recovers any pending stream jobs cleanly after restart.

## Severity & Escalation
- Default severity: **P1** (or **P0** if all replicas are flapping).
