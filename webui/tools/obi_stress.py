"""Stress test for the OBI applet / Glasgow USB link, to root-cause USB errors (notes/OBI_USB_ERRORS.md).

Talks to the applet directly (the bridge's own client, job_runner.ObiCapture), cycling through
the traffic patterns the bridge produces, and logs every cycle with a timestamp:

  small   30 small frames back to back on one connection, 8 and 16 bit (like the live view)
  large   one big frame sent in 0.25 s slices (like a job capture)
  abort   a big frame aborted part-way, then a frame on the same connection (job Abort)
  drop    a big frame whose connection is closed mid-stream, then a new connection at once
          (a page displaced by a job / image: the pattern just before event 1)
  burst   connect, one tiny frame, disconnect, many times quickly (clients coming and going)

    python webui/tools/obi_stress.py --label "libusb0, Renesas port 8" --hours 2
    python webui/tools/obi_stress.py --patterns drop,abort --minutes 30 --wait-restart

Run it with nothing else using OBI: close the page's live view, and no job running (the applet
serves one client; another client would knock this one off and be logged as an error).
The SEM may be off: the pixel values do not matter, only the transfers.

Output: webui/logs/obi_stress_<date>_<time>.log (one line per cycle, then a summary per
pattern), plus a header with the USB setup (driver, controller port) read from Windows.
If the applet dies (connection refused), the time and the cycle are logged; with --wait-restart
the test waits for the applet to come back (restart it by hand or with the bridge window's
Start OBI), logs the downtime and goes on; otherwise it stops.
"""
import argparse
import asyncio
import collections
import datetime
import os
import random
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from job_runner import JobError, ObiCapture  # noqa: E402

PATTERNS = ["small", "large", "abort", "drop", "burst"]
UNIT_NS = 125


class Log:
    def __init__(self, path):
        self.f = open(path, "a", encoding="utf-8", buffering=1)
        self.path = path

    def __call__(self, msg):
        t = time.time()
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t))}.{int(t * 1000) % 1000:03d} {msg}"
        print(line, flush=True)
        self.f.write(line + "\n")


def listening(host, port):
    s = socket.socket()
    try:
        s.settimeout(0.5)
        s.bind(("127.0.0.1", port))      # bind, not connect: a connection would be a client
        return False
    except OSError:
        return True
    finally:
        s.close()


def usb_setup():
    """Driver and attachment of the Glasgow, from Windows (best effort)."""
    if os.name != "nt":
        return "not Windows"
    ps = (
        "$d = Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -match 'VID_20B7&PID_9DB1' } | Select-Object -First 1;"
        "if (-not $d) { 'Glasgow not found'; exit };"
        "$k = 'DEVPKEY_Device_Service','DEVPKEY_Device_DriverVersion','DEVPKEY_Device_DriverProvider','DEVPKEY_Device_LocationInfo';"
        "$v = foreach ($n in $k) { (Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName $n).Data };"
        "$p = (Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName DEVPKEY_Device_Parent).Data;"
        "$pp = (Get-PnpDeviceProperty -InstanceId $p -KeyName DEVPKEY_Device_Parent).Data;"
        "$c = (Get-PnpDevice -InstanceId $pp -ErrorAction SilentlyContinue).FriendlyName;"
        "\"$($d.InstanceId) | driver $($v[0]) $($v[1]) ($($v[2])) | $($v[3]) on $p | controller: $c\"")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=30)
        return r.stdout.strip() or r.stderr.strip()
    except Exception as e:  # noqa: BLE001
        return f"(could not read: {e})"


class Stress:
    def __init__(self, a, log):
        self.a, self.log = a, log
        self.rng = random.Random(a.seed)
        self.stats = collections.defaultdict(lambda: collections.Counter())
        self.bytes = 0
        self.cycle = 0
        self.deaths = []

    def dwell(self, us):
        return max(1, min(65535, round(us * 1000 / UNIT_NS)))

    async def frame(self, obi, w, h, bits, us, **kw):
        d = self.dwell(us)
        scan_s = w * h * d * UNIT_NS * 1e-9
        data = await obi.frame(w, h, bits, d, timeout=scan_s * 1.5 + 10, unit_ns=UNIT_NS, **kw)
        self.bytes += len(data)
        return data

    # ------------------------------------------------------------ patterns
    async def p_small(self):
        """30 small frames back to back on one connection, like the live view."""
        obi = ObiCapture(self.a.host, self.a.port)
        try:
            n = 0
            for _ in range(15):
                w = self.rng.choice([128, 256, 512])
                bits = self.rng.choice([8, 16])
                t1 = asyncio.ensure_future(self.frame(obi, w, w, bits, 0.125))
                await t1
                t2 = asyncio.ensure_future(self.frame(obi, w, w, bits, 0.125))
                await t2
                n += 2
            return f"{n} frames"
        finally:
            obi.close()

    async def p_large(self):
        obi = ObiCapture(self.a.host, self.a.port)
        try:
            w = self.rng.choice([1024, 2048])
            bits = self.rng.choice([8, 16])
            us = self.rng.choice([0.125, 0.25, 0.5])
            await self.frame(obi, w, w, bits, us)
            return f"{w}x{w} {bits}-bit {us} us"
        finally:
            obi.close()

    async def p_abort(self):
        obi = ObiCapture(self.a.host, self.a.port)
        try:
            t = asyncio.ensure_future(self.frame(obi, 2048, 2048, 16, 0.5))   # ~2.1 s
            wait = self.rng.uniform(0.05, 1.5)
            await asyncio.sleep(wait)
            obi.abort()
            try:
                await t
                return "frame finished before the abort"
            except JobError as e:
                if "aborted" not in str(e):
                    raise
            await self.frame(obi, 256, 256, 16, 0.125)       # same connection: must resync
            return f"aborted after {wait:.2f} s, next frame ok (skipped {obi.skipped} stale bytes)"
        finally:
            obi.close()

    async def p_drop(self):
        obi = ObiCapture(self.a.host, self.a.port)
        t = asyncio.ensure_future(self.frame(obi, 2048, 2048, 16, 0.5))
        wait = self.rng.uniform(0.05, 1.5)
        await asyncio.sleep(wait)
        obi.close()                                          # mid-stream, no Abort
        try:
            await t
        except (JobError, Exception):  # noqa: BLE001 - the dropped frame is expected to fail
            pass
        gap = self.rng.choice([0, 0, 0.01, 0.1])
        await asyncio.sleep(gap)
        obi2 = ObiCapture(self.a.host, self.a.port)
        try:
            await self.frame(obi2, 512, 512, 16, 1.0)         # like get_image in event 1
            return f"dropped after {wait:.2f} s, reconnected after {gap * 1000:.0f} ms, frame ok"
        finally:
            obi2.close()

    async def p_burst(self):
        n = self.rng.randint(5, 20)
        for _ in range(n):
            obi = ObiCapture(self.a.host, self.a.port)
            try:
                await self.frame(obi, 64, 64, 16, 0.125)
            finally:
                obi.close()
        return f"{n} connections"

    # ------------------------------------------------------------ run
    async def run(self):
        a = self.a
        pats = a.patterns
        t_end = time.time() + a.seconds
        t0 = self.t0 = time.time()
        last_sum = time.time()
        while time.time() < t_end:
            self.cycle += 1
            p = self.rng.choice(pats)
            ts = time.time()
            try:
                info = await getattr(self, "p_" + p)()
                dt = time.time() - ts
                self.stats[p]["ok"] += 1
                self.log(f"#{self.cycle} {p:5s} ok   {dt:6.2f} s  {info}")
            except Exception as e:  # noqa: BLE001 - every failure is data
                dt = time.time() - ts
                kind = classify(e)
                self.stats[p][kind] += 1
                self.log(f"#{self.cycle} {p:5s} FAIL {dt:6.2f} s  [{kind}] {type(e).__name__}: {e}")
                await asyncio.sleep(0.3)
                if not listening(a.host, a.port):
                    self.deaths.append((datetime.datetime.now(), self.cycle, p, str(e)))
                    self.log(f"!!! OBI applet is gone (nothing listening on :{a.port}) after cycle "
                             f"#{self.cycle} ({p}); {fmt_dur(time.time() - t0)} into the test. "
                             "Copy the applet's output (traceback) into notes/OBI_USB_ERRORS.md.")
                    if not a.wait_restart:
                        break
                    td = time.time()
                    self.log("waiting for the applet to be restarted...")
                    while not listening(a.host, a.port):
                        await asyncio.sleep(1)
                    await asyncio.sleep(3)
                    self.log(f"applet back after {fmt_dur(time.time() - td)}; continuing")
            if a.pause:
                await asyncio.sleep(a.pause)
            if time.time() - last_sum > 600:
                last_sum = time.time()
                self.summary(t0, interim=True)
        self.summary(t0)

    def summary(self, t0, interim=False):
        el = time.time() - t0
        self.log(("interim " if interim else "") + f"summary after {fmt_dur(el)}, {self.cycle} cycles, "
                 f"{self.bytes / 1e9:.2f} GB from OBI ({self.bytes / 1e6 / max(el, 1):.1f} MB/s average), "
                 f"{len(self.deaths)} applet death(s)")
        for p in self.a.patterns:
            c = self.stats[p]
            self.log(f"   {p:5s} " + ", ".join(f"{k} {v}" for k, v in sorted(c.items())) if c else f"   {p:5s} -")
        for when, cyc, p, err in self.deaths:
            self.log(f"   applet died {when:%H:%M:%S} at cycle #{cyc} ({p}): {err}")


def classify(e):
    s = str(e)
    if "not reachable" in s:
        return "refused"            # the applet is not listening (died, or not started)
    if "out of step" in s:
        return "data"               # wrong marker: lost or corrupted bytes
    if "timed out" in s:
        return "timeout"
    if "connection lost" in s:
        return "lost"               # the applet closed on us (another client, or it died)
    return "other"


def fmt_dur(s):
    s = int(s)
    return f"{s // 3600} h {s % 3600 // 60:02d} min" if s >= 3600 else f"{s // 60} min {s % 60:02d} s"


def main():
    ap = argparse.ArgumentParser(description="OBI / Glasgow USB stress test (see notes/OBI_USB_ERRORS.md)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=2224)
    ap.add_argument("--patterns", default=",".join(PATTERNS), help=f"comma list from {','.join(PATTERNS)}")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--hours", type=float)
    g.add_argument("--minutes", type=float)
    ap.add_argument("--label", default="", help="the configuration under test, e.g. 'WinUSB, Intel port 3'")
    ap.add_argument("--wait-restart", action="store_true", help="if the applet dies, wait for it and go on")
    ap.add_argument("--pause", type=float, default=0.0, help="seconds between cycles (default 0)")
    ap.add_argument("--seed", type=int, default=None, help="random seed (to repeat a run)")
    a = ap.parse_args()
    a.patterns = [p.strip() for p in a.patterns.split(",") if p.strip()]
    bad = [p for p in a.patterns if p not in PATTERNS]
    if bad:
        sys.exit(f"unknown pattern(s): {bad}")
    a.seconds = (a.hours or 0) * 3600 + (a.minutes or 0) * 60 or 600
    if a.seed is None:
        a.seed = random.randrange(1 << 30)

    logs = os.path.join(os.path.dirname(HERE), "logs")
    os.makedirs(logs, exist_ok=True)
    log = Log(os.path.join(logs, f"obi_stress_{datetime.datetime.now():%Y-%m-%d_%H%M%S}.log"))
    log(f"OBI stress test: label '{a.label}', patterns {a.patterns}, {fmt_dur(a.seconds)}, seed {a.seed}, "
        f"applet {a.host}:{a.port}")
    log(f"USB: {usb_setup()}")
    log(f"log file: {log.path}")
    if not listening(a.host, a.port):
        log(f"nothing is listening on :{a.port}: start the OBI applet (pdm server) first")
        sys.exit(1)
    st = Stress(a, log)
    try:
        asyncio.run(st.run())
    except KeyboardInterrupt:
        log("stopped by Ctrl+C")
        if getattr(st, "t0", None):
            st.summary(st.t0)


if __name__ == "__main__":
    main()
