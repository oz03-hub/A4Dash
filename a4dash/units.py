"""Imperial display conversions and derived signals. Recordings stay metric."""

from __future__ import annotations

KPA_PER_PSI = 6.894757
STD_BARO_KPA = 101.3


def c_to_f(c: float) -> float:
    return c * 9 / 5 + 32


def kmh_to_mph(kmh: float) -> float:
    return kmh * 0.621371


def kpa_to_psi(kpa: float) -> float:
    return kpa / KPA_PER_PSI


def boost_psi(boost_act_kpa: float, baro_kpa: float | None) -> float:
    """Gauge boost: charge pressure (absolute) minus barometric pressure."""
    return kpa_to_psi(boost_act_kpa - (baro_kpa if baro_kpa is not None else STD_BARO_KPA))


def derive(values: dict, latest: dict) -> dict:
    """Signals computed from a fresh sample (`values`) plus the latest known values.
    Baro is a slow signal, so until it's read boost uses standard pressure."""
    out = {}
    if isinstance(values.get("boost_act"), (int, float)):
        baro = values.get("baro", latest.get("baro"))
        out["boost_psi"] = round(boost_psi(values["boost_act"], baro), 2)
    return out
