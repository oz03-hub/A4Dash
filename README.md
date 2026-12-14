# A4Dash

Dashboard / diagnostics / tuning tool for a 2016 Audi A4 B8.5 2.0 TFSI flex-fuel (US, quattro),
using a USB ELM327 adapter and Python.

## One-time setup (Ubuntu)

Python and uv are managed by [mise](https://mise.jdx.dev) (`mise.toml`); packages by uv (`pyproject.toml`, `uv.lock`).

```bash
sudo usermod -aG dialout $USER     # serial port access; log out/in afterwards
mise trust && mise install         # Python 3.13 + uv
uv sync                            # creates .venv (mise auto-activates it on cd)
```

Add a package: `uv add <name>`.

Plug the adapter into the laptop and check it shows up:

```bash
lsusb                 # look for 1a86:7523 (CH340), 0403:6001 (FTDI), 067b:2303 (PL2303)
ls -l /dev/ttyUSB* /dev/serial/by-id/
```

**CH340 adapter and no `/dev/ttyUSB0`?** `brltty` (braille display service) grabs it.
`sudo apt remove brltty`, then replug.

## Hooking up to the car

The OBD-II port is under the dash, left of the steering column, above the pedals.

1. **Ignition off**, plug the adapter into the OBD port, USB into the laptop.
2. `uv run tools/probe_adapter.py` — expect an `ELM327 v1.x` version and ~12 V.
3. **Ignition on** (engine off is fine), run it again — expect `RESULT: ECU answered`
   and protocol `ISO 15765-4 CAN 11-bit 500k`.
4. Start the engine: `uv run tools/read_basic.py` (add `--csv` to log).

Every probe run writes a log to `logs/`.

Don't leave the adapter plugged in with the car off for days — it draws from the battery.

## Dashboard

```bash
uv run a4dash                 # connection check, then live dashboard in a browser tab
uv run a4dash --replay        # play back the newest logs/rec_* session (or --replay logs/rec_...)
uv run a4dash --check         # connection check in the terminal only
```

Launch from anywhere with an alias (uses the venv's script, so mise/uv needn't be on PATH):

```bash
alias a4dash='~/Documents/A4Dash/.venv/bin/a4dash'
```

- Serves on `http://127.0.0.1:8765` only and opens a Firefox tab. Quit with the Quit button or Ctrl-C.
- **Connection check** before going live: USB port -> permissions -> port free -> adapter answers ->
  battery voltage -> engine ECU answers, each with a fix hint. It retries on its own (plug the
  adapter in or turn the ignition on and it goes live). "Open replay" works without the car.
- **Live**: tiles in imperial units (boost psi = charge pressure - baro, °F, mph, psi), 60 s boost
  and RPM trends; fast signals ~1.4 Hz, slow ones every ~5 s. Tiles grey out when stale, amber
  with "out of range" past a threshold. Knock candidates are shown raw and marked unverified.
- **Record** switch writes a `logs/rec_*` session (same format as `tools/record.py`, no snapshot).
- If the adapter locks up, is unplugged, or the car stops answering, it drops back to the checklist
  with the reason.

## Notes
- Everything here is read-only: no codes are cleared, nothing is written to any module.
- Standard OBD (Mode 01) gives the basics. Audi-specific data (real boost, knock retard per
  cylinder, LPFP/HPFP pressure, ECU ethanol estimate) needs manufacturer Mode 22 PIDs.
  That comes next.

## Tools
| Tool | What it does |
|---|---|
| `tools/probe_adapter.py` | Raw adapter + car link check, step by step |
| `tools/read_basic.py` | Live standard OBD values via python-OBD, DTC read, optional CSV |
| `tools/bench.py` | Request latency under different adapter settings |
| `tools/did_test.py` | ECU identification, Mode 22 timing, multi-DID requests via `a4dash.transport` |
| `tools/did_scan.py` | Finds every supported Mode 22 DID in given ranges |
| `tools/record.py` | Streaming recorder for dashboard development: `logs/rec_<time>/` |
| `a4dash` | The dashboard (see above); `uv run pytest` runs the tests |
| `tools/make_synthetic.py` | Writes a SYNTHETIC drive to `logs/rec_*_synthetic/` for UI work without the car (made-up values) |
| `tools/did_probe.py` | Tries candidate Mode 22 DIDs (boost, knock, fuel pressures, ...) and shows each formula's decode |

All tools lock the adapter port, so only one runs at a time.

## Adapter findings (USB "ELM327 v2.1" clone, Jieli chip, `/dev/ttyACM0`)
- ~70 ms per request no matter the ELM timing settings; each extra reply frame adds ~20-30 ms.
- So throughput comes from packing: up to 6 PIDs per Mode 01 request, several DIDs per Mode 22 request.
- Engine ECU: `EV_ECM20TFS011`, part `8K5907115Q`, SW `0003`. Mode 22 works in the default session
  and accepts multiple DIDs per request.

ECU family: Bosch MED17.1 (EA888 Gen2). No DID list is verified for it, so `did_probe.py` tests
candidates taken from related VAG ECUs (bri3d/VW_Flash Simos18 list, OBDb Audi-A5/Q5).
