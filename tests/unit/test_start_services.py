# Copyright 2025-2026 Canonical Ltd
# See LICENSE file for licensing details.

import subprocess
from subprocess import CalledProcessError
from unittest.mock import patch

from ops.model import ActiveStatus, WaitingStatus, BlockedStatus
from ops.testing import Harness
import pytest

from charm import (
    LANDSCAPE_OUTBOX_SERVICE,
    LANDSCAPE_OUTBOX_SNAP,
    LandscapeServerCharm,
    LSCTL,
    OUTBOX_RESTART_GRACE_SECONDS,
    OUTBOX_RESTART_TIMEOUT_SECONDS,
    OUTBOX_STABLE_POLLS,
)


@pytest.fixture
def charm():
    harness = Harness(LandscapeServerCharm)
    harness.begin()
    charm = harness.charm
    charm._stored.install_source = "deb"
    yield charm
    harness.cleanup()


class FakeClock:
    """Monotonic counter so the polling loops terminate without sleeping."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 0.5
        return self.now


def start_services(charm, running_states, check_call_error=None, clock=None):
    """Run _start_services with system interaction mocked out.

    ``running_states`` is consumed one entry per poll; once exhausted the last
    value keeps being returned. ``check_call_error`` is raised only for the
    ``snap restart`` call, so the Landscape Server restart still succeeds.
    """
    states = list(running_states)

    def fake_service_running(_name):
        return states.pop(0) if len(states) > 1 else states[0]

    def fake_check_call(command, *args, **kwargs):
        if check_call_error is not None and command[0] == "snap":
            raise check_call_error
        return None

    with (
        patch("charm.update_default_settings"),
        patch("charm.get_modified_env_vars", return_value={}),
        patch("charm.check_call") as check_call_mock,
        patch(
            "charm.service_running", side_effect=fake_service_running
        ) as running_mock,
        patch("charm.time.sleep"),
        patch("charm.time.monotonic", side_effect=clock or FakeClock()),
    ):
        check_call_mock.side_effect = fake_check_call
        result = charm._start_services()

    return result, check_call_mock, running_mock


def test_start_services_marks_ready_once_outbox_is_running(charm):
    result, _, running_mock = start_services(charm, [True])

    assert result is True
    assert isinstance(charm.unit.status, ActiveStatus)
    assert charm.unit.status.message == "Unit is ready"
    assert charm._stored.outbox_start_attempts == 0
    assert running_mock.call_count == OUTBOX_STABLE_POLLS


def test_start_services_restarts_landscape_services_then_outbox(charm):
    _, check_call_mock, _ = start_services(charm, [True])

    assert check_call_mock.call_args_list[0].args[0] == [LSCTL, "restart"]
    outbox_call = check_call_mock.call_args_list[1]
    assert outbox_call.args[0] == ["snap", "restart", LANDSCAPE_OUTBOX_SNAP]
    assert outbox_call.kwargs["timeout"] == OUTBOX_RESTART_TIMEOUT_SECONDS


def test_start_outbox_waits_for_a_slow_start(charm):
    # Two polls where the service is not up yet, then it comes up.
    result, _, running_mock = start_services(charm, [False, False, True])

    assert result is True
    assert running_mock.call_count == 2 + OUTBOX_STABLE_POLLS
    assert isinstance(charm.unit.status, ActiveStatus)


def test_start_outbox_reports_waiting_when_it_never_comes_up(charm):
    result, _, _ = start_services(
        charm, [False], check_call_error=CalledProcessError(1, "snap")
    )

    assert result is False
    assert charm._stored.outbox_start_attempts == 1
    status = charm.unit.status
    assert isinstance(status, WaitingStatus)
    assert "landscape-outbox" in status.message
    assert "attempt 1" in status.message


def test_start_outbox_retries_use_the_short_grace_window(charm):
    """A failed restart must not hold the hook for the full restart timeout."""
    clock = FakeClock()
    result, _, _ = start_services(
        charm, [False], check_call_error=CalledProcessError(1, "snap"), clock=clock
    )

    assert result is False
    # The clock advances 0.5s per monotonic() call, so bounding the poll by the
    # grace window keeps the number of iterations far below the full timeout.
    assert clock.now < OUTBOX_RESTART_TIMEOUT_SECONDS
    assert clock.now >= OUTBOX_RESTART_GRACE_SECONDS - 1


def test_start_outbox_restart_timeout_still_polls_for_the_service(charm):
    result, _, _ = start_services(
        charm,
        [True],
        check_call_error=subprocess.TimeoutExpired(["snap", "restart"], 120),
    )

    assert result is True
    assert isinstance(charm.unit.status, ActiveStatus)


def test_transient_failure_is_retried_and_recovers(charm):
    result, _, _ = start_services(charm, [False])
    assert result is False
    assert charm._stored.outbox_start_attempts == 1
    assert isinstance(charm.unit.status, WaitingStatus)

    result, _, _ = start_services(charm, [True])
    assert result is True
    assert charm._stored.outbox_start_attempts == 0
    assert isinstance(charm.unit.status, ActiveStatus)


def test_attempts_accumulate_while_it_stays_down_and_blocks_eventually(charm):
    for expected in (1, 2, 3 , 4, 5):
        result, _, _ = start_services(charm, [False])
        assert result is False
        assert charm._stored.outbox_start_attempts == expected


    assert "5 attempts" in charm.unit.status.message
    assert isinstance(charm.unit.status, BlockedStatus)


def test_missing_systemctl_does_not_raise(charm):
    with (
        patch("charm.update_default_settings"),
        patch("charm.get_modified_env_vars", return_value={}),
        patch("charm.check_call"),
        patch("charm.service_running", return_value=False),
        patch("charm.time.sleep"),
        patch("charm.time.monotonic", side_effect=FakeClock()),
        patch("charm.subprocess.run", side_effect=FileNotFoundError("systemctl")),
    ):
        assert charm._start_services() is False

    assert "state unknown" in charm.unit.status.message
