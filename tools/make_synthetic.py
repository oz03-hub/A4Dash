#!/usr/bin/env python3
"""Write a SYNTHETIC recording (logs/rec_<time>_synthetic/) for dashboard/UI development.

Simulates a drive (idle, pull-away, cruise, a WOT pull with a shift and a knock event,
lift-off, highway cruise, a part-throttle pull, back to idle). Values are encoded into
the reply bytes the ECU would send, then decoded with a4dash.signals.decode, so the
file is exactly what record.py would write, request timing included (real per-group
latencies from the idle recording). The values are made up: never use them for tuning.

    uv run tools/make_synthetic.py               # 180 s
    uv run tools/make_synthetic.py --seconds 300 --seed 2
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from a4dash.signals import (  # noqa: E402
    CAND_LEN, CANDIDATES, decode, plan_meta, poll_cycle, signals_meta,
)

# median request time per group from logs/rec_20261213_162307 (ms)
LATENCY_MS = {"f01": 129, "fboost": 171, "fknock": 140, "fmix": 129, "s01a": 119,
              "sfuel": 140, "smix": 129, "s01b": 119, "storque": 150, "sadapt": 150}

# keyframes (t s, value); linear in between
SPEED_KMH = [(0, 0), (20, 0), (45, 56), (61, 56), (75, 100), (76, 100), (90, 135), (110, 105),
             (140, 105), (158, 118), (176, 0), (180, 0)]
RPM = [(0, 700), (20, 700), (22, 1400), (30, 2600), (31, 1700), (40, 2500), (41, 1800), (45, 1900),
       (61, 1650), (62, 2100), (74.5, 6300), (75.5, 4300), (89, 6100), (90, 6000), (92, 2600),
       (110, 2100), (140, 2100), (141, 2500), (152, 4300), (153, 3100), (158, 3300), (170, 1500),
       (175, 800), (180, 700)]
THROTTLE = [(0, 11), (20, 11), (21, 26), (44, 26), (45, 16), (61, 16), (62, 86), (74.5, 86), (75, 20),
            (75.6, 86), (89.5, 86), (90.5, 11), (110, 11), (111, 22), (140, 22), (141, 52), (157.5, 52),
            (158.5, 11), (180, 11)]
BOOST_PSI = [(0, 0.1), (20, 0.1), (25, 2), (44, 3), (45, 0.5), (61, 0.5), (62, 2), (65, 12), (67, 18.5),
             (70, 17), (74.5, 14.5), (75.2, 3), (76.5, 15.5), (80, 17), (89.5, 14), (90.5, 6), (92, 0.3),
             (110, 0.3), (112, 1.5), (140, 1.8), (142, 4), (146, 9.5), (157.5, 9), (158.5, 1), (165, 0.2),
             (180, 0.1)]
# knock "retard" raw bytes per candidate DID (unknown scaling, so just small integers)
KNOCK = {0x10E4: [(0, 0), (67.5, 0), (68.2, 4), (69, 3), (71, 0), (180, 0)],     # cyl 3
         0x10E2: [(0, 0), (81.5, 0), (82, 2), (83.5, 0), (180, 0)]}              # cyl 1
BARO = 101.0
CAND_RAW = {0x13F4: "8a04", 0x11FF: "03", 0x1200: "fb", 0x1201: "f1", 0x11D4: "0f1e"}  # idle values


def interp(frames: list[tuple[float, float]], t: float) -> float:
    for (t0, v0), (t1, v1) in zip(frames, frames[1:]):
        if t0 <= t <= t1:
            return v0 if t1 == t0 else v0 + (v1 - v0) * (t - t0) / (t1 - t0)
    return frames[-1][1]


def physical(t: float, rnd: random.Random) -> dict:
    """All signals (metric, as decoded) at time t."""
    n = lambda s: rnd.gauss(0, s)  # noqa: E731
    rpm = interp(RPM, t) + n(8 if interp(RPM, t) < 900 else 25)
    thr = max(0.0, interp(THROTTLE, t) + n(0.3))
    boost = interp(BOOST_PSI, t) + n(0.15)
    boost_kpa = boost * 6.894757
    speed = max(0.0, interp(SPEED_KMH, t) + n(0.4))
    knock = {d: max(0, round(interp(f, t))) for d, f in KNOCK.items()}
    retard = max(knock.values()) * 0.75
    load = min(100.0, 10 + max(boost, 0) * 4.6 + (thr - 11) * 0.3 + n(0.5))
    idle = rpm < 900 and speed < 2
    overrun = thr <= 12 and not idle
    if idle:
        timing = 6 + n(2.5)
    elif overrun:
        timing = 18 + n(1)
    else:
        timing = 32 - 1.35 * max(boost, 0) - retard + n(0.7)
    wot = boost > 10
    lam = 0.82 if wot else 1.0
    return {
        "rpm": max(0.0, rpm), "speed": speed, "throttle": thr, "load": max(0.0, load), "timing": timing,
        "maf": max(1.5, rpm / 700 * 2 * max(load, 10) / 10 + n(0.3)),
        "boost_act": BARO + boost_kpa, "boost_cmd": max(0, round(interp(BOOST_PSI, t) * 69)),
        "map_cmd": min(BARO + boost_kpa, 30 + load * 1.1), "p_before_throttle": BARO + boost_kpa + 0.1,
        "pedal": 14.9 + (thr - 11) * 0.95, "knock": knock,
        "coolant": 92 + 2 * math.sin(t / 25) + (4 if 70 < t < 120 else 0),
        "iat": 24 + 22 * math.exp(-speed / 40) + max(boost, 0) * 0.5 + n(0.3), "ambient": 14,
        "stft": 0.0 if overrun else n(2.0), "ltft": 4.7, "baro": BARO,
        "lpfp_cmd": 600.0, "lpfp_act": 597 - max(boost, 0) * 4.2 + n(2),
        "rail": 3900 + max(boost, 0) * 650 + max(rpm - 700, 0) * 0.35 + n(60),
        "ethanol": 10.0, "lambda_cmd": lam, "oil": 97 + t / 180 * 9,
        "volts": 14.3 + n(0.05), "fuel_level": 64 - t / 180 * 0.5, "abs_load": max(0.0, load * 0.9),
        "torque": 25 + max(boost, 0) * 18 + (thr - 11) * 0.4 + n(1),
    }


def _b(v: float, n: int = 1, signed: bool = False) -> bytes:
    lo, hi = (-(1 << (8 * n - 1)), (1 << (8 * n - 1)) - 1) if signed else (0, (1 << (8 * n)) - 1)
    return int(min(max(round(v), lo), hi)).to_bytes(n, "big", signed=signed)


def encode_pid(pid: int, p: dict) -> bytes:
    return {
        0x04: lambda: _b(p["load"] * 255 / 100), 0x05: lambda: _b(p["coolant"] + 40),
        0x06: lambda: _b((p["stft"] + 100) * 1.28), 0x07: lambda: _b((p["ltft"] + 100) * 1.28),
        0x0C: lambda: _b(p["rpm"] * 4, 2), 0x0D: lambda: _b(p["speed"]),
        0x0E: lambda: _b((p["timing"] + 64) * 2), 0x0F: lambda: _b(p["iat"] + 40),
        0x10: lambda: _b(p["maf"] * 100, 2), 0x11: lambda: _b(p["throttle"] * 255 / 100),
        0x2F: lambda: _b(p["fuel_level"] * 255 / 100), 0x33: lambda: _b(p["baro"]),
        0x42: lambda: _b(p["volts"] * 1000, 2), 0x43: lambda: _b(p["abs_load"] * 255 / 100, 2),
        0x44: lambda: _b(p["lambda_cmd"] * 32768, 2), 0x46: lambda: _b(p["ambient"] + 40),
    }[pid]()


def encode_did(did: int, p: dict) -> bytes:
    if did in p["knock"]:
        return _b(p["knock"][did])
    if did in CANDIDATES:
        return bytes.fromhex(CAND_RAW.get(did, "00" * CAND_LEN[did]))
    return {
        0x11F0: lambda: _b(p["boost_act"] * 128, 2), 0x1149: lambda: _b(p["boost_cmd"], 2, signed=True),
        0x11DD: lambda: _b(p["map_cmd"] * 640 / 5, 2), 0x11EE: lambda: _b(p["p_before_throttle"] * 640 / 5, 2),
        0x11C8: lambda: _b(p["lpfp_act"] * 10, 2), 0x11CE: lambda: _b(p["lpfp_cmd"] * 10, 2),
        0xF423: lambda: _b(p["rail"] / 10, 2), 0xF452: lambda: _b(p["ethanol"] * 255 / 100),
        0xF444: lambda: _b(p["lambda_cmd"] * 32768, 2), 0x11BD: lambda: _b((p["oil"] + 273.1) * 10, 2),
        0x1010: lambda: _b(p["torque"] * 10, 2, signed=True), 0xF449: lambda: _b(p["pedal"] * 255 / 100),
    }[did]()


def response(svc: int, items: list[int], p: dict) -> bytes:
    out = bytearray([svc + 0x40])
    for x in items:
        if svc == 0x01:
            out += bytes([x]) + encode_pid(x, p)
        else:
            out += bytes([x >> 8, x & 0xFF]) + encode_did(x, p)
    return bytes(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=180.0)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    rnd = random.Random(args.seed)
    scale = args.seconds / 180.0  # stretch the drive profile to the requested length

    out = ROOT / "logs" / f"rec_{datetime.now():%Y%m%d_%H%M%S}_synthetic"
    out.mkdir(parents=True)
    wall0 = time.time()
    meta = {
        "created": datetime.now().isoformat(timespec="seconds"),
        "synthetic": True,
        "note": "SYNTHETIC drive generated by tools/make_synthetic.py for UI development. Not real car data.",
        "vehicle": "2016 Audi A4 B8.5 2.0 TFSI flex fuel (US), quattro",
        "adapter": {"version": "synthetic", "port": "none"},
        "ecu": {"family": "Bosch MED17.1 (EA888 Gen2)"},
        "signals": signals_meta(),
        **plan_meta(),
        "units": "metric (kPa absolute, C, km/h); boost gauge = boost_act - baro",
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2))

    t, n = 0.0, 0
    with (out / "samples.jsonl").open("w") as fh:
        for gid, svc, items in poll_cycle():
            if t > args.seconds:
                break
            p = physical(t / scale, rnd)
            raw = response(svc, items, p)
            ms = round(LATENCY_MS[gid] + rnd.gauss(0, 2), 1)
            fh.write(json.dumps({"t": round(t, 3), "wall": round(wall0 + t, 3), "group": gid, "ms": ms,
                                 "raw": raw.hex(), "v": decode(svc, items, raw)}) + "\n")
            t += ms / 1000 + 0.001
            n += 1
    with (out / "events.jsonl").open("w") as fh:
        fh.write(json.dumps({"t": 0.0, "wall": round(wall0, 3), "event": "stream_start", "synthetic": True}) + "\n")
        fh.write(json.dumps({"t": round(t, 3), "wall": round(wall0 + t, 3), "event": "stream_stop",
                             "ok": n, "err": 0}) + "\n")
    print(f"Wrote {n} synthetic samples ({t:.0f} s) to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
