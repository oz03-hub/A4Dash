"""Find the ELM327 USB serial port and explain common Linux problems."""

from __future__ import annotations

import glob
import grp
import os
import shutil


def candidate_ports() -> list[str]:
    """Return likely serial ports, stable /dev/serial/by-id names first."""
    ports: list[str] = []
    seen: set[str] = set()
    for pattern in ("/dev/serial/by-id/*", "/dev/ttyUSB*", "/dev/ttyACM*"):
        for p in sorted(glob.glob(pattern)):
            real = os.path.realpath(p)
            if real not in seen:
                seen.add(real)
                ports.append(p)
    return ports


def diagnose_no_port() -> str:
    lines = ["No USB serial port found (/dev/ttyUSB*, /dev/ttyACM*)."]
    lines.append("  - Is the adapter plugged into the laptop? Check `lsusb`.")
    if shutil.which("brltty") or os.path.exists("/usr/bin/brltty"):
        lines.append(
            "  - brltty is installed: it steals CH340/CH341 adapters (lsusb ID 1a86:7523)\n"
            "    and the tty disappears. Fix: `sudo apt remove brltty`, then replug."
        )
    lines.append("  - Check `sudo dmesg | tail -30` right after plugging in.")
    return "\n".join(lines)


def diagnose_permission(port: str) -> str:
    try:
        in_dialout = "dialout" in [g.gr_name for g in grp.getgrall() if os.getlogin() in g.gr_mem] or \
            grp.getgrnam("dialout").gr_gid in os.getgroups()
    except Exception:
        in_dialout = False
    msg = f"Permission denied opening {port}."
    if not in_dialout:
        msg += "\n  Fix: `sudo usermod -aG dialout $USER`, then log out and back in (or reboot)."
    else:
        msg += "\n  You're in dialout in /etc/group but this session doesn't have it yet: log out/in."
    return msg
