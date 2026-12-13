"""Minimal ELM327 transport: exclusive port open, command/response, read-only guard."""

from __future__ import annotations

import fcntl
import os
import time

import serial

from a4dash.ports import diagnose_permission

# OBD / UDS services that only READ. Everything else (04 clear DTCs, 10 session,
# 27 security, 2E write, 2F I/O control, 31 routines, 34-37 flashing, ...) is refused.
READ_ONLY_SERVICES = {
    "01",  # current data
    "02",  # freeze frame
    "03",  # stored DTCs
    "07",  # pending DTCs
    "09",  # vehicle info (VIN, calibration ID)
    "0A",  # permanent DTCs
    "22",  # UDS ReadDataByIdentifier
}


class ForbiddenCommand(Exception):
    pass


class PortBusy(Exception):
    pass


# AT commands that would defeat the guard or change the adapter permanently:
# CAF0 = raw CAN frames (first byte becomes the length, so "021003" would pass as
# service 02 but actually request a diagnostic session); PP = programmable parameters.
FORBIDDEN_AT_PREFIXES = ("ATCAF0", "ATPP")


def check_read_only(cmd: str) -> None:
    c = cmd.replace(" ", "").upper()
    if c.startswith("AT"):
        if c.startswith(FORBIDDEN_AT_PREFIXES):
            raise ForbiddenCommand(f"refusing adapter command {cmd!r}")
        return
    if c[:2] not in READ_ONLY_SERVICES:
        raise ForbiddenCommand(f"refusing non-read-only request {cmd!r} (service {c[:2]})")


def open_port(port: str, baud: int = 38400) -> serial.Serial:
    """Open the adapter exclusively, so two tools can't fight over it."""
    try:
        return serial.Serial(port, baud, timeout=0.1, exclusive=True)
    except serial.SerialException as e:
        msg = str(e)
        if "Permission denied" in msg or getattr(e, "errno", None) == 13:
            raise PermissionError(diagnose_permission(port)) from e
        if "lock" in msg.lower() or "Resource temporarily unavailable" in msg:
            raise PortBusy(f"{port} is in use by another program (close other A4Dash tools).") from e
        raise


def lock_port(port: str) -> int:
    """Take the same exclusive lock pyserial's exclusive=True uses, without opening it
    as a serial port. For code that opens the port some other way (python-OBD).
    Keep the returned fd open for the whole session; os.close() releases it."""
    fd = os.open(port, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise PortBusy(f"{port} is in use by another program (close other A4Dash tools).") from None
    return fd


def send(ser: serial.Serial, cmd: str, timeout: float = 3.0) -> str:
    """Send a command, read until the '>' prompt, return cleaned response lines."""
    check_read_only(cmd)
    ser.reset_input_buffer()
    ser.write((cmd + "\r").encode("ascii"))
    ser.flush()
    buf = b""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        chunk = ser.read(ser.in_waiting or 1)
        if chunk:
            buf += chunk
            if b">" in buf:
                break
    text = buf.decode("ascii", errors="replace").replace(">", "")
    lines = [l.strip() for l in text.replace("\r", "\n").split("\n") if l.strip()]
    # drop the echo of our own command if echo is on
    if lines and lines[0].replace(" ", "").upper() == cmd.replace(" ", "").upper():
        lines = lines[1:]
    return "\n".join(lines)
