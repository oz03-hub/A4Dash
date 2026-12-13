"""Mode 22 DIDs for the engine ECU (Bosch MED17.1, EV_ECM20TFS011, 8K5907115Q).

Found by tools/did_scan.py on the car (324 supported DIDs in 1000-13FF / F400-F4FF),
named and scaled using the OBDb Audi-A5/Q5 signalsets (github.com/OBDb), then checked
against known conditions. `verified` says how far each one has been checked:
  "idle"  - value matches a known reference at warm idle (baro, Mode 01 value, setpoint)
  "range" - plausible at idle but not yet compared under load
  None    - name from OBDb only; needs a load/drive test before trusting
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


def _u(b: bytes) -> int:
    return int.from_bytes(b, "big")


def _s(b: bytes) -> int:
    return int.from_bytes(b, "big", signed=True)


@dataclass(frozen=True)
class Did:
    did: int
    key: str
    name: str
    unit: str
    length: int
    decode: Callable[[bytes], float]
    verified: str | None
    note: str = ""


DIDS = [
    # boost / air
    Did(0x11F0, "boost_act", "Boost pressure, actual (absolute)", "kPa", 2, lambda b: _u(b) / 128, "idle",
        "101.6 kPa at idle = baro (Mode 01 33: 101)"),
    Did(0x11EE, "p_before_throttle", "Pressure before throttle, actual", "kPa", 2, lambda b: _u(b) * 5 / 64 / 10, "idle",
        "OBDb x*5/64 is hPa; 101.7 kPa at idle"),
    Did(0x11DD, "map_cmd", "Intake manifold pressure, commanded", "kPa", 2, lambda b: _u(b) * 5 / 64 / 10, "range",
        "30 kPa at idle"),
    Did(0x1149, "boost_cmd", "Boost pressure, commanded", "?", 2, lambda b: _s(b), None,
        "0 at idle; scaling unknown, check under boost"),
    # fuel
    Did(0x11C8, "lpfp_act", "Low fuel pressure, actual", "kPa", 2, lambda b: _u(b) / 10, "idle",
        "~597 kPa, tracks commanded 600"),
    Did(0x11CE, "lpfp_cmd", "Low fuel pressure, commanded", "kPa", 2, lambda b: _u(b) / 10, "idle"),
    Did(0xF423, "rail_p", "Fuel rail pressure (Mode 01 PID 23 mirror)", "kPa", 2, lambda b: _u(b) * 10, "idle",
        "standard OBD scaling; ~39 bar at idle"),
    Did(0xF452, "ethanol", "Ethanol content", "%", 1, lambda b: b[0] * 100 / 255, "idle", "9.8 % = Mode 01 52"),
    Did(0xF444, "lambda_cmd", "Lambda, commanded", "", 2, lambda b: _u(b) / 32768, "idle"),
    # engine
    Did(0xF40C, "rpm", "Engine speed", "rpm", 2, lambda b: _u(b) / 4, "idle"),
    Did(0xF40E, "timing", "Ignition timing advance (Mode 01 PID 0E mirror)", "deg", 1, lambda b: b[0] / 2 - 64, "idle"),
    Did(0x11BD, "oil_temp", "Engine oil temperature", "C", 2, lambda b: _u(b) / 10 - 273.1, "range", "97 C, coolant 99 C"),
    Did(0x1010, "torque", "Engine torque", "Nm", 2, lambda b: _s(b) / 10, None, "25 Nm at idle"),
    Did(0xF449, "pedal", "Accelerator pedal position", "%", 1, lambda b: b[0] * 100 / 255, None,
        "14.9 % at rest is the sensor offset; check full travel"),
]

BY_KEY = {d.key: d for d in DIDS}

# Candidates to identify with a load/drive test (scan raw values at idle in brackets):
#   10E2..10E5  4 x 1 byte, all 00 at idle - likely knock retard cyl 1-4 (OBDb names vary)
#   13F4        "IGA_CYL_KNK" per OBDb, 2 bytes here (8a04)
#   11FF..1201  "EA888b boost pressure control adaptation values" per OBDb
#   11D4        "turbo inlet pressure" per OBDb, but decodes to 288 hPa at idle: name or formula wrong
# Not trustworthy: 114F/1150 ("misfires cyl 1/3" in one OBDb file, "soot mass" in another).
