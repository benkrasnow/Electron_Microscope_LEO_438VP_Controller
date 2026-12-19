"""Bench test of focus_engine against the simulated SEM (tools/sem_sim.py), no hardware.

A fake control box (wd / stig / wobble / scan commands, status) and a fake OBI (frames rendered
by sem_sim through a settling lens, paced in real time) stand in for the bridge's. Runs trials
with random hidden focus / stigmator centres and starting errors and reports the results.

    python tools/af_bench.py --trials 5 --kind focus --mode full --mag 10000
    python tools/af_bench.py --trials 3 --kind stig
"""
import argparse
import asyncio
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import numpy as np  # noqa: E402

import focus_engine as fe  # noqa: E402
import sem_sim as ss  # noqa: E402


class FakeBox:
    def __init__(self, mag, wd, stig):
        self.eo = {"mag": mag, "wd": wd, "stigx": stig[0], "stigy": stig[1], "wob": 0, "wobfast": 1, "mode": "external"}
        self.n = 0

    @property
    def status(self):
        return json.dumps({"t": "st", "eo": self.eo, "eht": {"beam": "on"}})

    async def send(self, text):
        self.n += 1
        w = text.split()
        if w[0] == "wd":
            self.eo["wd"] = float(w[1])
        elif w[0] == "stig":
            self.eo["stigx"], self.eo["stigy"] = int(w[1]), int(w[2])
        elif w[0] == "wobble":
            self.eo["wob"] = float(w[1])
        await asyncio.sleep(0.003)                  # USB + EO link
        return {"ok": True}


class FakeObi:
    def __init__(self, opt, box, rng):
        self.opt, self.box, self.rng = opt, box, rng
        self.lens = ss.LensState(opt, box.eo["wd"])
        self.skipped = 0
        self.cache = {}

    async def frame(self, w, h, bits, dc, timeout, unit_ns=125, region=None):
        x0, y0, x1, y1 = region
        step = int(min((x1 - x0) * 16384 / w, (y1 - y0) * 16384 / h) * 256)
        xs = int(x0 * 16384 + ((x1 - x0) * 16384 - w * step / 256) / 2)
        ys = int(y0 * 16384 + ((y1 - y0) * 16384 - h * step / 256) / 2)
        wd = self.lens.update(self.box.eo["wd"])
        eo = self.box.eo
        img = ss.frame(self.opt, (xs, w, step, ys, h, step), eo["mag"], wd, (eo["stigx"], eo["stigy"]),
                       dc * unit_ns, self.rng, cache=self.cache)
        await asyncio.sleep(w * h * dc * unit_ns * 1e-9 + 0.004)     # scan time + overhead
        return ((img * 0.8 * 16383).astype(np.uint16) << 2).astype(">u2").tobytes()

    def abort(self):
        pass

    def close(self):
        pass


async def trial(a, seed):
    opt = ss.Optics(seed=seed)
    rng = np.random.default_rng(seed + 100)
    dof = (opt.hfw1_um / a.mag * 0.25 / 256) / opt.alpha / 1000
    off = float(rng.choice([-1, 1])) * a.start_dof * dof
    if a.kind == "stig":
        stig = (opt.stig0[0] + int(rng.integers(-a.stig_err, a.stig_err)), opt.stig0[1] + int(rng.integers(-a.stig_err, a.stig_err)))
    else:
        stig = opt.stig0
    box = FakeBox(a.mag, opt.wd_focus + off, stig)
    obi = FakeObi(opt, box, rng)
    run = fe.FocusRun(a.kind, {"mode": a.mode, "method": a.method}, box, log=(print if a.verbose else (lambda m: None)), obi=obi)
    t0 = time.time()
    r = await run.run()
    dt = time.time() - t0
    eo = box.eo
    err_um = (eo["wd"] - opt.wd_focus) * 1000
    line = f"seed {seed}: {run.state} in {dt:.1f} s, {run.frames} frames ({run.frames / dt:.0f} fps); " \
           f"start {off * 1000:+.1f} um -> focus error {err_um:+.2f} um (DOF {dof * 1000:.2f} um)"
    if a.kind == "stig":
        e0 = (stig[0] - opt.stig0[0], stig[1] - opt.stig0[1])
        e1 = (eo["stigx"] - opt.stig0[0], eo["stigy"] - opt.stig0[1])
        line += f"; stig error {e0} -> {e1} ({r.get('method')}, gain {r.get('gain')})"
    if run.error:
        line += f"; error: {run.error}"
    print(line, flush=True)
    return run.state == "done", abs(err_um) / (dof * 1000)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=5)
    ap.add_argument("--kind", default="focus", choices=["focus", "stig"])
    ap.add_argument("--mode", default="full", choices=["fine", "full"])
    ap.add_argument("--mag", type=float, default=10000)
    ap.add_argument("--start-dof", type=float, default=15, help="starting focus error in DOF")
    ap.add_argument("--stig-err", type=int, default=400, help="max starting stig error, counts")
    ap.add_argument("--seed", type=int, default=10)
    ap.add_argument("--method", default="auto", choices=["auto", "fft", "hill-climb"], help="--kind stig")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    res = [await trial(a, a.seed + i) for i in range(a.trials)]
    ok = sum(r[0] for r in res)
    print(f"{ok}/{len(res)} done; focus error / DOF: median {np.median([r[1] for r in res]):.2f}, "
          f"max {max(r[1] for r in res):.2f}")


if __name__ == "__main__":
    asyncio.run(main())
