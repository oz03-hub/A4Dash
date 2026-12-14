import json
import time
from pathlib import Path

import pytest

from a4dash.elm import check_read_only
from a4dash.recording import list_recordings
from a4dash.signals import FAST, SLOW, decode, poll_cycle, request_bytes
from a4dash.sources import ReplaySource, State
from a4dash.tiles import SECTIONS
from a4dash.units import boost_psi, c_to_f, derive, kmh_to_mph, kpa_to_psi

RECS = list_recordings()


@pytest.mark.skipif(not RECS, reason="no logs/rec_* recording")
@pytest.mark.parametrize("rec_dir", RECS, ids=lambda p: p.name)
def test_decode_matches_recording(rec_dir: Path):
    """Re-decoding every stored raw reply gives exactly the stored values."""
    groups = {g: (svc, items) for g, svc, items in FAST + SLOW}
    n = 0
    for line in (rec_dir / "samples.jsonl").open():
        r = json.loads(line)
        if "raw" not in r or r["group"] not in groups:
            continue
        svc, items = groups[r["group"]]
        assert decode(svc, items, bytes.fromhex(r["raw"])) == r["v"]
        n += 1
    assert n > 0


def test_plan_requests_fit_adapter_and_are_read_only():
    for _, svc, items in FAST + SLOW:
        req = request_bytes(svc, items)
        assert len(req) <= 7, req.hex()
        check_read_only(req.hex())


def test_poll_cycle_order():
    it = poll_cycle()
    first = [next(it) for _ in range(len(FAST) + 1)]
    assert first == FAST + [SLOW[0]]
    second = [next(it) for _ in range(len(FAST) + 1)]
    assert second == FAST + [SLOW[1]]


def test_units():
    assert c_to_f(100) == pytest.approx(212)
    assert kmh_to_mph(100) == pytest.approx(62.137, abs=1e-3)
    assert kpa_to_psi(6.894757) == pytest.approx(1)
    assert boost_psi(101.0 + 6.894757 * 15, 101.0) == pytest.approx(15)
    assert boost_psi(101.3, None) == pytest.approx(0)


def test_derive_boost_uses_latest_baro():
    assert derive({"boost_act": 101.0 + 6.894757}, {"baro": 101.0})["boost_psi"] == pytest.approx(1, abs=0.01)
    assert derive({"rpm_obd": 800}, {}) == {}


def test_every_tile_key_is_produced():
    """Each tile shows a key the plan decodes (or a derived one)."""
    from a4dash.signals import CANDIDATES, DID_BY_ID, PIDS
    produced = {v[0] for v in PIDS.values()} | {d.key for d in DID_BY_ID.values()} | set(CANDIDATES.values())
    produced.add("boost_psi")
    for _, tiles in SECTIONS:
        for t in tiles:
            assert t.key in produced, t.key


def test_tile_display_and_warn():
    tiles = {t.key: t for _, ts in SECTIONS for t in ts}
    assert tiles["coolant"].display(90) == ("194", False)
    assert tiles["coolant"].display(120)[1] is True
    assert tiles["cand_10E2"].display("00") == ("0", False)
    assert tiles["cand_10E2"].display("04") == ("4", True)


@pytest.mark.skipif(not RECS, reason="no logs/rec_* recording")
def test_replay_feeds_state():
    st = State()
    src = ReplaySource(RECS[0], st, speed=50.0)
    src.start()
    time.sleep(1.0)
    src.stop()
    snap = st.snapshot()
    assert "rpm_obd" in snap and "boost_psi" in snap
    assert st.series("rpm_obd", -1)


def test_every_tile_has_help_and_source():
    for _, tiles in SECTIONS:
        for t in tiles:
            assert len(t.help) > 10, t.key
            assert t.source, t.key
