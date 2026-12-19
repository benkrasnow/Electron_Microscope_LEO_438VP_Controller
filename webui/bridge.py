"""LEO 438VP web UI bridge: the SEM server.

Owns the control box (Teensy, USB serial) and relays the Open Beam Interface applet, and serves
the page at http://localhost:8438/. Pages, scripts and (later) the MCP server are its clients.

    python bridge.py [--port 8438] [--obi-host localhost] [--obi-port 2224]
                     [--box-serial <USB serial no.> | --box-port COM3 | --no-box]
                     [--open] [--start-obi] [--obi-dir <OBI software folder>] [--no-window]

It opens a status window (bridge_window.py) however it is started, so it is always visible that
it runs; closing the window stops it. Only one bridge runs per port: starting a second one brings
the first one's window forward (and with --open opens the page) and exits.

Needs pyserial for the control box (pip install pyserial); without it only imaging works.
Listens on the loopback addresses only (127.0.0.1, ::1), and refuses requests whose Host or Origin is not this server.

WebSocket /api (control box; same commands and JSON lines as firmware/PROTOCOL.md):
  client->bridge: {"id":12,"cmd":"beam on"}            one command; the reply comes back with "r":12
                  {"op":"box","on":false|true}          release the serial port / connect again
  bridge->client: the box's JSON lines (st, ev, tr, hello, set, replies)
                  {"t":"bridge","box":"connected"|"searching"|"down"|"off","port":..,"sn":..,"msg":..}
HTTP:
  GET  /api/status      last status object (404 when the box is not connected)
  GET  /api/box         bridge / box state
  POST /api/cmd         body: one command line (text/plain) or {"cmd":"..."}; returns the reply
  POST /api/window      bring the status window forward (used by a second start)
  /api/job...           jobs (README, job_runner.py)

WebSocket /obi:
  binary messages   = raw OBI command / data bytes, relayed unchanged in both directions
  text, bridge->page: {"type":"status","obi":"connected"|"down","msg":...}
  text, page->bridge: {"cmd":"connect"}  (retry the TCP connection)
"""
import argparse
import asyncio
import base64
import hashlib
import json
import mimetypes
import os
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

from box_link import ApiClient, BoxLink
from job_runner import Job, JobError, snapshot

try:
    from focus_engine import FocusError, FocusRun
except ImportError as _e:                 # numpy missing: everything else still works
    FocusRun, FocusError = None, Exception
    FOCUS_IMPORT_ERR = str(_e)

ROOT = os.path.dirname(os.path.abspath(__file__))
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml",
        ".png": "image/png", ".ico": "image/x-icon", ".webmanifest": "application/manifest+json"}


class WebSocket:
    """Minimal RFC 6455 server side: unfragmented sends, reassembly of fragmented receives."""

    def __init__(self, reader, writer):
        self.r, self.w = reader, writer
        self.closed = False

    async def send(self, data, text=False):
        if self.closed:
            return
        payload = data.encode() if text else data
        n = len(payload)
        hdr = bytes([0x81 if text else 0x82])
        if n < 126:
            hdr += bytes([n])
        elif n < 65536:
            hdr += bytes([126]) + struct.pack(">H", n)
        else:
            hdr += bytes([127]) + struct.pack(">Q", n)
        self.w.write(hdr + payload)
        await self.w.drain()

    async def recv(self):
        """Returns (is_text, payload) or None when closed."""
        buf, kind = b"", None
        while True:
            h = await self.r.readexactly(2)
            fin, op = h[0] & 0x80, h[0] & 0x0F
            n = h[1] & 0x7F
            if n == 126:
                n = struct.unpack(">H", await self.r.readexactly(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", await self.r.readexactly(8))[0]
            mask = await self.r.readexactly(4) if h[1] & 0x80 else None
            data = await self.r.readexactly(n)
            if mask:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data)) if n < 64 else _unmask(data, mask)
            if op == 0x8:
                self.closed = True
                return None
            if op == 0x9:
                self.w.write(bytes([0x8A, len(data)]) + data)
                await self.w.drain()
                continue
            if op == 0xA:
                continue
            if op in (1, 2):
                kind = op
            buf += data
            if fin:
                return kind == 1, buf


def _unmask(data, mask):
    # XOR with the repeated 4-byte mask, done on big integers for speed.
    n = len(data)
    m = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(m, "big")).to_bytes(n, "big")


# The OBI applet serves one client: a second connection drops the first. With two pages
# open they would knock each other off every few seconds, so only one page holds OBI.
# A running job takes OBI from the page (obi_owner = "job") and gives it back when it ends.
obi_owner = None
obi_kick = None
LOG = print              # main() replaces it with the bridge log (console / window / logs/bridge.log)          # closes the page's OBI connection: obi_kick(reason)


async def obi_take():
    """For a job: take OBI from a page that holds it (its live view pauses)."""
    global obi_owner
    LOG("OBI: taken for a job / image" + (" (from a page)" if obi_owner not in (None, "job") else ""))
    if obi_owner is not None and obi_owner != "job" and obi_kick:
        obi_kick("OBI taken by a job, script image or autofocus: live view resumes when it is done")
        for _ in range(40):
            if obi_owner is None:
                break
            await asyncio.sleep(0.05)
    obi_owner = "job"


def obi_give_back():
    global obi_owner
    if obi_owner == "job":
        obi_owner = None
        LOG("OBI: job / image done, free for a page")


async def obi_session(ws, host, port):
    global obi_owner, obi_kick
    tcp = None
    kicked = None

    async def status(state, msg=""):
        await ws.send(json.dumps({"type": "status", "obi": state, "msg": msg}), text=True)

    def kick(reason):
        # Release at once: closing our own socket does not always wake pump_tcp's read (Windows).
        nonlocal kicked
        kicked = reason
        release()
        if not ws.closed:
            asyncio.ensure_future(status("down", reason))

    async def connect():
        nonlocal tcp, kicked
        global obi_owner, obi_kick
        if obi_owner == "job":
            await status("down", "OBI is in use by a job, script image or autofocus: live view resumes when it is done")
            return
        if obi_owner is not None and obi_owner is not ws:
            await status("down", "OBI is in use by another open page: close it, this page then connects")
            return
        kicked = None
        try:
            r, w = await asyncio.wait_for(asyncio.open_connection(host, port), 3)
            tcp = (r, w)
            obi_owner = ws
            obi_kick = kick
            await status("connected", f"{host}:{port}")
            LOG(f"OBI: page connected to the applet {host}:{port}")
            asyncio.ensure_future(pump_tcp(r))
        except Exception as e:  # noqa: BLE001 - report any connection failure to the page
            tcp = None
            await status("down", f"{host}:{port}: {e}")

    async def pump_tcp(r):
        nonlocal tcp
        try:
            while True:
                chunk = await r.read(1 << 18)
                if not chunk:
                    break
                await ws.send(chunk)
        except Exception:  # noqa: BLE001
            pass
        release()
        if not ws.closed:
            try:
                await status("down", kicked or "OBI closed the connection")
            except Exception:  # noqa: BLE001 - the page went away too
                pass

    def release():
        nonlocal tcp
        global obi_owner
        if tcp is not None:
            tcp[1].close()                 # also when OBI closed first (no CLOSE_WAIT left behind)
            tcp = None
        global obi_kick
        if obi_owner is ws:
            obi_owner = None
            obi_kick = None
            LOG("OBI: page link closed" + (f" ({kicked})" if kicked else ""))

    try:
        await connect()
        while True:
            m = await ws.recv()
            if m is None:
                break
            is_text, data = m
            if is_text:
                try:
                    cmd = json.loads(data).get("cmd")
                except ValueError:
                    cmd = None
                if cmd == "connect" and tcp is None:
                    await connect()
            elif tcp is not None:
                tcp[1].write(data)
                await tcp[1].drain()
    finally:
        release()


def focus_busy(args):
    """Why autofocus / auto-stig cannot start now, or None."""
    job = args.job
    if job and job.state in ("running", "paused"):
        return f"job '{job.name}' is {job.state} and holds OBI"
    if args.imaging:
        return "an image is being taken"
    f = args.focus
    if f and f.state in ("new", "running"):
        return f"{'autofocus' if f.kind == 'focus' else 'auto-stig'} is already running"
    return None


async def focus_api(path, method, body, args, reply_json):
    """/api/focus: GET state; POST /api/focus/start {"kind": "focus"|"stig", ...}; POST /api/focus/abort.
    Start replies at once; follow it with GET /api/focus or the {"t": "af"} lines on /api."""
    f = args.focus
    if path == "/api/focus" and method == "GET":
        reply_json("200 OK", f.info() if f else {"t": "af", "state": "none"})
    elif path == "/api/focus/abort" and method == "POST":
        if not f or f.state not in ("new", "running"):
            reply_json("409 Conflict", {"ok": False, "err": "no autofocus / auto-stig running"})
            return
        f.abort()
        reply_json("200 OK", {"ok": True})
    elif path == "/api/focus/start" and method == "POST":
        if FocusRun is None:
            reply_json("500 Internal Server Error", {"ok": False, "err": f"autofocus unavailable: {FOCUS_IMPORT_ERR}"})
            return
        busy = focus_busy(args)
        if busy:
            reply_json("409 Conflict", {"ok": False, "err": busy})
            return
        if args.box.state != "connected" or not args.box.status:
            reply_json("409 Conflict", {"ok": False, "err": "control box not connected"})
            return
        try:
            spec = json.loads(body.decode("utf-8", "replace")) if body.strip() else {}
            def notify(info):
                asyncio.ensure_future(args.box.broadcast(json.dumps(info)))
            run = FocusRun(spec.get("kind", "focus"), spec, args.box, args.log, notify,
                           obi_host=args.obi_host, obi_port=args.obi_port, obi_take=obi_take,
                           obi_release=obi_give_back)
        except (FocusError, ValueError, TypeError) as e:
            reply_json("400 Bad Request", {"ok": False, "err": str(e)})
            return
        args.focus = run
        asyncio.ensure_future(run.run())
        reply_json("200 OK", dict(run.info(), ok=True, started=True))
    else:
        reply_json("404 Not Found", {"err": "unknown focus API path"})


STALL_MIN_S = 60          # at most one page-reported wedge recovery per minute


async def obi_stalled(body, args, reply_json):
    """The page holds OBI and is scanning live, but no frame has come for a while (several frame
    times): the gateware is probably wedged (connected, no data; notes/OBI_USB_ERRORS.md event 3).
    Record it and restart OBI with the bitstream reloaded, as for a job's timed-out frame."""
    try:
        d = json.loads(body.decode("utf-8", "replace")) if body.strip() else {}
    except ValueError:
        d = {}
    svc = args.obi
    if svc is None:
        reply_json("200 OK", {"ok": False, "err": "no local OBI service (remote OBI or simulation)"})
        return
    if obi_owner in (None, "job"):
        reply_json("200 OK", {"ok": False, "err": "no page holds OBI now"})
        return
    now = time.time()
    if getattr(args, "stall_busy", False) or now - getattr(args, "stall_t", 0) < STALL_MIN_S:
        reply_json("200 OK", {"ok": False, "err": "a recovery ran less than a minute ago"})
        return
    args.stall_busy, args.stall_t = True, now
    waited = float(d.get("waited_s", 0) or 0)
    reason = (f"live view got no frame for {waited:.0f} s (expected one every {float(d.get('frame_s', 0) or 0):.2f} s; "
              f"{d.get('cfg', '')})")
    args.log(f"OBI: page reports {reason}")

    async def go():
        try:
            ok = await asyncio.to_thread(svc.recover, reason, True)
            args.log("OBI: recovered after the page's report" if ok else "OBI: recovery after the page's report failed")
        finally:
            args.stall_busy = False
    asyncio.ensure_future(go())
    reply_json("200 OK", {"ok": True, "started": True})


async def job_api(path, method, body, args, writer, reply_json):
    """/api/job...: check, start, state, pause / resume / abort, preview of the last frame."""
    job = args.job
    def spec():
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except ValueError as e:
            raise JobError(f"job is not valid JSON: {e}") from None
    try:
        if path == "/api/job" and method == "GET":
            reply_json("200 OK", job.info() if job else {"t": "job", "state": "none"})
        elif path == "/api/job/check" and method == "POST":
            reply_json("200 OK", dict(Job(spec(), args.box, args.obi_host, args.obi_port, args.log).check(), ok=True))
        elif path == "/api/job/start" and method == "POST":
            if job and job.state in ("running", "paused"):
                reply_json("409 Conflict", {"ok": False, "err": f"job '{job.name}' is still {job.state}"})
                return
            if args.imaging:
                reply_json("409 Conflict", {"ok": False, "err": "an image is being taken; try again in a moment"})
                return
            if args.focus and args.focus.state in ("new", "running"):
                reply_json("409 Conflict", {"ok": False, "err": "autofocus / auto-stig is running; try again when it is done"})
                return
            if args.box.state != "connected":
                raise JobError("control box not connected")
            def notify(info):
                asyncio.ensure_future(args.box.broadcast(json.dumps(info)))
            recover = None
            if args.obi is not None:
                async def recover(reason, wedged, stop):
                    return await asyncio.to_thread(args.obi.recover, reason, wedged, stop)
            j = Job(spec(), args.box, args.obi_host, args.obi_port, args.log, obi_take, obi_give_back, notify,
                    obi_recover=recover)
            summary = j.check()
            args.job = j
            asyncio.ensure_future(j.run())
            reply_json("200 OK", dict(summary, ok=True, started=True))
        elif path in ("/api/job/abort", "/api/job/pause", "/api/job/resume") and method == "POST":
            if not job or job.state not in ("running", "paused"):
                reply_json("409 Conflict", {"ok": False, "err": "no job running"})
                return
            getattr(job, path.rsplit("/", 1)[1])()
            reply_json("200 OK", dict(job.info(), ok=True))
        elif path == "/api/image" and method == "POST":
            if job and job.state in ("running", "paused"):
                reply_json("409 Conflict", {"ok": False, "err": f"job '{job.name}' is {job.state} and holds OBI"})
                return
            if args.imaging:
                reply_json("409 Conflict", {"ok": False, "err": "another image is being taken"})
                return
            if args.focus and args.focus.state in ("new", "running"):
                reply_json("409 Conflict", {"ok": False, "err": "autofocus / auto-stig is running"})
                return
            args.imaging = True
            try:
                body_spec = spec() if body.strip() else {}
                r = await snapshot(body_spec, args.box, args.obi_host, args.obi_port, obi_take, obi_give_back,
                                   float(body_spec.get("dwell_unit_ns", 125)), float(body_spec.get("hfw1_mm", 110)))
            finally:
                args.imaging = False
            reply_json("200 OK", r)
        elif path == "/api/job/preview.png" and method == "GET":
            if not job or not job.preview:
                reply_json("404 Not Found", {"err": "no frame yet"})
                return
            writer.write((f"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: {len(job.preview)}\r\n"
                          "Cache-Control: no-cache\r\nConnection: close\r\n\r\n").encode() + job.preview)
        else:
            reply_json("404 Not Found", {"err": "unknown job API path"})
    except JobError as e:
        if path == "/api/image":
            args.log(f"image failed: {e}")
        reply_json("400 Bad Request", {"ok": False, "err": str(e)})


async def handle(reader, writer, args):
    try:
        head = await reader.readuntil(b"\r\n\r\n")
    except Exception:  # noqa: BLE001
        writer.close()
        return
    lines = head.decode("latin-1").split("\r\n")
    try:
        method, path, _ = lines[0].split(" ", 2)
    except ValueError:
        writer.close()
        return
    hdrs = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            hdrs[k.strip().lower()] = v.strip()
    path = path.split("?", 1)[0]

    # Only this server's own pages and local programs: a web page from elsewhere must not be able
    # to drive the microscope (cross-site requests carry its Origin; DNS rebinding a foreign Host).
    host = hdrs.get("host", "").lower()
    origin = hdrs.get("origin", "")
    ok_hosts = {f"localhost:{args.port}", f"127.0.0.1:{args.port}", f"[::1]:{args.port}"}
    if host not in ok_hosts or (origin and origin.lower() not in {f"http://{h}" for h in ok_hosts}):
        writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()
        return

    def reply_json(code, obj):
        body = json.dumps(obj).encode()
        writer.write((f"HTTP/1.1 {code}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                      "Cache-Control: no-cache\r\nConnection: close\r\n\r\n").encode() + body)

    if path == "/api" and hdrs.get("upgrade", "").lower() == "websocket":
        key = hdrs.get("sec-websocket-key", "")
        acc = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Accept: {acc}\r\n\r\n").encode())
        await writer.drain()
        try:
            await ApiClient(WebSocket(reader, writer), args.box).run()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        writer.close()
        return

    if path.startswith("/api/"):
        box = args.box
        body_raw = b""
        if method == "POST":
            try:
                n = int(hdrs.get("content-length", "0"))
                body_raw = await reader.readexactly(n) if n else b""
            except (ValueError, asyncio.IncompleteReadError):
                body_raw = b""
        if path == "/api/window" and method == "POST":
            win = getattr(args, "window", None)
            if win is not None:
                win.show_req = True
            reply_json("200 OK", {"ok": True, "window": win is not None})
            await writer.drain()
            writer.close()
            return
        if path == "/api/focus" or path.startswith("/api/focus/"):
            await focus_api(path, method, body_raw, args, reply_json)
            await writer.drain()
            writer.close()
            return
        if path.startswith("/api/job") or path == "/api/image":
            await job_api(path, method, body_raw, args, writer, reply_json)
            await writer.drain()
            writer.close()
            return
        if path == "/api/status" and method == "GET":
            if box.status:
                body = box.status.encode()
                writer.write((f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                              "Cache-Control: no-cache\r\nConnection: close\r\n\r\n").encode() + body)
            else:
                reply_json("404 Not Found", dict(box.info(), err="no status: control box not connected"))
        elif path == "/api/obi/stalled" and method == "POST":
            await obi_stalled(body_raw, args, reply_json)
        elif path == "/api/box" and method == "GET":
            reply_json("200 OK", box.info())
        elif path == "/api/cmd" and method == "POST":
            raw = body_raw.decode("utf-8", "replace")
            text = raw
            if raw.lstrip().startswith("{"):
                try:
                    text = json.loads(raw).get("cmd", "")
                except ValueError:
                    text = ""
            r = await box.send(text)
            r.pop("r", None)
            reply_json("200 OK", r)
        else:
            reply_json("404 Not Found", {"err": "unknown API path"})
        await writer.drain()
        writer.close()
        return

    if path == "/obi" and hdrs.get("upgrade", "").lower() == "websocket":
        key = hdrs.get("sec-websocket-key", "")
        acc = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Accept: {acc}\r\n\r\n").encode())
        await writer.drain()
        ws = WebSocket(reader, writer)
        try:
            await obi_session(ws, args.obi_host, args.obi_port)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        writer.close()
        return

    if method != "GET":
        writer.write(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n")
    else:
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        full = os.path.realpath(os.path.join(ROOT, rel))
        if not full.startswith(ROOT + os.sep) or not os.path.isfile(full) or full.endswith(".py"):
            writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
        else:
            with open(full, "rb") as f:
                body = f.read()
            ctype = MIME.get(os.path.splitext(full)[1], mimetypes.guess_type(full)[0] or "application/octet-stream")
            writer.write((f"HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
                          "Cache-Control: no-cache\r\nConnection: close\r\n\r\n").encode() + body)
    await writer.drain()
    writer.close()


DEFAULT_OBI_DIR = r"C:\OBI823\Open-Beam-Interface\software"
CREATE_NO_WINDOW = 0x08000000


def parse_args():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=None, help="HTTP port for the page (default 8438; 8448 with --sim)")
    ap.add_argument("--obi-host", default="localhost", help="OBI applet TCP host")
    ap.add_argument("--obi-port", type=int, default=None, help="OBI applet TCP port (default 2224; 2234 with --sim)")
    ap.add_argument("--sim", action="store_true",
                    help="simulated control box and SEM (sim_box.py, tools/sem_sim.py): no hardware is opened; "
                         "for trying the page, autofocus and auto-stig")
    ap.add_argument("--sim-seed", type=int, default=1, help="--sim: seed for the hidden true focus / stigmators")
    ap.add_argument("--box-serial", help="USB serial number of the control-box Teensy (skips the search)")
    ap.add_argument("--box-port", help="serial port of the control box, e.g. COM3 (skips the search)")
    ap.add_argument("--no-box", action="store_true", help="do not open the control box (imaging only)")
    ap.add_argument("--open", action="store_true", help="open the page in the browser")
    ap.add_argument("--start-obi", action="store_true", help="start the OBI applet server if it is not running")
    ap.add_argument("--obi-dir", default=None,
                    help="OBI software folder with its .venv, for Start OBI (default: the folder set in the "
                         f"window, saved in webui/bridge_settings.json, else {DEFAULT_OBI_DIR})")
    ap.add_argument("--no-window", action="store_true", help="no status window (console only)")
    ap.add_argument("--obi-stock", action="store_true",
                    help="start OBI without the Glasgow dropped-client fix (to reproduce event 2)")
    ap.add_argument("--obi-trace", action="store_true", help="write OBI's TRACE lines to logs/obi.log (large)")
    a = ap.parse_args()
    if a.port is None:
        a.port = 8448 if a.sim else 8438
    if a.obi_port is None:
        a.obi_port = 2234 if a.sim else 2224
    if a.sim:
        a.obi_host, a.start_obi = "127.0.0.1", False
    return a


def existing_bridge(port):
    """If a bridge already serves this port: ask it to show its window and return True."""
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/window", data=b"", method="POST",
                                 headers={"Host": f"localhost:{port}"})
    try:
        with urllib.request.urlopen(req, timeout=2) as r:
            return json.loads(r.read()).get("ok", False)
    except Exception:  # noqa: BLE001 - not a bridge, or not answering
        return False


def port_free(port):
    import socket
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


async def serve(args, started):
    """The bridge itself: HTTP / WebSocket server, control-box link. Runs until args.stop is set."""
    log = args.log
    args.loop = asyncio.get_running_loop()
    args.stop = asyncio.Event()
    if args.sim:
        from sim_box import SimBox, start_sim_obi
        args.box = SimBox(log)
        try:
            args.sim_obi = await start_sim_obi(args.box, args.obi_port, args.sim_seed, log)
        except OSError as e:
            log(f"simulated OBI: port {args.obi_port} in use ({e})")
    else:
        args.box = BoxLink(port=args.box_port, serial_number=args.box_serial, enabled=not args.no_box, log=log)
    server = None
    for _ in range(40):                     # a bridge being restarted may still hold the port briefly
        try:
            # Both loopback addresses: Windows tries "localhost" as ::1 first, and a refused ::1
            # costs every client (scripts, the MCP server) about 2 s per request.
            server = await asyncio.start_server(lambda r, w: handle(r, w, args), ["127.0.0.1", "::1"], args.port)
            break
        except OSError:
            await asyncio.sleep(0.25)
    if server is None:
        args.error = f"port {args.port} is in use by another program"
        log(f"cannot start: {args.error}")
        started.set()
        return
    log(f"LEO 438VP UI: http://localhost:{args.port}/   (OBI relay -> {args.obi_host}:{args.obi_port})")
    if args.box.msg and not args.box.enabled:
        log(f"control box: {args.box.msg}")
    asyncio.ensure_future(args.box.run())
    asyncio.ensure_future(args.box.reap())
    started.set()
    if args.open:
        webbrowser.open(f"http://localhost:{args.port}/")
    async with server:
        await args.stop.wait()
        log("stopping")
        if args.job is not None and args.job.state in ("running", "paused"):
            args.job.abort()
            await asyncio.sleep(0.5)
        await args.box.release()
        server.close()
    await asyncio.sleep(0.2)


def restart_cmd():
    exe = sys.executable
    return [exe, os.path.abspath(__file__)] + [a for a in sys.argv[1:] if a != "--open"]


def main():
    windowed = sys.stdout is None or os.path.basename(sys.executable).lower() == "pythonw.exe"
    if windowed:                                      # pythonw (shortcut, restart): keep a log file
        os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
        f = open(os.path.join(ROOT, "logs", "bridge.log"), "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = f
        print(f"\n==== {time.strftime('%Y-%m-%d %H:%M:%S')} pid {os.getpid()}: {' '.join(sys.argv)}")
    args = parse_args()
    from obi_service import load_settings
    saved = load_settings().get("obi_dir")
    if args.obi_dir:
        args.obi_dir_source = "--obi-dir"
    elif saved:
        args.obi_dir, args.obi_dir_source = saved, "saved"
    elif os.path.isdir(DEFAULT_OBI_DIR):
        args.obi_dir, args.obi_dir_source = DEFAULT_OBI_DIR, "default"
    else:
        args.obi_dir_source = "none"
    args.job = None
    args.imaging = False
    args.focus = None
    args.window = None
    args.error = None
    args.crashed = None
    args.obi_owner = lambda: obi_owner

    if not port_free(args.port) and existing_bridge(args.port):
        print(f"A bridge is already running on port {args.port}: brought its window forward.")
        if args.open:
            webbrowser.open(f"http://localhost:{args.port}/")
        return

    win = None
    if not args.no_window:
        try:
            from bridge_window import StatusWindow
        except Exception as e:  # noqa: BLE001 - no tkinter: run without the window
            print(f"no status window ({e})")
            StatusWindow = None
    def log(msg):
        try:
            if sys.stdout is not None:
                t = time.time()
                print(f"{time.strftime('%H:%M:%S', time.localtime(t))}.{int(t * 1000) % 1000:03d} {msg}")
                sys.stdout.flush()
        except (OSError, ValueError):       # no usable console: never let logging stop the bridge
            pass
        if win is not None:
            win.add_log(msg)
    args.log = log
    global LOG
    LOG = log

    def obi_context():
        j = args.job
        o = obi_owner
        c = {"obi_owner": "job / image" if o == "job" else "page" if o is not None else "nobody",
             "bridge_pid": os.getpid()}
        if j is not None and j.state in ("running", "paused"):
            c.update(job=j.name, job_step=j.step_text, job_captures=j.captures, job_out=j.out)
        f = args.focus
        if f is not None and f.state in ("new", "running"):
            c.update(focus=f"{f.kind} {f.mode}: {f.phase}")
        return c
    args.obi = None
    if args.obi_host in ("localhost", "127.0.0.1", "::1") and not args.sim:
        from obi_service import ObiService
        args.obi = ObiService(args.obi_dir, args.obi_port, log, auto=args.start_obi, stock=args.obi_stock,
                              trace=args.obi_trace, context=obi_context)
        log(f"OBI folder: {args.obi_dir or '(none)'} ({args.obi_dir_source})")

    def start_obi():
        if args.obi is None or not args.start_obi:
            return
        if args.obi.listening():
            log(f"OBI: already running on :{args.obi_port}"
                + ("" if args.obi.running() else " (started elsewhere: the watchdog restarts it if it goes away)"))
        else:
            args.obi.start(why="--start-obi")

    if args.no_window or StatusWindow is None:
        start_obi()
        started = asyncio.Event()
        try:
            asyncio.run(serve(args, started))
        except KeyboardInterrupt:
            pass
        return

    started = threading.Event()

    class _Ev:                               # serve() sets it from the loop thread
        def set(self):
            started.set()
    def run_serve():
        try:
            asyncio.run(serve(args, _Ev()))
        except BaseException as e:  # noqa: BLE001 - show it in the window instead of a silent dead bridge
            import traceback
            args.crashed = f"{type(e).__name__}: {e}"
            log("BRIDGE STOPPED by an error:\n" + traceback.format_exc())
            started.set()
        else:
            if not restart["on"] and not getattr(args, "stop", None) is None and not args.stop.is_set():
                args.crashed = "server ended"
    th = threading.Thread(target=run_serve, daemon=True)
    restart = {"on": False}

    def call(fn):
        res = fn()
        if asyncio.iscoroutine(res):
            asyncio.run_coroutine_threadsafe(res, args.loop)

    def stop():
        if getattr(args, "loop", None) and getattr(args, "stop", None):
            args.loop.call_soon_threadsafe(args.stop.set)

    def do_restart():
        restart["on"] = True
        stop()

    win = StatusWindow(args, None, lambda fn: args.loop.call_soon_threadsafe(call, fn), stop, do_restart)
    args.window = win
    th.start()
    started.wait(15)
    if args.error:
        from tkinter import messagebox
        messagebox.showerror("LEO 438VP bridge", f"Cannot start the bridge: {args.error}.", parent=win.root)
        return
    start_obi()
    try:
        win.run()
    except KeyboardInterrupt:
        pass
    stop()
    th.join(5)
    if restart["on"]:
        log("restarting")
        subprocess.Popen(restart_cmd(), cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,
                         creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)


if __name__ == "__main__":
    main()
