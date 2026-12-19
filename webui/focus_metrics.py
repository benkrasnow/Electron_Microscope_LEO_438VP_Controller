"""Image measures for autofocus and auto-stigmation (numpy only).

sharpness(a)        focus score of one frame: RMS contrast in the band (band signal power over
                    the squared mean brightness), so a PMT gain change cancels; keep the
                    brightness offset fixed during a sweep. The white-noise floor,
                    measured in the spectrum's corners (above the band, where a scanned image has
                    almost no signal), is subtracted first: without that, a defocused frame is
                    mostly noise, noise is broadband, and the score rises again far from focus.
astig_vector(u, o)  astigmatism from a through-focus pair: an under-focus frame (u) and an
                    over-focus frame (o). With astigmatism the probe is a line one way below focus
                    and a line the perpendicular way above it, so the two power spectra are
                    stretched in perpendicular directions. The 2-theta moments of
                    log(P_over / P_under) give a 2-vector (c, s): its length grows with the
                    astigmatism and its angle is twice the smear direction. The specimen's own
                    anisotropy (lines, edges) is the same in both frames and cancels in the ratio.
                    The two stigmators each move this vector along some direction; auto-stig
                    measures those directions (calibration) and steps against the vector.
peak_fit(xs, ys)    vertex of a parabola through log(score) around the maximum (a Gaussian
                    focus curve); falls back to the best sample.

All frames are 2-D float arrays (any scale). Spectra skip the kx = 0 and ky = 0 lines, where
raster scanning puts line-to-line and pixel-to-pixel noise.
"""
import math

import numpy as np

BAND = (0.04, 0.30)           # cycles / pixel used by both measures


def _prep(a):
    a = np.asarray(a, dtype=np.float64)
    a = a - a.mean()
    h, w = a.shape
    win = np.outer(np.hanning(h), np.hanning(w))
    return a * win


_grids = {}


def band_for_step(step_dof):
    """Band (cycles / pixel) for a sweep whose steps are step_dof depths of field apart: a
    defocus of dz blurs by ~dz / DOF pixels, so a band reaching f cycles / pixel stays above half
    its peak for about +-1 / f DOF (measured on tools/sem_sim.py). The band is lowered for coarse
    steps so the peak spans about 5 of them: a real peak, not a one-point noise spike."""
    hi = min(BAND[1], max(0.02, 0.4 / max(step_dof, 1e-6)))
    return (max(hi / 5, 0.012), hi)


def _grid(h, w, bnd=BAND):
    k = (h, w, bnd)
    if k not in _grids:
        fy = np.fft.fftfreq(h)[:, None]
        fx = np.fft.rfftfreq(w)[None, :]
        r = np.sqrt(fx ** 2 + fy ** 2)
        th = np.arctan2(fy, fx)
        band = (r >= bnd[0]) & (r <= bnd[1])
        band &= (np.abs(fx) > 1.5 / w) & (np.abs(fy) > 1.5 / h)        # skip the scan axes
        low = (r > 0) & (r < bnd[0])
        noise = (r > 0.42) & (np.abs(fx) > 1.5 / w) & (np.abs(fy) > 1.5 / h)
        _grids[k] = (band, low, np.cos(2 * th), np.sin(2 * th), r, noise)
    return _grids[k]


def power(a):
    F = np.fft.rfft2(_prep(a))
    return F.real ** 2 + F.imag ** 2


_WIN = {}


def sharpness(a, band=BAND, with_err=False):
    """RMS contrast of the band-pass signal (noise floor removed), as a fraction of the mean
    brightness. Higher = sharper; ~0 when blurred out. with_err: (score, 1-sigma error), from
    the spread of the spectrum's power (windowed bins are correlated ~2.25 at a time)."""
    a = np.asarray(a, dtype=np.float64)
    h, w = a.shape
    m = float(a.mean())
    if m <= 0:
        return (0.0, 1.0) if with_err else 0.0
    P = power(a)
    bm, _, _, _, _, noise = _grid(h, w, tuple(band))
    nf = float(np.median(P[noise])) / 0.693         # median of an exponential = 0.693 x mean
    Pb = P[bm]
    b = max(float(Pb.sum()) - nf * int(bm.sum()), 0.0)
    if (h, w) not in _WIN:                          # Parseval with the Hanning window, rfft half
        _WIN[(h, w)] = float((np.outer(np.hanning(h), np.hanning(w)) ** 2).sum()) * h * w / 2
    W = _WIN[(h, w)]
    sc = math.sqrt(b / W) / m
    if not with_err:
        return sc
    sb = math.sqrt(2.25 * float((Pb ** 2).sum()))
    err = (math.sqrt((b + sb) / W) - math.sqrt(max(b - sb, 0.0) / W)) / 2 / m
    return sc, err


def _smooth(P):
    # 3x3 box on the spectrum: speckle of a single frame is large; the moments need the trend.
    Q = P.copy()
    Q[1:, :] += P[:-1, :]
    Q[:-1, :] += P[1:, :]
    R = Q.copy()
    R[:, 1:] += Q[:, :-1]
    R[:, :-1] += Q[:, 1:]
    return R


def astig_vector(under, over):
    """(c, s, strength): 2-theta moments of log(P_over / P_under) in the band, and a measure of
    how much signal the band has (band power over the low-frequency power, both frames)."""
    u, o = np.asarray(under), np.asarray(over)
    if u.shape != o.shape:
        raise ValueError("under / over frames differ in size")
    Pu, Po = _smooth(power(u)), _smooth(power(o))
    band, low, c2, s2, _, _ = _grid(*u.shape, BAND)
    eps = 1e-12 + 1e-6 * max(float(Pu[band].mean()), float(Po[band].mean()))
    D = np.log(Po[band] + eps) - np.log(Pu[band] + eps)
    D = D - D.mean()                              # overall sharpness difference is not astigmatism
    c = float((D * c2[band]).mean()) * 2
    s = float((D * s2[band]).mean()) * 2
    lo = float(Pu[low].sum() + Po[low].sum())
    strength = float(Pu[band].sum() + Po[band].sum()) / lo if lo > 0 else 0.0
    return c, s, strength


def directional(a):
    """(c, s) 2-theta moments of one frame's band power: which way a single image is smeared
    (includes the specimen's own anisotropy; for display / hints only)."""
    a = np.asarray(a)
    P = _smooth(power(a))
    band, _, c2, s2, _, _ = _grid(*a.shape, BAND)
    tot = float(P[band].sum()) or 1.0
    return float((P[band] * c2[band]).sum() / tot), float((P[band] * s2[band]).sum() / tot)


def peak_fit(xs, ys, keep=0.5):
    """Best x of a focus curve: parabola through log(y) of the points within `keep` of the
    maximum (at least 3, contiguous around it). Returns (x_best, info dict)."""
    xs = np.asarray(xs, dtype=float)
    ys = np.asarray(ys, dtype=float)
    order = np.argsort(xs)
    xs, ys = xs[order], ys[order]
    k = int(np.argmax(ys))
    info = {"k": k, "n": len(xs), "edge": k in (0, len(xs) - 1), "fit": False,
            "contrast": float(ys.max() / ys.min()) if ys.min() > 0 else float("inf")}
    if len(xs) < 3:
        return float(xs[k]), info
    lo, hi = k, k
    thr = ys[k] * keep
    while lo > 0 and ys[lo - 1] >= thr:
        lo -= 1
    while hi < len(xs) - 1 and ys[hi + 1] >= thr:
        hi += 1
    lo, hi = max(0, min(lo, k - 1)), min(len(xs) - 1, max(hi, k + 1))
    if hi - lo < 2:
        if lo > 0:
            lo -= 1
        elif hi < len(xs) - 1:
            hi += 1
    X, Y = xs[lo:hi + 1], np.log(np.maximum(ys[lo:hi + 1], 1e-12))
    if len(X) < 3:
        return float(xs[k]), info
    a2, a1, _ = np.polyfit(X, Y, 2)
    if a2 >= 0:
        return float(xs[k]), info
    xb = -a1 / (2 * a2)
    if not (X[0] <= xb <= X[-1]):
        return float(xs[k]), info
    # width of the Gaussian: y ~ exp(a2 (x - xb)^2) -> sigma = sqrt(-1 / (2 a2))
    info.update(fit=True, sigma=float(math.sqrt(-1 / (2 * a2))), points=int(len(X)))
    return float(xb), info
