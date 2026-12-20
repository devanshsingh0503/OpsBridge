"""Unit tests for split-transaction incident approval & SSRF dispatch guards."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.incidents import router as incidents_router
from app.auth import AuthContext, get_current_user
from opsbridge_shared.config import Settings, get_settings


def _build_test_app(
    *,
    slack_url: str | None,
    dry_run: bool,
    http_handler: Any,
) -> tuple[FastAPI, list[str], list[Any], list[int]]:
    tenant_id = uuid4()
    user_id = uuid4()
    incident_id = uuid4()
    trace_id = uuid4()

    app = FastAPI()
    app.include_router(incidents_router)
    app.dependency_overrides[get_current_user] = lambda: AuthContext(
        user_id=user_id,
        tenant_id=tenant_id,
        role="engineer",
        email="eng@acme.example",
    )
    app.dependency_overrides[get_settings] = lambda: Settings(dry_run_side_effects=dry_run)

    statuses = ["awaiting_approval"]
    added: list[Any] = []
    tx_depth = 0
    tx_depth_during_http: list[int] = []

    incident_row = SimpleNamespace(
        id=incident_id,
        webhook_id=uuid4(),
        trace_id=trace_id,
        title="FATAL 53300",
        severity="P0",
        root_cause_hypothesis="Pool exhausted",
        recommended_steps=["Check pg_stat_activity"],
        proposed_action="post_slack_alert",
    )
    tenant_row = SimpleNamespace(
        id=tenant_id,
        config_json={"slack_webhook_url": slack_url} if slack_url else {},
    )

    class FakeResult:
        def __init__(self, obj: Any) -> None:
            self._obj = obj

        def scalar_one_or_none(self) -> Any:
            return self._obj

        def scalars(self) -> "FakeResult":
            return self

        def all(self) -> list[Any]:
            return []

    class FakeSession:
        async def execute(self, stmt: Any) -> FakeResult:
            sql = str(stmt)
            if "FROM tenants" in sql:
                return FakeResult(tenant_row)
            if "UPDATE incidents" in sql:
                params = stmt.compile().params
                target_status = params.get("status")
                if target_status == "approved" and statuses[0] == "awaiting_approval":
                    statuses[0] = "approved"
                    return FakeResult(incident_row)
                if target_status == "dispatched" and statuses[0] == "approved":
                    statuses[0] = "dispatched"
                return FakeResult(None)
            return FakeResult(None)

        def add(self, obj: Any) -> None:
            added.append(obj)

    @asynccontextmanager
    async def fake_sf() -> AsyncIterator[FakeSession]:
        yield FakeSession()

    @asynccontextmanager
    async def fake_tenant_session(_sf: Any, _tid: Any) -> AsyncIterator[FakeSession]:
        nonlocal tx_depth
        tx_depth += 1
        try:
            yield FakeSession()
        finally:
            tx_depth -= 1

    app.state.session_factory = fake_sf

    class TrackingClient(httpx.AsyncClient):
        async def post(self, *args: Any, **kwargs: Any) -> httpx.Response:
            tx_depth_during_http.append(tx_depth)
            return await super().post(*args, **kwargs)

    transport = httpx.MockTransport(http_handler)
    app.state._test_patches = (  # type: ignore[attr-defined]
        patch("app.api.v1.incidents.tenant_session", fake_tenant_session),
        patch(
            "opsbridge_shared.dispatcher.httpx.AsyncClient",
            lambda **_kw: TrackingClient(transport=transport),
        ),
        incident_id,
    )
    return app, statuses, added, tx_depth_during_http


def test_approve_incident_splits_tx_around_slack_dispatch() -> None:
    def ok_slack(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="ok")

    app, statuses, added, tx_depths = _build_test_app(
        slack_url="https://hooks.slack.com/services/T1/B1/SECRET",
        dry_run=False,
        http_handler=ok_slack,
    )
    p1, p2, incident_id = app.state._test_patches  # type: ignore[attr-defined]
    with p1, p2:
        resp = TestClient(app).post(f"/api/v1/incidents/{incident_id}/approve")

    assert resp.status_code == 200
    assert resp.json()["status"] == "dispatched"
    assert statuses[0] == "dispatched"
    assert tx_depths == [0]  # External HTTP ran with NO DB transaction held open.
    assert any(getattr(o, "action", None) == "incident.approve" for o in added)
    assert any(getattr(o, "span_name", None) == "approval.dispatch" for o in added)


def test_approve_incident_preserves_approved_status_when_slack_fails() -> None:
    def failing_slack(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="slack outage")

    app, statuses, added, tx_depths = _build_test_app(
        slack_url="https://hooks.slack.com/services/T1/B1/SECRET",
        dry_run=False,
        http_handler=failing_slack,
    )
    p1, p2, incident_id = app.state._test_patches  # type: ignore[attr-defined]
    with p1, p2:
        resp = TestClient(app).post(f"/api/v1/incidents/{incident_id}/approve")

    assert resp.status_code == 502
    assert statuses[0] == "approved"
    assert tx_depths == [0]
    assert any(getattr(o, "action", None) == "incident.dispatch_failed" for o in added)


def test_approve_incident_blocks_ssrf_slack_url() -> None:
    called = False

    def spy_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    app, statuses, _added, _tx_depths = _build_test_app(
        slack_url="https://127.0.0.1/internal",
        dry_run=False,
        http_handler=spy_handler,
    )
    p1, p2, incident_id = app.state._test_patches  # type: ignore[attr-defined]
    with p1, p2:
        resp = TestClient(app).post(f"/api/v1/incidents/{incident_id}/approve")

    assert resp.status_code == 200
    assert resp.json()["mode"] == "dry_run_no_webhook_configured"
    assert called is False
    assert statuses[0] == "dispatched"
