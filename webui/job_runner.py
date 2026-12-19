"""Job runner for the bridge: runs a list of steps (box commands, waits, image captures) unattended.

A job is JSON:

    {"name": "x_flythrough",
     "vars": {"x0": 50.0},                       # numbers; steps can change them with "let"
     "steps": [
        {"cmd": "mag 2000"},
        {"repeat": 300, "var": "i", "steps": [
            {"cmd": "stage goto {x0 + i*0.010:.4f} - - - -"},
            {"wait_for": "stage_idle", "timeout": 60},
            {"wait": 2},
            {"capture": {"size": "2048x2048", "dwell_us": 32}}
        ]}
     ]}

Steps:
  {"cmd": "<box command>"}          any command of firmware/PROTOCOL.md except the raw / flashing /
                                     settings-admin ones; "{expr[:fmt]}" is replaced by its value.
                                     A refusal stops the job unless "optional": true.
  {"wait": seconds}
  {"wait_for": "stage_idle" | "beam_on" | "idle" | "vacuum_ready", "timeout": s (default 120)}
  {"let": {"name": "expr", ...}}    set variables
  {"capture": {"size": "WxH" (or "w","h"), "dwell_us": d, "bits": 16|8, "name": "frame_{n:04d}"}}
                                     full-field OBI frame (as the page's photo), saved as TIFF with
                                     the microscope state in its description; n counts captures from 0
  {"repeat": N, "var": "i", "steps": [...]}
  {"log": "text {expr}"}
  {"autofocus": {"mode": "fine" | "full", "region": [x0, y0, x1, y1], "on_fail": "continue" | "stop",
                 "settle_ms": 100, "budget_ms": 50}}
                                     autofocus (focus_engine.py) in a window of the field (default:
                                     the centre quarter). "fine" (default) is the touch-up for small
                                     height changes; it widens to a full search when it must. After
                                     it, variables af_wd (mm) and af_ok (1 / 0) are set. On failure
                                     WD is restored and, with on_fail "continue" (default), the job
                                     goes on (logged); "stop" ends the job.
  {"autostig": {...}}                auto-stigmation, the same options plus "method" ("auto",
                                     "fft", "hill-climb"); sets af_wd, stig_x, stig_y, af_ok.
Any step can carry "when": "expr": it runs only if expr is not 0, e.g. "when": "i % 10 == 0".
Expressions: numbers, variables, + - * / // % **, comparisons (== != < <= > >=, giving 1 or 0),
and sin cos tan sqrt abs min max round floor ceil radians degrees pi. Top level: "name", "vars", "steps", "out" (folder; default
~/Pictures/LEO_jobs/<date>_<name>), "scan_ext" (default true: "scan ext" first),
"dwell_unit_ns" (125), "hfw1_mm" (110, field width at 1x for the metadata), "obi_retries"
(default 3: tries again per frame after an OBI failure).

OBI failures: if a frame fails because OBI died, wedged (no data) or dropped the connection, the
job asks the bridge's OBI service to recover (restart OBI with the bitstream reloaded, see
obi_service.py), waits for it and scans the same frame again, up to "obi_retries" times; nothing
else is repeated, so the stage and optics are where they were. Each retry is in the job log and in
frames.csv's obi_retries column; the crash itself in webui/logs/obi_crashes.csv.

Output folder: the frames, job.json (the job as run), frames.csv (one row per capture with
time, stage position and optics) and job.log (every job message, timestamped).
"""
import ast
import asyncio
import csv
import datetime
import json
import math
import os
import re
import struct
import time
import zlib

try:
    import numpy as np
except ImportError:
    np = None

# Commands a job may not send (no interlock bypass, no flashing, no settings administration).
FORBIDDEN = {"raw", "reboot", "bootloader", "default", "save", "tel", "trace", "list", "time"}
CONDITIONS = {
    "stage_idle": lambda s: not s["stg"]["mv"] and not s["stg"]["homing"],
    "beam_on": lambda s: s["eht"]["beam"] == "on",
    "idle": lambda s: s["sys"]["op"] == "none" and s["eht"]["beam"] not in ("starting", "stopping"),
    "vacuum_ready": lambda s: bool(s["vac"]["ready"]),
}
FUNCS = {k: getattr(math, k) for k in ("sin", "cos", "tan", "sqrt", "floor", "ceil", "radians", "degrees")}
FUNCS.update(abs=abs, min=min, max=max, round=round)
MAX_STEPS = 1_000_000


class JobError(Exception):
    pass


# ---------------------------------------------------------------- expressions and templates
def evaluate(expr, env):
    """Safe arithmetic: numbers, variables, operators, a few math functions."""
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.Name):
            if n.id == "pi":
                return math.pi
            if n.id in env:
                return env[n.id]
            raise JobError(f"unknown variable '{n.id}'")
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            v = ev(n.operand)
            return -v if isinstance(n.op, ast.USub) else v
        if isinstance(n, ast.BinOp):
            a, b = ev(n.left), ev(n.right)
            ops = {ast.Add: lambda: a + b, ast.Sub: lambda: a - b, ast.Mult: lambda: a * b, ast.Div: lambda: a / b,
                   ast.FloorDiv: lambda: a // b, ast.Mod: lambda: a % b, ast.Pow: lambda: a ** b}
            f = ops.get(type(n.op))
            if f is None:
                raise JobError("operator not allowed")
            return f()
        if isinstance(n, ast.Compare):
            ops = {ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b, ast.Lt: lambda a, b: a < b,
                   ast.LtE: lambda a, b: a <= b, ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b}
            a = ev(n.left)
            for op, rhs in zip(n.ops, n.comparators):
                f = ops.get(type(op))
                if f is None:
                    raise JobError("comparison not allowed")
                b = ev(rhs)
                if not f(a, b):
                    return 0
                a = b
            return 1
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in FUNCS and not n.keywords:
            return FUNCS[n.func.id](*[ev(a) for a in n.args])
        raise JobError(f"not allowed in an expression: {ast.dump(n)[:40]}")
    try:
        tree = ast.parse(str(expr), mode="eval")
    except SyntaxError as e:
        raise JobError(f"bad expression '{expr}': {e.msg}") from None
    try:
        return ev(tree)
    except ZeroDivisionError:
        raise JobError(f"division by zero in '{expr}'") from None


_TPL = re.compile(r"\{([^{}]+)\}")


def render(text, env):
    def sub(m):
        body = m.group(1)
        expr, fmt = body, ""
        k = body.rfind(":")
        if k > 0 and re.fullmatch(r"[<>^=+\- #0-9,._]*[bdeEfFgGnox%]?", body[k + 1:]):
            expr, fmt = body[:k], body[k + 1:]
        v = evaluate(expr, env)
        if not fmt and isinstance(v, float):
            return f"{v:.6g}"
        return format(v, fmt)
    return _TPL.sub(sub, str(text))


# ---------------------------------------------------------------- images
def tiff_bytes(w, h, bits, data_be, desc):
    """Baseline grayscale TIFF, big-endian ("MM") so OBI's big-endian 16-bit data goes in as is."""
    desc_b = desc.encode("utf-8", "replace") + b"\0"
    SHORT, LONG, ASCII = 3, 4, 2
    n_tags = 10
    desc_off = 8 + 2 + n_tags * 12 + 4
    data_off = desc_off + len(desc_b) + (len(desc_b) & 1)
    entries = [(256, LONG, 1, w), (257, LONG, 1, h), (258, SHORT, 1, bits), (259, SHORT, 1, 1), (262, SHORT, 1, 1),
               (270, ASCII, len(desc_b), desc_off), (273, LONG, 1, data_off), (277, SHORT, 1, 1), (278, LONG, 1, h),
               (279, LONG, 1, len(data_be))]
    out = bytearray(b"MM\x00\x2a" + struct.pack(">I", 8) + struct.pack(">H", n_tags))
    for t, ty, c, v in entries:
        if ty == SHORT and c == 1:
            out += struct.pack(">HHIHH", t, ty, c, v, 0)
        else:
            out += struct.pack(">HHII", t, ty, c, v)
    out += struct.pack(">I", 0)
    out += desc_b + (b"\0" if len(desc_b) & 1 else b"")
    return bytes(out) + data_be


def png_gray8(w, h, pix):
    raw = b"".join(b"\0" + pix[y * w:(y + 1) * w] for y in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


def preview_png(w, h, bits, data, max_side=512):
    """Downscaled 8-bit PNG with a 0.5-99.5 % stretch (for the page and, later, MCP)."""
    k = max(1, math.ceil(max(w, h) / max_side))
    if np is not None:
        a = np.frombuffer(data, dtype=">u2" if bits == 16 else np.uint8).reshape(h, w)
        hh, ww = (h // k) * k, (w // k) * k
        a = a[:hh, :ww].reshape(hh // k, k, ww // k, k).mean(axis=(1, 3))
        lo, hi = np.percentile(a, [0.5, 99.5])
        a = np.clip((a - lo) / max(hi - lo, 1e-9) * 255, 0, 255).astype(np.uint8)
        return png_gray8(a.shape[1], a.shape[0], a.tobytes())
    pw, ph = w // k, h // k
    vals = []
    for y in range(ph):
        for x in range(pw):
            i = (y * k) * w + x * k
            vals.append((data[2 * i] << 8 | data[2 * i + 1]) if bits == 16 else data[i])
    s = sorted(vals[::max(1, len(vals) // 4096)])
    lo, hi = s[len(s) // 200], s[-1 - len(s) // 200]
    pix = bytes(max(0, min(255, int((v - lo) * 255 / max(hi - lo, 1)))) for v in vals)
    return png_gray8(pw, ph, pix)


# ---------------------------------------------------------------- OBI capture
class ObiCapture:
    """One TCP connection to the OBI applet for the job (protocol as webui/js/obi-worker.js)."""
    SYNC, ABORT, FLUSH, REGION, RUN = 0x00, 0x10, 0x20, 0xA0, 0xC0

    def __init__(self, host, port):
        self.host, self.port = host, port
        self.r = self.w = None
        self.cookie = 2
        self.skipped = 0            # stale bytes skipped before frame markers
        self.stop = False           # set by abort(): the frame in progress ends

    async def open(self):
        if self.w is None:
            try:
                self.r, self.w = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), 5)
            except Exception as e:  # noqa: BLE001
                raise JobError(f"OBI applet not reachable at {self.host}:{self.port} ({e})") from None

    def close(self):
        if self.w is not None:
            try:
                self.w.close()
            except Exception:  # noqa: BLE001
                pass
        self.r = self.w = None

    def _cookie(self):
        self.cookie = (self.cookie + 2) & 0xFFFE
        if self.cookie in (0, 0xFFFE):
            self.cookie = 2
        return self.cookie

    async def frame(self, w, h, bits, dwell_counts, timeout, unit_ns=125, region=None):
        """Scan one full-field frame and return its pixels (big-endian for 16 bits).

        OBI runs its commands in order and Abort only ends the raster region that is executing,
        so an Abort queued behind a whole frame's Run commands would wait for the frame to finish.
        The frame is therefore sent in slices of about 0.25 s, keeping about 1 s queued ahead:
        abort() then stops sending and the scan ends within about a second."""
        await self.open()
        mode = 0 if bits == 16 else 1
        bpp = 2 if bits == 16 else 1
        n = w * h
        x0, y0, x1, y1 = region or (0, 0, 1, 1)       # part of the field, fractions; square pixels
        rw, rh = (x1 - x0) * 16384, (y1 - y0) * 16384
        step = max(1, min(65535, int(min(rw / w, rh / h) * 256)))
        xs = round(x0 * 16384 + (rw - w * step / 256) / 2)
        ys = round(y0 * 16384 + (rh - h * step / 256) / 2)
        ca, cb = self._cookie(), self._cookie()
        px_s = 1e9 / (dwell_counts * unit_ns)                    # pixels per second
        slice_px = int(max(256, min(65536, px_s * 0.25)))
        ahead_px = int(max(4 * slice_px, px_s * 1.0))
        w_, r = self.w, self.r
        sent = 0
        self.stop = False

        async def read(k):
            while True:
                if self.stop:
                    raise JobError("aborted")
                try:
                    return await asyncio.wait_for(r.read(k), 0.3)
                except asyncio.TimeoutError:
                    continue

        def send_until(limit):
            nonlocal sent
            out = bytearray()
            while sent < n and sent < limit:
                ln = min(slice_px, n - sent)
                out += bytes([self.RUN]) + struct.pack(">HH", ln - 1, dwell_counts)
                sent += ln
            if sent >= n and out:
                out += bytes([self.SYNC | 1 | (mode << 1)]) + struct.pack(">H", cb)
            if out:
                w_.write(bytes(out + bytes([self.FLUSH])))

        head = bytearray([self.SYNC | 1 | (mode << 1)]) + struct.pack(">H", ca)
        head += bytes([self.REGION]) + struct.pack(">6H", xs, w, step, ys, h, step)
        w_.write(bytes(head))
        send_until(ahead_px)

        async def rd():
            # Skip anything left over from an aborted frame (still on its way from the applet)
            # up to this frame's start marker. 14-bit pixels in 16-bit words never contain FF FF.
            marker = b"\xff\xff" + struct.pack(">H", ca)
            buf = b""
            while True:
                chunk = await read(1 << 20)
                if not chunk:
                    raise asyncio.IncompleteReadError(buf, None)
                buf += chunk
                k = buf.find(marker)
                if k >= 0:
                    self.skipped += k
                    buf = buf[k + 4:]
                    break
                self.skipped += max(0, len(buf) - 3)
                buf = buf[-3:]
            parts, got, need = [buf], len(buf), n * bpp + 4
            while got < need:
                send_until(got // bpp + ahead_px)
                await w_.drain()
                chunk = await read(min(1 << 20, need - got))
                if not chunk:
                    raise asyncio.IncompleteReadError(b"", None)
                parts.append(chunk)
                got += len(chunk)
            data = b"".join(parts)
            tail = data[n * bpp:need]
            if tail != b"\xff\xff" + struct.pack(">H", cb):
                raise JobError(f"OBI out of step (got {tail.hex()} at frame end)")
            return data[:n * bpp]

        try:
            await w_.drain()
            return await asyncio.wait_for(rd(), timeout)
        except asyncio.TimeoutError:
            self.abort()
            raise JobError(f"OBI frame timed out after {timeout:.0f} s") from None
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as e:
            self.close()
            raise JobError(f"OBI connection lost ({e})") from None

    def abort(self):
        """Stop the frame in progress: no more slices are sent, Abort ends the region. The
        connection is kept so the next frame needs no new connection (the applet serves one);
        the at most ~1 s of data still in flight is skipped by the next frame's marker search."""
        if self.w is not None:
            try:
                self.w.write(bytes([self.ABORT, self.FLUSH]))
            except Exception:  # noqa: BLE001
                pass
        self.stop = True


# ---------------------------------------------------------------- checking and running
def parse_size(c):
    if "size" in c:
        m = re.fullmatch(r"\s*(\d+)\s*[x×]\s*(\d+)\s*", str(c["size"]))
        if not m:
            raise JobError(f"bad capture size '{c['size']}' (use \"2048x1536\")")
        w, h = int(m.group(1)), int(m.group(2))
    else:
        w, h = int(c.get("w", 1024)), int(c.get("h", c.get("w", 1024)))
    if not (8 <= w <= 16384 and 8 <= h <= 16384):
        raise JobError(f"capture size {w}x{h} out of range (8..16384)")
    if w * h > 8192 * 8192:
        raise JobError(f"capture {w}x{h} is too large (at most 8192x8192 pixels)")
    return w, h


def parse_region(c):
    """"region": [x0, y0, x1, y1] as fractions of the field (0..1, x right, y down), or None."""
    r = c.get("region")
    if r is None:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in r)
    except (TypeError, ValueError):
        raise JobError("region is [x0, y0, x1, y1], fractions of the field") from None
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        raise JobError("region must lie within [0, 0, 1, 1] with x0 < x1 and y0 < y1")
    if min(x1 - x0, y1 - y0) * 16384 < 16:
        raise JobError("region too small (under 16 DAC codes)")
    return (x0, y0, x1, y1)


def scan_meta(s0, s, w, h, bits, d_ns, hfw1, region):
    x0, y0, x1, y1 = region or (0, 0, 1, 1)
    hfw = hfw1 / s0["eo"]["mag"]
    px_mm = min((x1 - x0) * hfw / w, (y1 - y0) * hfw / h)
    m = {"instrument": "LEO 438VP", "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
         "width": w, "height": h, "bits": bits, "dwell_ns": d_ns, "hfw_mm": round(hfw, 6),
         "pixel_nm": round(px_mm * 1e6, 3), "image_width_um": round(px_mm * w * 1e3, 3),
         "kv": s0["eht"]["kvset"], "emission_ua": s0["eht"]["emis"], "mag": s0["eo"]["mag"],
         "wd_mm": s0["eo"]["wd"], "rotation_deg": s0["eo"]["rot"], "focus": s0["eo"]["focus"],
         "stig": f"{s0['eo']['stigx']},{s0['eo']['stigy']}", "pmt": s0["eht"]["pm1"],
         "vacuum": s0["vac"]["st"], "pressure_torr": s0["vac"]["torr"],
         "stage_mm_deg": ",".join(str(v) for v in s0["stg"]["pos"]), "probe_current_pa": s0["eo"]["probe"],
         "beam": s0["eht"]["beam"],
         "stage_moved_during_scan": bool(s["stg"]["mv"] or s0["stg"]["pos"] != s["stg"]["pos"])}
    if region:
        m["region"] = ",".join(f"{v:g}" for v in region)
    return m


def pixel_stats(w, h, bits, data):
    if np is None:
        return {}
    a = np.frombuffer(data, dtype=">u2" if bits == 16 else np.uint8).astype(np.float64).reshape(h, w)
    gy, gx = np.gradient(a)
    p = np.percentile(a, [1, 50, 99])
    # Sharpness: mean squared gradient over variance (scale-free; higher = more fine detail / better focus).
    sharp = float((gx ** 2 + gy ** 2).mean() / max(a.var(), 1e-9))
    return {"min": int(a.min()), "max": int(a.max()), "mean": round(float(a.mean()), 1),
            "std": round(float(a.std()), 1), "p1": int(p[0]), "median": int(p[1]), "p99": int(p[2]),
            "full_scale": 65535 if bits == 16 else 255,
            "white_clip_frac": round(float((a >= 0.995 * (65535 if bits == 16 else 255)).mean()), 5),
            "black_clip_frac": round(float((a <= 0.005 * (65535 if bits == 16 else 255)).mean()), 5),
            "sharpness": round(sharp, 5)}


async def snapshot(spec, box, obi_host, obi_port, obi_take, obi_release, unit_ns=125, hfw1=110):
    """One image outside a job (for scripts and the MCP server). spec: size / w,h, dwell_us,
    bits, region, max_side (preview), save (bool or folder). Returns a dict with a PNG preview."""
    w, h = parse_size(spec)
    bits = int(spec.get("bits", 16))
    if bits not in (8, 16):
        raise JobError("bits must be 8 or 16")
    region = parse_region(spec)
    d = max(1, min(65535, round(float(spec.get("dwell_us", 1)) * 1000 / unit_ns)))
    scan_s = w * h * d * unit_ns * 1e-9
    if scan_s > 600:
        raise JobError(f"a single image may take at most 10 min (this one {fmt_dur(scan_s)}); use a job")
    s0 = json.loads(box.status) if box.status else None      # imaging works without the box
    obi = ObiCapture(obi_host, obi_port)
    await obi_take()
    try:
        data = await obi.frame(w, h, bits, d, timeout=scan_s * 1.5 + 15, unit_ns=unit_ns, region=region)
    finally:
        obi.close()
        obi_release()
    if s0 is None:
        meta = {"instrument": "LEO 438VP", "width": w, "height": h, "bits": bits, "dwell_ns": d * unit_ns,
                "note": "control box not connected: no microscope state"}
    else:
        meta = scan_meta(s0, json.loads(box.status), w, h, bits, d * unit_ns, hfw1, region)
    out = {"ok": True, "meta": meta, "stats": await asyncio.to_thread(pixel_stats, w, h, bits, data),
           "scan_s": round(scan_s, 3)}
    png = await asyncio.to_thread(preview_png, w, h, bits, data, int(spec.get("max_side", 768)))
    out["png_b64"] = __import__("base64").b64encode(png).decode()
    if spec.get("save"):
        folder = spec["save"] if isinstance(spec["save"], str) else os.path.join("~", "Pictures", "LEO_snapshots")
        folder = os.path.abspath(os.path.expanduser(folder))
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"{datetime.datetime.now():%Y-%m-%d_%H%M%S}_{w}x{h}.tif")
        desc = "\n".join(f"{k}={v}" for k, v in meta.items())
        await asyncio.to_thread(Job._save, path, w, h, bits, data, desc)
        out["file"] = path
    return out


class Job:
    def __init__(self, spec, box, obi_host, obi_port, log, obi_take=None, obi_release=None, notify=None,
                 obi_recover=None):
        if not isinstance(spec, dict) or not isinstance(spec.get("steps"), list):
            raise JobError('a job is {"name":..., "steps":[...]}')
        self.spec = spec
        self.box, self.log = box, log
        self.name = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(spec.get("name", "job")))[:60] or "job"
        self.unit = float(spec.get("dwell_unit_ns", 125))
        self.hfw1 = float(spec.get("hfw1_mm", 110))
        self.obi = ObiCapture(obi_host, obi_port)
        self.obi_take, self.obi_release, self.notify = obi_take, obi_release, notify
        self.obi_recover = obi_recover          # async (reason, wedged, stop) -> bool, from the bridge
        self.obi_retries = int(spec.get("obi_retries", 3))
        self.obi_failures = 0                   # frames scanned again after an OBI failure
        self.focus_failures = 0                 # autofocus / autostig steps that failed (on_fail continue)
        self.focus_run = None
        self.logf = None                        # job.log in the output folder
        self.state = "new"          # new / running / paused / done / aborted / failed
        self.error = ""
        self.step_text = ""
        self.captures = 0
        self.total_captures = 0
        self.est_s = 0.0
        self.t0 = None
        self.t_end = None
        self.last_file = None
        self.preview = None         # PNG bytes of the last frame
        self.out = None
        self._abort = False
        self._resume = asyncio.Event()
        self._resume.set()
        self.history = []           # last log lines

    # ------------------------------------------------------------ dry run
    def check(self):
        """Walk the job without doing anything: syntax, expressions, limits, totals."""
        env = {k: float(v) for k, v in self.spec.get("vars", {}).items()}
        tot = {"captures": 0, "scan_s": 0.0, "wait_s": 0.0, "stage_waits": 0, "commands": 0, "bytes": 0, "steps": 0}
        cmds_seen = set()

        def walk(steps, depth):
            if depth > 8:
                raise JobError("repeat nested too deeply")
            for st in steps:
                tot["steps"] += 1
                if tot["steps"] > MAX_STEPS:
                    raise JobError(f"more than {MAX_STEPS} steps")
                if not isinstance(st, dict) or len(set(st) - {"optional", "timeout", "var", "steps", "when"}) != 1:
                    raise JobError(f"bad step {json.dumps(st)[:80]}")
                if "when" in st:
                    evaluate(st["when"], env)
                if "cmd" in st:
                    text = render(st["cmd"], env)
                    word = text.split()[0] if text.split() else ""
                    if word in FORBIDDEN or (word == "eo" and text.split()[1:2] == ["w"]):
                        raise JobError(f"'{word}' is not allowed in a job")
                    if word == "set" and not (len(text.split()) > 1 and text.split()[1].startswith("op.")):
                        raise JobError(f"'{text}': a job may only set op.* values")
                    cmds_seen.add(word)
                    tot["commands"] += 1
                elif "wait" in st:
                    tot["wait_s"] += float(st["wait"])
                elif "wait_for" in st:
                    if st["wait_for"] not in CONDITIONS:
                        raise JobError(f"unknown wait_for '{st['wait_for']}' (use {', '.join(CONDITIONS)})")
                    tot["stage_waits"] += 1
                elif "let" in st:
                    for k, v in st["let"].items():
                        if not re.fullmatch(r"[A-Za-z_]\w*", k):
                            raise JobError(f"bad variable name '{k}'")
                        env[k] = evaluate(v, env)
                elif "capture" in st:
                    c = st["capture"]
                    w, h = parse_size(c)
                    parse_region(c)
                    bits = int(c.get("bits", 16))
                    if bits not in (8, 16):
                        raise JobError("capture bits must be 8 or 16")
                    d = max(1, min(65535, round(float(c.get("dwell_us", 1)) * 1000 / self.unit)))
                    render(c.get("name", "frame_{n:04d}"), dict(env, n=tot["captures"]))
                    tot["captures"] += 1
                    tot["scan_s"] += w * h * d * self.unit * 1e-9
                    tot["bytes"] += w * h * bits // 8
                elif "repeat" in st:
                    n = int(evaluate(st["repeat"], env))
                    if n < 0 or n > MAX_STEPS:
                        raise JobError(f"repeat {n} out of range")
                    var = st.get("var", "i")
                    for i in range(n):
                        env[var] = i
                        walk(st.get("steps", []), depth + 1)
                elif "log" in st:
                    render(st["log"], env)
                elif "autofocus" in st or "autostig" in st:
                    k = "autofocus" if "autofocus" in st else "autostig"
                    o = st[k]
                    if not isinstance(o, dict):
                        raise JobError(f'{k} takes options: {{"{k}": {{}}}}')
                    if o.get("mode", "fine") not in ("fine", "full"):
                        raise JobError(f"{k} mode is 'fine' or 'full'")
                    if o.get("on_fail", "continue") not in ("continue", "stop"):
                        raise JobError(f"{k} on_fail is 'continue' or 'stop'")
                    if "region" in o:
                        parse_region(o)
                    tot["focus_runs"] = tot.get("focus_runs", 0) + 1
                    tot["wait_s"] += 6 if k == "autofocus" and o.get("mode", "fine") == "fine" else 25
                    env.update(af_wd=0.0, af_ok=1.0, stig_x=2048.0, stig_y=2048.0)
                else:
                    raise JobError(f"unknown step {json.dumps(st)[:80]}")

        walk(self.spec["steps"], 0)
        # Rough time: scan + waits + ~1 s per stage wait and ~0.3 s per capture for transfer and saving.
        est = tot["scan_s"] + tot["wait_s"] + tot["stage_waits"] * 1.0 + tot["captures"] * 0.3 + tot["commands"] * 0.05
        self.total_captures, self.est_s = tot["captures"], est
        return dict(tot, est_s=round(est, 1), est=fmt_dur(est), gb=round(tot["bytes"] / 1e9, 3),
                    commands_used=sorted(cmds_seen), name=self.name)

    # ------------------------------------------------------------ status
    def info(self):
        el = (self.t_end or time.time()) - self.t0 if self.t0 else 0
        left = None
        if self.state in ("running", "paused") and self.captures and self.total_captures:
            left = el / self.captures * (self.total_captures - self.captures)
        elif self.state in ("running", "paused"):
            left = max(0, self.est_s - el)
        return {"t": "job", "state": self.state, "name": self.name, "error": self.error, "step": self.step_text,
                "captures": self.captures, "total": self.total_captures, "elapsed_s": round(el, 1),
                "left_s": None if left is None else round(left, 1), "est_s": round(self.est_s, 1),
                "out": self.out, "last_file": self.last_file, "obi_failures": self.obi_failures,
                "focus_failures": self.focus_failures,
                "log": self.history[-12:]}

    def say(self, msg):
        line = f"{datetime.datetime.now():%H:%M:%S} {msg}"
        self.history.append(line)
        self.history = self.history[-200:]
        self.log(f"job {self.name}: {msg}")
        if self.logf is not None:
            try:
                self.logf.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S.%f}"[:-3] + f" {msg}\n")
                self.logf.flush()
            except (OSError, ValueError):
                pass

    def changed(self):
        if self.notify:
            self.notify(self.info())

    # ------------------------------------------------------------ control
    def abort(self):
        self._abort = True
        self._resume.set()
        if self.focus_run is not None:
            self.focus_run.abort()
        self.obi.abort()

    def pause(self):
        if self.state == "running":
            self.state = "paused"
            self._resume.clear()
            self.say("paused (after the current step)")
            self.changed()

    def resume(self):
        if self.state == "paused":
            self.state = "running"
            self._resume.set()
            self.say("resumed")
            self.changed()

    async def _gate(self):
        await self._resume.wait()
        if self._abort:
            raise JobError("aborted")

    # ------------------------------------------------------------ run
    async def run(self):
        self.check()
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
        self.out = os.path.abspath(os.path.expanduser(self.spec.get("out") or
                                   os.path.join("~", "Pictures", "LEO_jobs", f"{stamp}_{self.name}")))
        os.makedirs(self.out, exist_ok=True)
        with open(os.path.join(self.out, "job.json"), "w", encoding="utf-8") as f:
            json.dump(self.spec, f, indent=2)
        self.logf = open(os.path.join(self.out, "job.log"), "a", encoding="utf-8")
        self.csv_f = open(os.path.join(self.out, "frames.csv"), "w", newline="", encoding="utf-8")
        self.csv = csv.writer(self.csv_f)
        self.csv.writerow(["n", "file", "time", "elapsed_s", "x_mm", "y_mm", "z_mm", "t_deg", "r_deg", "mag", "wd_mm",
                           "kv", "focus", "stig_x", "stig_y", "probe_pa", "beam", "scan_s", "obi_retries"])
        self.state, self.t0 = "running", time.time()
        self.say(f"started: {self.total_captures} captures, about {fmt_dur(self.est_s)}; output {self.out}")
        self.changed()
        ticker = asyncio.ensure_future(self._tick())
        try:
            if self.obi_take:
                await self.obi_take()
            if self.spec.get("scan_ext", True):
                await self.command("scan ext")
            env = {k: float(v) for k, v in self.spec.get("vars", {}).items()}
            await self.steps(self.spec["steps"], env)
            self.state = "done"
            self.say(f"done: {self.captures} captures in {fmt_dur(time.time() - self.t0)}")
        except JobError as e:
            self.state = "aborted" if self._abort else "failed"
            self.error = "" if self._abort else str(e)
            self.say("aborted" if self._abort else f"failed: {e}")
        except Exception as e:  # noqa: BLE001 - report anything unexpected instead of dying silently
            self.state, self.error = "failed", f"{type(e).__name__}: {e}"
            self.say(f"failed: {self.error}")
        finally:
            ticker.cancel()
            self.t_end = time.time()
            self.obi.close()
            self.csv_f.close()
            if self.obi_failures:
                self.say(f"OBI failures during the job: {self.obi_failures} (each followed by a recovery and a "
                         "new scan of the frame; see webui/logs/obi_crashes.csv)")
            if self.logf is not None:
                self.logf.close()
                self.logf = None
            if self.obi_release:
                self.obi_release()
            self.changed()

    async def _tick(self):
        while True:
            await asyncio.sleep(1)
            self.changed()

    async def command(self, text, optional=False):
        r = await self.box.send(text)
        if not r.get("ok"):
            msg = f"'{text}' refused: {r.get('err', '?')}"
            if optional:
                self.say(msg + " (optional, continuing)")
                return r
            raise JobError(msg)
        return r

    def status(self):
        if not self.box.status:
            raise JobError("no status from the control box (not connected)")
        return json.loads(self.box.status)

    async def steps(self, steps, env):
        for st in steps:
            await self._gate()
            if "when" in st and not evaluate(st["when"], env):
                continue
            if "cmd" in st:
                text = render(st["cmd"], env)
                self.step_text = text
                await self.command(text, st.get("optional", False))
            elif "wait" in st:
                self.step_text = f"wait {st['wait']} s"
                t_end = time.time() + float(st["wait"])
                while time.time() < t_end:
                    if self._abort:
                        raise JobError("aborted")
                    await asyncio.sleep(min(0.2, max(0, t_end - time.time())))
            elif "wait_for" in st:
                cond, tmo = CONDITIONS[st["wait_for"]], float(st.get("timeout", 120))
                self.step_text = f"wait for {st['wait_for']}"
                t0 = time.time()
                await asyncio.sleep(0.6)          # let a just-started move show up in the status
                while not cond(self.status()):
                    if self._abort:
                        raise JobError("aborted")
                    if time.time() - t0 > tmo:
                        raise JobError(f"{st['wait_for']} not reached within {tmo:.0f} s")
                    await asyncio.sleep(0.2)
            elif "let" in st:
                for k, v in st["let"].items():
                    env[k] = evaluate(v, env)
            elif "capture" in st:
                await self.capture(st["capture"], env)
            elif "repeat" in st:
                var = st.get("var", "i")
                for i in range(int(evaluate(st["repeat"], env))):
                    env[var] = i
                    await self.steps(st.get("steps", []), env)
            elif "log" in st:
                self.say(render(st["log"], env))
            elif "autofocus" in st or "autostig" in st:
                await self.focus_step("focus" if "autofocus" in st else "stig", st.get("autofocus", st.get("autostig")), env)

    async def focus_step(self, kind, o, env):
        from focus_engine import FocusError, FocusRun
        o = dict(o or {})
        o.setdefault("dwell_unit_ns", self.unit)
        o.setdefault("hfw1_mm", self.hfw1)
        name = "autofocus" if kind == "focus" else "autostig"
        self.step_text = f"{name} ({o.get('mode', 'fine')})"
        self.changed()
        run = FocusRun(kind, o, self.box, lambda m: self.say(m), self.notify, obi=self.obi)
        self.focus_run = run
        try:
            r = await run.run()
        finally:
            self.focus_run = None
        if self._abort:
            raise JobError("aborted")
        ok = run.state == "done"
        s = self.status()["eo"]
        env.update(af_ok=1.0 if ok else 0.0, af_wd=float(s["wd"]), stig_x=float(s["stigx"]), stig_y=float(s["stigy"]))
        if not ok:
            if o.get("on_fail", "continue") == "stop":
                raise JobError(f"{name} failed: {run.error}")
            self.focus_failures += 1
            self.say(f"{name} failed ({run.error}); WD / stigmators kept as before, continuing")
        elif kind == "focus":
            self.say(f"{name}: WD {r['wd_mm']:.4f} mm ({r['moved_um']:+.1f} um)")
        else:
            self.say(f"{name}: stig {r['stig'][0]} {r['stig'][1]}, WD {r['wd_mm']:.4f} mm ({r['method']})")

    async def capture(self, c, env):
        w, h = parse_size(c)
        bits = int(c.get("bits", 16))
        d = max(1, min(65535, round(float(c.get("dwell_us", 1)) * 1000 / self.unit)))
        scan_s = w * h * d * self.unit * 1e-9
        name = render(c.get("name", "frame_{n:04d}"), dict(env, n=self.captures))
        name = re.sub(r"[^A-Za-z0-9_.-]+", "_", name)
        if not name.lower().endswith((".tif", ".tiff")):
            name += ".tif"
        self.step_text = f"capture {w}x{h} {d * self.unit / 1000:g} us -> {name} ({fmt_dur(scan_s)})"
        self.changed()
        s0 = self.status()
        skipped0 = self.obi.skipped
        region = parse_region(c)
        data, tries = await self.frame_retrying(name, w, h, bits, d, scan_s, region)
        if self.obi.skipped != skipped0:
            self.say(f"skipped {self.obi.skipped - skipped0} stale bytes from OBI before this frame")
        s = self.status()
        meta = dict({"job": self.name, "frame": self.captures},
                    **scan_meta(s0, s, w, h, bits, d * self.unit, self.hfw1, region))
        desc = "\n".join(f"{k}={v}" for k, v in meta.items())
        path = os.path.join(self.out, name)
        await asyncio.to_thread(self._save, path, w, h, bits, data, desc)
        self.preview = await asyncio.to_thread(preview_png, w, h, bits, data)
        p = s0["stg"]["pos"]
        self.csv.writerow([self.captures, name, meta["date"], round(time.time() - self.t0, 2), *p, s0["eo"]["mag"],
                           s0["eo"]["wd"], s0["eht"]["kvset"], s0["eo"]["focus"], s0["eo"]["stigx"], s0["eo"]["stigy"],
                           s0["eo"]["probe"], s0["eht"]["beam"], round(scan_s, 3), tries])
        self.csv_f.flush()
        self.captures += 1
        self.last_file = path
        self.say(f"saved {name}")
        self.changed()

    async def frame_retrying(self, name, w, h, bits, d, scan_s, region):
        """One frame; after an OBI failure, recover OBI and scan the same frame again."""
        tries = 0
        while True:
            try:
                data = await self.obi.frame(w, h, bits, d, timeout=scan_s * 1.5 + 15, unit_ns=self.unit,
                                            region=region)
                if tries:
                    self.say(f"{name}: scanned after {tries} retr{'y' if tries == 1 else 'ies'}")
                return data, tries
            except JobError as e:
                err = str(e)
                if self._abort or err == "aborted":
                    raise
                if tries >= self.obi_retries:
                    raise JobError(f"{err} (gave up after {tries} retr{'y' if tries == 1 else 'ies'})") from None
                tries += 1
                self.obi_failures += 1
                wedged = "timed out" in err
                self.say(f"OBI failed on {name}: {err}; recovering OBI and scanning it again "
                         f"(retry {tries} of {self.obi_retries})")
                self.step_text = f"recovering OBI ({err[:60]})"
                self.changed()
                self.obi.close()
                t0 = time.time()
                if "out of step" in err:
                    ok = True                       # data error: a new connection resynchronises
                elif self.obi_recover is not None:
                    ok = await self.obi_recover(err, wedged, lambda: self._abort)
                else:
                    ok = await self._wait_listening(120)
                if self._abort:
                    raise JobError("aborted") from None
                if not ok:
                    raise JobError(f"{err}; OBI did not come back") from None
                self.say(f"OBI is back after {time.time() - t0:.0f} s")
                await asyncio.sleep(1.0)

    async def _wait_listening(self, timeout):
        t_end = time.time() + timeout
        while time.time() < t_end and not self._abort:
            try:
                r, w = await asyncio.wait_for(asyncio.open_connection(self.obi.host, self.obi.port), 3)
                w.close()
                return True
            except Exception:  # noqa: BLE001
                await asyncio.sleep(2)
        return False

    @staticmethod
    def _save(path, w, h, bits, data, desc):
        with open(path + ".part", "wb") as f:
            f.write(tiff_bytes(w, h, bits, data, desc))
        os.replace(path + ".part", path)


def fmt_dur(s):
    s = float(s)
    if s < 60:
        return f"{s:.1f} s"
    m, s = divmod(int(round(s)), 60)
    if m < 60:
        return f"{m} min {s:02d} s"
    h, m = divmod(m, 60)
    return f"{h} h {m:02d} min"
