"""Write a recording session to logs/rec_<time>/ (the format tools/record.py documents).

  meta.json       adapter, ECU identification, every signal, the request groups and plan
  samples.jsonl   one line per request: {"t", "wall", "group", "ms", "raw", "v"} or {..., "err"}
  events.jsonl    start/stop, errors, adapter lock-ups
  (snapshot.csv is written by tools/record.py only)
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from a4dash.signals import plan_meta, signals_meta
from a4dash.transport import Elm327, NegativeResponse, NoResponse

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"

IDENT_REQUESTS = (("22F187", "part_number"), ("22F189", "sw_version"), ("22F191", "hw_number"),
                  ("22F19E", "odx_file"), ("22F1A2", "odx_version"), ("0904", "calibration_id"))


def read_ident(elm: Elm327) -> dict[str, str]:
    ident = {}
    for req, key in IDENT_REQUESTS:
        try:
            r = elm.request(req, timeout=5.0)
            ident[key] = r[3:].decode("ascii", "replace").replace("\x00", " ").strip()
        except (NoResponse, NegativeResponse) as e:
            ident[key] = f"error: {e}"
    return ident


def list_recordings() -> list[Path]:
    """Recording dirs that have samples, newest first."""
    return sorted((p for p in LOGS.glob("rec_*") if (p / "samples.jsonl").exists()), reverse=True)


class Recording:
    def __init__(self, root: Path = LOGS):
        self.dir = root / f"rec_{datetime.now():%Y%m%d_%H%M%S}"
        self.dir.mkdir(parents=True)
        self.t0 = time.monotonic()
        self._events = (self.dir / "events.jsonl").open("w")
        self._samples = None
        self._last_flush = 0.0

    def rel_t(self) -> float:
        return round(time.monotonic() - self.t0, 3)

    def write_meta(self, elm: Elm327) -> None:
        meta = {
            "created": datetime.now().isoformat(timespec="seconds"),
            "vehicle": "2016 Audi A4 B8.5 2.0 TFSI flex fuel (US), quattro",
            "adapter": {"version": elm.version, "port": elm.port,
                        "notes": "USB ELM327 v2.1 clone; ~70 ms/request, max 7-byte requests (3 DIDs), "
                                 "20 ms gap needed between requests"},
            "ecu": {"family": "Bosch MED17.1 (EA888 Gen2)", **read_ident(elm)},
            "signals": signals_meta(),
            **plan_meta(),
            "units": "metric (kPa absolute, C, km/h); boost gauge = boost_act - baro",
        }
        (self.dir / "meta.json").write_text(json.dumps(meta, indent=2))

    def event(self, kind: str, **kw) -> None:
        self._events.write(json.dumps({"t": self.rel_t(), "wall": round(time.time(), 3),
                                       "event": kind, **kw}) + "\n")
        self._events.flush()

    def sample(self, rec: dict) -> None:
        if self._samples is None:
            self._samples = (self.dir / "samples.jsonl").open("w")
        self._samples.write(json.dumps(rec) + "\n")
        now = time.monotonic()
        if now - self._last_flush > 0.5:
            self._samples.flush()
            self._last_flush = now

    def close(self) -> None:
        if self._samples is not None:
            self._samples.close()
        self._events.close()
