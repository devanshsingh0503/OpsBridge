"""Single-container supervisor running OpsBridge API and Worker for free PaaS tiers.

Designed for 1-container free cloud tiers (Hugging Face Docker Spaces / Render Free)
that expose one HTTP port (`$PORT`, defaulting to `7860`) and do not include a
separate free background-worker service.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def build_service_commands(
    *,
    port: int,
    root_dir: Path = ROOT_DIR,
    python_exe: str = sys.executable,
) -> tuple[tuple[list[str], dict[str, str]], tuple[list[str], dict[str, str]]]:
    """Return ((api_cmd, api_env_overrides), (worker_cmd, worker_env_overrides))."""
    api_cmd = [
        python_exe,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "0.0.0.0",
        "--port",
        str(port),
        "--proxy-headers",
        "--forwarded-allow-ips=*",
        "--timeout-graceful-shutdown",
        "25",
    ]
    api_env = {"PYTHONPATH": str(root_dir / "services" / "api")}

    worker_cmd = [python_exe, "-m", "app.main"]
    worker_env = {
        "PYTHONPATH": str(root_dir / "services" / "worker"),
        "WORKER_HEALTH_PORT": os.environ.get("WORKER_HEALTH_PORT", "8001"),
    }
    return (api_cmd, api_env), (worker_cmd, worker_env)


def run_init_step(label: str, cmd: list[str], env_overrides: dict[str, str] | None = None) -> None:
    print(f"[INIT] Running {label}: {' '.join(cmd)}", flush=True)
    env = dict(os.environ)
    if env_overrides:
        env.update(env_overrides)
    subprocess.run(cmd, cwd=str(ROOT_DIR), env=env, check=True)


def _terminate_children(procs: list[subprocess.Popen[bytes]]) -> None:
    for proc in procs:
        if proc.poll() is None:
            proc.terminate()
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline and any(p.poll() is None for p in procs):
        time.sleep(0.2)
    for proc in procs:
        if proc.poll() is None:
            proc.kill()


def main() -> int:
    port = int(os.environ.get("PORT", "7860"))

    if env_bool("AUTO_BOOTSTRAP", default=False):
        run_init_step(
            "bootstrap_db",
            [sys.executable, "-m", "opsbridge_shared.bootstrap_db"],
        )
    if env_bool("AUTO_MIGRATE", default=False):
        run_init_step(
            "alembic_upgrade",
            [
                sys.executable,
                "-m",
                "alembic",
                "-c",
                "packages/shared/alembic.ini",
                "upgrade",
                "head",
            ],
        )
    if env_bool("AUTO_SEED", default=False):
        run_init_step(
            "seed",
            [sys.executable, "-m", "opsbridge_shared.seed"],
        )
    if env_bool("AUTO_INGEST", default=False):
        run_init_step(
            "rag_ingest",
            [sys.executable, "-m", "app.rag.ingest"],
            {"PYTHONPATH": str(ROOT_DIR / "services" / "worker")},
        )

    (api_cmd, api_overrides), (worker_cmd, worker_overrides) = build_service_commands(port=port)

    api_env = dict(os.environ, **api_overrides)
    worker_env = dict(os.environ, **worker_overrides)

    print(f"[SUPERVISOR] Starting OpsBridge API on :0.0.0.0:{port} and Worker", flush=True)
    api_proc = subprocess.Popen(api_cmd, cwd=str(ROOT_DIR), env=api_env)
    worker_proc = subprocess.Popen(worker_cmd, cwd=str(ROOT_DIR), env=worker_env)
    procs = [api_proc, worker_proc]

    stopping = False

    def _handle_sig(signum: int, _frame: object) -> None:
        nonlocal stopping
        print(f"[SUPERVISOR] Received signal {signum}; shutting down...", flush=True)
        stopping = True
        _terminate_children(procs)

    signal.signal(signal.SIGINT, _handle_sig)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_sig)

    exit_code = 0
    try:
        while not stopping:
            api_rc = api_proc.poll()
            worker_rc = worker_proc.poll()
            if api_rc is not None:
                print(f"[SUPERVISOR] API exited with code {api_rc}; stopping worker.", flush=True)
                exit_code = api_rc if api_rc != 0 else 1
                break
            if worker_rc is not None:
                print(
                    f"[SUPERVISOR] Worker exited with code {worker_rc}; stopping API.",
                    flush=True,
                )
                exit_code = worker_rc if worker_rc != 0 else 1
                break
            time.sleep(0.5)
    finally:
        _terminate_children(procs)

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
