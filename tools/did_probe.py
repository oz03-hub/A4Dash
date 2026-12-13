#!/usr/bin/env python3
"""Probe candidate Mode 22 DIDs on the engine ECU (Bosch MED17.1, EV_ECM20TFS011).

No public DID list is verified for this ECU; candidates come from the Simos18
list in bri3d/VW_Flash and the OBDb Audi-A5/Q5 signalsets. Each DID is read on
its own; the reply is shown raw and decoded with every candidate formula, so the
right scaling can be picked against known conditions (e.g. pressure before
throttle at idle ~= barometric ~100 kPa; knock retard at idle ~= 0).
Read-only (service 22 only).

    uv run tools/did_probe.py          # engine idling is best
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from a4dash.elm import PortBusy  # noqa: E402
from a4dash.transport import NRC, Elm327, NegativeResponse, NoResponse  # noqa: E402


def u(b: bytes) -> int:
    return int.from_bytes(b, "big", signed=False)


def s(b: bytes) -> int:
    return int.from_bytes(b, "big", signed=True)


# (did, name, [(formula label, fn(bytes) -> float)])
CANDIDATES = [
    (0x39C0, "MAP actual", [("x/10 kPa", lambda b: u(b) / 10)]),
    (0x39C1, "MAP setpoint", [("x/10 kPa", lambda b: u(b) / 10)]),
    (0x202A, "pressure before throttle actual", [("x/10 kPa", lambda b: u(b) / 10), ("x*0.08", lambda b: u(b) * 0.08)]),
    (0x2029, "pressure before throttle specified", [("x/10 kPa", lambda b: u(b) / 10), ("x*0.08", lambda b: u(b) * 0.08)]),
    (0x11DC, "MAP raw", [("x*5/64", lambda b: u(b) * 5 / 64)]),
    (0x11DD, "manifold pressure commanded", [("x*5/64", lambda b: u(b) * 5 / 64)]),
    (0x2004, "ignition angle actual", [("s/100 deg", lambda b: s(b) / 100)]),
    (0x200A, "knock retard cyl 1", [("s/100 deg (2B)", lambda b: s(b) / 100), ("x*0.375-48 (1B)", lambda b: b[0] * 0.375 - 48)]),
    (0x200B, "knock retard cyl 2", [("s/100 deg (2B)", lambda b: s(b) / 100), ("x*0.375-48 (1B)", lambda b: b[0] * 0.375 - 48)]),
    (0x200C, "knock retard cyl 3", [("s/100 deg (2B)", lambda b: s(b) / 100), ("x*0.375-48 (1B)", lambda b: b[0] * 0.375 - 48)]),
    (0x200D, "knock retard cyl 4", [("s/100 deg (2B)", lambda b: s(b) / 100), ("x*0.375-48 (1B)", lambda b: b[0] * 0.375 - 48)]),
    (0x2025, "low fuel pressure actual", [("x/1000 bar", lambda b: u(b) / 1000)]),
    (0x2932, "low fuel pressure setpoint", [("x/1000 bar", lambda b: u(b) / 1000)]),
    (0x11C8, "low fuel pressure actual (alt)", [("x/10 kPa", lambda b: u(b) / 10)]),
    (0x11CE, "low fuel pressure commanded (alt)", [("x/10 kPa", lambda b: u(b) / 10)]),
    (0x2027, "rail pressure actual", [("x/10 bar", lambda b: u(b) / 10)]),
    (0x293B, "rail pressure setpoint", [("x/10 bar", lambda b: u(b) / 10)]),
    (0x1108, "charge pressure control specified", [("x*20/13107 %", lambda b: u(b) * 20 / 13107)]),
    (0x11CC, "boost regulator feedback", [("x/100 %", lambda b: u(b) / 100)]),
    (0x1181, "charge adjuster output (N75?)", [("x/100 %", lambda b: u(b) / 100)]),
    (0x39A2, "wastegate position (electric)", [("100-x/100 %", lambda b: 100 - u(b) / 100)]),
    (0xF452, "ethanol %", [("x/2.55 %", lambda b: b[0] / 2.55)]),
    (0x10C0, "lambda actual", [("x/1024", lambda b: u(b) / 1024)]),
    (0xF444, "lambda specified", [("x/32768", lambda b: u(b) / 32768)]),
    (0x20BA, "throttle position", [("s/10 %", lambda b: s(b) / 10)]),
    (0x1070, "pedal position", [("x/10.24 %", lambda b: u(b) / 10.24)]),
    (0xF40C, "engine speed", [("x/4 rpm", lambda b: u(b) / 4)]),
    (0x1001, "intake air temp", [("x*0.75-48 C", lambda b: b[0] * 0.75 - 48)]),
    (0x2032, "airflow", [("x kg/h", lambda b: u(b))]),
    (0x202F, "oil temp", [("(x-2731.4)/10 C", lambda b: (u(b) - 2731.4) / 10), ("x/10-273.1 C", lambda b: u(b) / 10 - 273.1)]),
    (0x11BD, "oil temp (alt)", [("x/10-273.1 C", lambda b: u(b) / 10 - 273.1)]),
    (0x11CD, "coolant temp", [("x-40 C", lambda b: b[0] - 40)]),
    (0x437C, "torque actual", [("s/10 Nm", lambda b: s(b) / 10)]),
    (0x4380, "torque requested", [("s/10 Nm", lambda b: s(b) / 10)]),
    (0x1047, "engine torque (alt)", [("s/10 Nm", lambda b: s(b) / 10)]),
    (0x2904, "misfire counter", [("x", lambda b: u(b))]),
    (0x10F2, "misfires total", [("x", lambda b: u(b))]),
]


class Tee:
    def __init__(self) -> None:
        (ROOT / "logs").mkdir(exist_ok=True)
        self.path = ROOT / "logs" / f"didprobe_{datetime.now():%Y%m%d_%H%M%S}.txt"
        self.f = self.path.open("w")

    def __call__(self, msg: str = "") -> None:
        print(msg, flush=True)
        self.f.write(msg + "\n")
        self.f.flush()


def main() -> int:
    log = Tee()
    try:
        elm = Elm327(trace=True)
    except (PortBusy, PermissionError, NoResponse) as e:
        print(e)
        return 2
    log(f"A4Dash DID probe  {datetime.now():%Y-%m-%d %H:%M:%S}   trace: {elm.trace_path}")
    log("reference (Mode 01): " + reference(elm))
    log("")

    supported = []
    for did, name, formulas in CANDIDATES:
        try:
            data = elm.read_did(did, timeout=3.0)
        except NegativeResponse as e:
            log(f"  {did:04X}  {name:<36} --  NRC {e.nrc:02X} {NRC.get(e.nrc, '')}")
            continue
        except NoResponse as e:
            log(f"  {did:04X}  {name:<36} --  {e}")
            continue
        decoded = []
        for label, fn in formulas:
            try:
                decoded.append(f"{label} = {fn(data):.2f}")
            except Exception:
                decoded.append(f"{label} = ?")
        log(f"  {did:04X}  {name:<36} OK  {len(data)}B  raw {data.hex(' '):<12} " + "  |  ".join(decoded))
        supported.append(did)

    log(f"\n{len(supported)}/{len(CANDIDATES)} DIDs answered: " + " ".join(f"{d:04X}" for d in supported))

    log("\n[request size] can this adapter send more than 3 DIDs (multi-frame request)?")
    for req in ("22F187F189F191", "22F187F189F191F1A2"):
        try:
            r = elm.request(req, timeout=3.0)
            log(f"  {len(req) // 4} DIDs ({len(req) // 2} bytes): OK, {len(r)} bytes back")
        except (NoResponse, NegativeResponse) as e:
            log(f"  {len(req) // 4} DIDs ({len(req) // 2} bytes): {e}")

    log("\nreference again: " + reference(elm))
    elm.close()
    log(f"\nSaved: {log.path}")
    return 0


def reference(elm: Elm327) -> str:
    """Standard values to sanity-check the DID formulas against."""
    try:
        v = elm.query_pids([0x0C, 0x0E, 0x0F, 0x05, 0x33], {0x0C: 2, 0x0E: 1, 0x0F: 1, 0x05: 1, 0x33: 1})
        return (f"RPM {u(v[0x0C]) / 4:.0f}  timing {v[0x0E][0] / 2 - 64:.1f} deg  IAT {v[0x0F][0] - 40} C  "
                f"coolant {v[0x05][0] - 40} C  baro {v[0x33][0]} kPa")
    except (NoResponse, NegativeResponse, KeyError) as e:
        return f"failed ({e!r})"


if __name__ == "__main__":
    sys.exit(main())
