#!/usr/bin/env python3
"""Live standard-OBD data via python-OBD. Read-only (never clears codes).

    uv run tools/read_basic.py                 # auto-detect port
    uv run tools/read_basic.py --port /dev/ttyUSB0 --csv
    uv run tools/read_basic.py --verbose       # python-OBD debug output
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
from datetime import datetime
from pathlib import Path

import obd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from a4dash.elm import PortBusy, lock_port  # noqa: E402
from a4dash.ports import candidate_ports, diagnose_no_port  # noqa: E402

# (label, python-OBD command name, unit to display in)
WATCH = [
    ("RPM", "RPM", None),
    ("Speed", "SPEED", "mph"),
    ("Coolant", "COOLANT_TEMP", "degF"),
    ("Intake air", "INTAKE_TEMP", "degF"),
    ("MAP", "INTAKE_PRESSURE", "psi"),
    ("Baro", "BAROMETRIC_PRESSURE", "psi"),
    ("Throttle", "THROTTLE_POS", None),
    ("Load", "ENGINE_LOAD", None),
    ("Timing adv", "TIMING_ADVANCE", None),
    ("MAF", "MAF", None),
    ("STFT B1", "SHORT_FUEL_TRIM_1", None),
    ("LTFT B1", "LONG_FUEL_TRIM_1", None),
    ("Ethanol", "ETHANOL_PERCENT", None),
    ("Rail press", "FUEL_RAIL_PRESSURE_DIRECT", "psi"),
    ("ECU volts", "CONTROL_MODULE_VOLTAGE", None),
]


def fmt(resp, unit: str | None) -> str:
    if resp is None or resp.is_null():
        return "--"
    v = resp.value
    try:
        if unit is not None:
            v = v.to(unit)
        return f"{v.magnitude:8.1f} {v.units:~P}"
    except Exception:
        return str(v)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port")
    ap.add_argument("--baud", type=int)
    ap.add_argument("--csv", action="store_true", help="log samples to logs/live_<time>.csv")
    ap.add_argument("--interval", type=float, default=0.5, help="seconds between screen refreshes")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    if args.verbose:
        obd.logger.setLevel(obd.logging.DEBUG)

    port = args.port
    if not port:
        ports = candidate_ports()
        if not ports:
            print(diagnose_no_port())
            return 1
        port = ports[0]

    try:
        lock_fd = lock_port(port)  # held until exit; python-OBD itself takes no lock
    except PortBusy as e:
        print(e)
        return 2
    print(f"Connecting on {port} ... (ignition must be ON)")
    conn = obd.OBD(port, baudrate=args.baud, fast=False, timeout=1.0)
    print(f"Status:   {conn.status()}")
    if conn.status() != obd.OBDStatus.CAR_CONNECTED:
        print("Not connected to the car. Run tools/probe_adapter.py to see which step fails.")
        conn.close()
        return 1
    print(f"Protocol: {conn.protocol_name()}  ({conn.protocol_id()})")

    supported = sorted(c.name for c in conn.supported_commands if c.mode == 1)
    print(f"\nECU reports {len(supported)} supported Mode 01 PIDs:")
    print("  " + ", ".join(supported))

    v = conn.query(obd.commands.ELM_VOLTAGE)
    print(f"\nBattery (adapter): {fmt(v, None)}")

    dtc = conn.query(obd.commands.GET_DTC)
    if dtc.is_null():
        print("Stored DTCs: (no response)")
    elif not dtc.value:
        print("Stored DTCs: none")
    else:
        print("Stored DTCs:")
        for code, desc in dtc.value:
            print(f"  {code}  {desc}")

    watch = []
    for label, name, unit in WATCH:
        cmd = getattr(obd.commands, name, None)
        if cmd is not None and conn.supports(cmd):
            watch.append((label, cmd, unit))
        else:
            print(f"  (not supported by ECU: {label})")

    writer = None
    if args.csv:
        (ROOT / "logs").mkdir(exist_ok=True)
        path = ROOT / "logs" / f"live_{datetime.now():%Y%m%d_%H%M%S}.csv"
        fh = path.open("w", newline="")
        writer = csv.writer(fh)
        writer.writerow(["time"] + [label for label, _, _ in watch])
        print(f"Logging to {path}")

    input("\nPress Enter to start live view (Ctrl-C to stop) ...")
    try:
        while True:
            t0 = time.monotonic()
            row = [(label, conn.query(cmd), unit) for label, cmd, unit in watch]
            dt = time.monotonic() - t0
            print("\033[2J\033[H", end="")  # clear screen
            print(f"A4Dash live  {datetime.now():%H:%M:%S}   ({len(watch)} PIDs in {dt*1000:.0f} ms)\n")
            for label, resp, unit in row:
                print(f"  {label:<12} {fmt(resp, unit)}")
            if writer:
                writer.writerow([datetime.now().isoformat(timespec="milliseconds")] +
                                ["" if r.is_null() else getattr(r.value, "magnitude", r.value) for _, r, _ in row])
            time.sleep(max(0.0, args.interval - dt))
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
