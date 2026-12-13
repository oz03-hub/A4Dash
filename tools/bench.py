#!/usr/bin/env python3
"""Benchmark ELM327 request latency under different adapter settings.

Run with the engine idling (ignition-on also works, but spares the battery less).
Every request is read-only; a4dash.elm refuses anything else.

    uv run tools/bench.py            # 50 requests per test
    uv run tools/bench.py -n 100

Tests (median ms per request, failures):
  A  broadcast 7DF, default timing          (what python-OBD does)
  B  broadcast, "010C1"                     (return after 1 reply)
  C  addressed to engine ECU 7E0, filter 7E8
  D  C + adaptive timing ATAT2
  E  ATAT0 + ATST sweep                     (how short a timeout the clone tolerates)
  F  multi-PID: 2 and 6 PIDs per request
  G  ECU identification: Mode 09 + UDS 22 F187/F189/F191/F19E
"""

from __future__ import annotations

import argparse
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from a4dash.elm import PortBusy, open_port, send  # noqa: E402
from a4dash.ports import candidate_ports, diagnose_no_port  # noqa: E402

# data bytes per Mode 01 PID, for parsing multi-PID replies
PID_LEN = {0x04: 1, 0x05: 1, 0x0C: 2, 0x0D: 1, 0x0F: 1, 0x11: 1}
BAD = ("NO DATA", "STOPPED", "ERROR", "?", "UNABLE", "BUFFER FULL", "BUS", "SEARCHING")


class Tee:
    def __init__(self) -> None:
        (ROOT / "logs").mkdir(exist_ok=True)
        self.path = ROOT / "logs" / f"bench_{datetime.now():%Y%m%d_%H%M%S}.txt"
        self.f = self.path.open("w")

    def __call__(self, msg: str = "") -> None:
        print(msg, flush=True)
        self.f.write(msg + "\n")
        self.f.flush()


def payload(resp: str) -> bytes | None:
    """Turn an ATH0/ATS0 response (single or multi-frame) into the raw payload bytes."""
    if any(b in resp.upper() for b in BAD):
        return None
    lines = [ln.replace(" ", "") for ln in resp.splitlines() if ln.strip()]
    length = None
    hexstr = ""
    for ln in lines:
        m = re.fullmatch(r"([0-9A-F]):([0-9A-F]+)", ln, re.I)
        if m:
            hexstr += m.group(2)
        elif re.fullmatch(r"[0-9A-F]{3}", ln, re.I) and length is None and not hexstr:
            length = int(ln, 16)  # multi-frame total length line
        elif re.fullmatch(r"[0-9A-F]+", ln, re.I):
            hexstr += ln
        else:
            return None
    if len(hexstr) % 2:
        return None
    data = bytes.fromhex(hexstr)
    return data[:length] if length else data


def parse_mode01(data: bytes | None, pids: list[int]) -> dict[int, bytes] | None:
    """Parse '41 pid val.. pid val..' and check every requested PID came back."""
    if not data or data[0] != 0x41:
        return None
    out, i = {}, 1
    while i < len(data):
        pid = data[i]
        n = PID_LEN.get(pid)
        if n is None or i + 1 + n > len(data):
            break
        out[pid] = data[i + 1 : i + 1 + n]
        i += 1 + n
    return out if all(p in out for p in pids) else None


def run(ser, cmd: str, pids: list[int], n: int) -> dict:
    times, fails, sample = [], 0, ""
    for _ in range(n):
        t0 = time.perf_counter()
        r = send(ser, cmd, timeout=2.0)
        dt = (time.perf_counter() - t0) * 1000
        if parse_mode01(payload(r), pids) is None:
            fails += 1
            sample = sample or r
        else:
            times.append(dt)
            sample = sample or r
    res = {"cmd": cmd, "n": n, "fails": fails, "sample": sample.replace("\n", " | ")}
    if times:
        times.sort()
        res["median"] = statistics.median(times)
        res["p90"] = times[int(len(times) * 0.9) - 1] if len(times) >= 10 else times[-1]
    return res


def show(log: Tee, label: str, res: dict, npids: int = 1) -> None:
    if "median" in res:
        hz = 1000 / res["median"]
        log(f"  {label:<38} {res['median']:7.1f} ms  p90 {res['p90']:7.1f}  "
            f"{hz:5.1f} req/s  {hz * npids:6.1f} PIDs/s  fails {res['fails']}/{res['n']}")
    else:
        log(f"  {label:<38}  ALL FAILED  sample: {res['sample']!r}")


def at(ser, *cmds: str) -> None:
    for c in cmds:
        send(ser, c, timeout=1.0)


def ascii_of(data: bytes | None, skip: int) -> str:
    if not data:
        return "-"
    s = data[skip:].decode("ascii", errors="replace")
    return "".join(ch for ch in s if ch.isprintable()).strip() or data.hex(" ")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port")
    ap.add_argument("-n", type=int, default=50, help="requests per test (default 50)")
    args = ap.parse_args()
    n = args.n

    ports = [args.port] if args.port else candidate_ports()
    if not ports:
        print(diagnose_no_port())
        return 1
    try:
        ser = open_port(ports[0])
    except (PermissionError, PortBusy) as e:
        print(e)
        return 2

    log = Tee()
    log(f"A4Dash ELM327 benchmark  {datetime.now():%Y-%m-%d %H:%M:%S}  port {ports[0]}  n={n}")

    ser.write(b"\r\r")
    time.sleep(0.3)
    log(f"  ATZ: {send(ser, 'ATZ', 4.0)!r}")
    at(ser, "ATE0", "ATL0", "ATS0", "ATH0", "ATSP6")
    log(f"  RV:  {send(ser, 'ATRV', 1.0)!r}")
    if "41" not in send(ser, "0100", 10.0):
        log("ECU did not answer 0100 — ignition on / engine running?")
        return 1

    # who answers a broadcast 010C?
    at(ser, "ATH1")
    log(f"  broadcast 010C with headers: {send(ser, '010C', 2.0)!r}")
    at(ser, "ATH0")

    results: list[tuple[str, dict, int]] = []

    def test(label: str, cmd: str, pids: list[int]) -> dict:
        res = run(ser, cmd, pids, n)
        show(log, label, res, len(pids))
        results.append((label, res, len(pids)))
        return res

    def broadcast():
        at(ser, "ATSH7DF", "ATCRA", "ATAT1", "ATST32")

    def addressed(at_mode: str = "ATAT1"):
        at(ser, "ATSH7E0", "ATCRA7E8", at_mode, "ATST32")

    log("\n[A/B] broadcast to all modules (7DF)")
    broadcast()
    test("A  010C   broadcast, defaults", "010C", [0x0C])
    test("B  010C1  broadcast, 1 reply", "010C1", [0x0C])

    log("\n[C/D] addressed to engine ECU only (7E0 -> 7E8)")
    addressed("ATAT1")
    test("C1 010C   7E0, ATAT1", "010C", [0x0C])
    test("C2 010C1  7E0, ATAT1", "010C1", [0x0C])
    addressed("ATAT2")
    test("D1 010C   7E0, ATAT2", "010C", [0x0C])
    test("D2 010C1  7E0, ATAT2", "010C1", [0x0C])

    log("\n[E] ATAT0 + fixed timeout sweep (ATST units = 4.096 ms), 010C without count")
    addressed("ATAT0")
    for st in ("32", "19", "10", "0A", "08", "06", "04"):
        at(ser, f"ATST{st}")
        res = test(f"E  ATST{st} ({int(st, 16) * 4.096:5.1f} ms)", "010C", [0x0C])
        if res["fails"] > n * 0.1:
            log("     -> too short, stopping sweep")
            break

    log("\n[F] multiple PIDs per request (7E0, ATAT1/ATAT2)")
    for mode in ("ATAT1", "ATAT2"):
        addressed(mode)
        test(f"F  2 PIDs 010C0D  {mode}", "010C0D", [0x0C, 0x0D])
        test(f"F  2 PIDs 010C0D1 {mode}", "010C0D1", [0x0C, 0x0D])
        six = [0x0C, 0x0D, 0x0F, 0x11, 0x05, 0x04]
        test(f"F  6 PIDs no count {mode}", "010C0D0F110504", six)
        test(f"F  6 PIDs count 1  {mode}", "010C0D0F1105041", six)

    log("\n[G] ECU identification (read-only)")
    addressed("ATAT1")
    for cmd, desc, skip in (
        ("0902", "VIN", 3),
        ("0904", "calibration ID", 3),
        ("090A", "ECU name", 3),
        ("22F187", "VW spare part number", 3),
        ("22F189", "VW software version", 3),
        ("22F191", "VW hardware number", 3),
        ("22F19E", "ASAM/ODX data file", 3),
        ("22F1A2", "ASAM/ODX file version", 3),
    ):
        r = send(ser, cmd, 3.0)
        data = payload(r)
        if data and data[0] == 0x7F:
            log(f"  {cmd:<7} {desc:<24} negative response 7F {data[1:].hex(' ')}")
        else:
            log(f"  {cmd:<7} {desc:<24} {ascii_of(data, skip)!r}   raw: {r.replace(chr(10), ' | ')!r}")

    log("\n[summary] fastest single-PID setups:")
    single = [(l, r) for l, r, k in results if k == 1 and "median" in r and r["fails"] <= n * 0.02]
    for l, r in sorted(single, key=lambda x: x[1]["median"])[:5]:
        log(f"  {r['median']:6.1f} ms  {l}")
    multi = [(l, r, k) for l, r, k in results if k > 1 and "median" in r and r["fails"] <= n * 0.02]
    if multi:
        log("[summary] best PIDs/s:")
        for l, r, k in sorted(multi, key=lambda x: -x[2] * 1000 / x[1]["median"])[:3]:
            log(f"  {k * 1000 / r['median']:6.1f} PIDs/s  {l}")

    at(ser, "ATD")  # restore adapter defaults
    ser.close()
    log(f"\nSaved: {log.path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
