"""tests for the leased batch worker entry point."""

from __future__ import annotations

from typing import TYPE_CHECKING
from datetime import datetime, timezone, timedelta
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from red_team_prop_threader.jobs import ExecutionResult
from red_team_prop_threader.config import Settings
from red_team_prop_threader.worker import UtcClock, main, run_forever
from red_team_prop_threader.repositories import BatchStatus


if TYPE_CHECKING:
    from collections.abc import Iterator


def _settings() -> Settings:
    return Settings(
        status_heartbeat_seconds=30,
        slack_bot_token="xoxb-test",
        slack_signing_secret="secret",
        slack_app_token="xapp-test",
        shotgrid_script_name="script",
        shotgrid_script_key="key",
        shotgrid_url="https://respawn.shotgunstudio.com",
        slack_public_base_url="https://prop-threader-dev.example.invalid",
        shotgrid_test_page_id=23280,
        database_url="sqlite:///:memory:",
        test_postgres_url=None,
        canvas_timezone="America/Los_Angeles",
        web_host="127.0.0.1",
        web_port=3000,
        worker_poll_seconds=0,
        tunnel_command=None,
        tunnel_health_url=None,
        primary_asset_index_channel_id="C04H4QZEYUE",
        primary_asset_index_canvas_id="F0BKLFG5S0M",
    )


def test_utc_clock_returns_aware_datetime() -> None:
    """UtcClock returns timezone-aware UTC values."""
    now = UtcClock().now()
    assert now.tzinfo is not None


def test_run_forever_once_with_work() -> None:
    """once=True executes one claim cycle and returns after work."""
    settings = _settings()
    executor = MagicMock()
    executor.run_once.return_value = ExecutionResult(batch_id="b1", status=BatchStatus.SUCCEEDED, failed_operation=None)

    with (
        patch("red_team_prop_threader.worker.build_engine") as build_engine,
        patch("red_team_prop_threader.worker.session_scope") as session_scope,
        patch("red_team_prop_threader.worker.SlackGateway.from_settings"),
        patch("red_team_prop_threader.worker.BatchExecutor", return_value=executor),
        patch("red_team_prop_threader.worker.Repositories.from_session"),
        patch("red_team_prop_threader.worker.ChannelLeaseRepository"),
        patch("red_team_prop_threader.worker.drain_thread_message_inbox"),
    ):
        session_scope.return_value.__enter__.return_value = MagicMock()
        session_scope.return_value.__exit__.return_value = None
        build_engine.return_value = MagicMock()
        run_forever(settings=settings, once=True)

    executor.run_once.assert_called_once()


def test_run_forever_once_without_work_does_not_sleep_when_once() -> None:
    """once=True returns immediately even when no batch was claimed."""
    settings = _settings()
    executor = MagicMock()
    executor.run_once.return_value = None

    with (
        patch("red_team_prop_threader.worker.build_engine", return_value=MagicMock()),
        patch("red_team_prop_threader.worker.session_scope") as session_scope,
        patch("red_team_prop_threader.worker.SlackGateway.from_settings"),
        patch("red_team_prop_threader.worker.BatchExecutor", return_value=executor),
        patch("red_team_prop_threader.worker.Repositories.from_session"),
        patch("red_team_prop_threader.worker.ChannelLeaseRepository"),
        patch("red_team_prop_threader.worker.time.sleep") as sleep,
        patch("red_team_prop_threader.worker.drain_thread_message_inbox"),
    ):
        session_scope.return_value.__enter__.return_value = MagicMock()
        session_scope.return_value.__exit__.return_value = None
        run_forever(settings=settings, once=True)

    sleep.assert_not_called()


def test_main_invokes_run_forever() -> None:
    """Main delegates to run_forever."""
    with patch("red_team_prop_threader.worker.run_forever") as run:
        main()
    run.assert_called_once_with()


def test_run_forever_passes_mint_handler() -> None:
    """The worker hands mint_group jobs to the mint handler."""
    settings = _settings()
    executor = MagicMock()
    executor.run_once.return_value = None
    handler = MagicMock()
    with (
        patch("red_team_prop_threader.worker.build_engine", return_value=MagicMock()),
        patch("red_team_prop_threader.worker.session_scope") as session_scope,
        patch("red_team_prop_threader.worker.SlackGateway.from_settings"),
        patch("red_team_prop_threader.worker.BatchExecutor", return_value=executor),
        patch("red_team_prop_threader.worker.Repositories.from_session"),
        patch("red_team_prop_threader.worker.ChannelLeaseRepository"),
        patch("red_team_prop_threader.worker.make_mint_group_handler", return_value=handler) as make_handler,
        patch("red_team_prop_threader.worker.drain_thread_message_inbox") as drain,
    ):
        session_scope.return_value.__enter__.return_value = MagicMock()
        session_scope.return_value.__exit__.return_value = None
        run_forever(settings=settings, once=True)

    assert make_handler.call_args.kwargs["team_id"] == "T0297NTAU"
    assert drain.call_args.kwargs["mint_handler"] is handler


class _StopLoop(Exception):
    """raised by the patched sleep to end the worker loop."""


@contextmanager
def _worker_patches(executor: MagicMock, *, sleep_effect: object = None) -> Iterator[MagicMock]:
    """Patch every collaborator of run_forever and yield the heartbeat starter mock."""
    with (
        patch("red_team_prop_threader.worker.build_engine", return_value=MagicMock()),
        patch("red_team_prop_threader.worker.session_scope") as session_scope,
        patch("red_team_prop_threader.worker.SlackGateway.from_settings"),
        patch("red_team_prop_threader.worker.BatchExecutor", return_value=executor),
        patch("red_team_prop_threader.worker.Repositories.from_session"),
        patch("red_team_prop_threader.worker.ChannelLeaseRepository"),
        patch("red_team_prop_threader.worker.drain_thread_message_inbox"),
        patch("red_team_prop_threader.worker.time.sleep", side_effect=sleep_effect),
        patch("red_team_prop_threader.worker.start_heartbeat_thread") as starter,
    ):
        session_scope.return_value.__enter__.return_value = MagicMock()
        session_scope.return_value.__exit__.return_value = None
        yield starter


def _idle_executor() -> MagicMock:
    executor = MagicMock()
    executor.run_once.return_value = None
    return executor


def test_run_forever_once_does_not_start_the_heartbeat() -> None:
    """A one-shot run writes no heartbeat thread."""
    with _worker_patches(_idle_executor()) as starter:
        run_forever(settings=_settings(), once=True)
    starter.assert_not_called()


def test_run_forever_starts_the_worker_heartbeat_with_its_limits() -> None:
    """The long-running loop starts the worker heartbeat before polling, with the stall limit."""
    # two idle cycles sleep normally; the second sleep ends the loop
    with _worker_patches(_idle_executor(), sleep_effect=[None, _StopLoop]) as starter, pytest.raises(_StopLoop):
        run_forever(settings=_settings())
    starter.assert_called_once()
    args, kwargs = starter.call_args
    assert args[0].name == "threader-worker-status.json"
    assert args[1] == 30
    assert kwargs["name"] == "worker-heartbeat"
    assert kwargs["stall_after_seconds"] == 600


def test_the_heartbeat_reports_the_end_of_the_latest_cycle() -> None:
    """last_poll returns the clock time taken after each finished cycle, starting at setup."""
    start = datetime(2026, 12, 4, 21, 0, tzinfo=timezone.utc)
    ticks = [start + timedelta(seconds=n) for n in range(10)]
    seen: list[datetime | None] = []

    def sleep_then_look(_seconds: float) -> None:
        seen.append(starter.call_args.kwargs["last_poll"]())
        if len(seen) == 2:
            raise _StopLoop

    with (
        patch("red_team_prop_threader.worker.UtcClock") as clock_cls,
        _worker_patches(_idle_executor(), sleep_effect=sleep_then_look) as starter,
        pytest.raises(_StopLoop),
    ):
        clock_cls.return_value.now.side_effect = ticks
        assert starter.call_args is None
        run_forever(settings=_settings())

    # setup takes tick 0; each finished cycle takes the next tick
    assert seen == [ticks[1], ticks[2]]
