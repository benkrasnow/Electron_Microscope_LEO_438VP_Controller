"""Simulated SEM optics for developing autofocus and auto-stig without a beam.

render(region, mode, state) makes one frame as OBI would deliver it for a raster region:
- Specimen: particles of many sizes (an octave per factor of 2), defined in micrometres, so
  there is detail at every magnification, plus a little background texture.
- Probe: a Gaussian whose width follows defocus and astigmatism. Astigmatism splits focus into
  two perpendicular line foci a distance |A| apart along the beam; between them is the circle of
  least confusion. The blur along the two principal axes is
      sigma_1,2 = sqrt(r0^2 + (alpha * (dz -+ |A| / 2))^2) / 2.
- Stigmators: A (a 2-vector in "2-theta" space) = s * R(2 beta) . (stig - stig0). stig0, beta
  and s are hidden "true" values (Optics), so auto-stig has to calibrate rather than assume.
- Noise: Gaussian, falling as 1 / sqrt(dwell), like shot noise.
- The objective settles exponentially (tau), so autofocus has to wait for the lens.

    python tools/sem_sim.py      # self-test of webui/focus_metrics.py against this model
"""
import math
import time

import numpy as np


class Optics:
    def __init__(self, seed=1):
        rng = np.random.default_rng(seed)
        self.wd_focus = 14.2 + float(rng.uniform(-0.3, 0.3))   # display mm where the beam is focused
        self.stig0 = (2048 + int(rng.integers(-400, 400)), 2048 + int(rng.integers(-400, 400)))
        self.beta = float(rng.uniform(-math.pi / 4, math.pi / 4))   # stigmator axes vs image axes
        self.s_um = 0.03            # um of line-focus separation per stig count
        self.alpha = 3e-3           # convergence semi-angle, rad
        self.r0_um = 0.003          # probe size at focus
        self.tau = 0.04             # objective settling time constant, s
        self.noise = 0.05           # relative noise at 1 us dwell
        self.hfw1_um = 110e3        # field width at 1x

    def astig(self, sx, sy):
        dx, dy = sx - self.stig0[0], sy - self.stig0[1]
        c, s = math.cos(2 * self.beta), math.sin(2 * self.beta)
        return self.s_um * (c * dx - s * dy), self.s_um * (s * dx + c * dy)


def _hash(ix, iy, o, k):
    h = (ix.astype(np.uint64) * np.uint64(73856093)) ^ (iy.astype(np.uint64) * np.uint64(19349663))
    h ^= np.uint64((o * 83492791 + k * 2654435761) & 0xFFFFFFFF)
    h = (h * np.uint64(6364136223846793005) + np.uint64(1442695040888963407)) & np.uint64(0xFFFFFFFFFFFFFFFF)
    return ((h >> np.uint64(40)).astype(np.float64)) / float(1 << 24)


def specimen(X, Y, px_um):
    """Brightness 0..1 at positions X, Y (um); detail from ~1.5 px up to ~300 px."""
    v = np.full(X.shape, 0.30)
    c = 1.5 * px_um
    o = int(math.floor(math.log2(c / 0.001)))      # octave index in a fixed ladder (1 nm * 2^o)
    for oo in range(o, o + 8):
        cs = 0.001 * 2.0 ** oo
        ix, iy = np.floor(X / cs).astype(np.int64), np.floor(Y / cs).astype(np.int64)
        fx, fy = X / cs - ix, Y / cs - iy
        present = _hash(ix, iy, oo, 0) < 0.45
        cx, cy = 0.3 + 0.4 * _hash(ix, iy, oo, 1), 0.3 + 0.4 * _hash(ix, iy, oo, 2)
        r = 0.12 + 0.18 * _hash(ix, iy, oo, 3)
        inside = present & ((fx - cx) ** 2 + (fy - cy) ** 2 < r * r)
        v = np.where(inside, v + 0.22 * (0.6 + 0.4 * _hash(ix, iy, oo, 4)), v)
    return v


def blur(img, sig1, sig2, phi):
    """Anisotropic Gaussian blur (sigmas in pixels along phi and phi + 90 deg), by FFT."""
    h, w = img.shape
    fy = np.fft.fftfreq(h)[:, None]
    fx = np.fft.rfftfreq(w)[None, :]
    c, s = math.cos(phi), math.sin(phi)
    fu, fv = c * fx + s * fy, -s * fx + c * fy
    G = np.exp(-2 * math.pi ** 2 * (sig1 ** 2 * fu ** 2 + sig2 ** 2 * fv ** 2))
    return np.fft.irfft2(np.fft.rfft2(img) * G, s=img.shape)


def frame(opt, region, mag, wd, stig, dwell_ns, rng=None, wob_um=0.0, cache=None):
    """Pixels 0..1 (float) of a raster region (xs, w, step, ys, h, step) in DAC codes.
    cache: a dict keeping the unblurred specimen per (region, mag) (it is the slow part)."""
    xs, w, xstep, ys, h, ystep = region
    hfw = opt.hfw1_um / max(mag, 1e-6)
    px_um = hfw * (xstep / 256) / 16384
    key = (tuple(region), round(mag, 6))
    img = cache.get(key) if cache is not None else None
    if img is None:
        x = (xs + np.arange(w) * (xstep / 256)) / 16384 - 0.5
        y = (ys + np.arange(h) * (ystep / 256)) / 16384 - 0.5
        X, Y = np.meshgrid(x * hfw, y * hfw)
        img = specimen(X, Y, px_um)
        if cache is not None:
            if len(cache) > 16:
                cache.clear()
            cache[key] = img
    dz = (wd - opt.wd_focus) * 1000 + wob_um                    # um
    ac, as_ = opt.astig(*stig)
    A = math.hypot(ac, as_)
    phi = 0.5 * math.atan2(as_, ac)
    s1 = math.sqrt(opt.r0_um ** 2 + (opt.alpha * (dz - A / 2)) ** 2) / 2 / px_um
    s2 = math.sqrt(opt.r0_um ** 2 + (opt.alpha * (dz + A / 2)) ** 2) / 2 / px_um
    img = blur(img, max(s1, 0.35), max(s2, 0.35), phi)
    rng = rng or np.random.default_rng()
    sig = opt.noise * math.sqrt(1000 / max(dwell_ns, 1))
    return np.clip(img + rng.normal(0, sig, img.shape), 0, 1)


class LensState:
    """Settling objective: the effective WD follows the set WD with time constant tau."""

    def __init__(self, opt, wd):
        self.opt, self.wd_eff, self.wd_set, self.t = opt, wd, wd, time.time()

    def update(self, wd_set):
        now = time.time()
        dt = now - self.t
        self.t = now
        k = 1 - math.exp(-dt / self.opt.tau) if self.opt.tau > 0 else 1
        self.wd_eff += (self.wd_set - self.wd_eff) * k
        self.wd_set = wd_set
        return self.wd_eff


def _selftest():
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import focus_metrics as fm
    opt = Optics(seed=3)
    mag, px = 10000, 256
    step = int(0.25 * 256 * 16384 / px)              # window = 25 % of the field
    xs = int(8192 - px * step / 256 / 2)
    region = (xs, px, step, xs, px, step)
    rng = np.random.default_rng(0)
    print(f"true focus {opt.wd_focus:.4f} mm, stig0 {opt.stig0}, beta {math.degrees(opt.beta):.1f} deg")
    hfw = opt.hfw1_um / mag
    pxu = hfw * 0.25 / px
    dof_mm = pxu / opt.alpha / 1000
    print(f"window pixel {pxu * 1000:.1f} nm, DOF ~ {dof_mm * 1000:.1f} um")
    stig = opt.stig0
    wds = opt.wd_focus + np.linspace(-20, 20, 21) * dof_mm
    sc = [fm.sharpness(frame(opt, region, mag, wd, stig, 875, rng)) for wd in wds]
    xb, info = fm.peak_fit(wds, sc)
    print(f"focus sweep (no astig): best {xb:.4f} (error {(xb - opt.wd_focus) * 1000:+.2f} um), "
          f"contrast {info['contrast']:.2f}, fit {info['fit']}")
    stig = (opt.stig0[0] + 300, opt.stig0[1] - 200)
    sc = [fm.sharpness(frame(opt, region, mag, wd, stig, 875, rng)) for wd in wds]
    xb, info = fm.peak_fit(wds, sc)
    print(f"focus sweep (astig): best {xb:.4f} (error {(xb - opt.wd_focus) * 1000:+.2f} um)")
    d = 4 * dof_mm
    print("astig vector vs stig offset (true A shown):")
    for off in [(0, 0), (300, 0), (-300, 0), (0, 300), (0, -300), (150, 150)]:
        st_ = (opt.stig0[0] + off[0], opt.stig0[1] + off[1])
        u = frame(opt, region, mag, opt.wd_focus - d, st_, 875, rng)
        o = frame(opt, region, mag, opt.wd_focus + d, st_, 875, rng)
        c, s, strength = fm.astig_vector(u, o)
        A = opt.astig(*st_)
        print(f"  off {off}: v = ({c:+.3f}, {s:+.3f}) |v| {math.hypot(c, s):.3f}  "
              f"true A = ({A[0]:+.2f}, {A[1]:+.2f}) um, angle v {math.degrees(math.atan2(s, c)):+.0f} "
              f"vs A {math.degrees(math.atan2(A[1], A[0])):+.0f}  strength {strength:.3f}")


if __name__ == "__main__":
    _selftest()
