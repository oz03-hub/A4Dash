"""Controller state machine with fake checks: fail -> auto-retry -> live -> car off -> checklist."""

import time

import pytest

import a4dash.controller as c
from a4dash.precheck import FAIL, OK, STEPS, Check, PrecheckResult
from tests.test_live import RECS, FakeElm

pytestmark = pytest.mark.skipif(not RECS, reason="no logs/rec_* recording")


def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_retry_until_ecu_answers_then_car_off(monkeypatch):
    monkeypatch.setattr(c, "RETRY_S", 0.2)
    attempts = []

    def fake_checks(on_update=None):
        attempts.append(1)
        checks = [Check(k, n, OK) for k, n in STEPS]
        if len(attempts) < 3:  # ignition off for the first two tries
            checks[-1].status = FAIL
            return PrecheckResult(checks, port="/dev/fake")
        return PrecheckResult(checks, elm=FakeElm(fail_after=20), port="/dev/fake", cal_id="CAL")

    monkeypatch.setattr(c, "run_checks", fake_checks)
    ctrl = c.Controller()
    ctrl.start()
    try:
        assert wait_for(lambda: ctrl.mode == c.LIVE)
        assert len(attempts) == 3 and ctrl.cal_id == "CAL"
        # FakeElm starts failing after 20 requests -> 10 errors in a row -> back to checklist
        assert wait_for(lambda: ctrl.mode in (c.PRECHECK, c.CHECKING) and ctrl.banner)
        assert "errors in a row" in ctrl.banner
    finally:
        ctrl.shutdown()


def test_disconnect_turns_auto_retry_off(monkeypatch):
    monkeypatch.setattr(c, "RETRY_S", 0.1)
    monkeypatch.setattr(c, "run_checks", lambda on_update=None: PrecheckResult(
        [Check(k, n, OK) for k, n in STEPS], elm=FakeElm(), port="/dev/fake"))
    ctrl = c.Controller()
    ctrl.start()
    try:
        assert wait_for(lambda: ctrl.mode == c.LIVE)
        ctrl.disconnect()
        assert wait_for(lambda: ctrl.mode == c.PRECHECK)
        time.sleep(0.5)
        assert ctrl.mode == c.PRECHECK and not ctrl.auto_retry
        ctrl.open_replay(RECS[0])
        assert wait_for(lambda: ctrl.mode == c.REPLAY)
    finally:
        ctrl.shutdown()
