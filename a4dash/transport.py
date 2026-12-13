"""ELM327 transport for the engine ECU (CAN 11-bit 500k, 7E0 -> 7E8).

Design notes (from tools/bench.py on the car's v2.1 clone, 2026-12-13):
- ~70 ms per reply frame-burst regardless of ATST/ATAT/response count, so we
  don't bother tuning those; throughput comes from packing PIDs per request.
- Headers are turned on (ATH1) and ISO-TP frames reassembled here, because the
  clone numbers multi-frame lines inconsistently.
- The ECU may answer 7F <svc> 78 ("response pending") before the real answer.
- Late replies can leak into the next read, so every reply is matched against
  the request (service + 0x40 and PID/DID echo); anything else is discarded.

Read-only: every request passes a4dash.elm.check_read_only.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import TextIO

from a4dash.elm import check_read_only, open_port
from a4dash.ports import candidate_ports

ECU_TX = "7E0"
ECU_RX = "7E8"
ADAPTER_ERRORS = ("NO DATA", "STOPPED", "ERROR", "UNABLE", "BUFFER FULL", "BUS INIT", "?")


class NoResponse(Exception):
    pass


class NegativeResponse(Exception):
    def __init__(self, service: int, nrc: int):
        self.service, self.nrc = service, nrc
        super().__init__(f"negative response to service {service:02X}: NRC {nrc:02X} ({NRC.get(nrc, '?')})")


NRC = {
    0x10: "general reject", 0x11: "service not supported", 0x12: "sub-function not supported",
    0x13: "bad length/format", 0x14: "response too long", 0x22: "conditions not correct",
    0x31: "request out of range", 0x33: "security access denied", 0x78: "response pending",
    0x7E: "not supported in active session", 0x7F: "service not supported in active session",
}


class IsoTpAssembler:
    """Reassemble ISO-TP messages from ELM lines like '7E8 10 14 49 02 01 ...' (ATS0: no spaces)."""

    def __init__(self, rx_id: str):
        self.rx_id = rx_id.upper()
        self.buf: bytearray | None = None
        self.expected = 0

    def feed(self, line: str) -> bytes | None:
        s = line.replace(" ", "").upper()
        if len(s) < 5 or not s.startswith(self.rx_id):
            return None
        try:
            frame = bytes.fromhex(s[3:] if len(s[3:]) % 2 == 0 else s[3:-1])
        except ValueError:
            return None
        if not frame:
            return None
        kind = frame[0] >> 4
        if kind == 0:  # single frame
            n = frame[0] & 0x0F
            self.buf = None
            return bytes(frame[1 : 1 + n])
        if kind == 1:  # first frame
            self.expected = ((frame[0] & 0x0F) << 8) | frame[1]
            self.buf = bytearray(frame[2:])
        elif kind == 2 and self.buf is not None:  # consecutive frame
            self.buf += frame[1:]
        else:
            return None
        if self.buf is not None and len(self.buf) >= self.expected:
            msg = bytes(self.buf[: self.expected])
            self.buf = None
            return msg
        return None


def _matches(req: bytes, resp: bytes) -> bool:
    """Positive response to *this* request? service+0x40 and the PID/DID echo."""
    if not resp or resp[0] != req[0] + 0x40:
        return False
    svc = req[0]
    if svc in (0x01, 0x09):
        return len(resp) >= 2 and resp[1] == req[1]
    if svc == 0x22:
        return len(resp) >= 3 and resp[1:3] == req[1:3]
    return True


# Minimum pause between the adapter's prompt and our next command. Without it the
# clone dropped ~1% of requests and then locked up for good (did_scan, 2026-12-13);
# with 20 ms it handled 1000+ requests with no drops.
MIN_GAP_S = 0.020


class Elm327:
    def __init__(self, port: str | None = None, trace: bool = False):
        if port is None:
            ports = candidate_ports()
            if not ports:
                raise NoResponse("no adapter port found")
            port = ports[0]
        self.port = port
        self.ser = open_port(port)
        self._last_rx = 0.0
        self.trace: TextIO | None = None
        if trace:
            root = Path(__file__).resolve().parent.parent / "logs"
            root.mkdir(exist_ok=True)
            self.trace_path = root / f"trace_{datetime.now():%Y%m%d_%H%M%S}.txt"
            self.trace = self.trace_path.open("w")
        self._init_adapter()

    # -- low level -------------------------------------------------------
    def _log(self, direction: str, text: str) -> None:
        if self.trace:
            self.trace.write(f"{time.time():.3f} {direction} {text!r}\n")
            self.trace.flush()

    def _write(self, cmd: str) -> None:
        check_read_only(cmd)
        wait = MIN_GAP_S - (time.monotonic() - self._last_rx)
        if wait > 0:
            time.sleep(wait)
        self.ser.reset_input_buffer()
        self._log("TX", cmd)
        self.ser.write((cmd + "\r").encode("ascii"))
        self.ser.flush()

    def _read_until_prompt(self, timeout: float) -> tuple[str, bool]:
        """Read until '>' or timeout. Returns (text, saw_prompt)."""
        buf = b""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            chunk = self.ser.read(self.ser.in_waiting or 1)
            if chunk:
                buf += chunk
                if b">" in buf:
                    break
        self._last_rx = time.monotonic()
        text = buf.decode("ascii", errors="replace")
        self._log("RX", text)
        return text.replace(">", ""), b">" in buf

    def at(self, cmd: str, timeout: float = 1.0) -> str:
        self._write(cmd)
        text, _ = self._read_until_prompt(timeout)
        lines = [l.strip() for l in text.replace("\r", "\n").split("\n") if l.strip()]
        if lines and lines[0].replace(" ", "").upper() == cmd.replace(" ", "").upper():
            lines = lines[1:]
        return "\n".join(lines)

    def alive(self, timeout: float = 1.0) -> bool:
        """Does the adapter still answer a plain AT command? (The clone sometimes locks up.)"""
        return "ELM" in self.at("ATI", timeout).upper()

    def _init_adapter(self) -> None:
        self.ser.write(b"\r\r")
        time.sleep(0.3)
        self.version = self.at("ATZ", 4.0) or self.at("ATI")
        for c in ("ATE0", "ATL0", "ATS0", "ATH1", "ATCAF1", "ATSP6",
                  f"ATSH{ECU_TX}", f"ATCRA{ECU_RX}", "ATAT1", "ATST32"):
            self.at(c)

    # -- requests --------------------------------------------------------
    def request(self, data: bytes | str, timeout: float = 2.0) -> bytes:
        """Send one request to the engine ECU, return the matching positive response."""
        req = bytes.fromhex(data) if isinstance(data, str) else data
        if len(req) > 7:
            # The clone can't send multi-frame requests: it silently truncates to 7 bytes
            # (seen on the car: 22 + 4 DIDs came back with only 3). So max 3 DIDs per 22 request.
            raise ValueError(f"request {req.hex()} is {len(req)} bytes; this adapter sends at most 7")
        cmd = req.hex().upper()
        self._write(cmd)
        asm = IsoTpAssembler(ECU_RX)
        deadline = time.monotonic() + timeout
        pending = False
        discarded = False
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise NoResponse(f"{cmd}: timeout" + (" after response-pending" if pending else ""))
            text, prompt = self._read_until_prompt(left)
            for line in text.replace("\r", "\n").split("\n"):
                line = line.strip()
                if not line:
                    continue
                if any(e in line.upper() for e in ADAPTER_ERRORS) and not pending:
                    raise NoResponse(f"{cmd}: {line}")
                msg = asm.feed(line)
                if msg is None:
                    continue
                if msg[0] == 0x7F and len(msg) >= 3 and msg[1] == req[0]:
                    if msg[2] == 0x78:
                        pending = True
                        continue
                    raise NegativeResponse(req[0], msg[2])
                if _matches(req, msg):
                    return msg
                discarded = True
                self._log("--", f"discarded stale/unmatched {msg.hex()}")
            # Prompt seen without our answer. Keep listening (until the deadline) if the ECU
            # said "pending", if that prompt belonged to a stale reply, or if nothing came at
            # all (the clone sometimes prompts before a slow reply). Otherwise give up.
            if prompt and not (pending or discarded or not text.strip()):
                raise NoResponse(f"{cmd}: no matching reply in {text.strip()!r}")

    def query_pids(self, pids: list[int], lengths: dict[int, int]) -> dict[int, bytes]:
        """Mode 01 with up to 6 PIDs in one request. lengths: data bytes per PID."""
        if not 1 <= len(pids) <= 6:
            raise ValueError("1-6 PIDs per request")
        resp = self.request(bytes([0x01, *pids]))
        out, i = {}, 1
        while i < len(resp):
            pid = resp[i]
            n = lengths.get(pid)
            if n is None or i + 1 + n > len(resp):
                break
            out[pid] = resp[i + 1 : i + 1 + n]
            i += 1 + n
        return out

    def read_did(self, did: int, timeout: float = 2.0) -> bytes:
        """UDS 22: return the data bytes of one DID (without the 62 xx xx echo)."""
        return self.request(bytes([0x22, did >> 8, did & 0xFF]), timeout)[3:]

    def close(self) -> None:
        try:
            self.at("ATD")
        finally:
            self.ser.close()
            if self.trace:
                self.trace.close()
