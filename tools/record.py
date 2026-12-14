#!/usr/bin/env python3
"""Record a streaming session for dashboard development / replay. Read-only.

Writes logs/rec_<time>/:
  meta.json       adapter, ECU identification, every signal (key, name, unit, source,
                  verified status), the request groups and the polling plan
  snapshot.csv    one raw read of every DID found by did_scan (all 324), at start
  samples.jsonl   one line per request: {"t": s since start, "wall": epoch, "group": id,
                  "ms": request time, "raw": hex, "v": {key: value}}  or  {"err": ...}
  events.jsonl    start/stop, errors, adapter lock-ups

    uv run tools/record.py                     # until Ctrl-C
    uv run tools/record.py --minutes 10
    uv run tools/record.py --no-snapshot       # skip the ~40 s DID snapshot

Polling plan (this adapter: ~70 ms/request + ~25 ms per extra reply frame, 3 DIDs max
per Mode 22 request): every cycle reads the FAST groups, plus one SLOW group in turn.
"""

from __future__ import annotations

import argparse
import csv
import glob
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from a4dash.elm import PortBusy  # noqa: E402
from a4dash.recording import Recording  # noqa: E402
from a4dash.signals import FAST, SLOW, decode, request_bytes  # noqa: E402
from a4dash.transport import Elm327, NegativeResponse, NoResponse  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--minutes", type=float, help="stop after this many minutes (default: Ctrl-C)")
    ap.add_argument("--no-snapshot", action="store_true", help="skip the all-DID snapshot at start")
    args = ap.parse_args()

    try:
        elm = Elm327()
    except (PortBusy, PermissionError, NoResponse) as e:
        print(e)
        return 2

    rec_out = Recording()
    out, t0, event = rec_out.dir, rec_out.t0, rec_out.event
    print(f"Recording to {out}")
    rec_out.write_meta(elm)

    if not args.no_snapshot:
        scans = sorted(glob.glob(str(ROOT / "logs" / "didscan_*.csv")))
        dids = sorted({int(r["did"], 16) for f in scans for r in csv.DictReader(open(f))})
        print(f"Snapshot of {len(dids)} DIDs (~{len(dids) * 0.1:.0f} s) ...")
        with (out / "snapshot.csv").open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["did", "len", "raw", "t"])
            for i, did in enumerate(dids):
                try:
                    data = elm.read_did(did)
                    w.writerow([f"{did:04X}", len(data), data.hex(), round(time.monotonic() - t0, 3)])
                except NegativeResponse as e:
                    w.writerow([f"{did:04X}", "", f"NRC {e.nrc:02X}", ""])
                except NoResponse as e:
                    w.writerow([f"{did:04X}", "", "no reply", ""])
                    if not elm.alive():
                        event("adapter_lockup", during="snapshot", did=f"{did:04X}")
                        print("\nAdapter locked up: replug its USB cable and rerun with --no-snapshot.")
                        return 1
                print(f"\r  {i + 1}/{len(dids)}", end="", flush=True)
        print()
        event("snapshot_done", count=len(dids))

    stop = False

    def on_sigint(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, on_sigint)
    deadline = t0 + args.minutes * 60 if args.minutes else None
    event("stream_start")
    print("Streaming. Ctrl-C to stop.\n")
    cycle, slow_i, n_ok, n_err, consecutive_err = 0, 0, 0, 0, 0
    last_print = 0.0
    latest: dict = {}
    while not stop and (deadline is None or time.monotonic() < deadline):
        groups = FAST + [SLOW[slow_i % len(SLOW)]]
        slow_i += 1
        for gid, svc, items in groups:
            if stop:
                break
            req = request_bytes(svc, items)
            ts = time.monotonic()
            rec = {"t": round(ts - t0, 3), "wall": round(time.time(), 3), "group": gid}
            try:
                resp = elm.request(req)
                rec["ms"] = round((time.monotonic() - ts) * 1000, 1)
                rec["raw"] = resp.hex()
                rec["v"] = decode(svc, items, resp)
                latest.update(rec["v"])
                n_ok += 1
                consecutive_err = 0
            except (NoResponse, NegativeResponse) as e:
                rec["ms"] = round((time.monotonic() - ts) * 1000, 1)
                rec["err"] = str(e)
                n_err += 1
                consecutive_err += 1
                if isinstance(e, NoResponse) and not elm.alive():
                    event("adapter_lockup", group=gid)
                    print("\nAdapter locked up: replug its USB cable; this recording is saved.")
                    stop = True
            rec_out.sample(rec)
            if consecutive_err >= 10:
                event("too_many_errors")
                print("\n10 errors in a row (car off?). Stopping.")
                stop = True
        cycle += 1
        now = time.monotonic()
        if now - last_print > 1.0:
            last_print = now
            boost = latest.get("boost_act", 0) - latest.get("baro", 101)
            print(f"\r  {now - t0:6.0f}s  cycles {cycle}  ok {n_ok}  err {n_err}  |  "
                  f"rpm {latest.get('rpm_obd', 0):5.0f}  boost {boost / 6.895:5.1f} psi  "
                  f"timing {latest.get('timing_obd', 0):5.1f}  speed {latest.get('speed', 0):3.0f} km/h   ",
                  end="", flush=True)

    event("stream_stop", cycles=cycle, ok=n_ok, err=n_err)
    rec_out.close()
    try:
        elm.close()
    except Exception:
        pass
    print(f"\n\nSaved {n_ok} samples ({n_err} errors) in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
