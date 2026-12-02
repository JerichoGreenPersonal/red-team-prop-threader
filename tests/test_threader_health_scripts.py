"""Health helper and logon script, driven through powershell.exe."""

from __future__ import annotations

import os
import shutil
from typing import TYPE_CHECKING
from pathlib import Path
import threading
import subprocess
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

import pytest


if TYPE_CHECKING:
    from collections.abc import Iterator


pytestmark = pytest.mark.skipif(shutil.which("powershell.exe") is None, reason="needs Windows PowerShell")

_BIN = Path(__file__).resolve().parents[1] / "bin"
_CLOSED_PORT_URL = "http://127.0.0.1:1/healthz"


def _decode(raw: bytes) -> str:
    """Decode Windows PowerShell stdout, which is sometimes UTF-16 when piped."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")) or raw[:80].find(b"\x00") >= 0:
        return raw.decode("utf-16")
    return raw.decode("utf-8", errors="replace")


def _powershell(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", *args], check=False, capture_output=True, env=env)
    return subprocess.CompletedProcess(done.args, done.returncode, _decode(done.stdout), done.stderr.decode("utf-8", errors="replace"))


def _call(expression: str, env: dict[str, str] | None = None) -> str:
    """Dot-source the helper, evaluate one expression, and return its trimmed output."""
    done = _powershell("-Command", f". '{_BIN / 'threader-health.ps1'}'; {expression}", env=env)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


class _Ok(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


@pytest.fixture
def health_url() -> Iterator[str]:
    """Serve a 200 on a local port and yield its /healthz URL."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Ok)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/healthz"
    server.shutdown()
    server.server_close()


def test_healthz_true_for_a_200(health_url: str) -> None:
    """A 200 response counts as healthy."""
    assert _call(f"Test-HealthzUrl '{health_url}'") == "True"


def test_healthz_false_when_nothing_listens() -> None:
    """A refused connection counts as unhealthy."""
    assert _call(f"Test-HealthzUrl '{_CLOSED_PORT_URL}'") == "False"


def test_worker_process_true_when_another_process_matches() -> None:
    """A matching process other than the checker is found."""
    # pytest runs under python, a different process from the checking powershell.exe
    assert _call("Test-WorkerProcess 'python'") == "True"


def test_worker_process_false_when_nothing_matches() -> None:
    """No match returns False."""
    # build the pattern in two pieces so this command line does not contain it
    assert _call("Test-WorkerProcess ('no-such-' + 'worker-xyz')") == "False"


def test_targets_default_to_localhost_and_the_worker_name() -> None:
    """Defaults apply with no environment overrides."""
    env = {k: v for k, v in os.environ.items() if k not in {"WEB_HOST", "WEB_PORT", "WATCHDOG_HEALTH_URL", "WATCHDOG_WORKER_PATTERN"}}
    assert _call("(Get-ThreaderTargets).HealthUrl", env=env) == "http://127.0.0.1:3000/healthz"
    assert _call("(Get-ThreaderTargets).WorkerPattern", env=env) == "prop-threader-worker"


def test_targets_follow_the_environment() -> None:
    """Environment variables override the defaults."""
    env = {**os.environ, "WEB_PORT": "4567", "WATCHDOG_WORKER_PATTERN": "my-worker"}
    env.pop("WATCHDOG_HEALTH_URL", None)
    assert _call("(Get-ThreaderTargets).HealthUrl", env=env) == "http://127.0.0.1:4567/healthz"
    assert _call("(Get-ThreaderTargets).WorkerPattern", env=env) == "my-worker"
    env["WATCHDOG_HEALTH_URL"] = "http://example.invalid/up"
    assert _call("(Get-ThreaderTargets).HealthUrl", env=env) == "http://example.invalid/up"


def _ensure(*args: str) -> subprocess.CompletedProcess[str]:
    return _powershell("-File", str(_BIN / "ensure-threader.ps1"), "-CheckOnly", *args)


def test_ensure_does_nothing_when_both_checks_pass(health_url: str) -> None:
    """Both checks passing means nothing is started."""
    done = _ensure("-HealthUrl", health_url, "-WorkerPattern", "python")
    assert done.returncode == 0, done.stderr
    assert "threader up; nothing to do" in done.stdout


def test_ensure_would_start_when_the_web_is_down() -> None:
    """A dead web endpoint triggers a start."""
    done = _ensure("-HealthUrl", _CLOSED_PORT_URL, "-WorkerPattern", "python")
    assert done.returncode == 0, done.stderr
    assert "threader down (web=False worker=True); would start" in done.stdout


def test_ensure_would_start_when_only_the_worker_is_missing(health_url: str) -> None:
    """A missing worker triggers a start even when the web is up."""
    done = _ensure("-HealthUrl", health_url, "-WorkerPattern", "no-such-worker-xyz")
    assert done.returncode == 0, done.stderr
    assert "threader down (web=True worker=False); would start" in done.stdout
