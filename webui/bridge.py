"""LEO 438VP web UI bridge: the SEM server.

Owns the control box (Teensy, USB serial) and relays the Open Beam Interface applet, and serves
the page at http://localhost:8438/. Pages, scripts and (later) the MCP server are its clients.

    python bridge.py [--port 8438] [--obi-host localhost] [--obi-port 2224]
                     [--box-serial <USB serial no.> | --box-port COM3 | --no-box]

Needs pyserial for the control box (pip install pyserial); without it only imaging works.
Listens on 127.0.0.1 only, and refuses requests whose Host or Origin is not this server.

WebSocket /api (control box; same commands and JSON lines as firmware/PROTOCOL.md):
  client->bridge: {"id":12,"cmd":"beam on"}            one command; the reply comes back with "r":12
                  {"op":"box","on":false|true}          release the serial port / connect again
  bridge->client: the box's JSON lines (st, ev, tr, hello, set, replies)
                  {"t":"bridge","box":"connected"|"searching"|"down"|"off","port":..,"sn":..,"msg":..}
HTTP:
  GET  /api/status      last status object (404 when the box is not connected)
  GET  /api/box         bridge / box state
  POST /api/cmd         body: one command line (text/plain) or {"cmd":"..."}; returns the reply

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
import sys

from box_link import ApiClient, BoxLink
from job_runner import Job, JobError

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
obi_kick = None          # closes the page's OBI connection: obi_kick(reason)


async def obi_take():
    """For a job: take OBI from a page that holds it (its live view pauses)."""
    global obi_owner
    if obi_owner is not None and obi_owner != "job" and obi_kick:
        obi_kick("OBI taken by a running job: live view resumes when it ends")
        for _ in range(40):
            if obi_owner is None:
                break
            await asyncio.sleep(0.05)
    obi_owner = "job"


def obi_give_back():
    global obi_owner
    if obi_owner == "job":
        obi_owner = None


async def obi_session(ws, host, port):
    global obi_owner, obi_kick
    tcp = None
    kicked = None

    async def status(state, msg=""):
        await ws.send(json.dumps({"type": "status", "obi": state, "msg": msg}), text=True)

    def kick(reason):
        nonlocal kicked
        kicked = reason
        if tcp is not None:
            tcp[1].close()                 # pump_tcp ends, releases, and tells the page why

    async def connect():
        nonlocal tcp, kicked
        global obi_owner, obi_kick
        if obi_owner == "job":
            await status("down", "OBI is in use by a running job: live view resumes when it ends")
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
            if args.box.state != "connected":
                raise JobError("control box not connected")
            def notify(info):
                asyncio.ensure_future(args.box.broadcast(json.dumps(info)))
            j = Job(spec(), args.box, args.obi_host, args.obi_port, args.log, obi_take, obi_give_back, notify)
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
        elif path == "/api/job/preview.png" and method == "GET":
            if not job or not job.preview:
                reply_json("404 Not Found", {"err": "no frame yet"})
                return
            writer.write((f"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: {len(job.preview)}\r\n"
                          "Cache-Control: no-cache\r\nConnection: close\r\n\r\n").encode() + job.preview)
        else:
            reply_json("404 Not Found", {"err": "unknown job API path"})
    except JobError as e:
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
    ok_hosts = {f"localhost:{args.port}", f"127.0.0.1:{args.port}"}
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
        if path.startswith("/api/job"):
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


async def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=8438, help="HTTP port for the page (default 8438)")
    ap.add_argument("--obi-host", default="localhost", help="OBI applet TCP host")
    ap.add_argument("--obi-port", type=int, default=2224, help="OBI applet TCP port (default 2224)")
    ap.add_argument("--box-serial", help="USB serial number of the control-box Teensy (skips the search)")
    ap.add_argument("--box-port", help="serial port of the control box, e.g. COM3 (skips the search)")
    ap.add_argument("--no-box", action="store_true", help="do not open the control box (imaging only)")
    args = ap.parse_args()

    def log(msg):
        print(msg)
        sys.stdout.flush()

    args.log = log
    args.job = None
    args.box = BoxLink(port=args.box_port, serial_number=args.box_serial, enabled=not args.no_box, log=log)
    server = await asyncio.start_server(lambda r, w: handle(r, w, args), "127.0.0.1", args.port)
    log(f"LEO 438VP UI: http://localhost:{args.port}/   (OBI relay -> {args.obi_host}:{args.obi_port})")
    if args.box.msg and not args.box.enabled:
        log(f"control box: {args.box.msg}")
    asyncio.ensure_future(args.box.run())
    asyncio.ensure_future(args.box.reap())
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
