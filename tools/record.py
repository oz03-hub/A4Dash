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
import json
import signal
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from a4dash.dids import BY_KEY as DID_BY_KEY  # noqa: E402
from a4dash.elm import PortBusy  # noqa: E402
from a4dash.transport import Elm327, NegativeResponse, NoResponse  # noqa: E402


def u(b: bytes) -> int:
    return int.from_bytes(b, "big")


# Mode 01 PIDs: pid -> (key, name, unit, length, decode)
PIDS = {
    0x04: ("load", "Calculated engine load", "%", 1, lambda b: b[0] * 100 / 255),
    0x05: ("coolant", "Coolant temperature", "C", 1, lambda b: b[0] - 40),
    0x06: ("stft1", "Short term fuel trim B1", "%", 1, lambda b: b[0] / 1.28 - 100),
    0x07: ("ltft1", "Long term fuel trim B1", "%", 1, lambda b: b[0] / 1.28 - 100),
    0x0C: ("rpm_obd", "Engine speed", "rpm", 2, lambda b: u(b) / 4),
    0x0D: ("speed", "Vehicle speed", "km/h", 1, lambda b: b[0]),
    0x0E: ("timing_obd", "Timing advance", "deg", 1, lambda b: b[0] / 2 - 64),
    0x0F: ("iat", "Intake air temperature", "C", 1, lambda b: b[0] - 40),
    0x10: ("maf", "Mass air flow", "g/s", 2, lambda b: u(b) / 100),
    0x11: ("throttle", "Throttle position", "%", 1, lambda b: b[0] * 100 / 255),
    0x2F: ("fuel_level", "Fuel level", "%", 1, lambda b: b[0] * 100 / 255),
    0x33: ("baro", "Barometric pressure", "kPa", 1, lambda b: b[0]),
    0x42: ("ecu_volts", "Control module voltage", "V", 2, lambda b: u(b) / 1000),
    0x43: ("abs_load", "Absolute load", "%", 2, lambda b: u(b) * 100 / 255),
    0x44: ("lambda_cmd_obd", "Commanded equivalence ratio", "", 2, lambda b: u(b) / 32768),
    0x46: ("ambient", "Ambient air temperature", "C", 1, lambda b: b[0] - 40),
}

# Mode 22 DIDs not (yet) in a4dash.dids: recorded raw so a drive can identify them.
CANDIDATES = {
    0x10E2: "cand_10E2", 0x10E3: "cand_10E3", 0x10E4: "cand_10E4", 0x10E5: "cand_10E5",  # knock cyl 1-4?
    0x13F4: "cand_13F4",  # IGA_CYL_KNK?
    0x11FF: "cand_11FF", 0x1200: "cand_1200", 0x1201: "cand_1201",  # boost control adaptation?
    0x11D4: "cand_11D4",  # "turbo inlet pressure"?
}
CAND_LEN = {0x10E2: 1, 0x10E3: 1, 0x10E4: 1, 0x10E5: 1, 0x13F4: 2, 0x11FF: 1, 0x1200: 1, 0x1201: 1, 0x11D4: 2}

# (group id, service, items) ; items: PIDs for 01, DIDs for 22 (max 3)
FAST = [
    ("f01", 0x01, [0x0C, 0x0D, 0x11, 0x04, 0x0E, 0x10]),       # rpm speed throttle load timing maf
    ("fboost", 0x22, [0x11F0, 0x1149, 0x11DD]),                  # boost act, boost cmd, map cmd
    ("fknock", 0x22, [0x10E2, 0x10E3, 0x10E4]),                  # knock candidates cyl 1-3
    ("fmix", 0x22, [0x10E5, 0xF449, 0x11EE]),                    # knock cand cyl 4, pedal, p before throttle
]
SLOW = [
    ("s01a", 0x01, [0x05, 0x0F, 0x06, 0x07, 0x33, 0x46]),       # coolant iat trims baro ambient
    ("sfuel", 0x22, [0x11C8, 0x11CE, 0xF423]),                   # lpfp act/cmd, rail
    ("smix", 0x22, [0xF452, 0xF444, 0x11BD]),                    # ethanol, lambda cmd, oil temp
    ("s01b", 0x01, [0x42, 0x2F, 0x44, 0x43]),                    # volts, fuel level, cmd lambda, abs load
    ("storque", 0x22, [0x1010, 0x13F4, 0x11D4]),                 # torque, candidates
    ("sadapt", 0x22, [0x11FF, 0x1200, 0x1201]),                  # boost adaptation candidates
]

DID_BY_ID = {d.did: d for d in DID_BY_KEY.values()}


def did_len(did: int) -> int:
    if did in DID_BY_ID:
        return DID_BY_ID[did].length
    return CAND_LEN[did]


def decode_group(service: int, items: list[int], resp: bytes) -> dict:
    out: dict[str, float | str] = {}
    i = 1
    if service == 0x01:
        while i < len(resp):
            pid = resp[i]
            if pid not in PIDS:
                break
            key, _, _, n, fn = PIDS[pid]
            out[key] = round(fn(resp[i + 1 : i + 1 + n]), 3)
            i += 1 + n
        return out
    while i + 2 <= len(resp):  # 62 [did data]...
        did = (resp[i] << 8) | resp[i + 1]
        if did not in items:
            break
        n = did_len(did)
        data = resp[i + 2 : i + 2 + n]
        if did in DID_BY_ID:
            out[DID_BY_ID[did].key] = round(DID_BY_ID[did].decode(data), 3)
        else:
            out[CANDIDATES[did]] = data.hex()
        i += 2 + n
    return out


def signals_meta() -> list[dict]:
    sig = [{"key": k, "name": n, "unit": un, "source": f"01 {pid:02X}", "verified": "standard OBD"}
           for pid, (k, n, un, _, _) in PIDS.items()]
    sig += [{"key": d.key, "name": d.name, "unit": d.unit, "source": f"22 {d.did:04X}",
             "verified": d.verified, "note": d.note} for d in DID_BY_KEY.values()]
    sig += [{"key": k, "name": "candidate, raw hex", "unit": "raw", "source": f"22 {did:04X}",
             "verified": None} for did, k in CANDIDATES.items()]
    return sig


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

    out = ROOT / "logs" / f"rec_{datetime.now():%Y%m%d_%H%M%S}"
    out.mkdir(parents=True)
    events = (out / "events.jsonl").open("w")
    t0 = time.monotonic()

    def event(kind: str, **kw) -> None:
        events.write(json.dumps({"t": round(time.monotonic() - t0, 3), "wall": round(time.time(), 3),
                                 "event": kind, **kw}) + "\n")
        events.flush()

    print(f"Recording to {out}")
    ident = {}
    for req, key in (("22F187", "part_number"), ("22F189", "sw_version"), ("22F191", "hw_number"),
                     ("22F19E", "odx_file"), ("22F1A2", "odx_version"), ("0904", "calibration_id")):
        try:
            r = elm.request(req, timeout=5.0)
            ident[key] = r[3:].decode("ascii", "replace").replace("\x00", " ").strip()
        except (NoResponse, NegativeResponse) as e:
            ident[key] = f"error: {e}"
    meta = {
        "created": datetime.now().isoformat(timespec="seconds"),
        "vehicle": "2016 Audi A4 B8.5 2.0 TFSI flex fuel (US), quattro",
        "adapter": {"version": elm.version, "port": elm.port,
                    "notes": "USB ELM327 v2.1 clone; ~70 ms/request, max 7-byte requests (3 DIDs), "
                             "20 ms gap needed between requests"},
        "ecu": {"family": "Bosch MED17.1 (EA888 Gen2)", **ident},
        "signals": signals_meta(),
        "groups": {g: {"service": f"{s:02X}", "items": [f"{x:02X}" if s == 1 else f"{x:04X}" for x in it],
                       "rate": "fast" if (g, s, it) in FAST else "slow"} for g, s, it in FAST + SLOW},
        "plan": "each cycle: all FAST groups, then the next SLOW group (round robin)",
        "units": "metric (kPa absolute, C, km/h); boost gauge = boost_act - baro",
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2))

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
    samples = (out / "samples.jsonl").open("w")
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
            req = bytes([svc, *([b for d in items for b in (d >> 8, d & 0xFF)] if svc == 0x22 else items)])
            ts = time.monotonic()
            rec = {"t": round(ts - t0, 3), "wall": round(time.time(), 3), "group": gid}
            try:
                resp = elm.request(req)
                rec["ms"] = round((time.monotonic() - ts) * 1000, 1)
                rec["raw"] = resp.hex()
                rec["v"] = decode_group(svc, items, resp)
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
            samples.write(json.dumps(rec) + "\n")
            if consecutive_err >= 10:
                event("too_many_errors")
                print("\n10 errors in a row (car off?). Stopping.")
                stop = True
        samples.flush()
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
    samples.close()
    events.close()
    try:
        elm.close()
    except Exception:
        pass
    print(f"\n\nSaved {n_ok} samples ({n_err} errors) in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
