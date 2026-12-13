#!/usr/bin/env python3
"""Raw ELM327 probe: talks AT commands directly over pyserial (no python-OBD).

Separates "is the adapter working?" from "is the car answering?".
Read-only: only AT commands and Mode 01 PID 00 (supported-PIDs query).

    uv run tools/probe_adapter.py            # auto-detect port & baud
    uv run tools/probe_adapter.py --port /dev/ttyUSB0 --baud 38400
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

import serial

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from a4dash.elm import PortBusy, open_port, send  # noqa: E402
from a4dash.ports import candidate_ports, diagnose_no_port  # noqa: E402

BAUDS = (38400, 115200, 9600, 230400, 57600)
PROTOCOLS = {
    "0": "automatic (none found yet)", "1": "SAE J1850 PWM", "2": "SAE J1850 VPW", "3": "ISO 9141-2",
    "4": "ISO 14230-4 KWP (5 baud init)", "5": "ISO 14230-4 KWP (fast init)",
    "6": "ISO 15765-4 CAN 11-bit 500k", "7": "ISO 15765-4 CAN 29-bit 500k",
    "8": "ISO 15765-4 CAN 11-bit 250k", "9": "ISO 15765-4 CAN 29-bit 250k",
    "A": "SAE J1939 CAN",
}


class Log:
    def __init__(self) -> None:
        (ROOT / "logs").mkdir(exist_ok=True)
        self.path = ROOT / "logs" / f"probe_{datetime.now():%Y%m%d_%H%M%S}.txt"
        self.f = self.path.open("w")

    def __call__(self, msg: str = "") -> None:
        print(msg)
        self.f.write(msg + "\n")
        self.f.flush()


def find_baud(port: str, log: Log) -> serial.Serial | None:
    for baud in BAUDS:
        log(f"  trying {baud} baud ...")
        try:
            ser = open_port(port, baud)
        except (PermissionError, PortBusy) as e:
            log(str(e))
            sys.exit(2)
        time.sleep(0.2)
        # wake it up / abort anything in progress, then ask for version
        ser.write(b"\r\r")
        time.sleep(0.3)
        resp = send(ser, "ATI", timeout=1.5)
        if "ELM" in resp.upper() or "OBD" in resp.upper():
            log(f"  -> adapter answered at {baud}: {resp!r}")
            return ser
        ser.close()
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", help="serial port (default: auto-detect)")
    ap.add_argument("--baud", type=int, help="baud rate (default: auto-detect)")
    args = ap.parse_args()

    log = Log()
    log(f"A4Dash adapter probe  {datetime.now():%Y-%m-%d %H:%M:%S}")
    log(f"log file: {log.path}\n")

    ports = [args.port] if args.port else candidate_ports()
    if not ports:
        log(diagnose_no_port())
        return 1
    log("Candidate ports: " + ", ".join(ports))

    ser = None
    for port in ports:
        log(f"\n[1] Opening {port}")
        if args.baud:
            try:
                ser = open_port(port, args.baud)
            except (PermissionError, PortBusy) as e:
                log(str(e))
                return 2
        else:
            ser = find_baud(port, log)
        if ser:
            break
    if not ser:
        log("\nNo ELM327 answered on any port/baud.\n  Many adapters power the ELM chip from the car, not USB: is it plugged into the OBD port\n  with the car awake (door opened / ignition on)? Otherwise it may be dead or not an ELM327.")
        return 1

    log("\n[2] Adapter checks (work with ignition OFF)")
    steps = [
        ("ATZ", "reset", 4.0),
        ("ATE0", "echo off", 1.0),
        ("ATL0", "linefeeds off", 1.0),
        ("ATI", "version", 1.0),
        ("AT@1", "device description", 1.0),
        ("ATRV", "battery voltage at OBD pin 16", 1.0),
    ]
    results: dict[str, str] = {}
    for cmd, desc, to in steps:
        r = send(ser, cmd, timeout=to)
        results[cmd] = r
        log(f"  {cmd:<6} ({desc}): {r!r}")

    volts = results.get("ATRV", "").rstrip("Vv")
    try:
        v = float(volts)
        if v < 9:
            log(f"  !! {v} V is low — adapter may not be seated in the car's OBD port.")
        else:
            log(f"  OK: adapter is powered by the car ({v} V).")
    except ValueError:
        log("  !! Could not read voltage — adapter not plugged into the car?")

    log("\n[3] Talking to the car (needs ignition ON or engine running)")
    log(f"  ATSP0  (auto protocol): {send(ser, 'ATSP0', 1.0)!r}")
    send(ser, "ATS1", 1.0)  # spaces on, so we can parse the CAN headers
    send(ser, "ATH1", 1.0)  # show CAN headers, so we can see which modules answer
    r = send(ser, "0100", timeout=10.0)  # first query triggers protocol search
    send(ser, "ATH0", 1.0)
    log(f"  0100   (supported PIDs 01-20): {r!r}")
    dpn = send(ser, "ATDPN", 1.0)
    proto = PROTOCOLS.get(dpn.lstrip("A").strip()[:1], "?")
    log(f"  ATDPN  (protocol): {dpn!r}  -> {proto}")

    ok = "41 00" in r or "4100" in r.replace(" ", "")
    if ok:
        ecus = sorted({line.split()[0] for line in r.splitlines() if line.split() and len(line.split()[0]) == 3})
        log("\nRESULT: ECU answered. The adapter and car link work.")
        if ecus:
            log(f"  responding CAN IDs: {', '.join(ecus)} (7E8 = engine ECU, 7E9 = transmission)")
    elif "UNABLE TO CONNECT" in r.upper() or "NO DATA" in r.upper() or "SEARCHING" in r.upper():
        log("\nRESULT: adapter OK but the car did not answer. Turn ignition ON and re-run.")
    else:
        log("\nRESULT: unexpected response — see log above.")

    # extra: a couple of live values in raw form, decoded by hand
    if ok:
        rpm = send(ser, "010C", 2.0).replace(" ", "")
        if "410C" in rpm:
            i = rpm.index("410C") + 4
            log(f"  raw RPM: {(int(rpm[i:i+2], 16) * 256 + int(rpm[i+2:i+4], 16)) / 4:.0f} rpm")
        ect = send(ser, "0105", 2.0).replace(" ", "")
        if "4105" in ect:
            i = ect.index("4105") + 4
            log(f"  raw coolant temp: {int(ect[i:i+2], 16) - 40} °C")

    ser.close()
    log(f"\nSaved log: {log.path}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
