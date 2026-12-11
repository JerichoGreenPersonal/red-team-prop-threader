"""Health helper and logon script, driven through powershell.exe."""

from __future__ import annotations

import os
import json
import time
import shutil
from typing import TYPE_CHECKING
from pathlib import Path
from datetime import datetime, timezone, timedelta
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


def test_targets_point_at_the_worker_status_file() -> None:
    """The worker status file follows REVIEWPREP_EXTERNAL_LINKS_ROOT, with the config default otherwise."""
    env = {k: v for k, v in os.environ.items() if k != "REVIEWPREP_EXTERNAL_LINKS_ROOT"}
    default = r"R:\Departments\Artists\R5_RED\RED_Team_ReviewPrep\SyncedData\SG_Card_Links\threader-worker-status.json"
    assert _call("(Get-ThreaderTargets).WorkerStatusPath", env=env) == default
    env["REVIEWPREP_EXTERNAL_LINKS_ROOT"] = r"C:\share\links"
    assert _call("(Get-ThreaderTargets).WorkerStatusPath", env=env) == r"C:\share\links\threader-worker-status.json"


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _worker_file(directory: Path, *, age: float = 0.0, poll_gap: float = 30.0, **fields: object) -> Path:
    """Write a worker status file whose checked_at is ``age`` seconds ago and whose last poll is ``poll_gap`` before that."""
    checked = datetime.now(timezone.utc) - timedelta(seconds=age)
    payload: dict[str, object] = {
        "status": "ok",
        "host": "EAV1089717",
        "pid": 2,
        "checked_at": _iso(checked),
        "last_poll_at": _iso(checked - timedelta(seconds=poll_gap)),
    }
    payload.update(fields)
    path = directory / "threader-worker-status.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


def _verdict(path: Path) -> str:
    return _call(f"$v = Get-WorkerStatusVerdict -Path '{path}'; '{{0}}|{{1}}|{{2}}' -f $v.Ok, $v.Stuck, $v.Reason")


def test_a_fresh_moving_worker_is_ok(tmp_path: Path) -> None:
    """A recent file with a recent cycle passes."""
    assert _verdict(_worker_file(tmp_path, stale_after_seconds=90, stall_after_seconds=600)) == "True|False|"


def test_a_missing_worker_file_fails(tmp_path: Path) -> None:
    """No file means the worker heartbeat is not being written."""
    assert _verdict(tmp_path / "threader-worker-status.json") == "False|False|worker status file missing"


def test_an_unreadable_worker_file_fails(tmp_path: Path) -> None:
    """A file that is not json fails with its own reason."""
    path = tmp_path / "threader-worker-status.json"
    path.write_text("not-json", encoding="utf-8")
    assert _verdict(path) == "False|False|worker status file unreadable"


def test_an_old_worker_file_is_stale_by_its_modified_time(tmp_path: Path) -> None:
    """Past the default 90 seconds the writer counts as gone."""
    assert _verdict(_worker_file(tmp_path, age=150)) == "False|False|worker status file stale (2m)"


def test_the_writer_sets_its_own_stale_limit(tmp_path: Path) -> None:
    """A writer limit of 300 keeps a 150-second-old file fresh."""
    assert _verdict(_worker_file(tmp_path, age=150, stale_after_seconds=300)) == "True|False|"


def test_a_worker_that_stopped_finishing_cycles_is_stuck(tmp_path: Path) -> None:
    """A fresh file whose last cycle is 11 minutes before checked_at is stuck."""
    assert _verdict(_worker_file(tmp_path, poll_gap=660, stall_after_seconds=600)) == "False|True|worker stuck: no finished cycle for 11m"


def test_the_writer_sets_its_own_stall_limit(tmp_path: Path) -> None:
    """A stall limit of 1800 keeps an 11-minute cycle healthy."""
    assert _verdict(_worker_file(tmp_path, poll_gap=660, stall_after_seconds=1800)) == "True|False|"


def test_an_old_worker_file_falls_back_to_the_ten_minute_stall_limit(tmp_path: Path) -> None:
    """A 1.3.x file without stall_after_seconds uses 600 seconds."""
    assert _verdict(_worker_file(tmp_path, poll_gap=660)).startswith("False|True|")
    assert _verdict(_worker_file(tmp_path, poll_gap=500)) == "True|False|"


def test_alert_text_says_stuck_when_that_is_the_only_problem() -> None:
    """A stuck-only failure posts STUCK; anything else posts DOWN."""
    stuck = _call("Get-AlertText -HostName 'EAV1' -Reasons @('worker stuck: no finished cycle for 11m') -Stuck $true")
    assert stuck == "RED Team Prop Threader STUCK on EAV1 - worker stuck: no finished cycle for 11m"
    down = _call("Get-AlertText -HostName 'EAV1' -Reasons @('/healthz failed', 'worker stuck: no finished cycle for 11m') -Stuck $true")
    assert down == "RED Team Prop Threader DOWN on EAV1 - /healthz failed and worker stuck: no finished cycle for 11m"
    plain = _call("Get-AlertText -HostName 'EAV1' -Reasons @('worker process missing') -Stuck $false")
    assert plain == "RED Team Prop Threader DOWN on EAV1 - worker process missing"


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
