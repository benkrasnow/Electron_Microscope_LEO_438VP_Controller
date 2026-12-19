"""Stand-in for the OBI applet's TCP endpoint, for testing the page and bridge without a Glasgow.

Speaks the OBI command stream (Synchronize, RasterRegion, RasterPixelRun, Flush, ...) and returns
synthetic pixels plus FF FF <cookie> sync markers, paced to roughly the requested dwell time.
    python tools/mock_obi.py [--port 2224]

--sim: a simulated SEM (tools/sem_sim.py) instead of the fixed pattern. Each frame is rendered
from the control box's live magnification, WD, stigmators and wobble, read from a bridge's
/api/status (--bridge), through a settling objective; for autofocus / auto-stig development:
    python tools/mock_obi.py --port 2234 --sim --bridge http://127.0.0.1:8447
    python bridge.py --port 8447 --obi-port 2234
The hidden true focus and stigmator centre are printed (and written to --truth, JSON).
"""
import argparse
import asyncio
import math
import random
import struct
import time

LEN = {0x0: 3, 0x1: 1, 0x2: 1, 0x3: 1, 0x4: 1, 0x5: 1, 0x6: 3, 0x9: 3, 0xA: 13, 0xB: 3, 0xC: 5, 0xD: 3, 0xE: 7, 0xF: 5}


_cache = {}
PACE_NS = 125          # simulated time per dwell count (--pace 0: as fast as possible)
SIM = None             # Sim() with --sim
STALL_AFTER = None     # --stall-after N: after N frames, accept commands and send nothing (a wedge)
FRAMES = 0             # frames started, all connections


class Sim:
    """Simulated column state: `source` is a bridge URL (its /api/status is polled in a thread)
    or a callable returning the live "eo" dict (bridge.py --sim, in-process)."""

    def __init__(self, source, seed):
        import json
        import os
        import sys
        import threading
        import urllib.request
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import numpy as np
        import sem_sim
        self.np, self.ss = np, sem_sim
        self.opt = sem_sim.Optics(seed=seed)
        self.rng = np.random.default_rng(seed + 1)
        self.st = {"mag": 1000.0, "wd": self.opt.wd_focus + 0.5, "stigx": 2048, "stigy": 2048, "wob": 0, "wobfast": 1}
        self.lens = sem_sim.LensState(self.opt, self.st["wd"])
        self.cache = {}
        self.ok = False
        if callable(source):
            self.st = source()
            self.ok = True
            return
        bridge = source

        def poll():
            while True:
                try:
                    with urllib.request.urlopen(bridge + "/api/status", timeout=2) as r:
                        d = json.loads(r.read())
                    eo = d.get("eo") or {}
                    for k in ("mag", "wd", "stigx", "stigy", "wob", "wobfast"):
                        if eo.get(k) is not None:
                            self.st[k] = eo[k]
                    self.ok = True
                except Exception:  # noqa: BLE001
                    self.ok = False
                time.sleep(0.03)
        threading.Thread(target=poll, daemon=True).start()

    def truth(self):
        o = self.opt
        return {"wd_focus": round(o.wd_focus, 5), "stig0": list(o.stig0), "beta_deg": round(math.degrees(o.beta), 2),
                "alpha": o.alpha, "tau_s": o.tau, "s_um_per_count": o.s_um}

    def render(self, region, mode, dwell_counts):
        np = self.np
        st = self.st if isinstance(self.st, dict) else {}
        wd = self.lens.update(float(st["wd"]))
        wob = 0.0
        if st.get("wob"):
            f = 4.0 if st.get("wobfast", 1) else 0.7
            wob = float(st["wob"]) / 100 * 30.0 * math.sin(2 * math.pi * f * time.time())   # um
        v = self.ss.frame(self.opt, region, float(st["mag"]), wd, (st["stigx"], st["stigy"]),
                          dwell_counts * PACE_NS if PACE_NS else dwell_counts * 125, self.rng, wob, self.cache)
        px = (v * 0.8 * 16383).astype(np.uint16)
        return (px << 2).astype(">u2").tobytes() if mode == 0 else (px >> 6).astype(np.uint8).tobytes() if mode == 1 else b""


def pattern(region, mode):
    """Synthetic frame as wire bytes, built once per region and mode. Pixel values depend on the
    DAC position (x = x_start + i * step), so a sub-region shows its part of the field."""
    key = (region, mode)
    if key not in _cache:
        if len(_cache) > 64:
            _cache.clear()
        xs, w, xstep, ys, h, ystep = region
        try:
            import numpy as np
            x = xs + np.arange(w) * (xstep / 256)
            y = ys + np.arange(h) * (ystep / 256)
            X, Y = np.meshgrid(x, y)
            v = 0.5 + 0.3 * np.sin(X * 0.003) * np.cos(Y * 0.0025)
            v += 0.15 * ((np.floor(X / 512) + np.floor(Y / 512)) % 2)            # 512-code checkerboard
            v += np.random.uniform(-0.05, 0.05, v.shape)
            px = np.clip(v * 0.8 * 16383, 0, 16383).astype(np.uint16)
            _cache[key] = (px << 2).astype(">u2").tobytes() if mode == 0 else (px >> 6).astype(np.uint8).tobytes() if mode == 1 else b""
        except ImportError:
            px = []
            for j in range(h):
                for i in range(w):
                    X, Y = xs + i * xstep / 256, ys + j * ystep / 256
                    v = 0.5 + 0.3 * math.sin(X * 0.003) * math.cos(Y * 0.0025) + 0.15 * ((int(X // 512) + int(Y // 512)) % 2)
                    px.append(max(0, min(16383, int(v * 0.8 * 16383))))
            if mode == 0:
                _cache[key] = struct.pack(f">{len(px)}H", *[p << 2 for p in px])
            elif mode == 1:
                _cache[key] = bytes(p >> 6 for p in px)
            else:
                _cache[key] = b""
    return _cache[key]


async def session(reader, writer):
    buf = b""
    mode = 0                      # 0 = 16-bit, 1 = 8-bit, 2 = none
    region = (0, 512, 8192, 0, 512, 8192)
    pos = 0
    frame = 0
    simg = None
    print("client connected")
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            buf += data
            out = bytearray()
            while buf:
                kind = buf[0] >> 4
                n = LEN.get(kind)
                if n is None:
                    buf = buf[1:]
                    continue
                if len(buf) < n:
                    break
                c, buf = buf[:n], buf[n:]
                if kind == 0x0:
                    mode = (c[0] >> 1) & 3
                    out += b"\xff\xff" + c[1:3]
                elif kind == 0xA:
                    region = struct.unpack(">6H", c[1:])
                    pos = 0
                    frame += 1
                    global FRAMES
                    FRAMES += 1
                    if STALL_AFTER is not None and FRAMES == STALL_AFTER + 1:
                        print(f"stalling after {STALL_AFTER} frames (as a wedged gateware)")
                    simg = None                                 # rendered at the frame's first run
                elif kind == 0xC:
                    length, dwell = struct.unpack(">HH", c[1:])
                    count = length + 1
                    if SIM is not None:
                        if simg is None:
                            simg = await asyncio.to_thread(SIM.render, region, mode, dwell)
                        img = simg
                    else:
                        img = pattern(region, mode)
                    bpp = 2 if mode == 0 else (1 if mode == 1 else 0)
                    shift = 0
                    start = (pos * bpp + shift) % max(len(img), 1)
                    need = count * bpp
                    while need > 0 and img:                         # copy with wrap-around
                        k = min(need, len(img) - start)
                        out += memoryview(img)[start:start + k]
                        need -= k
                        start = 0
                    pos += count
                    await asyncio.sleep(count * max(dwell, 1) * PACE_NS * 1e-9)
            if STALL_AFTER is not None and FRAMES > STALL_AFTER:
                out = bytearray()
            if out:
                writer.write(bytes(out))
                await writer.drain()
    except ConnectionError:
        pass
    print("client disconnected")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=2224)
    ap.add_argument("--pace", type=float, default=125, help="ns per dwell count (0 = no pacing)")
    ap.add_argument("--sim", action="store_true", help="simulated SEM (tools/sem_sim.py) following a bridge")
    ap.add_argument("--bridge", default="http://127.0.0.1:8438", help="bridge whose status --sim follows")
    ap.add_argument("--seed", type=int, default=1, help="--sim: seed for the hidden true focus / stig")
    ap.add_argument("--truth", help="--sim: write the hidden true values to this JSON file")
    ap.add_argument("--stall-after", type=int, help="after this many frames send nothing more (wedge test)")
    a = ap.parse_args()
    global PACE_NS, SIM, STALL_AFTER
    STALL_AFTER = a.stall_after
    PACE_NS = a.pace
    if a.sim:
        import json
        SIM = Sim(a.bridge, a.seed)
        print(f"simulated SEM following {a.bridge}: truth {SIM.truth()}")
        if a.truth:
            with open(a.truth, "w") as f:
                json.dump(SIM.truth(), f)
    srv = await asyncio.start_server(session, "127.0.0.1", a.port)
    print(f"mock OBI on localhost:{a.port}")
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
