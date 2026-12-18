"""Control-box (Teensy) link for the bridge: owns the USB serial port and shares it.

The bridge is the only program that opens the control box. Pages, scripts and the MCP server
all talk to the box through the bridge (WebSocket /api, HTTP /api/...), so any number of them
can watch it at once and their commands go to the box one at a time.

Finding the box: the control box sends a {"t":"hello","fw":"leo_control",...} line as soon as a
port is opened (DTR asserted). The bridge opens each PJRC (Teensy) serial port and listens for
that line, without sending anything, so another Teensy on the PC (the serial logger, say) is
never sent a byte. A port that stays silent is not probed again until it is unplugged and comes
back, or the bridge restarts. --box-port / --box-serial skip the search.

Needs pyserial (pip install pyserial).
"""
import asyncio
import json
import threading
import time

try:
    import serial
    from serial.tools import list_ports
except ImportError:          # reported by the bridge at start-up
    serial = None

PJRC_VID = 0x16C0
PROBE_S = 2.5                # how long to listen for "hello" on a candidate port
RETRY_S = 2.0
CMD_TIMEOUT_S = 20.0


class BoxLink:
    def __init__(self, port=None, serial_number=None, enabled=True, log=print):
        self.want_port, self.want_sn = port, serial_number
        self.enabled = enabled and serial is not None
        self.log = log
        self.ser = None
        self.port = None
        self.sn = None
        self.state = "off" if not self.enabled else "searching"
        self.msg = "pyserial is not installed (pip install pyserial)" if serial is None else ""
        self.hello = None            # last hello line (str)
        self.status = None           # last "st" line (str)
        self.status_obj = None
        self.clients = set()         # ApiClient
        self.pending = {}            # box id -> (client or None, client id, future or None, text, t0)
        self.next_id = 1
        self.list_owner = None       # box id of the running "list"
        self.not_box = set()         # (device, serial number) found silent 3 times
        self.silent = {}             # (device, serial number) -> times found silent
        self.loop = None
        self.wake = None

    # ------------------------------------------------------------ state shown to clients
    def info(self):
        return {"t": "bridge", "box": self.state, "port": self.port, "sn": self.sn, "msg": self.msg}

    async def broadcast(self, line):
        for c in list(self.clients):
            await c.send_line(line)

    async def set_state(self, state, msg=""):
        if state == self.state and msg == self.msg:
            return
        self.state, self.msg = state, msg
        if msg:
            self.log(f"control box: {state} - {msg}")
        else:
            self.log(f"control box: {state}")
        await self.broadcast(json.dumps(self.info()))

    # ------------------------------------------------------------ connection
    def candidates(self):
        ports = [p for p in list_ports.comports() if p.vid == PJRC_VID]
        if self.want_port:
            return [p for p in list_ports.comports() if p.device.lower() == self.want_port.lower()]
        if self.want_sn:
            return [p for p in ports if (p.serial_number or "") == self.want_sn]
        # Forget silent ports that went away, so a re-plugged one is probed again.
        present = {(p.device, p.serial_number) for p in ports}
        self.not_box &= present
        self.silent = {k: v for k, v in self.silent.items() if k in present}
        return [p for p in ports if (p.device, p.serial_number) not in self.not_box]

    def _probe(self, dev):
        """Open dev and wait for the hello line. Returns (serial, hello) or (None, None). Sends nothing."""
        try:
            s = serial.Serial(dev, 115200, timeout=0.2, write_timeout=1)
        except Exception as e:  # noqa: BLE001 - busy, gone, access denied
            return None, None, str(e)
        try:
            s.dtr = True
            s.rts = True
        except Exception:  # noqa: BLE001
            pass
        buf, t0 = b"", time.time()
        while time.time() - t0 < PROBE_S:
            try:
                buf += s.read(4096)
            except Exception as e:  # noqa: BLE001
                s.close()
                return None, None, str(e)
            for ln in buf.split(b"\n"):
                if b'"t":"hello"' in ln and b'"fw":"leo_control"' in ln:
                    return s, ln.decode("utf-8", "replace").strip(), ""
            buf = buf[-8192:]
        s.close()
        return None, None, "no hello"

    async def run(self):
        self.loop = asyncio.get_running_loop()
        self.wake = asyncio.Event()
        while True:
            if not self.enabled:
                await self.set_state("off", self.msg if serial is None else "released (press Control box to connect)")
                await self.wait(None)
                continue
            if self.ser is None:
                await self.set_state("searching")
                found = None
                for p in self.candidates():
                    s, hello, why = await asyncio.to_thread(self._probe, p.device)
                    if s:
                        found = (p, s, hello)
                        break
                    key = (p.device, p.serial_number)
                    if why == "no hello" and not (self.want_port or self.want_sn):
                        # Three silent looks (a box that was just rebooting answers on the next one).
                        self.silent[key] = self.silent.get(key, 0) + 1
                        if self.silent[key] >= 3:
                            self.not_box.add(key)
                            self.log(f"control box: {p.device} (USB serial {p.serial_number}) is not the control box; not probing it again")
                    elif why != "no hello":
                        self.msg = f"{p.device}: {why}"
                if not found:
                    await self.set_state("down", self.msg or "no control box found (plugged in? running leo_control?)")
                    await self.wait(RETRY_S)
                    continue
                p, s, hello = found
                self.ser, self.port, self.sn, self.hello = s, p.device, p.serial_number, hello
                await self.set_state("connected", f"{p.device}, USB serial {p.serial_number}")
                if not (self.want_port or self.want_sn):
                    self.log(f"control box: start with --box-serial {p.serial_number} to skip the search next time")
                await self.broadcast(hello)
                threading.Thread(target=self._reader, args=(s,), daemon=True).start()
                # Set the box's clock from the PC on every connection (as the page used to).
                self.send(f"time {int(time.time())}")
            await self.wait(None)

    async def wait(self, timeout):
        self.wake.clear()
        try:
            await asyncio.wait_for(self.wake.wait(), timeout)
        except asyncio.TimeoutError:
            pass

    def _reader(self, s):
        pend = b""
        while self.ser is s:
            try:
                data = s.read(65536)
            except Exception:  # noqa: BLE001 - unplugged, rebooted
                break
            if not data:
                continue
            pend += data
            while b"\n" in pend:
                ln, pend = pend.split(b"\n", 1)
                ln = ln.strip()
                if ln:
                    self.loop.call_soon_threadsafe(self._line, ln.decode("utf-8", "replace"))
        self.loop.call_soon_threadsafe(self._lost, s, "connection lost")

    def _lost(self, s, why):
        if self.ser is not s:
            return
        self.ser = None
        try:
            s.close()
        except Exception:  # noqa: BLE001
            pass
        for bid, (c, cid, fut, text, _) in list(self.pending.items()):
            self._finish(bid, {"r": cid, "ok": False, "err": f"control box {why}"})
        self.list_owner = None
        self.status = self.status_obj = None
        asyncio.ensure_future(self.set_state("down", why))
        self.wake.set()

    async def release(self):
        """Close the port (so another program can use it) and stop searching."""
        self.enabled = False
        s = self.ser
        if s:
            self._lost(s, "released")
        self.wake.set()

    async def connect(self):
        if serial is None:
            return
        self.enabled = True
        self.not_box.clear()
        self.silent.clear()
        self.wake.set()

    # ------------------------------------------------------------ lines from the box
    def _line(self, line):
        if not line.startswith("{"):
            return
        if line.startswith('{"t":"st"'):
            self.status = line
            if '"r":' not in line[-40:]:             # telemetry; the "status" command's reply ends with "r"
                asyncio.ensure_future(self.broadcast(line))
                return
        if line.startswith('{"t":"set"'):
            own = self.pending.get(self.list_owner)
            if own and own[0]:
                asyncio.ensure_future(own[0].send_line(line))
            return
        try:
            m = json.loads(line)
        except ValueError:
            return
        if "r" in m:
            self._finish(m["r"], m)
            return
        if m.get("t") == "hello":
            self.hello = line
        asyncio.ensure_future(self.broadcast(line))

    def _finish(self, bid, m):
        ent = self.pending.pop(bid, None)
        if bid == self.list_owner:
            self.list_owner = None
        if not ent:
            return
        c, cid, fut, text, _ = ent
        m = dict(m, r=cid)
        if fut and not fut.done():
            fut.set_result(m)
        if c:
            asyncio.ensure_future(c.send_line(json.dumps(m)))

    # ------------------------------------------------------------ commands to the box
    def send(self, text, client=None, cid=None):
        """Queue one command line. Returns a future with the reply dict (r = cid)."""
        fut = asyncio.get_running_loop().create_future()
        text = " ".join(str(text).replace("\r", " ").replace("\n", " ").split())
        if not text:
            fut.set_result({"r": cid, "ok": False, "err": "empty command"})
            return fut
        if self.ser is None:
            fut.set_result({"r": cid, "ok": False, "err": f"control box not connected ({self.state})"})
            return fut
        is_list = text == "list" or text.startswith("list ")
        if is_list and self.list_owner is not None:
            fut.set_result({"r": cid, "ok": False, "err": "another client is reading the settings list; try again"})
            return fut
        bid = self.next_id
        self.next_id += 1
        self.pending[bid] = (client, cid, fut, text, time.time())
        if is_list:
            self.list_owner = bid
        try:
            self.ser.write(f"#{bid} {text}\n".encode())
        except Exception as e:  # noqa: BLE001
            self._finish(bid, {"ok": False, "err": f"write failed: {e}"})
        return fut

    async def reap(self):
        """Fail commands that got no reply."""
        while True:
            await asyncio.sleep(1)
            now = time.time()
            for bid, ent in list(self.pending.items()):
                if now - ent[4] > CMD_TIMEOUT_S:
                    self._finish(bid, {"ok": False, "err": "no reply from the control box"})


class ApiClient:
    """One WebSocket client of /api."""

    def __init__(self, ws, box):
        self.ws, self.box = ws, box

    async def send_line(self, line):
        try:
            await self.ws.send(line, text=True)
        except Exception:  # noqa: BLE001 - client went away; its session ends on its own
            pass

    async def run(self):
        box = self.box
        box.clients.add(self)
        try:
            await self.send_line(json.dumps(box.info()))
            if box.hello:
                await self.send_line(box.hello)
            if box.status:
                await self.send_line(box.status)
            while True:
                m = await self.ws.recv()
                if m is None:
                    break
                is_text, data = m
                if not is_text:
                    continue
                try:
                    req = json.loads(data)
                except ValueError:
                    continue
                if "cmd" in req:
                    box.send(req["cmd"], self, req.get("id"))
                elif req.get("op") == "box":
                    await (box.connect() if req.get("on") else box.release())
        finally:
            box.clients.discard(self)
