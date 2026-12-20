"""Worker side-effect dispatcher delegating to shared multi-channel dispatcher."""

from typing import Any

import httpx

from opsbridge_shared.dispatcher import DispatchOutcome, dispatch_incident_action

__all__ = ["DispatchOutcome", "dispatch_incident_action"]


async def send_incident_notification(
    *,
    action: str,
    incident_id: str,
    title: str,
    severity: str | None,
    summary: str,
    recommended_steps: list[str] | None = None,
    dry_run: bool = True,
    slack_webhook_url: str | None = None,
    oncall_webhook_url: str | None = None,
    pagerduty_routing_key: str | None = None,
    github_token: str | None = None,
    github_repo: str | None = None,
    raw_payload: dict[str, Any] | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    outcome = await dispatch_incident_action(
        action=action,
        incident_id=incident_id,
        title=title,
        severity=severity,
        summary=summary,
        recommended_steps=recommended_steps,
        dry_run=dry_run,
        slack_webhook_url=slack_webhook_url,
        oncall_webhook_url=oncall_webhook_url,
        pagerduty_routing_key=pagerduty_routing_key,
        github_token=github_token,
        github_repo=github_repo,
        raw_payload=raw_payload,
        http_client=http_client,
    )
    return {
        "dispatched": outcome.dispatched,
        "mode": outcome.mode,
        "channel": outcome.channel,
        "action": outcome.action,
    }
