"""rewrite a status file on the reviewprep share so other machines can see the bot."""

from __future__ import annotations

import os
import json
import socket
from typing import TYPE_CHECKING
import logging
from pathlib import Path
from datetime import datetime, timezone
import threading
from contextlib import suppress
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version


if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ("StatusHeartbeat", "app_version", "heartbeat_path", "run_heartbeat_loop", "start_heartbeat_thread", "worker_heartbeat_path", "write_status")

_LOG = logging.getLogger(__name__)
_PACKAGE_NAME = "red-team-prop-threader"
_STATUS_FILENAME = "threader-status.json"
_WORKER_STATUS_FILENAME = "threader-worker-status.json"
_MISSED_WRITES_BEFORE_STALE = 3


def heartbeat_path(share_root: str) -> Path:
    """Return the status file path for a reviewprep share root.

    Args:
        share_root: directory that already holds sg card link files.

    Returns:
        Path: ``threader-status.json`` inside that directory.
    """
    return Path(share_root) / _STATUS_FILENAME


def worker_heartbeat_path(share_root: str) -> Path:
    """Return the worker status file path for a reviewprep share root.

    Args:
        share_root: directory that already holds sg card link files.

    Returns:
        Path: ``threader-worker-status.json`` inside that directory.
    """
    return Path(share_root) / _WORKER_STATUS_FILENAME


def _read_version_file(path: Path) -> str | None:
    """Return the stripped contents of a version file, if it exists.

    Args:
        path: candidate VERSION file.

    Returns:
        str | None: the version text, or None when the file is missing or blank.
    """
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8").strip()
    return text or None


def app_version() -> str:
    """Return the version the status file should report.

    A checkout's VERSION file wins over installed package metadata, which can
    stay at 0.0.0 until the project is reinstalled.

    Returns:
        str: the checkout or distribution version, or ``unknown`` when neither is available.
    """
    checkout = _read_version_file(Path(__file__).resolve().parents[2] / "VERSION")
    if checkout is not None:
        return checkout
    try:
        return version(_PACKAGE_NAME)
    except PackageNotFoundError:
        return "unknown"


@dataclass(frozen=True, slots=True)
class StatusHeartbeat:
    """one rewrite of the share status file."""

    status: str
    reason: str
    host: str
    version: str
    pid: int
    checked_at: str
    stale_after_seconds: int | None = None
    last_poll_at: str | None = None
    stall_after_seconds: int | None = None

    def as_dict(self) -> dict[str, object]:
        """Return the json object written to the share.

        Returns:
            dict[str, object]: status fields in a stable order. optional fields are omitted when None.
        """
        record: dict[str, object] = {
            "status": self.status,
            "reason": self.reason,
            "host": self.host,
            "version": self.version,
            "pid": self.pid,
            "checked_at": self.checked_at,
        }
        optional = {"stale_after_seconds": self.stale_after_seconds, "last_poll_at": self.last_poll_at, "stall_after_seconds": self.stall_after_seconds}
        record.update({key: value for key, value in optional.items() if value is not None})
        return record


def write_status(
    path: Path,
    *,
    now: datetime | None = None,
    host: str | None = None,
    version_text: str | None = None,
    pid: int | None = None,
    last_poll_at: datetime | None = None,
    stale_after_seconds: int | None = None,
    stall_after_seconds: int | None = None,
) -> StatusHeartbeat:
    """Atomically replace the status file.

    The parent directory must already exist. This does not create the share.

    Args:
        path: destination json file.
        now: timezone-aware timestamp. defaults to the current utc time.
        host: machine name. defaults to this computer's hostname.
        version_text: reported version. defaults to the installed package version.
        pid: process id. defaults to this process.
        last_poll_at: timezone-aware instant of the last finished poll. omitted from the file when None.
        stale_after_seconds: file age after which readers treat this writer as gone. omitted when None.
        stall_after_seconds: gap between ``checked_at`` and ``last_poll_at`` after which readers treat the worker as stuck. omitted when None.

    Returns:
        StatusHeartbeat: the record that was written.

    Raises:
        ValueError: if ``now`` or ``last_poll_at`` is naive.
        OSError: if the parent directory is missing or the replace fails.
    """
    moment = now if now is not None else datetime.now(timezone.utc)
    if moment.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    poll_text = None
    if last_poll_at is not None:
        if last_poll_at.tzinfo is None:
            raise ValueError("last_poll_at must be timezone-aware")
        poll_text = last_poll_at.astimezone(timezone.utc).isoformat(timespec="seconds")
    record = StatusHeartbeat(
        status="ok",
        reason="",
        host=host if host is not None else socket.gethostname(),
        version=version_text if version_text is not None else app_version(),
        pid=os.getpid() if pid is None else pid,
        checked_at=moment.astimezone(timezone.utc).isoformat(timespec="seconds"),
        stale_after_seconds=stale_after_seconds,
        last_poll_at=poll_text,
        stall_after_seconds=stall_after_seconds,
    )
    if not path.parent.is_dir():
        raise FileNotFoundError(f"status directory does not exist: {path.parent}")

    # replace the previous file so a reader never sees a partial write
    temporary = path.with_name(f".{path.stem}.{os.getpid()}.tmp")
    body = json.dumps(record.as_dict(), indent=2) + "\n"
    try:
        temporary.write_text(body, encoding="utf-8")
        try:
            temporary.replace(path)
        except OSError:
            # some studio shares refuse rename; a direct write still gives readers a whole file
            path.write_text(body, encoding="utf-8")
    finally:
        with suppress(OSError):
            temporary.unlink(missing_ok=True)
    return record


def run_heartbeat_loop(
    path: Path,
    interval_seconds: int,
    stop: threading.Event | None = None,
    last_poll: Callable[[], datetime | None] | None = None,
    stall_after_seconds: int | None = None,
) -> None:
    """Rewrite the status file until stopped.

    The first rewrite happens immediately. A failed write is logged and retried
    on the next interval. The share directory is not created. Each file states a
    stale limit of three intervals.

    Args:
        path: destination json file.
        interval_seconds: seconds between rewrites. ``0`` returns without writing.
        stop: event that ends the loop. defaults to an event that is never set.
        last_poll: callback returning the last finished poll instant for each write. omitted when None.
        stall_after_seconds: stuck limit written with each rewrite. omitted when None.

    Raises:
        ValueError: if ``interval_seconds`` is negative.
    """
    if interval_seconds < 0:
        raise ValueError("interval_seconds must be >= 0")
    if interval_seconds == 0:
        return
    gate = stop if stop is not None else threading.Event()
    while not gate.is_set():
        try:
            write_status(
                path,
                last_poll_at=last_poll() if last_poll is not None else None,
                stale_after_seconds=interval_seconds * _MISSED_WRITES_BEFORE_STALE,
                stall_after_seconds=stall_after_seconds,
            )
        except OSError as exc:
            _LOG.warning("status heartbeat write failed: %s", exc)
        if gate.wait(interval_seconds):
            return


def start_heartbeat_thread(
    path: Path, interval_seconds: int, *, name: str, last_poll: Callable[[], datetime | None] | None = None, stall_after_seconds: int | None = None
) -> threading.Thread | None:
    """Start the daemon thread that rewrites a status file.

    Args:
        path: destination json file.
        interval_seconds: seconds between rewrites. zero or less starts nothing.
        name: thread name, which also labels the log lines.
        last_poll: callback returning the last finished poll instant for each write. omitted when None.
        stall_after_seconds: stuck limit written with each rewrite. omitted when None.

    Returns:
        threading.Thread | None: the started thread, or None when disabled.
    """
    if interval_seconds <= 0:
        _LOG.info("%s disabled", name)
        return None

    def loop() -> None:
        run_heartbeat_loop(path, interval_seconds, last_poll=last_poll, stall_after_seconds=stall_after_seconds)

    thread = threading.Thread(target=loop, name=name, daemon=True)
    thread.start()
    _LOG.info("%s writing %s every %s seconds", name, path, interval_seconds)
    return thread
