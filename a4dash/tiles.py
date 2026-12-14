"""What the dashboard shows: tiles grouped in sections, in imperial units, with help text."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from a4dash.dids import BY_KEY as DID_BY_KEY
from a4dash.signals import CANDIDATES, PIDS
from a4dash.units import c_to_f, kmh_to_mph, kpa_to_psi

_PID_BY_KEY = {v[0]: pid for pid, v in PIDS.items()}
_CAND_BY_KEY = {k: did for did, k in CANDIDATES.items()}
_DERIVED_SOURCE = {"boost_psi": "Calculated: charge pressure (Mode 22 DID 11F0) minus barometric pressure "
                                "(Mode 01 PID 33)."}
_VERIFIED_TEXT = {"idle": "checked against a reference at warm idle", "range": "plausible at idle, not yet "
                  "checked under load", None: "name from OBDb only, not yet checked"}


def _hex_int(v: float | str) -> float:
    return int(v, 16) if isinstance(v, str) else v


@dataclass(frozen=True)
class Tile:
    key: str                        # signal key in State (metric, as recorded)
    label: str
    unit: str
    fmt: str = ".0f"
    conv: Callable[[float], float] | None = None   # metric -> display
    warn_above: float | None = None                 # in display units
    warn_below: float | None = None
    verified: bool = True
    help: str = ""                                  # shown by the tile's "?" button

    def display(self, value: float | str) -> tuple[str, bool]:
        """(text, warn) for a raw State value."""
        try:
            v = self.conv(value) if self.conv else float(value)
        except (TypeError, ValueError):
            return str(value), False
        warn = (self.warn_above is not None and v > self.warn_above) or \
               (self.warn_below is not None and v < self.warn_below)
        return format(v, self.fmt), warn

    @property
    def source(self) -> str:
        """Where the value comes from and how far it's been verified."""
        if self.key in _DERIVED_SOURCE:
            return _DERIVED_SOURCE[self.key]
        if self.key in _PID_BY_KEY:
            return f"Standard OBD: Mode 01 PID {_PID_BY_KEY[self.key]:02X}."
        if self.key in DID_BY_KEY:
            d = DID_BY_KEY[self.key]
            return f"Audi-specific: Mode 22 DID {d.did:04X}, {_VERIFIED_TEXT.get(d.verified, d.verified)}."
        if self.key in _CAND_BY_KEY:
            return f"Mode 22 DID {_CAND_BY_KEY[self.key]:04X}: unidentified candidate, raw byte."
        return ""

    @property
    def warn_text(self) -> str:
        parts = []
        if self.warn_below is not None:
            parts.append(f"below {self.warn_below:g} {self.unit}")
        if self.warn_above is not None:
            parts.append(f"above {self.warn_above:g} {self.unit}")
        return ("Turns amber " + " or ".join(parts) + " (placeholder threshold).") if parts else ""


SECTIONS: list[tuple[str, list[Tile]]] = [
    ("Power", [
        Tile("boost_psi", "Boost", "psi", ".1f", help=(
            "Turbo boost above atmospheric pressure. About 0 at idle and light cruise (this sensor sits "
            "before the throttle, so it doesn't show vacuum). Climbs under load; a stock 2.0 TFSI peaks "
            "at roughly 13-17 psi.")),
        Tile("rpm_obd", "RPM", "rpm", ".0f", warn_above=6500, help=(
            "Engine speed in revolutions per minute. About 700 at warm idle; redline is about 6,500.")),
        Tile("timing_obd", "Timing", "°", ".1f", help=(
            "Ignition timing advance: how many degrees before top dead center the spark fires. Higher is "
            "more efficient. It drops under boost, and drops further when the ECU detects knock.")),
        Tile("load", "Load", "%", ".0f", help=(
            "Calculated engine load: how much air the engine is taking in compared with the most it "
            "could take at this RPM. About 10-20 % at idle; near 100 % at full throttle.")),
        Tile("throttle", "Throttle", "%", ".0f", help=(
            "Throttle plate opening. Reads about 11 % at idle because the sensor never reads 0; "
            "about 85 % is wide open.")),
        Tile("speed", "Speed", "mph", ".0f", conv=kmh_to_mph, help=(
            "Vehicle speed as the engine computer sees it (sent in km/h, shown in mph).")),
    ]),
    ("Fuel", [
        Tile("lpfp_act", "LPFP", "psi", ".0f", conv=kpa_to_psi, warn_below=60, help=(
            "Low-pressure fuel pump: the in-tank pump's actual output, feeding the engine's high-pressure "
            "pump. It should track LPFP cmd (about 87 psi). If it sags well below the command under "
            "load, the pump can't keep up.")),
        Tile("lpfp_cmd", "LPFP cmd", "psi", ".0f", conv=kpa_to_psi, help=(
            "The low-pressure fuel pressure the ECU is asking for. Compare it with LPFP actual.")),
        Tile("rail_p", "Rail", "psi", ".0f", conv=kpa_to_psi, help=(
            "High-pressure fuel rail feeding the direct injectors. About 550-600 psi at idle, rising to "
            "the low thousands of psi under load.")),
        Tile("ethanol", "Ethanol", "%", ".0f", help=(
            "The ECU's estimate of ethanol in the fuel (flex fuel). About 10 % on pump gas (E10), up to "
            "about 85 % on E85. After a fill-up it changes slowly while the ECU relearns.")),
        Tile("lambda_cmd", "Lambda cmd", "λ", ".3f", help=(
            "Commanded air-fuel mixture as lambda: 1.000 is the chemically ideal mix for whatever fuel "
            "blend is in the tank; below 1 is richer. The ECU goes rich (about 0.8) at full load to keep "
            "things cool. This is the target, not a measured value.")),
        Tile("stft1", "STFT", "%", "+.1f", warn_above=10, warn_below=-10, help=(
            "Short-term fuel trim: the ECU's instant correction from the oxygen sensor. Positive means "
            "it's adding fuel (the mix was lean); negative means removing. Normally jumps around within "
            "about ±5 %.")),
        Tile("ltft1", "LTFT", "%", "+.1f", warn_above=10, warn_below=-10, help=(
            "Long-term fuel trim: the correction the ECU has learned over time. Within about ±10 % is "
            "normal. A large positive value, especially at idle, can point to an air leak after the "
            "air-flow sensor or weak fuel delivery.")),
    ]),
    ("Temps & electrical", [
        Tile("coolant", "Coolant", "°F", ".0f", conv=c_to_f, warn_above=230, help=(
            "Engine coolant temperature. Normal when warm is about 190-220 °F; it runs hotter on light "
            "cruise and cooler under load, as the thermostat intends.")),
        Tile("oil_temp", "Oil", "°F", ".0f", conv=c_to_f, warn_above=280, help=(
            "Engine oil temperature. It warms up more slowly than coolant; about 200-250 °F is typical "
            "once fully warm. Wait for it to warm up before driving hard.")),
        Tile("iat", "Intake air", "°F", ".0f", conv=c_to_f, warn_above=158, help=(
            "Temperature of the air entering the engine, after the intercooler. It rises when idling in "
            "heat (heat soak) and during repeated pulls. Hot air means less power, and the ECU pulls "
            "timing.")),
        Tile("ambient", "Ambient", "°F", ".0f", conv=c_to_f, help="Outside air temperature."),
        Tile("ecu_volts", "Voltage", "V", ".1f", warn_below=12.0, help=(
            "Supply voltage at the engine computer, about equal to the battery's. Engine running: "
            "about 13.5-14.7 V (alternator charging). Engine off: about 12.2-12.7 V.")),
        Tile("fuel_level", "Fuel level", "%", ".0f", warn_below=10, help="Fuel tank level."),
    ]),
    ("Unverified: knock retard candidates", [
        Tile(f"cand_10E{n}", f"Cyl {n - 1}? (10E{n})", "raw", ".0f", conv=_hex_int, warn_above=0, verified=False,
             help=(f"Probably the timing pulled by knock control on cylinder {n - 1} (a guess from "
                   "community DID lists, not confirmed on this car). Raw number, scale unknown; 0 at "
                   "idle. If it rises during hard acceleration while Timing drops, the guess is right."))
        for n in range(2, 6)
    ]),
]

STALE_S = 10.0  # slow signals refresh every ~5 s
