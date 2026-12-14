"""A4Dash dashboard: connection check, then live tiles + trend charts in a browser tab.

    a4dash                    check the adapter/car, then go live
    a4dash --replay [DIR]     play back a logs/rec_* session (newest if DIR omitted)
    a4dash --check            run the connection check in the terminal only

Serves on 127.0.0.1 only. Read-only, like everything in A4Dash.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from a4dash.controller import CHECKING, LIVE, PRECHECK, REPLAY, Controller
from a4dash.precheck import FAIL, OK, PENDING, RUNNING, SKIP, WARN
from a4dash.recording import list_recordings
from a4dash.tiles import SECTIONS, STALE_S

# Dark palette (dataviz reference instance): surfaces, inks, series, status.
PAGE_BG, CARD_BG = "#0b0b0b", "#191919"
INK, INK2, GRID, AXIS = "#efefef", "#9c9c9c", "#303030", "#474747"
BOOST_COLOR, RPM_COLOR = "#338ced", "#e76624"
WARNING, CRITICAL, GOOD = "#fbb315", "#dc3c3d", "#0aac23"
TREND_S = 60
# Fixed, gauge-like trend scales (widened only if data goes past them), so idle noise
# doesn't get zoomed into a dramatic-looking line.
TREND_RANGE = {"boost_psi": (-5, 25), "rpm_obd": (0, 7000)}

CSS = f"""
body {{ background: {PAGE_BG}; color: {INK}; }}
.tile {{ background: {CARD_BG}; border: 1px solid {GRID}; border-radius: 8px; }}
.tile .val {{ font-size: 2.4rem; font-weight: 700; line-height: 1.1; font-variant-numeric: tabular-nums; }}
.tile.warn {{ border-color: {WARNING}; }}
.tile.warn .val {{ color: {WARNING}; }}
.tile.stale .val {{ color: {AXIS}; }}
.section-title {{ color: {INK2}; text-transform: uppercase; letter-spacing: .08em; font-size: .8rem; }}
.ink2 {{ color: {INK2}; }}
.help-btn {{ color: {INK2}; margin: -6px -6px -6px 0; }}
.help-btn:hover {{ color: {INK}; }}
.help-box {{ background: {CARD_BG}; color: {INK}; border: 1px solid {AXIS}; }}
"""

ICON = {PENDING: ("radio_button_unchecked", INK2), OK: ("check_circle", GOOD), WARN: ("warning", WARNING),
        FAIL: ("cancel", CRITICAL), SKIP: ("remove", AXIS)}

ctrl: Controller  # set in main()


def _rec_label(p: Path) -> str:
    try:
        n = sum(1 for _ in (p / "samples.jsonl").open())
    except OSError:
        n = 0
    stamp = p.name.removeprefix("rec_")
    kind = "  SYNTHETIC" if p.name.endswith("_synthetic") else ""
    return f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]} {stamp[9:11]}:{stamp[11:13]}  ({n} samples){kind}"


def _trend_options(title: str, unit: str, color: str) -> dict:
    return {
        "animation": False,
        "backgroundColor": CARD_BG,
        "title": {"text": f"{title} ({unit}), last {TREND_S} s", "left": 8, "top": 6,
                  "textStyle": {"color": INK2, "fontSize": 12, "fontWeight": "normal"}},
        "grid": {"left": 56, "right": 16, "top": 34, "bottom": 28},
        "tooltip": {"trigger": "axis", "axisPointer": {"type": "line"},
                    "backgroundColor": CARD_BG, "borderColor": AXIS, "textStyle": {"color": INK}},
        "xAxis": {"type": "value", "min": -TREND_S, "max": 0, "interval": 10,
                  "axisLine": {"lineStyle": {"color": AXIS}}, "axisLabel": {"color": INK2, "formatter": "{value} s"},
                  "splitLine": {"show": False}},
        "yAxis": {"type": "value", "axisLabel": {"color": INK2},
                  "axisLine": {"show": False}, "splitLine": {"lineStyle": {"color": GRID, "width": 1}}},
        "series": [{"name": title, "type": "line", "showSymbol": False, "data": [],
                    "lineStyle": {"width": 2, "color": color}, "itemStyle": {"color": color}}],
    }


def help_button(t) -> None:
    """Small "?" on a tile; click opens a box explaining the value."""
    from nicegui import ui

    with ui.button(icon="help_outline").props("flat round dense size=sm color=grey-6").classes("help-btn") \
            .tooltip("What is this?"):
        with ui.menu().props('anchor="bottom right" self="top right"').classes("help-box"):
            with ui.column().classes("p-3 gap-2").style("max-width: 320px"):
                ui.label(f"{t.label} ({t.unit})").classes("font-bold")
                ui.label(t.help).classes("text-sm").style("line-height:1.4")
                if t.source:
                    ui.label(t.source).classes("text-xs ink2")
                if t.warn_text:
                    ui.label(t.warn_text).classes("text-xs ink2")


def build_page() -> None:
    from nicegui import app, ui

    ui.add_css(CSS)
    ui.page_title("A4Dash")

    # -- header ---------------------------------------------------------------
    with ui.header().classes("items-center gap-4 px-4 py-2").style(f"background:{CARD_BG}; border-bottom:1px solid {GRID}"):
        ui.label("A4Dash").classes("text-xl font-bold")
        mode_lbl = ui.label("").classes("text-sm font-medium px-2 py-1 rounded").style(f"border:1px solid {AXIS}")
        stats_lbl = ui.label("").classes("text-sm ink2")
        ui.space()
        rec_lbl = ui.label("").classes("text-xs ink2")
        rec_switch = ui.switch("Record", on_change=lambda e: ctrl.set_record(e.value))
        disc_btn = ui.button("Disconnect", icon="link_off", on_click=ctrl.disconnect).props("flat no-caps")
        close_replay_btn = ui.button("Close replay", icon="stop", on_click=ctrl.retry).props("flat no-caps")
        ui.button("Quit", icon="power_settings_new", on_click=app.shutdown).props("flat no-caps color=red-4")

    # -- connection checklist -------------------------------------------------
    with ui.column().classes("w-full max-w-3xl mx-auto p-4 gap-3") as check_view:
        banner = ui.label("").classes("w-full p-3 rounded").style(f"border:1px solid {WARNING}; color:{WARNING}")
        ui.label("Connection check").classes("text-2xl font-bold")
        check_box = ui.column().classes("w-full gap-2")
        with ui.row().classes("items-center gap-4"):
            ui.button("Retry", icon="refresh", on_click=ctrl.retry).props("no-caps")
            retry_lbl = ui.label("").classes("ink2 text-sm")
        ui.separator().classes("my-2")
        ui.label("No car? Play back a recording").classes("text-lg")
        recs = list_recordings()
        with ui.row().classes("items-center gap-3"):
            sel = ui.select({str(p): _rec_label(p) for p in recs}, value=str(recs[0]) if recs else None,
                            label="Recording").classes("min-w-[320px]").props("dark outlined dense")
            ui.button("Open replay", icon="play_arrow", on_click=lambda: sel.value and ctrl.open_replay(Path(sel.value))
                      ).props("no-caps outline")
        if not recs:
            ui.label("No recordings in logs/ yet (use the Record switch or tools/record.py).").classes("ink2 text-sm")

    # -- dashboard ------------------------------------------------------------
    tiles = []  # (Tile, card, value label, status label)
    charts = {}
    with ui.column().classes("w-full p-4 gap-3") as dash_view:
        for i, (title, section) in enumerate(SECTIONS):
            ui.label(title).classes("section-title mt-2")
            with ui.element("div").classes("grid gap-3 w-full").style(
                    "grid-template-columns: repeat(auto-fill, minmax(170px, 1fr))"):
                for t in section:
                    with ui.element("div").classes("tile p-3") as card:
                        with ui.row().classes("items-center justify-between w-full no-wrap gap-1"):
                            ui.label(t.label).classes("text-sm ink2")
                            help_button(t)
                        with ui.row().classes("items-baseline gap-1 no-wrap"):
                            val = ui.label("--").classes("val")
                            ui.label(t.unit).classes("ink2")
                        status = ui.label("").classes("text-xs")
                    tiles.append((t, card, val, status))
            if i == 0:  # trends right under the power tiles
                with ui.element("div").classes("grid gap-3 w-full").style(
                        "grid-template-columns: repeat(auto-fit, minmax(420px, 1fr))"):
                    charts["boost_psi"] = ui.echart(_trend_options("Boost", "psi", BOOST_COLOR)).classes("h-56 w-full")
                    charts["rpm_obd"] = ui.echart(_trend_options("RPM", "rpm", RPM_COLOR)).classes("h-56 w-full")

    # -- refresh --------------------------------------------------------------
    seen = {"checks": -1}

    def render_checks() -> None:
        check_box.clear()
        with check_box:
            for c in ctrl.checks:
                with ui.row().classes("items-start gap-3 w-full no-wrap"):
                    if c.status == RUNNING:
                        ui.spinner(size="1.5em")
                    else:
                        name, color = ICON[c.status]
                        ui.icon(name, size="1.5em").style(f"color:{color}")
                    with ui.column().classes("gap-0"):
                        ui.label(c.name).classes("font-medium")
                        if c.detail:
                            ui.label(c.detail).classes("text-sm ink2 break-all")
                        if c.hint and c.status in (FAIL, WARN):
                            ui.label(c.hint).classes("text-sm whitespace-pre-line").style(f"color:{WARNING}")

    def refresh_frame() -> None:
        mode = ctrl.mode
        on_dash = mode in (LIVE, REPLAY)
        check_view.set_visibility(not on_dash)
        dash_view.set_visibility(on_dash)
        disc_btn.set_visibility(mode == LIVE)
        close_replay_btn.set_visibility(mode == REPLAY)
        rec_switch.set_visibility(mode == LIVE)

        if mode == LIVE:
            mode_lbl.set_text(f"LIVE  {ctrl.port}" + (f"  ·  {ctrl.cal_id}" if ctrl.cal_id else ""))
        elif mode == REPLAY:
            name = ctrl.replay_dir.name if ctrl.replay_dir else ""
            synthetic = name.endswith("_synthetic")
            mode_lbl.set_text(f"REPLAY  {name.removesuffix('_synthetic')}" + ("  ·  SYNTHETIC DATA" if synthetic else ""))
            mode_lbl.style(f"color:{WARNING if synthetic else INK}; border-color:{WARNING if synthetic else AXIS}")
        else:
            mode_lbl.set_text("CHECKING" if mode == CHECKING else "NOT CONNECTED")

        rec_dir = ctrl.recording_dir
        rec_lbl.set_text(f"● recording to logs/{rec_dir.name}" if rec_dir else "")
        if mode != LIVE and rec_switch.value:
            rec_switch.value = False

        if not on_dash:
            if ctrl.checks_version != seen["checks"]:
                seen["checks"] = ctrl.checks_version
                render_checks()
            banner.set_text(ctrl.banner)
            banner.set_visibility(bool(ctrl.banner))
            nxt = ctrl.next_retry_in
            failed = ctrl.failed_check
            if mode == CHECKING:
                retry_lbl.set_text("Checking ...")
            elif failed and failed.key == "port" and ctrl.auto_retry:
                retry_lbl.set_text("Waiting for the adapter to be plugged in ...")
            elif nxt is not None:
                retry_lbl.set_text(f"Retrying automatically in {nxt:.0f} s")
            else:
                retry_lbl.set_text("Auto-retry is off." if mode == PRECHECK else "")

    def refresh_data() -> None:
        if ctrl.mode not in (LIVE, REPLAY):
            return
        st = ctrl.state
        now = st.now()
        stats_lbl.set_text(f"{st.req_rate():.1f} req/s · {st.n_err} errors" +
                           (f" · last: {st.last_err[:60]}" if st.n_err and st.last_err else ""))
        snap = st.snapshot()
        for t, card, val, status in tiles:
            if t.key not in snap:
                val.set_text("--")
                status.set_text("waiting")
                card.classes(remove="warn", add="stale")
                continue
            ts, raw = snap[t.key]
            text, warn = t.display(raw)
            stale = now - ts > STALE_S
            val.set_text(text)
            status.set_text("⚠ out of range" if warn else (f"stale ({now - ts:.0f} s)" if stale else ""))
            status.style(f"color:{WARNING if warn else INK2}")
            card.classes(remove="warn stale", add=" ".join(c for c, on in (("warn", warn), ("stale", stale)) if on))
        for key, chart in charts.items():
            pts = st.series(key, now - TREND_S)
            lo, hi = TREND_RANGE[key]
            vals = [v for _, v in pts]
            chart.options["yAxis"]["min"] = min([lo, *vals])
            chart.options["yAxis"]["max"] = max([hi, *vals])
            chart.options["series"][0]["data"] = [[round(t - now, 2), round(v, 2)] for t, v in pts]
            chart.update()

    ui.timer(0.5, refresh_frame)
    ui.timer(1.0, refresh_data)
    refresh_frame()
    refresh_data()  # a new tab shows current values immediately


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--replay", nargs="?", const="latest", metavar="DIR",
                    help="play back a logs/rec_* session instead of connecting (newest if DIR omitted)")
    ap.add_argument("--speed", type=float, default=1.0, help="replay speed factor (default 1)")
    ap.add_argument("--check", action="store_true", help="only run the connection check in the terminal")
    ap.add_argument("--http-port", type=int, default=8765, help="local web port (default 8765)")
    ap.add_argument("--no-browser", action="store_true", help="don't open a browser tab")
    args = ap.parse_args()

    if args.check:
        from a4dash.precheck import main as check_main
        return check_main()

    replay = None
    if args.replay:
        if args.replay == "latest":
            recs = list_recordings()
            if not recs:
                print("No recordings in logs/ to replay.")
                return 2
            replay = recs[0]
        else:
            replay = Path(args.replay).expanduser().resolve()
            if not (replay / "samples.jsonl").exists():
                print(f"{replay} has no samples.jsonl")
                return 2

    from nicegui import app, ui

    global ctrl
    ctrl = Controller(replay_speed=args.speed)
    app.on_startup(lambda: ctrl.start(replay))
    app.on_shutdown(ctrl.shutdown)
    print(f"A4Dash on http://127.0.0.1:{args.http_port}  (Ctrl-C or the Quit button to stop)")
    ui.run(build_page, host="127.0.0.1", port=args.http_port, title="A4Dash", dark=True,
           reload=False, show=not args.no_browser, show_welcome_message=False, favicon="🚗")
    return 0


if __name__ == "__main__":
    sys.exit(main())
