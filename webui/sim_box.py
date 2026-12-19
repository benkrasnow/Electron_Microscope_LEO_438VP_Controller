"""Simulated control box and SEM for `bridge.py --sim` (no hardware is touched).

SimBox has the BoxLink interface the bridge uses (state, status, hello, info, send, broadcast,
run, reap, connect, release). It answers commands like the box would for the column settings
(wd, focus, stig, mag, rot, wobble, scan, shift, kv, probe, ...), with ok:true for the rest, and
sends telemetry every 250 ms. Its status changes at once with each command (the real box sends
it every 250 ms; the simulated OBI must see each WD at once, as the real beam would).

start_sim_obi() serves the simulated OBI (tools/mock_obi.py --sim) on the OBI port, rendering
frames from SimBox's live values through tools/sem_sim.py (hidden true focus and stigmator
centre, printed in the bridge log, so autofocus / auto-stig results can be checked).
"""
import asyncio
import copy
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))

STATUS = {
    "t": "st", "up": 0, "rtc": 0,
    "sys": {"op": "none", "act": "", "sum": "SIMULATED  -  BEAM ON", "dirty": False, "drops": 0},
    "vac": {"link": True, "cfg": True, "st": "SPVR", "txt": "Vacuum ready (simulated)", "raw": 302,
            "torr": 9.8e-05, "inh": 0, "ready": True, "ver": "SIM"},
    "vp": {"link": True, "hs": True, "st": 3, "name": "PUMPING_LP", "req": 3, "gauge": 399, "pa": 0, "tgt": 20,
           "v8": 2, "v14": 0, "err": 0},
    "eht": {"link": True, "ready": True, "beam": "on", "sb": 64, "word": 3847, "kv": 10, "kvset": 10, "fil": 2468,
            "filset": 2468, "emis": 400, "kvout": 10, "emisout": 400, "coll": 300, "pm1": 1912, "cool": 30,
            "cold": False, "act": "", "id": "SIM"},
    "stg": {"valid": True, "homed": True, "mv": False, "lim": False, "homing": False,
            "pos": [50, 50, 1, 0, 0], "c": [8388608, 8286749, 7323727, 8388608, 8388608]},
    "eo": {"link": True, "mode": "external", "mag": 5000, "range": 1, "speed": 5, "rot": 0, "wd": 14.6, "tilt": 0,
           "objc": 790, "focus": 2234, "stigx": 2048, "stigy": 2048, "probe": 300, "pcmin": 1, "pcmax": 100000,
           "obeam": True, "model": True, "obmode": 0, "ap": 50, "kvlens": 10, "wob": 0, "wobfast": 1,
           "frz": False, "frames": 0, "q": 0, "line_us": 2811},
    "btn": [0, 0, 0],
    "init": {"eht": "running", "stg": "running", "vp": "running", "eo": "running", "need": False},
}


class SimBox:
    def __init__(self, log=print, start_wd=None):
        self.log = log
        self.enabled = True
        self.state = "connected"
        self.msg = "simulated control box (bridge --sim)"
        self.port, self.sn = "SIM", "SIM"
        self.st = copy.deepcopy(STATUS)
        if start_wd is not None:
            self.st["eo"]["wd"] = float(start_wd)
        self.eo = self.st["eo"]
        self.t0 = time.time()
        self.hello = json.dumps({"t": "hello", "fw": "leo_control (simulated)", "ver": "sim", "proto": 1})
        self.clients = set()
        self.status = None
        self._refresh()

    def info(self):
        return {"t": "bridge", "box": self.state, "port": self.port, "sn": self.sn, "msg": self.msg}

    def _refresh(self):
        self.st["up"] = int((time.time() - self.t0) * 1000)
        self.st["rtc"] = int(time.time())
        self.status = json.dumps(self.st)
        self.status_obj = self.st

    async def broadcast(self, line):
        for c in list(self.clients):
            await c.send_line(line)

    def _do(self, w):
        eo, eht = self.eo, self.st["eht"]
        c = w[0]
        f = [float(x) for x in w[1:] if _num(x)]
        if c == "wd" and f:
            eo["wd"] = min(150.0, max(2.0, f[0]))
        elif c == "focus" and f:
            eo["focus"] = f[0]          # objective DAC; the simulation follows "wd" only
        elif c == "stig" and len(f) >= 2:
            eo["stigx"], eo["stigy"] = (int(min(4095, max(0, v))) for v in f[:2])
        elif c == "mag" and f:
            eo["mag"] = min(1e6, max(1.0, f[0]))
        elif c == "rot" and f:
            eo["rot"] = f[0]
        elif c == "tilt" and f:
            eo["tilt"] = f[0]
        elif c == "wobble" and f:
            eo["wob"] = min(100.0, max(0.0, f[0]))
            if len(w) > 2:
                eo["wobfast"] = 0 if w[2] == "slow" else 1
        elif c == "scan" and len(w) > 1:
            eo["mode"] = {"ext": "external"}.get(w[1], w[1])
        elif c == "speed" and f:
            eo["speed"] = int(f[0])
        elif c == "kv" and f:
            eht["kv"] = eht["kvset"] = eht["kvout"] = eo["kvlens"] = f[0]
        elif c == "probe" and f:
            eo["probe"] = f[0]
        elif c == "beam" and len(w) > 1:
            eht["beam"] = "on" if w[1] == "on" else "off"
        elif c in ("hello",):
            return json.loads(self.hello) | {"ok": True}
        elif c == "time":
            return {"ok": True, "rtc": int(time.time())}
        elif c == "status":
            self._refresh()
            return dict(self.st, ok=True)
        elif c == "get" and len(w) > 1:
            return {"ok": True, "value": 0, "def": 0, "min": 0, "max": 0, "unit": "", "flags": 0,
                    "desc": "simulated box: settings are not modelled"}
        return {"ok": True}

    def send(self, text, client=None, cid=None):
        fut = asyncio.get_running_loop().create_future()
        w = " ".join(str(text).split()).split()
        if not w:
            r = {"ok": False, "err": "empty command"}
        else:
            try:
                r = self._do(w)
            except Exception as e:  # noqa: BLE001
                r = {"ok": False, "err": f"simulated box: {e}"}
            self._refresh()
        r = dict(r, r=cid)
        if client is not None:
            asyncio.ensure_future(client.send_line(json.dumps(r)))
        fut.set_result(r)
        return fut

    async def run(self):
        while True:
            self._refresh()
            await self.broadcast(self.status)
            await asyncio.sleep(0.25)

    async def reap(self):
        return

    async def connect(self):
        self.state = "connected"

    async def release(self):
        pass


def _num(x):
    try:
        float(x)
        return True
    except ValueError:
        return False


async def start_sim_obi(box, port, seed, log):
    """Serve the simulated OBI on 127.0.0.1:port, following box.eo."""
    sys.path.insert(0, os.path.join(HERE, "tools"))
    import mock_obi
    mock_obi.SIM = mock_obi.Sim(lambda: box.eo, seed)
    srv = await asyncio.start_server(mock_obi.session, "127.0.0.1", port)
    log(f"simulated OBI on 127.0.0.1:{port}; hidden truth {mock_obi.SIM.truth()}")
    return srv
