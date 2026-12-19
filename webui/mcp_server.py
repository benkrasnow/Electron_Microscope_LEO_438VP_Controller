"""MCP server for the LEO 438VP SEM: lets Claude (or another MCP client) run the microscope.

It is a client of the bridge (bridge.py must be running) and talks to it over HTTP on
localhost with leo_client.py, so everything goes through the bridge and the control box's
interlocks, alongside open pages. Transport: stdio (the MCP client starts this script).

    claude mcp add leo-sem -- python "<path>\\webui\\mcp_server.py"         (Claude Code)
    python webui/mcp_server.py --url http://localhost:8438                (what the client runs)

Safety tiers:
  - always: status, images, optics (mag, WD/focus, stig, shift, rotation, probe current, PMT,
    collector, kV, emission), stage moves, jobs without the commands below, and STOP.
  - confirm=true needed (the tool refuses until then; Claude asks the user first): pump, vent,
    beam on, EHT off/reset, VP, Initialize, stage home, filament current, condenser DACs, and
    jobs that use any of them.
  - never: raw link commands, EO register writes, reboot / bootloader, settings administration,
    set other than op.* (as for jobs).
"""
import argparse
import asyncio
import base64
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from leo_client import Leo, LeoError  # noqa: E402

from mcp.server.mcpserver import Image, MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
FORBIDDEN = {"raw", "reboot", "bootloader", "default", "save", "tel", "trace", "list", "time"}
CONFIRM = {"pump", "vent", "vp", "init", "fil", "cond", "eht"}       # first word
CONFIRM_2 = {("beam", "on"), ("stage", "home")}                       # first two words
CONFIRM_SET = {"op.fil_ma", "op.cond0", "op.cond1", "op.cond2", "op.cond3"}

INSTRUCTIONS = """\
You control a real scanning electron microscope, a LEO 438VP, through its control box. Be careful:
it is expensive hardware in someone's lab.

Rules:
- Before anything that changes vacuum, the beam/EHT, VP, Initialize, stage homing, or the filament
  (tools refuse these until confirm=true), describe what it will do and ask the user; only then call
  again with confirm=true. Never set confirm=true on your own initiative.
- The control box enforces interlocks (vacuum, filament cool-down before pressure changes, stage
  limits). If it refuses, report the reason; do not try to work around it.
- stop() is the emergency stop (aborts sequences, stops the stage, ramps the beam off). Use it at
  once if something looks wrong or the user says stop.
- Images: get_image returns a preview with 0.5-99.5 % stretch plus raw statistics. The field width
  is hfw_mm = 110 mm / magnification. stats.sharpness is a focus measure (higher = sharper) that is
  comparable between images of the same region, size and dwell. With no beam the image is noise.
- Focus is set as working distance (WD, mm): set_optics(wd_mm=...). autofocus() sweeps WD and picks
  the sharpest. Stigmators are counts 0..4095 (2048 = centre).
- Stage: X/Y/Z in mm, tilt T / rotation R in degrees. Moves are clamped to the limits. For series,
  approach from the same direction each time (backlash) and wait a little after a move.
- Repetitive or long acquisitions (series, fly-throughs, tiles) belong in a job: write it, call
  check_job (shows frames, time, disk), tell the user the summary, then run_job. Job format:
  read the resource leo://jobs. All commands: leo://protocol.
"""

ap = argparse.ArgumentParser(description="MCP server for the LEO 438VP SEM (needs bridge.py running)")
ap.add_argument("--url", default="http://127.0.0.1:8438", help="bridge address (default http://127.0.0.1:8438)")
ARGS, _ = ap.parse_known_args()
leo = Leo(ARGS.url)
mcp = MCPServer(name="leo-sem", title="LEO 438VP SEM", instructions=INSTRUCTIONS, version="0.1.0")


async def call(fn, *a, **k):
    """leo_client is blocking (urllib): run it in a thread; turn its errors into tool errors."""
    try:
        return await asyncio.to_thread(fn, *a, **k)
    except LeoError as e:
        raise ToolError(str(e)) from None


def classify(text):
    words = text.split()
    if not words:
        raise ToolError("empty command")
    w0 = words[0].lower()
    w1 = words[1].lower() if len(words) > 1 else ""
    if w0 in FORBIDDEN or (w0 == "eo" and w1 == "w"):
        return "forbidden"
    if w0 == "set":
        if not w1.startswith("op."):
            return "forbidden"
        return "confirm" if w1 in CONFIRM_SET else "ok"
    if w0 in CONFIRM or (w0, w1) in CONFIRM_2:
        return "confirm"
    return "ok"


async def send(text, confirm=False):
    kind = classify(text)
    if kind == "forbidden":
        raise ToolError(f"'{text}' is not available through MCP (raw / flashing / settings administration)")
    if kind == "confirm" and not confirm:
        raise ToolError(f"'{text}' changes vacuum, beam, VP, initialization, homing or the filament. "
                           "Explain to the user what it will do, ask, and call again with confirm=true "
                           "only after they agree.")
    return await call(leo.cmd, text)


def summary(s):
    e, v, eo, g, vp = s["eht"], s["vac"], s["eo"], s["stg"], s["vp"]
    return {
        "summary": s["sys"]["sum"],
        "sequence": {"running": s["sys"]["op"], "doing": s["sys"]["act"]},
        "vacuum": {"state": v["st"], "text": v["txt"], "ready": v["ready"], "pressure_torr": v["torr"],
                   "link": v["link"]},
        "vp": {"state": vp["st"], "name": vp.get("name"), "pa": vp.get("pa"), "target_pa": vp.get("tgt"),
               "link": vp["link"]},
        "beam": {"state": e["beam"], "kv_set": e["kvset"], "kv_out": e["kvout"], "emission_ua_set": e["emis"],
                 "emission_ua_out": e["emisout"], "filament": e["fil"], "filament_set": e["filset"],
                 "collector_v": e["coll"], "pmt": e["pm1"], "cooling_s": e["cool"], "activity": e["act"],
                 "link": e["link"]},
        "optics": {"mag": eo["mag"], "hfw_mm": round(110 / eo["mag"], 6), "wd_mm": eo["wd"], "focus": eo["focus"],
                   "stig": [eo["stigx"], eo["stigy"]], "rotation_deg": eo["rot"], "tilt_corr_deg": eo["tilt"],
                   "probe_pa": eo["probe"], "probe_range_pa": [eo["pcmin"], eo["pcmax"]],
                   "optibeam_mode": ["normal", "depth", "auto"][eo["obmode"]] if eo.get("obmode") in (0, 1, 2) else eo.get("obmode"),
                   "aperture_um": eo["ap"], "scan": eo["mode"], "wobble_pct": eo["wob"], "link": eo["link"]},
        "stage": {"x_mm": g["pos"][0], "y_mm": g["pos"][1], "z_mm": g["pos"][2], "t_deg": g["pos"][3],
                  "r_deg": g["pos"][4], "moving": g["mv"], "homed": g["homed"], "homing": g["homing"],
                  "position_known": g["valid"], "at_limit": g["lim"]},
        "boards": s.get("init"),
    }


def image_result(r, label=""):
    png = base64.b64decode(r.pop("png_b64"))
    text = json.dumps({k: v for k, v in r.items() if k != "ok"}, indent=1)
    return [Image(data=png, format="png"), (label + "\n" if label else "") + text]


# ---------------------------------------------------------------- tools
@mcp.tool()
async def get_status() -> dict:
    """Microscope state: vacuum, VP, beam/EHT, optics (mag, field width, WD, stig, probe current),
    stage position, running sequence, board initialization. Call this first and after changes."""
    return summary(await call(leo.status))


@mcp.tool()
async def get_image(size: str = "1024x1024", dwell_us: float = 1.0, region: list[float] | None = None,
                    bits: int = 16, save: bool = False):
    """Scan one image with OBI and return a preview (<= 768 px) plus metadata and pixel statistics
    (min/max/percentiles, saturated fraction, sharpness). size "WxH" (e.g. "512x512", "2048x1536");
    dwell_us per pixel (scan time = W*H*dwell). region [x0, y0, x1, y1] = part of the field as
    fractions (0..1, x right, y down) scanned at full size, i.e. a digital zoom with real pixels:
    useful for judging focus and stigmation on detail. save=true also writes a 16-bit TIFF to
    ~/Pictures/LEO_snapshots. The page's live view pauses while it scans. Not while a job runs."""
    r = await call(leo.image, size, dwell_us, bits, region, 768, save)
    return image_result(r)


@mcp.tool()
async def set_optics(mag: float | None = None, wd_mm: float | None = None, stig_x: int | None = None,
                     stig_y: int | None = None, probe_pa: float | None = None, rotation_deg: float | None = None,
                     shift_x: int | None = None, shift_y: int | None = None, pmt: int | None = None,
                     collector_v: float | None = None, kv: float | None = None,
                     emission_ua: float | None = None) -> dict:
    """Set any of: magnification, working distance (= focus, mm), stigmators (0..4095, 2048 centre),
    probe current (pA, Optibeam sets the condensers), scan rotation, beam shift (+-2047 counts),
    PMT voltage (brightness, DAC counts), SE collector bias (V), accelerating voltage (kV, ramped
    with the beam on), emission current (uA). Only the given ones change. Returns the replies."""
    cmds = []
    if mag is not None:
        cmds.append(f"mag {mag:g}")
    if wd_mm is not None:
        cmds.append(f"wd {wd_mm:g}")
    if stig_x is not None or stig_y is not None:
        s = (await call(leo.status))["eo"]
        cmds.append(f"stig {stig_x if stig_x is not None else s['stigx']} {stig_y if stig_y is not None else s['stigy']}")
    if shift_x is not None or shift_y is not None:
        cmds.append(f"shift {shift_x or 0} {shift_y or 0}")
    if probe_pa is not None:
        cmds.append(f"probe {probe_pa:g}")
    if rotation_deg is not None:
        cmds.append(f"rot {rotation_deg:g}")
    if pmt is not None:
        cmds.append(f"bright {pmt}")
    if collector_v is not None:
        cmds.append(f"coll {collector_v:g}")
    if kv is not None:
        cmds.append(f"kv {kv:g}")
    if emission_ua is not None:
        cmds.append(f"emis {emission_ua:g}")
    if not cmds:
        raise ToolError("nothing to set")
    out = {}
    for c in cmds:
        out[c] = await send(c)
    return out


@mcp.tool()
async def move_stage(x_mm: float | None = None, y_mm: float | None = None, z_mm: float | None = None,
                     t_deg: float | None = None, r_deg: float | None = None, relative: bool = True,
                     wait: bool = True, timeout_s: float = 90) -> dict:
    """Move the stage. relative=true (default): the values are steps (dx, dy...); false: absolute
    targets. Omitted axes stay. With wait=true it returns when the stage has stopped, with the
    position. Clamped to the active stage limits; needs a homed stage."""
    vals = [x_mm, y_mm, z_mm, t_deg, r_deg]
    if all(v is None for v in vals):
        raise ToolError("give at least one axis")
    if relative:
        txt = "stage move " + " ".join("0" if v is None else f"{v:g}" for v in vals)
    else:
        txt = "stage goto " + " ".join("-" if v is None else f"{v:g}" for v in vals)
    r = await send(txt)
    if wait:
        await asyncio.sleep(0.6)
        st = await call(leo.wait, lambda s: not s["stg"]["mv"] and not s["stg"]["homing"], timeout_s)
        r = {"reply": r, "stage": summary(st)["stage"]}
    return r


@mcp.tool()
async def autofocus(span_mm: float = 1.0, steps: int = 9, size: str = "512x512", dwell_us: float = 1.0,
                    region: list[float] | None = None, center_wd_mm: float | None = None) -> dict:
    """Focus by WD sweep: images at `steps` WDs over +-span_mm/2 around the current (or given)
    WD, sets the sharpest and returns the curve. Use a region with detail; narrow the span and
    repeat for fine focus (span ~ 10 x field width is a good start at low mag). Needs the beam on
    and a sample feature in view; with a flat or noisy image the result means nothing."""
    st = await call(leo.status)
    wd0 = center_wd_mm if center_wd_mm is not None else st["eo"]["wd"]
    steps = max(3, min(31, int(steps)))
    curve = []
    for i in range(steps):
        wd = wd0 - span_mm / 2 + span_mm * i / (steps - 1)
        await send(f"wd {wd:.4f}")
        await asyncio.sleep(0.15)
        r = await call(leo.image, size, dwell_us, 16, region, 64, False)
        curve.append({"wd_mm": round(wd, 4), "sharpness": r["stats"].get("sharpness"), "std": r["stats"].get("std")})
    best = max(curve, key=lambda c: c["sharpness"] or 0)
    await send(f"wd {best['wd_mm']:.4f}")
    k = curve.index(best)
    return {"best_wd_mm": best["wd_mm"], "set": True, "start_wd_mm": wd0, "curve": curve,
            "at_edge": k in (0, len(curve) - 1),
            "note": "best at the edge of the sweep: widen the span or move the centre" if k in (0, len(curve) - 1) else ""}


@mcp.tool()
async def send_command(command: str, confirm: bool = False) -> dict:
    """Send one control-box command (firmware protocol; read leo://protocol), e.g. "obeam depth",
    "wobble 20", "aperture 30", "get op.mag", "scan ext". Vacuum, beam on, EHT, VP, Initialize,
    stage home, filament and condenser commands need confirm=true, which you may set only after
    the user agreed. Raw, flashing and settings-administration commands are not available."""
    return await send(command, confirm)


@mcp.tool()
async def stop() -> dict:
    """EMERGENCY STOP, same as the red STOP button: aborts any sequence, stops the stage, ramps the
    beam off. Always allowed; use it immediately when something looks wrong or the user says stop."""
    r = await call(leo.cmd, "safe", False)
    try:
        await call(leo.abort_job)
    except ToolError:
        pass
    return r


@mcp.tool()
async def check_job(job: dict) -> dict:
    """Dry run of a job (format: resource leo://jobs): number of frames, estimated time and disk,
    commands used. Show the user this summary before run_job."""
    r = await call(leo.check_job, job)
    r["needs_confirm"] = risky_cmds(job)
    return r


def risky_cmds(job):
    """Commands of a job that need the user's confirmation (as for send_command)."""
    out, bad = set(), set()
    def walk(steps):
        for s in steps if isinstance(steps, list) else []:
            if isinstance(s, dict) and "cmd" in s:
                k = classify(str(s["cmd"]))
                (out if k == "confirm" else bad if k == "forbidden" else set()).add(str(s["cmd"]))
            if isinstance(s, dict) and "steps" in s:
                walk(s["steps"])
    walk(job.get("steps", []) if isinstance(job, dict) else [])
    return sorted(out)


@mcp.tool()
async def run_job(job: dict, confirm: bool = False) -> dict:
    """Start a job in the bridge (it runs unattended until done or aborted; the page shows its
    progress). Jobs whose commands include vacuum/beam/VP/Initialize/homing/filament need
    confirm=true after the user agreed. Follow it with job_status."""
    chk = await call(leo.check_job, job)
    risky = risky_cmds(job)
    if risky and not confirm:
        raise ToolError(f"this job sends {risky}: ask the user, then run_job(confirm=true)")
    r = await call(leo.run_job, job)
    return {"started": True, "captures": chk["captures"], "estimate": chk["est"], "gb": chk["gb"],
            "out": "see job_status"} | {k: r[k] for k in ("name",) if k in r}


@mcp.tool()
async def job_status(include_image: bool = False):
    """State of the current / last job: running, paused, done, aborted, failed; frames done / total,
    time elapsed and left, the step it is on, the output folder, the log. include_image=true adds
    the last frame's preview."""
    j = await call(leo.job)
    if include_image and j.get("captures"):
        try:
            png = await asyncio.to_thread(_preview)
            return [Image(data=png, format="png"), json.dumps(j, indent=1)]
        except Exception:  # noqa: BLE001
            pass
    return j


def _preview():
    import urllib.request
    with urllib.request.urlopen(ARGS.url.rstrip("/") + "/api/job/preview.png", timeout=10) as r:
        return r.read()


@mcp.tool()
async def abort_job() -> dict:
    """Abort the running job: the current capture stops within about a second; saved frames stay."""
    return await call(leo.abort_job)


@mcp.tool()
async def pause_job(resume: bool = False) -> dict:
    """Pause the running job after its current step, or resume=true to continue it."""
    return await call(leo.resume_job if resume else leo.pause_job)


# ---------------------------------------------------------------- resources
def _read(path, start=None):
    with open(path, encoding="utf-8") as f:
        t = f.read()
    return t if start is None else t[t.find(start):]


@mcp.resource("leo://protocol", name="Control-box protocol", mime_type="text/markdown",
              description="All control-box commands, settings and the status object (firmware/PROTOCOL.md)")
def protocol() -> str:
    return _read(os.path.join(ROOT, "..", "firmware", "PROTOCOL.md"))


@mcp.resource("leo://jobs", name="Job format", mime_type="text/markdown",
              description="How to write a job: steps, expressions, captures, output files")
def jobs_doc() -> str:
    import job_runner
    readme = _read(os.path.join(ROOT, "README.md"))
    a = readme.find("### Jobs")
    b = readme.find("\n## ", a)
    return readme[a:b] + "\n\nCapture options also: \"region\": [x0, y0, x1, y1] (fractions of the field).\n\n" + \
        "From job_runner.py:\n" + (job_runner.__doc__ or "")


if __name__ == "__main__":
    mcp.run("stdio")
