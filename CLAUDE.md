# A4Dash

Dashboard / diagnostics / (later) tuning app for a 2016 Audi A4 B8.5 2.0 TFSI flex fuel (US, quattro).
Python 3.13 via mise, packages via uv (`uv run ...`, `uv add ...`). Linux laptop, USB ELM327.

## Hard rules
- **Read-only.** All car traffic goes through `a4dash/elm.check_read_only` (services 01 02 03 07 09 0A 22 + AT,
  no ATCAF0/ATPP). Never add clearing, session changes, security access, writes, routines or flashing
  without the user explicitly asking.
- One tool at a time on the adapter: ports are locked (`exclusive=True` / `lock_port`).

## Adapter (USB "ELM327 v2.1" clone, Jieli 4c4a:4155, /dev/ttyACM0, CDC-ACM so baud is irrelevant)
- ~70 ms per request regardless of ATST/ATAT/response-count; +~25 ms per extra reply frame.
- Max 7-byte requests (no multi-frame TX): Mode 01 up to 6 PIDs, Mode 22 up to 3 DIDs per request.
- Needs a 20 ms gap after each prompt (`transport.MIN_GAP_S`) or it drops requests then locks up
  (recovery: replug USB). `Elm327.alive()` detects a lock-up.
- NRC 31 replies take ~140 ms; positive single-frame ~70 ms.

## ECU
Bosch MED17.1, EA888 Gen2 (probably CPMB). ODX `EV_ECM20TFS011` v001005, part 8K5907115Q, HW 8K2907115L,
SW 0003, cal ID `8K5115Q 0003AVCB`. CAN 11-bit 500k, engine 7E0/7E8 (transmission 7E9 also answers broadcasts).
Mode 22 works in the default session; ECU accepts multiple DIDs per request.
Mode 01 lacks MAP (0B) - boost only via Mode 22 (`11F0`). Standard PIDs supported: 41 (see logs).
324 Mode 22 DIDs exist in 1000-13FF + F400-F4FF (none in 0200-02FF); F4xx mirror Mode 01 PIDs.
Verified/candidate DIDs with formulas: `a4dash/dids.py`. Simos18 DIDs (2xxx/39xx) are NOT supported.

## Code map
- `a4dash/transport.py` - `Elm327`: headers on, own ISO-TP reassembly, 7F xx 78 handling, reply/request
  matching (stale replies discarded), `request()`, `query_pids()`, `read_did()`, optional raw trace.
- `a4dash/dids.py` - DID table (key, unit, decoder, verified status) + list of unidentified candidates.
- `a4dash/signals.py` - Mode 01 PIDs, candidate DIDs, FAST/SLOW polling plan, `decode()`, `poll_cycle()`.
  Shared by the recorder and the dashboard; data is keyed by signal key, not group.
- `a4dash/recording.py` - `Recording` writer for `logs/rec_<time>/` (meta.json, samples.jsonl, events.jsonl).
- `tools/record.py` - streaming recorder (adds snapshot.csv of all 324 DIDs).
- Dashboard (`a4dash` console script, NiceGUI on 127.0.0.1:8765, opens a browser tab):
  `precheck.py` staged connection check (also `a4dash --check`), `controller.py` state machine
  (checking/precheck/live/replay, auto-retry; GUI-independent), `sources.py` `State` + `LiveSource`
  (the only thread touching the adapter) + `ReplaySource`, `units.py` imperial + derived boost psi,
  `tiles.py` what's shown, `app.py` the page. Updates every 1-2 s are fine for the user.
- Tests: `uv run pytest` (decode regression against recordings, fake-adapter live/record/failure,
  controller flow).
- `tools/probe_adapter.py`, `read_basic.py` (python-OBD), `bench.py`, `did_test.py`, `did_probe.py`,
  `did_scan.py` - bring-up/diagnostic tools; their findings are summarised above.

## Next
Dashboard draft done (needs its first on-car run: precheck with adapter, live, Record -> replay).
Identify candidate DIDs (knock retard 10E2-10E5?, boost cmd 1149 scaling) from a recorded drive.
Adapter is the throughput bottleneck (~10-20 values/s per fast signal set); an STN-based adapter would help.
