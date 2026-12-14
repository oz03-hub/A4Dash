"""LiveSource against a fake adapter that answers with replies taken from a recording."""

import json
import time

import pytest
import serial

from a4dash.recording import list_recordings
from a4dash.signals import FAST, SLOW, request_bytes
from a4dash.sources import LiveSource, ReplaySource, State
from a4dash.transport import NoResponse

RECS = list_recordings()
pytestmark = pytest.mark.skipif(not RECS, reason="no logs/rec_* recording")


class FakeElm:
    version, port = "ELM327 v2.1 (fake)", "/dev/fake"

    def __init__(self, fail_after: int | None = None, fail_with=NoResponse, alive=True):
        groups = {g: request_bytes(s, it) for g, s, it in FAST + SLOW}
        self.replies = {}
        for line in (RECS[0] / "samples.jsonl").open():
            r = json.loads(line)
            if "raw" in r:
                self.replies.setdefault(groups[r["group"]], bytes.fromhex(r["raw"]))
        self.n, self.fail_after, self.fail_with, self._alive = 0, fail_after, fail_with, alive
        self.closed = False

    def request(self, req, timeout=2.0):
        req = bytes.fromhex(req) if isinstance(req, str) else req
        time.sleep(0.002)
        self.n += 1
        if self.fail_after is not None and self.n > self.fail_after:
            raise self.fail_with("fake failure")
        if req in self.replies:
            return self.replies[req]
        if req[0] == 0x22:  # ident DIDs
            return bytes([0x62, req[1], req[2]]) + b"TEST"
        return bytes([req[0] + 0x40, req[1]]) + b"TEST"

    def alive(self, timeout=1.0):
        return self._alive

    def close(self):
        self.closed = True


def run_until_dead(src, timeout=5.0):
    src.start()
    src.join(timeout)
    assert not src.is_alive()


def test_record_then_replay(tmp_path):
    st = State()
    elm = FakeElm()
    src = LiveSource(elm, st, rec_root=tmp_path)
    src.want_record = True
    src.start()
    time.sleep(0.5)
    rec_dir = src.recording_dir
    assert rec_dir is not None
    src.want_record = False
    time.sleep(0.1)
    src.stop()
    assert elm.closed
    meta = json.loads((rec_dir / "meta.json").read_text())
    assert meta["ecu"]["part_number"] == "TEST"
    events = [json.loads(l)["event"] for l in (rec_dir / "events.jsonl").open()]
    assert events == ["stream_start", "stream_stop"]
    assert "rpm_obd" in st.snapshot() and "boost_psi" in st.snapshot()
    # the dashboard's own recording plays back
    st2 = State()
    rp = ReplaySource(rec_dir, st2, speed=20)
    rp.start()
    time.sleep(0.5)
    rp.stop()
    assert "rpm_obd" in st2.snapshot()


def test_car_off_stops_after_consecutive_errors():
    elm = FakeElm(fail_after=3)
    src = LiveSource(elm, State())
    run_until_dead(src)
    assert "errors in a row" in src.reason and elm.closed


def test_lockup_detected():
    elm = FakeElm(fail_after=3, alive=False)
    src = LiveSource(elm, State())
    run_until_dead(src)
    assert "locked up" in src.reason and elm.closed


def test_unplug_detected():
    elm = FakeElm(fail_after=3, fail_with=serial.SerialException)
    src = LiveSource(elm, State())
    run_until_dead(src)
    assert "disconnected" in src.reason
