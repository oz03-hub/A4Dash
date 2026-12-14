"""Signals we poll, how they're grouped into requests, and how replies decode.

Shared by tools/record.py and the dashboard, so live data, recordings and replays all
use the same signal keys.

Polling plan (this adapter: ~70 ms/request + ~25 ms per extra reply frame, 3 DIDs max
per Mode 22 request): every cycle reads the FAST groups, plus one SLOW group in turn.
That's ~1.4 Hz per fast signal and one slow refresh every ~4-5 s.
"""

from __future__ import annotations

from collections.abc import Iterator

from a4dash.dids import BY_KEY as DID_BY_KEY


def _u(b: bytes) -> int:
    return int.from_bytes(b, "big")


# Mode 01 PIDs: pid -> (key, name, unit, length, decode)
PIDS = {
    0x04: ("load", "Calculated engine load", "%", 1, lambda b: b[0] * 100 / 255),
    0x05: ("coolant", "Coolant temperature", "C", 1, lambda b: b[0] - 40),
    0x06: ("stft1", "Short term fuel trim B1", "%", 1, lambda b: b[0] / 1.28 - 100),
    0x07: ("ltft1", "Long term fuel trim B1", "%", 1, lambda b: b[0] / 1.28 - 100),
    0x0C: ("rpm_obd", "Engine speed", "rpm", 2, lambda b: _u(b) / 4),
    0x0D: ("speed", "Vehicle speed", "km/h", 1, lambda b: b[0]),
    0x0E: ("timing_obd", "Timing advance", "deg", 1, lambda b: b[0] / 2 - 64),
    0x0F: ("iat", "Intake air temperature", "C", 1, lambda b: b[0] - 40),
    0x10: ("maf", "Mass air flow", "g/s", 2, lambda b: _u(b) / 100),
    0x11: ("throttle", "Throttle position", "%", 1, lambda b: b[0] * 100 / 255),
    0x2F: ("fuel_level", "Fuel level", "%", 1, lambda b: b[0] * 100 / 255),
    0x33: ("baro", "Barometric pressure", "kPa", 1, lambda b: b[0]),
    0x42: ("ecu_volts", "Control module voltage", "V", 2, lambda b: _u(b) / 1000),
    0x43: ("abs_load", "Absolute load", "%", 2, lambda b: _u(b) * 100 / 255),
    0x44: ("lambda_cmd_obd", "Commanded equivalence ratio", "", 2, lambda b: _u(b) / 32768),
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

Group = tuple[str, int, list[int]]  # (group id, service, items) ; items: PIDs for 01, DIDs for 22 (max 3)

FAST: list[Group] = [
    ("f01", 0x01, [0x0C, 0x0D, 0x11, 0x04, 0x0E, 0x10]),       # rpm speed throttle load timing maf
    ("fboost", 0x22, [0x11F0, 0x1149, 0x11DD]),                  # boost act, boost cmd, map cmd
    ("fknock", 0x22, [0x10E2, 0x10E3, 0x10E4]),                  # knock candidates cyl 1-3
    ("fmix", 0x22, [0x10E5, 0xF449, 0x11EE]),                    # knock cand cyl 4, pedal, p before throttle
]
SLOW: list[Group] = [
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


def request_bytes(service: int, items: list[int]) -> bytes:
    if service == 0x22:
        return bytes([service, *(b for d in items for b in (d >> 8, d & 0xFF))])
    return bytes([service, *items])


def decode(service: int, items: list[int], resp: bytes) -> dict[str, float | str]:
    """Decode a positive response to one group request into {signal key: value}.
    Candidate DIDs decode to their raw hex string."""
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


def poll_cycle() -> Iterator[Group]:
    """Endless polling order: all FAST groups, then the next SLOW group, repeat."""
    i = 0
    while True:
        yield from FAST
        yield SLOW[i % len(SLOW)]
        i += 1


def signals_meta() -> list[dict]:
    sig = [{"key": k, "name": n, "unit": un, "source": f"01 {pid:02X}", "verified": "standard OBD"}
           for pid, (k, n, un, _, _) in PIDS.items()]
    sig += [{"key": d.key, "name": d.name, "unit": d.unit, "source": f"22 {d.did:04X}",
             "verified": d.verified, "note": d.note} for d in DID_BY_KEY.values()]
    sig += [{"key": k, "name": "candidate, raw hex", "unit": "raw", "source": f"22 {did:04X}",
             "verified": None} for did, k in CANDIDATES.items()]
    return sig


def plan_meta() -> dict:
    return {
        "groups": {g: {"service": f"{s:02X}", "items": [f"{x:02X}" if s == 1 else f"{x:04X}" for x in it],
                       "rate": "fast" if (g, s, it) in FAST else "slow"} for g, s, it in FAST + SLOW},
        "plan": "each cycle: all FAST groups, then the next SLOW group (round robin)",
    }
