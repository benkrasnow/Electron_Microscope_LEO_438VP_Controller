"""Autofocus and auto-stigmation, run by the bridge (page buttons, job steps, MCP).

Both work on a small window of the field ("region", fractions [x0, y0, x1, y1]; the page sends
its focus window, else the centre quarter) scanned fast: the window's pixel count and dwell are
picked so a frame takes at most `budget_ms` (default 55 ms, i.e. over 15 frames/s), with the
longest dwell that fits (better signal). After every lens change the frames scanned during the
first `settle_ms` are not scored (they still go to the page's video).

Autofocus (kind "focus"), as on most SEMs: a through-focus sweep of the sharpness score
(focus_metrics.sharpness), then a parabola fit of log(score) around the peak (a Gaussian focus
curve), then a finer sweep around it.
- mode "fine": a short sweep, +-5 depths of field (DOF) around the present WD: the touch-up for
  small specimen height changes, e.g. between frames of a long acquisition. If the peak is at its
  edge, or the curve is flat, it falls back to "full".
- mode "full": +-30 DOF, widened up to twice if the curve is flat, followed along if the peak is
  at an edge, then the fine sweep.
- DOF is estimated from the window pixel size and the convergence angle `alpha` (default 3 mrad):
  DOF ~ pixel / alpha, in WD millimetres (the box's displayed WD).
- The last approach to the best WD is from below, the same direction as the sweeps (objective
  hysteresis).

Auto-stigmation (kind "stig"), through-focus method (as in Erasmus & Smith; Ong et al.):
1. autofocus ("fine", else "full"); its curve width sets the under / over-focus distance delta;
2. measure the astigmatism vector v from pairs of frames at WD - delta and WD + delta
   (focus_metrics.astig_vector), averaged over `pairs` pairs;
3. calibrate: v at stig + (d, 0) and stig + (0, d) gives the 2x2 matrix from the stigmators to v
   (their axes and gains at this magnification; d grows if the response is lost in noise);
4. step the stigmators by -gain * M^-1 v, measure again, until |v| is at the noise level;
5. autofocus again (correcting astigmatism moves the best focus).
If the window has too little structure for the FFT method (weak or ill-conditioned calibration,
or no convergence), it falls back to hill-climbing the sharpness on stig X and stig Y in turn
(5-point parabola fits, halving the step), then autofocuses.

Every run restores WD and stigmators if it fails or is aborted (and leaves the wobble off while
it runs, restoring it at the end). Results are in info() / the notifications ({"t": "af", ...}).
"""
import asyncio
import base64
import json
import math
import time

import numpy as np

import focus_metrics as fm
from job_runner import JobError, ObiCapture, preview_png

DEFAULT_REGION = (0.375, 0.375, 0.625, 0.625)
STIG_MIN, STIG_MAX = 0, 4095
WD_MIN, WD_MAX = 2.0, 150.0


class FocusError(Exception):
    pass


def choose_scan(region, budget_ms, unit_ns, px_max=256):
    """(w, h, dwell_counts) for the window: as many pixels as allow >= 250 ns dwell in the
    frame budget (at most px_max on the long side), and the longest dwell that fits."""
    x0, y0, x1, y1 = region
    rw, rh = x1 - x0, y1 - y0
    for px in (256, 224, 192, 160, 128, 96, 64):
        if px > px_max:
            continue
        w = px if rw >= rh else max(16, round(px * rw / rh))
        h = px if rh >= rw else max(16, round(px * rh / rw))
        dc = int(budget_ms * 1e6 / (w * h) / unit_ns)
        if dc * unit_ns >= 250 or px == 64:
            return w, h, max(1, min(65535, dc))
    return 64, 64, 1


class FocusRun:
    def __init__(self, kind, spec, box, log, notify=None, obi=None, obi_host="localhost", obi_port=2224,
                 obi_take=None, obi_release=None):
        if kind not in ("focus", "stig"):
            raise FocusError("kind is 'focus' or 'stig'")
        spec = dict(spec or {})
        self.kind, self.spec, self.box, self.log, self.notify = kind, spec, box, log, notify
        self.mode = spec.get("mode", "fine" if kind == "focus" else "fine")
        if self.mode not in ("fine", "full"):
            raise FocusError("mode is 'fine' or 'full'")
        r = spec.get("region") or DEFAULT_REGION
        try:
            r = tuple(float(v) for v in r)
            assert len(r) == 4 and 0 <= r[0] < r[2] <= 1 and 0 <= r[1] < r[3] <= 1
        except (TypeError, ValueError, AssertionError):
            raise FocusError("region is [x0, y0, x1, y1], fractions of the field") from None
        self.region = r
        self.unit = float(spec.get("dwell_unit_ns", 125))
        self.budget_ms = float(spec.get("budget_ms", 55))
        self.settle_s = float(spec.get("settle_ms", 100)) / 1000
        self.alpha = float(spec.get("alpha_rad", 3e-3))
        self.hfw1 = float(spec.get("hfw1_mm", 110))
        self.pairs = int(spec.get("pairs", 3))
        self.w, self.h, self.dc = choose_scan(r, self.budget_ms, self.unit, int(spec.get("px_max", 256)))
        self.own_obi = obi is None
        self.obi = obi or ObiCapture(obi_host, obi_port)
        self.obi_take, self.obi_release = obi_take, obi_release
        self.state = "new"            # new / running / done / failed / aborted
        self.phase = ""
        self.error = ""
        self.result = {}
        self.curve = []               # [wd, score] of the current sweep
        self.sweeps = []              # finished sweeps: {"label", "points"}
        self.stig_path = []           # [stigx, stigy, |v|] of auto-stig steps
        self.frames = 0
        self.t0 = self.t_end = None
        self._abort = False
        self._t_change = 0.0
        self._last_note = 0.0
        self._png = None
        self.wd = self.stigx = self.stigy = None
        self.history = []

    # ------------------------------------------------------------ state, notifications
    def info(self, with_frame=False):
        el = (self.t_end or time.time()) - self.t0 if self.t0 else 0
        d = {"t": "af", "kind": self.kind, "mode": self.mode, "state": self.state, "phase": self.phase,
             "error": self.error, "result": self.result, "region": list(self.region),
             "scan": {"w": self.w, "h": self.h, "dwell_ns": self.dc * self.unit,
                      "frame_ms": round(self.w * self.h * self.dc * self.unit / 1e6, 1)},
             "curve": self.curve[-60:], "sweeps": self.sweeps[-6:], "stig_path": self.stig_path[-20:],
             "wd": self.wd, "stig": [self.stigx, self.stigy], "frames": self.frames,
             "fps": round(self.frames / el, 1) if el > 0.5 else None, "elapsed_s": round(el, 1),
             "log": self.history[-10:], "in_job": not self.own_obi}
        if with_frame and self._png is not None:
            d["png_b64"] = base64.b64encode(self._png).decode()
        return d

    def say(self, msg):
        self.history.append(f"{time.strftime('%H:%M:%S')} {msg}")
        self.history = self.history[-100:]
        self.log(f"{'autofocus' if self.kind == 'focus' else 'autostig'}: {msg}")

    def _notify(self, force=False, frame=False):
        if not self.notify:
            return
        now = time.time()
        if force or now - self._last_note > 0.066:
            self._last_note = now
            self.notify(self.info(with_frame=frame))

    def abort(self):
        self._abort = True
        self.obi.abort()

    def _check(self):
        if self._abort:
            raise FocusError("aborted")

    # ------------------------------------------------------------ microscope access
    def status(self):
        if not self.box.status:
            raise FocusError("no status from the control box (not connected)")
        return json.loads(self.box.status)

    async def cmd(self, text):
        r = await self.box.send(text)
        if not r.get("ok"):
            raise FocusError(f"'{text}' refused: {r.get('err', '?')}")

    async def set_wd(self, wd):
        wd = min(WD_MAX, max(WD_MIN, float(wd)))
        await self.cmd(f"wd {wd:.5f}")
        self.wd = wd
        self._t_change = time.time()
        return wd

    async def set_stig(self, x, y):
        x = int(round(min(STIG_MAX, max(STIG_MIN, x))))
        y = int(round(min(STIG_MAX, max(STIG_MIN, y))))
        await self.cmd(f"stig {x} {y}")
        self.stigx, self.stigy = x, y
        self._t_change = time.time()
        return x, y

    async def grab(self):
        """One window frame (float array), after the lens has settled."""
        while True:
            self._check()
            if self.frames % 8 == 0:
                beam = (self.status().get("eht") or {}).get("beam")
                if beam != "on" and not self.spec.get("no_beam_ok"):
                    raise FocusError(f"the beam is {beam or 'unknown'} (needs to be on)")
            t_start = time.time()
            data = await self.obi.frame(self.w, self.h, 16, self.dc, timeout=5 + self.budget_ms / 100,
                                        unit_ns=self.unit, region=self.region)
            self.frames += 1
            if self.notify:
                if time.time() - self._last_note > 0.066:
                    self._png = preview_png(self.w, self.h, 16, data, 256)
                    self._notify(frame=True)
            if t_start >= self._t_change + self.settle_s:
                return np.frombuffer(data, dtype=">u2").astype(np.float64).reshape(self.h, self.w)

    async def score(self, n=1, band=fm.BAND):
        s = e = 0.0
        for _ in range(n):
            a, b = fm.sharpness(await self.grab(), band, with_err=True)
            s += a
            e += b * b
        return s / n, math.sqrt(e) / n

    def dof_mm(self, mag):
        hfw_um = self.hfw1 * 1000 / max(mag, 1e-6)
        px_um = hfw_um * (self.region[2] - self.region[0]) / self.w
        return max(px_um / self.alpha / 1000, 1e-5)

    # ------------------------------------------------------------ run
    async def run(self):
        self.state, self.t0 = "running", time.time()
        s = self.status()
        eo = s["eo"]
        self.wd, self.stigx, self.stigy = float(eo["wd"]), int(eo["stigx"]), int(eo["stigy"])
        start = (self.wd, self.stigx, self.stigy)
        wob = (float(eo.get("wob") or 0), int(eo.get("wobfast", 1)))
        self.mag = float(eo["mag"])
        self.say(f"start: WD {self.wd:.4f} mm, stig {self.stigx} {self.stigy}, mag {self.mag:g}x; window "
                 f"{self.w}x{self.h} px at {self.dc * self.unit / 1000:g} us "
                 f"({self.w * self.h * self.dc * self.unit / 1e6:.0f} ms/frame), DOF ~ {self.dof_mm(self.mag) * 1000:.2f} um")
        self._notify(force=True)
        took = False
        try:
            if self.own_obi and self.obi_take:
                await self.obi_take()
                took = True
            if wob[0]:
                await self.cmd("wobble 0")
            if s["eo"].get("mode") != "external":
                await self.cmd("scan ext")
            if self.kind == "focus":
                self.result = await self.autofocus(self.mode)
            else:
                self.result = await self.autostig()
            self.state = "done"
            self.say("done: " + ", ".join(f"{k} {v}" for k, v in self.result.items()
                                          if k in ("wd_mm", "stig", "method", "gain")))
        except (FocusError, JobError) as e:
            self.state = "aborted" if self._abort else "failed"
            self.error = "" if self._abort else str(e)
            self.say(("aborted" if self._abort else f"failed: {e}") + "; WD and stigmators restored")
            try:
                self._abort = False
                await self.set_stig(start[1], start[2])
                await self.set_wd(start[0])
            except Exception as e2:  # noqa: BLE001
                self.say(f"could not restore WD / stig: {e2}")
        except Exception as e:  # noqa: BLE001 - report it instead of a silent dead run
            self.state, self.error = "failed", f"{type(e).__name__}: {e}"
            self.say(f"failed: {self.error}")
        finally:
            if wob[0]:
                try:
                    await self.cmd(f"wobble {wob[0]:g} {'fast' if wob[1] else 'slow'}")
                except Exception:  # noqa: BLE001
                    pass
            if self.own_obi:
                self.obi.close()
                if took and self.obi_release:
                    self.obi_release()
            self.t_end = time.time()
            self._notify(force=True)
        return self.result

    # ------------------------------------------------------------ autofocus
    async def sweep(self, center, span, n, label):
        """Sweep n WDs over span, from below. Returns (best, info): info has the fit, whether the
        peak is at an edge, and its significance (peak minus median, in score errors)."""
        lo = center - span / 2
        step = span / (n - 1)
        wds = [lo + step * i for i in range(n)]
        band = fm.band_for_step(step / self.dof)
        self.curve = []
        self.phase = f"{label}: {wds[0]:.4f} .. {wds[-1]:.4f} mm"
        await self.set_wd(wds[0] - step)                # approach the start from below
        self._t_change += self.settle_s                 # a big jump: settle longer
        errs = []
        for wd in wds:
            wd = await self.set_wd(wd)
            sc, er = await self.score(1, band)
            self.curve.append([round(wd, 5), round(sc, 6)])
            errs.append(er)
            self._notify()
        self.sweeps.append({"label": label, "points": list(self.curve), "band": [round(b, 4) for b in band]})
        xs, ys = [p[0] for p in self.curve], [p[1] for p in self.curve]
        xb, info = fm.peak_fit(xs, ys)
        k = info["k"]
        info["signif"] = (ys[k] - float(np.median(ys))) / max(errs[k], 1e-6)
        sup = 1                                         # contiguous points above half the peak
        for d in (-1, 1):
            i = k + d
            while 0 <= i < len(ys) and ys[i] >= 0.5 * ys[k]:
                sup += 1
                i += d
        info["support"] = sup
        info["peak"] = info["signif"] >= 5 and (sup >= 3 or (info["edge"] and sup >= 2))
        info["step"] = step
        return xb, info

    async def autofocus(self, mode):
        dof = self.dof = self.dof_mm(self.mag)
        wd0 = self.wd
        s_start, _ = await self.score(2)
        best = sigma = None
        if mode == "fine":
            xb, info = await self.sweep(wd0, 10 * dof, 9, "fine sweep")
            if info["edge"] or not info["peak"] or not info["fit"]:
                why = "peak at the sweep edge" if info["edge"] else "no clear peak"
                self.say(f"fine sweep: {why}; full search")
                mode = "full"
            else:
                best, sigma = xb, info.get("sigma")
        if mode == "full":
            center, span = wd0, 60 * dof
            max_span = float(self.spec.get("max_span_dof", 200)) * dof
            moves = 0
            while True:
                self._check()
                xb, info = await self.sweep(center, span, 15, "coarse sweep")
                if not info["peak"]:
                    if span >= max_span:
                        raise FocusError(f"no focus peak within +-{span / 2 * 1000:.0f} um: focus roughly by hand "
                                         "(or at a lower magnification), and check the beam, contrast and that "
                                         "the window has specimen detail")
                    span = min(span * 2.5, max_span)
                    self.say(f"no peak; widening to +-{span / 2 * 1000:.0f} um")
                    continue
                if info["edge"]:
                    moves += 1
                    if moves > 4:
                        raise FocusError("focus peak keeps moving off the sweep edge")
                    center = self.curve[info["k"]][0]
                    self.say(f"peak at the sweep edge ({center:.4f} mm); moving the sweep there")
                    continue
                break
            # finer passes around it, each with the band matched to its step
            span = 4 * info["step"]
            while True:
                xb2, info2 = await self.sweep(xb, span, 11, "fine sweep")
                if info2["edge"] and info2["peak"]:
                    xb = self.curve[info2["k"]][0]
                    continue
                break
            if info2["fit"] and info2["peak"]:
                best, sigma = xb2, info2.get("sigma")
                if span / 10 > 1.5 * dof:               # still coarse: one more pass at ~1 DOF steps
                    xb3, info3 = await self.sweep(best, max(10 * dof, 2.5 * (sigma or 0)), 11, "final sweep")
                    if info3["fit"] and not info3["edge"] and info3["peak"]:
                        best, sigma = xb3, info3.get("sigma")
            else:
                best, sigma = xb, info.get("sigma")
        # Final approach from below (same direction as the sweeps).
        last = self.sweeps[-1]["points"]
        await self.set_wd(best - 3 * (last[1][0] - last[0][0]))
        await self.set_wd(best)
        s_end, e_end = await self.score(2)
        if mode == "fine" and s_end < s_start - 2 * e_end:
            self.say(f"sharpness at the fitted focus ({s_end:.4f}) is below the start ({s_start:.4f}); keeping the start")
            await self.set_wd(wd0 - 3 * dof)
            await self.set_wd(wd0)
            best, s_end = wd0, s_start
        self.last_sigma = sigma
        return {"wd_mm": round(best, 5), "start_wd_mm": round(wd0, 5), "moved_um": round((best - wd0) * 1000, 2),
                "score_start": round(s_start, 5), "score_end": round(s_end, 5),
                "gain": round(s_end / max(s_start, 1e-9), 3),
                "curve_sigma_um": None if sigma is None else round(sigma * 1000, 2), "dof_um": round(dof * 1000, 3),
                "mode": mode}

    # ------------------------------------------------------------ auto-stig
    async def measure_astig(self, wd, delta, pairs):
        vs, st = [], []
        for k in range(pairs):
            self._check()
            # alternate the order so the lens approaches each side from both directions equally
            first, second = (wd - delta, wd + delta) if k % 2 == 0 else (wd + delta, wd - delta)
            await self.set_wd(first)
            a = await self.grab()
            await self.set_wd(second)
            b = await self.grab()
            u, o = (a, b) if k % 2 == 0 else (b, a)
            c, s, strength = fm.astig_vector(u, o)
            vs.append((c, s))
            st.append(strength)
        v = np.mean(vs, axis=0)
        spread = float(np.std(vs, axis=0).mean()) / math.sqrt(max(1, pairs - 1)) if pairs > 1 else 0.05
        return v, spread, float(np.mean(st))

    async def autostig(self):
        r0 = await self.autofocus(self.mode)
        wd = r0["wd_mm"]
        dof = self.dof_mm(self.mag)
        sig = (r0["curve_sigma_um"] or 0) / 1000
        delta = min(max(1.0 * sig, 1.5 * dof), 4 * dof)
        s_start = (self.stigx, self.stigy)
        sharp_start = r0["score_end"]
        self.say(f"through-focus pairs at WD {wd:.4f} -+ {delta * 1000:.2f} um")
        self.phase = "measuring astigmatism"
        v0, noise, strength = await self.measure_astig(wd, delta, self.pairs)
        noise = max(noise, 0.01)
        self.stig_path.append([self.stigx, self.stigy, round(float(np.hypot(*v0)), 4)])
        self.say(f"astigmatism |v| {np.hypot(*v0):.3f} (noise ~{noise:.3f}), band strength {strength:.2f}")
        method = "fft"
        M = None
        want = self.spec.get("method", "auto")
        if want not in ("auto", "fft", "hill-climb"):
            raise FocusError("method is 'auto', 'fft' or 'hill-climb'")
        if want == "hill-climb":
            method = "hill-climb"
        elif strength < 0.02:
            self.say("too little fine structure in the window for the FFT method")
            method = "hill-climb"
        else:
            d = float(self.spec.get("stig_cal_counts", 150))
            for _ in range(3):
                self._check()
                self.phase = f"calibrating stigmators (+-{d:.0f} counts)"
                await self.set_stig(s_start[0] + d, s_start[1])
                vx, _, _ = await self.measure_astig(wd, delta, max(2, self.pairs - 1))
                await self.set_stig(s_start[0], s_start[1] + d)
                vy, _, _ = await self.measure_astig(wd, delta, max(2, self.pairs - 1))
                await self.set_stig(*s_start)
                mx, my = (vx - v0) / d, (vy - v0) / d
                cond = abs(mx[0] * my[1] - mx[1] * my[0]) / max(np.hypot(*mx) * np.hypot(*my), 1e-12)
                resp = min(np.hypot(*mx), np.hypot(*my)) * d
                self.say(f"calibration: X axis {math.degrees(math.atan2(mx[1], mx[0])):+.0f} deg, Y axis "
                         f"{math.degrees(math.atan2(my[1], my[0])):+.0f} deg, response {resp:.3f}, "
                         f"independence {cond:.2f}")
                if resp > 4 * noise and cond > 0.4:
                    M = np.array([[mx[0], my[0]], [mx[1], my[1]]])
                    break
                if d >= 600:
                    break
                d *= 2
            if M is None:
                self.say("stigmator response too weak or not independent: hill-climb instead")
                method = "hill-climb"
        best = (float(np.hypot(*v0)), s_start)
        if method == "fft":
            v = v0
            gain = 0.8
            worse = 0
            for it in range(8):
                self._check()
                ds = -gain * np.linalg.solve(M, v)
                n = float(np.hypot(*ds))
                if n > 600:
                    ds *= 600 / n
                if n < 3:
                    break
                self.phase = f"stig step {it + 1}: {ds[0]:+.0f}, {ds[1]:+.0f}"
                await self.set_stig(self.stigx + ds[0], self.stigy + ds[1])
                # near the end the signal is small: average more pairs
                pairs = self.pairs if float(np.hypot(*v)) > 5 * noise else 2 * self.pairs
                v, noise_i, _ = await self.measure_astig(wd, delta, pairs)
                av = float(np.hypot(*v))
                self.stig_path.append([self.stigx, self.stigy, round(av, 4)])
                self.say(f"stig {self.stigx} {self.stigy}: |v| {av:.3f}")
                self._notify()
                if av < best[0]:
                    best = (av, (self.stigx, self.stigy))
                    worse = 0
                else:
                    worse += 1
                    gain *= 0.5
                if av < max(1.5 * noise * math.sqrt(self.pairs / pairs), 0.01) or worse >= 2:
                    break
            await self.set_stig(*best[1])
            if want == "auto" and best[0] > 0.6 * float(np.hypot(*v0)) and float(np.hypot(*v0)) > 4 * noise:
                self.say("FFT method did not converge: hill-climb")
                method = "hill-climb"
        if method == "hill-climb":
            await self.hill_climb(wd)
        self.phase = "refocus"
        await self.set_wd(wd)
        r1 = await self.autofocus("fine")
        if r1["score_end"] < sharp_start * 0.98:
            self.say(f"sharpness fell ({sharp_start:.4f} -> {r1['score_end']:.4f}): back to the start stigmators")
            await self.set_stig(*s_start)
            r1 = await self.autofocus("fine")
        return {"stig": [self.stigx, self.stigy], "start_stig": list(s_start), "wd_mm": r1["wd_mm"],
                "method": method, "astig_start": round(float(np.hypot(*v0)), 4), "astig_end": round(best[0], 4),
                "noise": round(noise, 4), "score_start": sharp_start, "score_end": r1["score_end"],
                "gain": round(r1["score_end"] / max(sharp_start, 1e-9), 3), "delta_um": round(delta * 1000, 2)}

    async def hill_climb(self, wd):
        await self.set_wd(wd)
        step = float(self.spec.get("stig_step_counts", 160))
        for rnd in range(3):
            for axis in (0, 1):
                self._check()
                c = [self.stigx, self.stigy]
                xs, ys = [], []
                for k in (-2, -1, 0, 1, 2):
                    p = list(c)
                    p[axis] = c[axis] + k * step
                    await self.set_stig(*p)
                    sc, _ = await self.score(2)
                    xs.append(p[axis])
                    ys.append(sc)
                    self.stig_path.append([self.stigx, self.stigy, round(sc, 5)])
                    self._notify()
                xb, info = fm.peak_fit(xs, ys)
                if info["edge"]:
                    xb = xs[info["k"]]
                p = list(c)
                p[axis] = xb
                await self.set_stig(*p)
                self.say(f"hill-climb round {rnd + 1}, stig {'XY'[axis]} -> {p[axis]:.0f}")
            step /= 2
