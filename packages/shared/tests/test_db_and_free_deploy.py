"""Unit tests for cloud asyncpg URLs, DB role parsing, and free deploy supervisor."""

import importlib.util
from pathlib import Path
from typing import Any

import pytest

from opsbridge_shared.bootstrap_db import parse_runtime_role_and_db
from opsbridge_shared.db import normalize_asyncpg_url

_ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    ("raw_url", "expected"),
    [
        (
            "postgresql://neondb_owner:pw@ep-cool.aws.neon.tech/neondb?sslmode=require&channel_binding=require",
            "postgresql+asyncpg://neondb_owner:pw@ep-cool.aws.neon.tech/neondb?ssl=require",
        ),
        (
            "postgres://user:pw@db.example.com:5432/opsbridge?sslmode=verify-full",
            "postgresql+asyncpg://user:pw@db.example.com:5432/opsbridge?ssl=require",
        ),
        (
            "postgresql+asyncpg://opsbridge_app:pw@localhost:5432/opsbridge",
            "postgresql+asyncpg://opsbridge_app:pw@localhost:5432/opsbridge",
        ),
    ],
)
def test_normalize_asyncpg_url_handles_neon_and_local_urls(raw_url: str, expected: str) -> None:
    assert normalize_asyncpg_url(raw_url) == expected


def test_parse_runtime_role_and_db_validates_identifiers() -> None:
    user, pw, db = parse_runtime_role_and_db(
        "postgresql://opsbridge_app:secret123@ep.neon.tech/neondb?sslmode=require",
        "postgresql://neondb_owner:adminpw@ep.neon.tech/neondb?sslmode=require",
    )
    assert user == "opsbridge_app"
    assert pw == "secret123"
    assert db == "neondb"

    with pytest.raises(ValueError):
        parse_runtime_role_and_db(
            "postgresql://bad-role!;DROP:pw@localhost/neondb",
            "postgresql://postgres:pw@localhost/neondb",
        )


def test_start_all_in_one_builds_isolated_pythonpaths() -> None:
    module_path = _ROOT / "infra" / "start_all_in_one.py"
    spec = importlib.util.spec_from_file_location("start_all_in_one", module_path)
    assert spec is not None and spec.loader is not None
    mod: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    (api_cmd, api_env), (worker_cmd, worker_env) = mod.build_service_commands(port=7860)
    assert "--port" in api_cmd and "7860" in api_cmd
    assert api_env["PYTHONPATH"].endswith("services\\api") or api_env["PYTHONPATH"].endswith(
        "services/api"
    )
    assert worker_cmd[-1] == "app.main"
    assert worker_env["PYTHONPATH"].endswith("services\\worker") or worker_env[
        "PYTHONPATH"
    ].endswith("services/worker")
