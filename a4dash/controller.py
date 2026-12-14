"""App-level state machine, independent of the GUI toolkit.

    checking -> (all checks pass) -> live
             -> (a check fails)   -> precheck  -> auto-retry / Retry -> checking
    live     -> (adapter lost / car off) -> precheck (with a banner saying why)
    any      -> Open replay -> replay

One background thread owns every transition, so the UI only reads attributes and
queues commands; nothing serial ever runs in the web server's event loop.
"""

from __future__ import annotations

import queue
import threading
import time
from pathlib import Path

from a4dash.ports import candidate_ports
from a4dash.precheck import FAIL, STEPS, Check, run_checks
from a4dash.sources import LiveSource, ReplaySource, State, _Source

CHECKING, PRECHECK, LIVE, REPLAY = "checking", "precheck", "live", "replay"

RETRY_S = 5.0          # retry interval while the adapter/car isn't answering
PORT_POLL_S = 1.0      # how often to look for the USB port when it's missing


class Controller:
    def __init__(self, replay_speed: float = 1.0):
        self.state = State()
        self.replay_speed = replay_speed
        self.mode = CHECKING
        self.checks: list[Check] = [Check(k, n) for k, n in STEPS]
        self.checks_version = 0
        self.banner = ""
        self.auto_retry = True
        self.source: _Source | None = None
        self.port = ""
        self.cal_id = ""
        self.replay_dir: Path | None = None
        self._cmds: queue.Queue[tuple] = queue.Queue()
        self._shutdown = threading.Event()
        self._next_try: float | None = None
        self._failed: str | None = None
        self._thread = threading.Thread(target=self._loop, name="a4dash-controller", daemon=True)

    # -- commands from the UI (non-blocking) -----------------------------------
    def start(self, replay: Path | None = None) -> None:
        if replay:
            self._cmds.put(("replay", replay))
        self._thread.start()

    def retry(self) -> None:
        self._cmds.put(("retry",))

    def disconnect(self) -> None:
        self._cmds.put(("disconnect",))

    def open_replay(self, rec_dir: Path) -> None:
        self._cmds.put(("replay", rec_dir))

    def set_record(self, on: bool) -> None:
        if isinstance(self.source, LiveSource):
            self.source.want_record = on

    @property
    def recording_dir(self) -> Path | None:
        return self.source.recording_dir if isinstance(self.source, LiveSource) else None

    def shutdown(self) -> None:
        self._shutdown.set()
        self._cmds.put(("noop",))
        self._thread.join(6.0)
        self._stop_source()

    # -- internals --------------------------------------------------------------
    def _on_checks(self, checks: list[Check]) -> None:
        self.checks = checks
        self.checks_version += 1

    def _stop_source(self) -> None:
        src, self.source = self.source, None
        if src:
            src.stop()

    def _run_checks(self) -> None:
        self.mode = CHECKING
        res = run_checks(self._on_checks)
        self.port, self.cal_id = res.port, res.cal_id
        if self._shutdown.is_set() and res.elm:
            res.elm.close()
            return
        if res.ok:
            self.state.reset()
            self.banner = ""
            self.source = LiveSource(res.elm, self.state)
            self.source.start()
            self.mode = LIVE
            return
        self._failed = res.failed
        self.mode = PRECHECK
        # Always retry: even "access" can be a race with udev applying the dialout group
        # right after the port appears (a real permissions problem just keeps failing).
        self._next_try = time.monotonic() + RETRY_S

    def _start_replay(self, rec_dir: Path) -> None:
        self._stop_source()
        try:
            src = ReplaySource(rec_dir, self.state, self.replay_speed)
        except (OSError, ValueError) as e:
            self.banner = f"Can't open replay {rec_dir.name}: {e}"
            self.mode = PRECHECK
            return
        self.state.reset()
        self.replay_dir = rec_dir
        self.banner = ""
        self.source = src
        src.start()
        self.mode = REPLAY

    def _handle(self, cmd: tuple) -> None:
        match cmd:
            case ("retry",):
                self._stop_source()
                self.auto_retry = True
                self._run_checks()
            case ("disconnect",):
                self._stop_source()
                self.banner = "Disconnected. Press Retry to reconnect."
                self.auto_retry = False
                self.mode = PRECHECK
            case ("replay", rec_dir):
                self._start_replay(Path(rec_dir))

    def _loop(self) -> None:
        if self._cmds.empty():
            self._run_checks()
        while not self._shutdown.is_set():
            try:
                cmd = self._cmds.get(timeout=0.25)
            except queue.Empty:
                cmd = None
            if self._shutdown.is_set():
                break
            if cmd:
                self._handle(cmd)
                continue

            src = self.source
            if self.mode in (LIVE, REPLAY) and src is not None and not src.is_alive():
                self.source = None
                self.banner = src.reason or "Data source stopped."
                self.mode = PRECHECK
                self.auto_retry = True
                self._failed = None
                self._next_try = time.monotonic() + RETRY_S

            if self.mode == PRECHECK and self.auto_retry and self._next_try is not None:
                if self._failed == "port":
                    # cheap check: only rerun everything once the USB device shows up
                    if candidate_ports():
                        self._run_checks()
                    else:
                        self._next_try = time.monotonic() + PORT_POLL_S
                elif time.monotonic() >= self._next_try:
                    self._run_checks()

    @property
    def next_retry_in(self) -> float | None:
        if self.mode != PRECHECK or not self.auto_retry or self._next_try is None or self._failed == "port":
            return None
        return max(0.0, self._next_try - time.monotonic())

    @property
    def failed_check(self) -> Check | None:
        return next((c for c in self.checks if c.status == FAIL), None)
