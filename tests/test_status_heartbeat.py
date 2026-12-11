"""tests for the share status file and the heartbeat loop."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from datetime import datetime, timezone
import threading
from unittest.mock import patch

import pytest

from red_team_prop_threader import status_heartbeat
from red_team_prop_threader.status_heartbeat import app_version, write_status, run_heartbeat_loop, worker_heartbeat_path, start_heartbeat_thread


def test_write_status_replaces_the_file(tmp_path: Path) -> None:
    """A rewrite replaces the previous contents and leaves no temp file."""
    path = tmp_path / "threader-status.json"
    path.write_text("partial", encoding="utf-8")
    moment = datetime(2026, 10, 30, 17, 0, tzinfo=timezone.utc)

    record = write_status(path, now=moment, host="EAV1089717", version_text="1.2.5", pid=42)

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert record.host == "EAV1089717"
    assert payload == {"status": "ok", "reason": "", "host": "EAV1089717", "version": "1.2.5", "pid": 42, "checked_at": "2026-10-30T17:00:00+00:00"}
    assert list(tmp_path.glob(".threader-status.*.tmp")) == []


def test_write_status_records_the_limits_in_a_stable_order(tmp_path: Path) -> None:
    """The worker file carries both limits after the shared fields."""
    path = tmp_path / "threader-worker-status.json"
    now = datetime(2026, 12, 4, 21, 0, tzinfo=timezone.utc)

    write_status(path, now=now, host="EAV1089717", version_text="1.4.0", pid=7, last_poll_at=now, stale_after_seconds=90, stall_after_seconds=600)

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert list(payload) == ["status", "reason", "host", "version", "pid", "checked_at", "stale_after_seconds", "last_poll_at", "stall_after_seconds"]
    assert payload["stale_after_seconds"] == 90
    assert payload["stall_after_seconds"] == 600


def test_write_status_falls_back_to_a_direct_write_when_rename_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A share that refuses rename still gets a whole, readable status file and no temp file."""
    path = tmp_path / "threader-status.json"
    real_replace = Path.replace

    def refuse_rename(self: Path, target: Path) -> Path:
        if self.name.endswith(".tmp"):
            raise PermissionError("rename refused")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", refuse_rename)
    write_status(path, now=datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc), host="EAV1089717", version_text="1.3.0", pid=7)

    assert json.loads(path.read_text(encoding="utf-8"))["checked_at"] == "2026-12-03T09:00:00+00:00"
    assert list(tmp_path.glob(".threader-status.*.tmp")) == []


def test_write_status_does_not_create_a_missing_share(tmp_path: Path) -> None:
    """A missing share directory is left missing."""
    path = tmp_path / "not-there" / "threader-status.json"
    with pytest.raises(FileNotFoundError):
        write_status(path)
    assert not path.parent.exists()


def test_write_status_rejects_a_naive_clock() -> None:
    """A naive timestamp is rejected before any file is written."""
    with pytest.raises(ValueError, match="timezone-aware"):
        write_status(Path("unused.json"), now=datetime(2026, 10, 30, 17, 0))


def test_app_version_matches_the_version_file() -> None:
    """The reported version is the VERSION file shipped with this checkout."""
    version_file = Path(__file__).resolve().parents[1] / "VERSION"
    assert app_version() == version_file.read_text(encoding="utf-8").strip()


def test_app_version_uses_package_metadata_without_a_checkout_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """Installed metadata is used when this checkout has no VERSION file."""
    monkeypatch.setattr(status_heartbeat, "_read_version_file", lambda path: None)
    monkeypatch.setattr(status_heartbeat, "version", lambda name: "9.9.9")
    assert app_version() == "9.9.9"


def test_app_version_is_unknown_when_nothing_is_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing checkout and package metadata report unknown."""
    monkeypatch.setattr(status_heartbeat, "_read_version_file", lambda path: None)

    def missing(name: str) -> str:
        raise status_heartbeat.PackageNotFoundError

    monkeypatch.setattr(status_heartbeat, "version", missing)
    assert app_version() == "unknown"


def test_loop_logs_a_write_failure_and_stops(tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed rewrite is logged and the loop waits for the next interval."""
    # alembic's fileConfig (run by test_repositories) disables already-imported loggers
    monkeypatch.setattr(status_heartbeat._LOG, "disabled", False)
    path = tmp_path / "absent" / "threader-status.json"
    stop = threading.Event()

    def fail(target: Path, **_kwargs: object) -> None:
        stop.set()
        raise OSError("share offline")

    with caplog.at_level(logging.WARNING), patch("red_team_prop_threader.status_heartbeat.write_status", side_effect=fail):
        run_heartbeat_loop(path, 30, stop)

    assert "share offline" in caplog.text
    assert not path.parent.exists()


def test_loop_interval_zero_does_not_write(tmp_path: Path) -> None:
    """A zero interval returns without creating the status file."""
    path = tmp_path / "threader-status.json"
    run_heartbeat_loop(path, 0)
    assert not path.exists()


def test_start_heartbeat_thread_is_skipped_when_disabled(tmp_path: Path) -> None:
    """An interval of zero starts no thread."""
    with patch("red_team_prop_threader.status_heartbeat.threading.Thread") as thread_cls:
        assert start_heartbeat_thread(tmp_path / "x.json", 0, name="status-heartbeat") is None
    thread_cls.assert_not_called()


def test_start_heartbeat_thread_hands_the_stall_limit_to_the_loop(tmp_path: Path) -> None:
    """The thread runs the loop with the caller's stall limit."""
    with patch("red_team_prop_threader.status_heartbeat.threading.Thread") as thread_cls:
        start_heartbeat_thread(tmp_path / "x.json", 30, name="worker-heartbeat", stall_after_seconds=600)
    with patch("red_team_prop_threader.status_heartbeat.run_heartbeat_loop") as loop:
        thread_cls.call_args.kwargs["target"]()
    assert loop.call_args.kwargs["stall_after_seconds"] == 600


def test_start_heartbeat_thread_starts_a_named_daemon(tmp_path: Path) -> None:
    """A positive interval starts one named daemon thread."""
    with patch("red_team_prop_threader.status_heartbeat.threading.Thread") as thread_cls:
        started = start_heartbeat_thread(tmp_path / "x.json", 30, name="status-heartbeat")
    assert started is thread_cls.return_value
    assert thread_cls.call_args.kwargs["name"] == "status-heartbeat"
    assert thread_cls.call_args.kwargs["daemon"] is True
    thread_cls.return_value.start.assert_called_once_with()


def test_worker_heartbeat_path_is_next_to_the_web_file(tmp_path: Path) -> None:
    """The worker file lives in the same share folder with its own name."""
    assert worker_heartbeat_path(str(tmp_path)) == tmp_path / "threader-worker-status.json"


def test_write_status_records_the_last_poll(tmp_path: Path) -> None:
    """last_poll_at is written as utc iso text only when given."""
    path = tmp_path / "threader-worker-status.json"
    now = datetime(2026, 12, 2, 17, 0, tzinfo=timezone.utc)
    polled = datetime(2026, 12, 2, 16, 59, 30, tzinfo=timezone.utc)

    write_status(path, now=now, host="EAV1089717", version_text="1.3.0", pid=7, last_poll_at=polled)

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["last_poll_at"] == "2026-12-02T16:59:30+00:00"
    assert list(tmp_path.glob(".threader-worker-status.*.tmp")) == []


def test_write_status_omits_last_poll_when_not_given(tmp_path: Path) -> None:
    """The web file has no last_poll_at key."""
    path = tmp_path / "threader-status.json"
    write_status(path, now=datetime(2026, 12, 2, 17, 0, tzinfo=timezone.utc), host="h", version_text="1", pid=1)
    assert "last_poll_at" not in json.loads(path.read_text(encoding="utf-8"))


def test_write_status_rejects_a_naive_last_poll(tmp_path: Path) -> None:
    """A naive last_poll_at is rejected before any file is written."""
    with pytest.raises(ValueError, match="timezone-aware"):
        write_status(tmp_path / "x.json", last_poll_at=datetime(2026, 12, 2, 17, 0))
    assert not (tmp_path / "x.json").exists()
    assert list(tmp_path.glob(".x.*.tmp")) == []


def test_loop_passes_the_last_poll_into_each_write(tmp_path: Path) -> None:
    """run_heartbeat_loop asks the callback for last_poll_at on every write."""
    path = tmp_path / "threader-worker-status.json"
    polled = datetime(2026, 12, 2, 16, 59, 30, tzinfo=timezone.utc)
    stop = threading.Event()
    with patch.object(stop, "wait", side_effect=lambda _seconds: stop.set() or True):
        run_heartbeat_loop(path, 5, stop, last_poll=lambda: polled, stall_after_seconds=600)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["last_poll_at"] == "2026-12-02T16:59:30+00:00"
    assert payload["stall_after_seconds"] == 600


def test_loop_states_a_stale_limit_of_three_intervals(tmp_path: Path) -> None:
    """Readers treat the writer as gone after three missed rewrites."""
    path = tmp_path / "threader-status.json"
    stop = threading.Event()
    with patch.object(stop, "wait", side_effect=lambda _seconds: stop.set() or True):
        run_heartbeat_loop(path, 30, stop)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["stale_after_seconds"] == 90
    assert "stall_after_seconds" not in payload
