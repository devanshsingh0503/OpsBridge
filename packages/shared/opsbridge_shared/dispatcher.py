"""Shared multi-channel incident dispatcher (Slack, PagerDuty v2, GitHub Comments)."""

import re
from dataclasses import dataclass
from typing import Any

import httpx

from opsbridge_shared.logging import get_logger
from opsbridge_shared.network import is_safe_outbound_https_url

logger = get_logger(__name__)

PAGERDUTY_EVENTS_V2_URL = "https://events.pagerduty.com/v2/enqueue"
_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

_PD_SEVERITY_MAP = {
    "P0": "critical",
    "P1": "error",
    "P2": "warning",
    "P3": "info",
}


@dataclass(frozen=True, slots=True)
class DispatchOutcome:
    dispatched: bool
    mode: str
    channel: str
    action: str


def extract_github_issue_ref(
    raw_payload: dict[str, Any] | None,
    *,
    default_repo: str | None = None,
) -> tuple[str | None, int | None]:
    """Extract (owner/repo, issue_or_pr_number) from a stored GitHub webhook payload."""
    if not isinstance(raw_payload, dict):
        return (default_repo, None)

    repo_obj = raw_payload.get("repository")
    repo_name = (
        str(repo_obj.get("full_name"))
        if isinstance(repo_obj, dict) and repo_obj.get("full_name")
        else default_repo
    )
    if repo_name and not _GITHUB_REPO_RE.match(repo_name):
        repo_name = None

    issue_num: int | None = None
    for key in ("issue", "pull_request"):
        obj = raw_payload.get(key)
        if isinstance(obj, dict) and isinstance(obj.get("number"), int):
            issue_num = obj["number"]
            break
    if issue_num is None and isinstance(raw_payload.get("number"), int):
        issue_num = raw_payload["number"]

    return repo_name, issue_num


async def _post_json(
    url: str,
    *,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> None:
    if not is_safe_outbound_https_url(url):
        raise ValueError(f"Outbound URL rejected by SSRF guard: {url}")

    req_headers = headers or {"Content-Type": "application/json"}
    if http_client is not None:
        resp = await http_client.post(url, headers=req_headers, json=payload, timeout=10.0)
        resp.raise_for_status()
        return

    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(url, headers=req_headers, json=payload)
        resp.raise_for_status()


async def dispatch_incident_action(
    *,
    action: str,
    incident_id: str,
    title: str,
    severity: str | None,
    summary: str,
    recommended_steps: list[str] | None = None,
    approved_by: str | None = None,
    dry_run: bool = True,
    slack_webhook_url: str | None = None,
    oncall_webhook_url: str | None = None,
    pagerduty_routing_key: str | None = None,
    github_token: str | None = None,
    github_repo: str | None = None,
    raw_payload: dict[str, Any] | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> DispatchOutcome:
    """Dispatch an approved or automated action via Slack, PagerDuty, or GitHub API.

    Must strictly be called OUTSIDE any open PostgreSQL transaction.
    """
    if dry_run:
        logger.info(
            "side_effect_dispatched_dry_run",
            action=action,
            severity=severity,
            title=title,
            incident_id=incident_id,
        )
        return DispatchOutcome(dispatched=True, mode="dry_run", channel="dry_run", action=action)

    steps_block = ""
    if recommended_steps:
        steps_block = "\n" + "\n".join(f"- {s}" for s in recommended_steps[:5])
    actor_note = f"Approved by {approved_by}" if approved_by else "Automated triage"

    if action == "page_oncall":
        if pagerduty_routing_key:
            pd_payload = {
                "routing_key": pagerduty_routing_key,
                "event_action": "trigger",
                "dedup_key": f"opsbridge-{incident_id}",
                "payload": {
                    "summary": f"[{severity or 'P1'}] {title}"[:1024],
                    "severity": _PD_SEVERITY_MAP.get(severity or "P2", "warning"),
                    "source": "opsbridge",
                    "custom_details": {
                        "incident_id": incident_id,
                        "hypothesis": summary,
                        "recommended_steps": recommended_steps or [],
                        "actor": actor_note,
                    },
                },
            }
            await _post_json(PAGERDUTY_EVENTS_V2_URL, payload=pd_payload, http_client=http_client)
            return DispatchOutcome(
                dispatched=True, mode="live", channel="pagerduty", action=action
            )
        if oncall_webhook_url:
            await _post_json(
                oncall_webhook_url,
                payload={
                    "incident_id": incident_id,
                    "severity": severity,
                    "title": title,
                    "summary": summary,
                    "recommended_steps": recommended_steps or [],
                    "actor": actor_note,
                },
                http_client=http_client,
            )
            return DispatchOutcome(
                dispatched=True, mode="live", channel="oncall_webhook", action=action
            )

    if action == "comment_github":
        repo_name, issue_num = extract_github_issue_ref(raw_payload, default_repo=github_repo)
        if github_token and repo_name and issue_num is not None:
            comment_body = (
                f"### OpsBridge AI Triage (`{severity or 'INCIDENT'}`)\n\n"
                f"**Root Cause Hypothesis:** {summary}\n"
                f"{steps_block}\n\n"
                f"_{actor_note} · action=`{action}`_"
            )
            await _post_json(
                f"https://api.github.com/repos/{repo_name}/issues/{issue_num}/comments",
                payload={"body": comment_body},
                headers={
                    "Authorization": f"Bearer {github_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "Content-Type": "application/json",
                },
                http_client=http_client,
            )
            return DispatchOutcome(dispatched=True, mode="live", channel="github", action=action)

    if slack_webhook_url:
        text_msg = (
            f"*[{severity or 'INCIDENT'}] {title}*\n"
            f"{summary}{steps_block}\n"
            f"_{actor_note} · action={action}_"
        )
        await _post_json(slack_webhook_url, payload={"text": text_msg}, http_client=http_client)
        return DispatchOutcome(dispatched=True, mode="live", channel="slack", action=action)

    logger.info("dispatch_no_channel_configured", action=action, incident_id=incident_id)
    return DispatchOutcome(
        dispatched=True,
        mode="dry_run_no_webhook_configured",
        channel="none",
        action=action,
    )
