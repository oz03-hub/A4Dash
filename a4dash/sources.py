"""Data sources for the dashboard: one reader thread feeding a shared State.

LiveSource polls the car through one Elm327 (all serial I/O stays on its thread).
ReplaySource plays a logs/rec_* session back at its recorded pace, looping.
Both produce {signal key: value} updates, so the UI doesn't care which one runs.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from pathlib import Path

import serial

from a4dash.recording import LOGS, Recording
from a4dash.signals import decode, poll_cycle, request_bytes
from a4dash.transport import Elm327, NegativeResponse, NoResponse
from a4dash.units import derive

HISTORY_S = 120.0
MAX_CONSECUTIVE_ERRORS = 10


class State:
    """Latest values + short history, keyed by signal. Written by one source thread,
    read by UI timers (any number of browser tabs)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.latest: dict[str, tuple[float, float | str]] = {}
            self.history: dict[str, deque[tuple[float, float]]] = {}
            self.req_times: deque[float] = deque(maxlen=200)
            self.n_ok = 0
            self.n_err = 0
            self.last_err = ""
            self._t = 0.0          # source time of the newest sample
            self._mono = time.monotonic()

    def update(self, t: float, values: dict) -> None:
        with self.lock:
            values = {**values, **derive(values, {k: v for k, (_, v) in self.latest.items()})}
            for k, v in values.items():
                self.latest[k] = (t, v)
                if isinstance(v, (int, float)):
                    h = self.history.setdefault(k, deque())
                    h.append((t, v))
                    while h and h[0][0] < t - HISTORY_S:
                        h.popleft()
            self._tick(t)
            self.n_ok += 1

    def error(self, t: float, msg: str) -> None:
        with self.lock:
            self._tick(t)
            self.n_err += 1
            self.last_err = msg

    def _tick(self, t: float) -> None:
        self._t, self._mono = t, time.monotonic()
        self.req_times.append(self._mono)

    def now(self) -> float:
        """Current time on the source's clock (seconds since it started)."""
        with self.lock:
            return self._t + (time.monotonic() - self._mono)

    def req_rate(self, window: float = 5.0) -> float:
        with self.lock:
            cutoff = time.monotonic() - window
            return sum(1 for x in self.req_times if x >= cutoff) / window

    def snapshot(self) -> dict[str, tuple[float, float | str]]:
        with self.lock:
            return dict(self.latest)

    def series(self, key: str, since: float) -> list[tuple[float, float]]:
        with self.lock:
            return [p for p in self.history.get(key, ()) if p[0] >= since]


class _Source(threading.Thread):
    def __init__(self, state: State, name: str):
        super().__init__(name=name, daemon=True)
        self.state = state
        self._halt = threading.Event()
        self.reason = ""  # why it ended on its own ("" = still running or stopped by request)

    def stop(self, timeout: float = 3.0) -> None:
        self._halt.set()
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout)


class LiveSource(_Source):
    def __init__(self, elm: Elm327, state: State, rec_root: Path = LOGS):
        super().__init__(state, "a4dash-live")
        self.elm = elm
        self.rec_root = rec_root
        self.want_record = False
        self.recording: Recording | None = None

    @property
    def recording_dir(self) -> Path | None:
        rec = self.recording
        return rec.dir if rec else None

    def _sync_recording(self) -> None:
        # Recording setup reads ECU ident over serial, so it happens here on the reader thread.
        if self.want_record and self.recording is None:
            rec = Recording(self.rec_root)
            rec.write_meta(self.elm)
            rec.event("stream_start", source="dashboard")
            self.recording = rec
        elif not self.want_record and self.recording is not None:
            self._close_recording()

    def _close_recording(self, why: str = "") -> None:
        rec, self.recording = self.recording, None
        if rec:
            if why:
                rec.event(why)
            rec.event("stream_stop")
            rec.close()

    def run(self) -> None:
        t0 = time.monotonic()
        consecutive = 0
        cycle = poll_cycle()
        try:
            while not self._halt.is_set():
                self._sync_recording()
                gid, svc, items = next(cycle)
                ts = time.monotonic()
                rec = {"t": 0.0, "wall": round(time.time(), 3), "group": gid}
                try:
                    resp = self.elm.request(request_bytes(svc, items))
                    rec["ms"] = round((time.monotonic() - ts) * 1000, 1)
                    rec["raw"] = resp.hex()
                    rec["v"] = decode(svc, items, resp)
                    self.state.update(ts - t0, rec["v"])
                    consecutive = 0
                except (NoResponse, NegativeResponse) as e:
                    rec["ms"] = round((time.monotonic() - ts) * 1000, 1)
                    rec["err"] = str(e)
                    self.state.error(ts - t0, str(e))
                    consecutive += 1
                    if isinstance(e, NoResponse) and not self.elm.alive():
                        self.reason = "Adapter locked up: replug its USB cable."
                if self.recording:
                    rec["t"] = round(ts - self.recording.t0, 3)
                    self.recording.sample(rec)
                if self.reason:
                    break
                if consecutive >= MAX_CONSECUTIVE_ERRORS:
                    self.reason = f"{consecutive} errors in a row: car switched off? ({rec.get('err', '')})"
                    break
        except (serial.SerialException, OSError) as e:
            self.reason = f"Adapter disconnected ({e})."
        except Exception as e:  # keep the app alive, show what happened
            self.reason = f"Reader crashed: {e!r}"
        finally:
            self._close_recording("adapter_lost" if self.reason else "")
            try:
                self.elm.close()
            except Exception:
                try:
                    self.elm.ser.close()
                except Exception:
                    pass


def load_samples(rec_dir: Path) -> list[dict]:
    rows = []
    with (rec_dir / "samples.jsonl").open() as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass  # e.g. last line cut off by a crash
    rows.sort(key=lambda r: r["t"])
    return rows


class ReplaySource(_Source):
    def __init__(self, rec_dir: Path, state: State, speed: float = 1.0, loop: bool = True):
        super().__init__(state, "a4dash-replay")
        self.rec_dir = rec_dir
        self.speed = speed
        self.loop = loop
        self.rows = load_samples(rec_dir)
        if not self.rows:
            raise ValueError(f"{rec_dir} has no samples")

    def run(self) -> None:
        first = self.rows[0]["t"]
        duration = self.rows[-1]["t"] - first + 1.0
        offset = 0.0
        while not self._halt.is_set():
            start = time.monotonic()
            for r in self.rows:
                rel = r["t"] - first
                wait = start + rel / self.speed - time.monotonic()
                if wait > 0 and self._halt.wait(wait):
                    return
                if "v" in r:
                    self.state.update(offset + rel, r["v"])
                else:
                    self.state.error(offset + rel, r.get("err", "error"))
            if not self.loop:
                self.reason = "Replay finished."
                return
            offset += duration
