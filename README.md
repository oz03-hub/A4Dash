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
| `tools/did_probe.py` | Tries candidate Mode 22 DIDs (boost, knock, fuel pressures, ...) and shows each formula's decode |

All tools lock the adapter port, so only one runs at a time.

## Adapter findings (USB "ELM327 v2.1" clone, Jieli chip, `/dev/ttyACM0`)
- ~70 ms per request no matter the ELM timing settings; each extra reply frame adds ~20-30 ms.
- So throughput comes from packing: up to 6 PIDs per Mode 01 request, several DIDs per Mode 22 request.
- Engine ECU: `EV_ECM20TFS011`, part `8K5907115Q`, SW `0003`. Mode 22 works in the default session
  and accepts multiple DIDs per request.

ECU family: Bosch MED17.1 (EA888 Gen2). No DID list is verified for it, so `did_probe.py` tests
candidates taken from related VAG ECUs (bri3d/VW_Flash Simos18 list, OBDb Audi-A5/Q5).
