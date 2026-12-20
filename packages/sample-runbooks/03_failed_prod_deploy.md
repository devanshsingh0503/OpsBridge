# Failed Production Deploy & Rollback Procedure

## Symptoms
- GitHub Actions production deployment workflow fails or triggers post-deploy healthcheck alerts.
- Error rate spikes immediately after a new image tag rolls out (`5xx`, `CrashLoopBackOff`).
- `/ready` returns `503` on new pods/containers.

## Likely Root Causes
- Missing or renamed environment variable introduced in the release.
- Non-backward-compatible database migration dropped/renamed an active column.
- Broken dependency version or syntax/import error in startup lifespan hook.

## Immediate Mitigation
1. Freeze further merges to `main` and pause progressive rollout immediately.
2. Roll back container image to the last known healthy SHA tag.
3. Verify `/ready` returns `200` and error rate normalizes within 3 minutes.
4. Check Alembic migration status before attempting forward fixes.

## Severity & Escalation
- Default severity: **P1** for failed deploy blocked before traffic cutover; **P0** if broken build serves live traffic.
- Post incident summary in `#incidents` and link the offending commit SHA.
