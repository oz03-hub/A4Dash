#!/usr/bin/env python3
"""Test the new transport on the car: ECU identification, Mode 22 timing,
multiple DIDs per request, and packed Mode 01 timing. Read-only.

    uv run tools/did_test.py          # ignition on or engine idling
"""

from __future__ import annotations

import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from a4dash.elm import PortBusy  # noqa: E402
from a4dash.transport import Elm327, NegativeResponse, NoResponse  # noqa: E402

PID_LEN = {0x04: 1, 0x05: 1, 0x0C: 2, 0x0D: 1, 0x0F: 1, 0x11: 1}


class Tee:
    def __init__(self) -> None:
        (ROOT / "logs").mkdir(exist_ok=True)
        self.path = ROOT / "logs" / f"didtest_{datetime.now():%Y%m%d_%H%M%S}.txt"
        self.f = self.path.open("w")

    def __call__(self, msg: str = "") -> None:
        print(msg, flush=True)
        self.f.write(msg + "\n")
        self.f.flush()


def text(b: bytes) -> str:
    s = b.decode("ascii", errors="replace").replace("\x00", " ")
    return "".join(c for c in s if c.isprintable()).strip()


def timed(log: Tee, label: str, fn, n: int = 20) -> None:
    times, fails, last_err = [], 0, ""
    for _ in range(n):
        t0 = time.perf_counter()
        try:
            fn()
            times.append((time.perf_counter() - t0) * 1000)
        except (NoResponse, NegativeResponse) as e:
            fails += 1
            last_err = str(e)
    if times:
        log(f"  {label:<40} median {statistics.median(times):6.1f} ms  max {max(times):6.1f}  fails {fails}/{n}")
    else:
        log(f"  {label:<40} ALL FAILED: {last_err}")
    if fails and times:
        log(f"     last error: {last_err}")


def main() -> int:
    log = Tee()
    try:
        elm = Elm327(trace=True)
    except (PortBusy, PermissionError, NoResponse) as e:
        print(e)
        return 2
    log(f"A4Dash transport test  {datetime.now():%Y-%m-%d %H:%M:%S}")
    log(f"adapter: {elm.version!r}   raw trace: {elm.trace_path}")

    log("\n[1] ECU identification")
    for req, desc in (("0904", "calibration ID"), ("090A", "ECU name"),
                      ("22F187", "spare part number"), ("22F189", "software version"),
                      ("22F191", "hardware number"), ("22F19E", "ODX data file"),
                      ("22F1A2", "ODX file version")):
        try:
            r = elm.request(req, timeout=5.0)
            log(f"  {req:<7} {desc:<18} {text(r[3:])!r}")
        except (NoResponse, NegativeResponse) as e:
            log(f"  {req:<7} {desc:<18} {e}")

    log("\n[2] Multiple DIDs in one request")
    for req in ("22F187F189", "22F187F189F191"):
        try:
            r = elm.request(req, timeout=5.0)
            log(f"  {req:<16} positive: {r.hex(' ')}")
            log(f"  {'':<16} as text: {text(r)!r}")
            log(f"  {'':<16} -> F189 present: {bytes.fromhex('F189') in r[3:]}")
        except (NoResponse, NegativeResponse) as e:
            log(f"  {req:<16} {e}")

    log("\n[3] Timing (20 requests each)")
    timed(log, "22 F189 (1 DID, single frame)", lambda: elm.read_did(0xF189))
    timed(log, "22 F187 (1 DID, multi-frame)", lambda: elm.read_did(0xF187))
    timed(log, "01 0C (RPM)", lambda: elm.query_pids([0x0C], PID_LEN))
    timed(log, "01 0D0F11 (3 x 1 byte, single frame)", lambda: elm.query_pids([0x0D, 0x0F, 0x11], PID_LEN))
    timed(log, "01 0C0D0F110504 (6 PIDs, multi-frame)",
          lambda: elm.query_pids([0x0C, 0x0D, 0x0F, 0x11, 0x05, 0x04], PID_LEN))

    log("\n[4] Decoded sample")
    try:
        v = elm.query_pids([0x0C, 0x0D, 0x0F, 0x11, 0x05, 0x04], PID_LEN)
        log(f"  RPM {((v[0x0C][0] << 8) | v[0x0C][1]) / 4:.0f}   speed {v[0x0D][0]} km/h   "
            f"IAT {v[0x0F][0] - 40} C   throttle {v[0x11][0] * 100 / 255:.1f} %   "
            f"coolant {v[0x05][0] - 40} C   load {v[0x04][0] * 100 / 255:.1f} %")
    except (NoResponse, NegativeResponse, KeyError) as e:
        log(f"  failed: {e!r}")

    elm.close()
    log(f"\nSaved: {log.path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
