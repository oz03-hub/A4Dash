#!/usr/bin/env python3
"""Scan Mode 22 DID ranges on the engine ECU and record which ones it supports.

The ECU answers NRC 31 (request out of range) for DIDs it doesn't have, so a
read of every DID in a range tells us exactly what exists. Read-only (22 only).
~140 ms per unsupported DID on the current adapter: the default ranges take ~4 min.

    uv run tools/did_scan.py                          # default ranges
    uv run tools/did_scan.py --ranges 1000-10FF,F400-F4FF

Output: logs/didscan_<time>.csv  (did, length, raw hex)
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from a4dash.elm import PortBusy  # noqa: E402
from a4dash.transport import Elm327, NegativeResponse, NoResponse  # noqa: E402

DEFAULT_RANGES = "0200-02FF,1000-13FF,F400-F4FF"


def parse_ranges(spec: str) -> list[int]:
    dids: list[int] = []
    for part in spec.split(","):
        lo, _, hi = part.partition("-")
        dids.extend(range(int(lo, 16), int(hi or lo, 16) + 1))
    return dids


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ranges", default=DEFAULT_RANGES, help=f"hex ranges (default {DEFAULT_RANGES})")
    ap.add_argument("--gap", type=float, default=0.0, help="extra pause between requests, ms (transport already waits 20 ms)")
    args = ap.parse_args()
    dids = parse_ranges(args.ranges)

    try:
        elm = Elm327(trace=True)
    except (PortBusy, PermissionError, NoResponse) as e:
        print(e)
        return 2

    (ROOT / "logs").mkdir(exist_ok=True)
    path = ROOT / "logs" / f"didscan_{datetime.now():%Y%m%d_%H%M%S}.csv"
    found, nrcs, timeouts, consecutive_timeouts = 0, {}, 0, 0
    t0 = time.monotonic()
    print(f"Scanning {len(dids)} DIDs ({args.ranges}), about {len(dids) * 0.075 / 60:.1f} min ...")
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["did", "len", "raw"])
        for i, did in enumerate(dids):
            try:
                data = elm.read_did(did, timeout=2.0)
                w.writerow([f"{did:04X}", len(data), data.hex()])
                fh.flush()
                found += 1
                consecutive_timeouts = 0
                print(f"\r{'':<40}\r  {did:04X}  found {len(data)}B  {data.hex()[:24]}", flush=True)
            except NegativeResponse as e:
                nrcs[e.nrc] = nrcs.get(e.nrc, 0) + 1
                consecutive_timeouts = 0
            except NoResponse:
                timeouts += 1
                consecutive_timeouts += 1
                print(f"\r{'':<40}\r  {did:04X}  no reply", flush=True)
                if not elm.alive():
                    print(f"\nAdapter stopped answering at {did:04X} (it locks up now and then).\n"
                          f"Unplug its USB cable for 5 s, plug back in, then resume with:\n"
                          f"  uv run tools/did_scan.py --ranges {did:04X}-{dids[-1]:04X}")
                    break
                if consecutive_timeouts >= 10:
                    print(f"\n10 timeouts in a row at {did:04X}: car asleep? Stopping.")
                    break
            if args.gap:
                time.sleep(args.gap / 1000)
            if i % 32 == 0:
                done = (i + 1) / len(dids)
                print(f"\r  {did:04X}  {done:5.1%}  found {found}", end="", flush=True)
    try:
        elm.close()
    except Exception:
        pass
    print(f"\n\nDone in {time.monotonic() - t0:.0f} s: {found} DIDs found, "
          f"negative responses {', '.join(f'NRC {k:02X} x{v}' for k, v in nrcs.items()) or 'none'}, "
          f"timeouts {timeouts}")
    print(f"Saved: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
