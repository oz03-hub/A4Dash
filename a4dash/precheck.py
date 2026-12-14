"""Step-by-step connection check: USB port -> permissions -> adapter -> car.

    uv run python -m a4dash.precheck      (or: a4dash --check)

Read-only: the only car traffic is 0100 (supported PIDs) and 0904 (calibration ID), sent
through Elm327, which enforces a4dash.elm.check_read_only.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field, replace

import serial

from a4dash.elm import PortBusy
from a4dash.ports import candidate_ports, diagnose_no_port, diagnose_permission
from a4dash.transport import Elm327, NegativeResponse, NoResponse

PENDING, RUNNING, OK, WARN, FAIL, SKIP = "pending", "running", "ok", "warn", "fail", "skip"

STEPS = (
    ("port", "Adapter USB port found"),
    ("access", "Port accessible (permissions)"),
    ("open", "Port free and opens"),
    ("adapter", "Adapter answers"),
    ("volts", "Battery voltage"),
    ("ecu", "Engine ECU answers"),
)

HINT_BUSY = "Another program has the adapter: close tools/record.py, did_scan.py, etc. (one tool at a time)."
HINT_GONE = "The port disappeared while opening it: replug the adapter's USB cable."
HINT_SILENT = "The adapter doesn't answer AT commands. The clone sometimes locks up: replug its USB cable."
HINT_ECU = ("The car didn't answer. Turn the ignition on (engine running or not).\n"
            "If it is on, check the adapter is pushed fully into the OBD port (under the dash, left of the column).")


@dataclass
class Check:
    key: str
    name: str
    status: str = PENDING
    detail: str = ""
    hint: str = ""


@dataclass
class PrecheckResult:
    checks: list[Check]
    elm: Elm327 | None = None  # open and ready when every check passed
    cal_id: str = ""
    port: str = ""

    @property
    def ok(self) -> bool:
        return self.elm is not None

    @property
    def failed(self) -> str | None:
        return next((c.key for c in self.checks if c.status == FAIL), None)


@dataclass
class _Run:
    on_update: Callable[[list[Check]], None] | None
    checks: list[Check] = field(default_factory=lambda: [Check(k, n) for k, n in STEPS])

    def set(self, key: str, status: str, detail: str = "", hint: str = "") -> None:
        for c in self.checks:
            if c.key == key:
                c.status, c.detail, c.hint = status, detail, hint
        if status == FAIL:  # everything after a failure is skipped
            after = False
            for c in self.checks:
                if after and c.status in (PENDING, RUNNING):
                    c.status = SKIP
                after = after or c.key == key
        if self.on_update:
            self.on_update([replace(c) for c in self.checks])


def run_checks(on_update: Callable[[list[Check]], None] | None = None, port: str | None = None) -> PrecheckResult:
    r = _Run(on_update)
    res = PrecheckResult(r.checks)

    r.set("port", RUNNING)
    ports = [port] if port else candidate_ports()
    if not ports:
        r.set("port", FAIL, "no /dev/ttyACM* or /dev/ttyUSB*", diagnose_no_port())
        return res
    port = ports[0]
    res.port = port
    r.set("port", OK, f"{port} -> {os.path.realpath(port)}")

    r.set("access", RUNNING)
    if not os.access(port, os.R_OK | os.W_OK):
        r.set("access", FAIL, "no read/write permission", diagnose_permission(port))
        return res
    r.set("access", OK, "read/write")

    r.set("open", RUNNING, "opening and initialising the adapter ...")
    try:
        elm = Elm327(port)
    except PermissionError as e:
        r.set("open", FAIL, "permission denied", str(e))
        return res
    except PortBusy as e:
        r.set("open", FAIL, str(e), HINT_BUSY)
        return res
    except (serial.SerialException, OSError) as e:
        r.set("open", FAIL, str(e), HINT_GONE)
        return res
    r.set("open", OK, "opened exclusively")

    def give_up(key: str, detail: str, hint: str) -> PrecheckResult:
        r.set(key, FAIL, detail, hint)
        try:
            elm.close()
        except Exception:
            pass
        return res

    step = "adapter"
    try:
        r.set("adapter", RUNNING)
        version = elm.version.strip()
        if "ELM" not in version.upper() and not elm.alive():
            return give_up("adapter", f"no answer (got {version!r})", HINT_SILENT)
        r.set("adapter", OK, version or "answers ATI")

        step = "volts"
        r.set("volts", RUNNING)
        rv = elm.at("ATRV")
        m = re.search(r"(\d+(?:\.\d+)?)\s*V", rv)
        if not m:
            r.set("volts", WARN, f"couldn't read voltage ({rv!r})")
        else:
            v = float(m.group(1))
            if v < 11.8:
                r.set("volts", WARN, f"{v:.1f} V", "Battery is low. Start the engine or don't stay on long.")
            else:
                r.set("volts", OK, f"{v:.1f} V ({'engine running' if v > 13.2 else 'engine off'})")

        step = "ecu"
        r.set("ecu", RUNNING)
        try:
            elm.request("0100", timeout=3.0)
        except NegativeResponse:
            pass  # a negative answer is still an answer
        except NoResponse as e:
            return give_up("ecu", str(e), HINT_ECU)
        try:
            raw = elm.request("0904", timeout=3.0)
            res.cal_id = raw[3:].decode("ascii", "replace").replace("\x00", " ").strip()
        except (NoResponse, NegativeResponse):
            pass
        r.set("ecu", OK, f"cal ID {res.cal_id}" if res.cal_id else "answers")
    except (serial.SerialException, OSError) as e:
        return give_up(step, str(e), HINT_GONE)

    res.elm = elm
    return res


SYMBOL = {PENDING: " ", RUNNING: "…", OK: "✓", WARN: "!", FAIL: "✗", SKIP: "-"}


def format_checks(checks: list[Check]) -> str:
    lines = []
    for c in checks:
        lines.append(f" {SYMBOL[c.status]}  {c.name:32} {c.detail}")
        if c.hint and c.status in (FAIL, WARN):
            lines += [f"      {h}" for h in c.hint.splitlines()]
    return "\n".join(lines)


def main() -> int:
    done: set[str] = set()

    def show(checks: list[Check]) -> None:
        for c in checks:
            if c.status not in (PENDING, RUNNING) and c.key not in done:
                done.add(c.key)
                print(format_checks([c]), flush=True)

    res = run_checks(show)
    if res.elm:
        res.elm.close()
    print("\nAll checks passed." if res.ok else "\nCheck failed.")
    return 0 if res.ok else 1


if __name__ == "__main__":
    sys.exit(main())
