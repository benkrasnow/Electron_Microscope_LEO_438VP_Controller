"""Start the OBI applet server (what `pdm server` runs: python -m obi.launch) with crash fixes
and logging for long acquisitions. Nothing in the OBI or Glasgow install is changed: everything
is applied in memory. The bridge's OBI service (obi_service.py) starts OBI this way.

1. Fix for Glasgow's Windows dropped-client crash (event 2 in notes/OBI_USB_ERRORS.md).
   glasgow.support.endpoint.ServerEndpoint._refill treats only BrokenPipeError and
   ConnectionResetError as a client hanging up; on Windows a client closing while the applet is
   still sending to it ends with ConnectionAbortedError (WinError 10053), which escaped and ended
   the applet. The fix treats every ConnectionError as end-of-stream (and logs each one it saves).
2. Logging. OBI's own output has no timestamps and, at TRACE level, about 14 MB per GB of image
   data. Here every line gets a millisecond timestamp; TRACE lines are kept only in memory (the
   last --trace-lines of them) unless --trace; the log file rotates (--log-mb, 5 old files kept).
3. Crash capture. An exception that ends the applet is logged with its traceback, and the
   in-memory trace lines are saved next to it, in <log-dir>/crashes/<time>_obi_trace.log.
4. --reload loads the FPGA bitstream again even if the device already has it. Needed after a
   crash mid-frame: the gateware stays wedged (commands accepted, no data) across a plain restart,
   because Glasgow skips the download when the bitstream ID matches.

Run it with the OBI venv's Python, from the OBI software folder (it reads microscope.toml there):

    cd C:\\OBI823\\Open-Beam-Interface\\software
    .venv\\Scripts\\python.exe "<repo>\\webui\\obi_launch.py" [--reload] [--log-dir DIR] [--trace]

Without --log-dir the log goes to the console (stdout) as before, with timestamps.
"""
import argparse
import asyncio
import collections
import datetime
import logging
import logging.handlers
import os
import runpy
import sys
import time
import traceback

TRACE = 5


def parse():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--reload", action="store_true", help="reload the FPGA bitstream at start")
    ap.add_argument("--log-dir", help="write obi.log (rotating) and crashes/ here instead of the console")
    ap.add_argument("--log-mb", type=float, default=20, help="size of obi.log before it rotates (default 20)")
    ap.add_argument("--trace", action="store_true", help="also write TRACE lines to the log (large)")
    ap.add_argument("--trace-lines", type=int, default=4000, help="TRACE lines kept in memory for a crash")
    ap.add_argument("--stock", action="store_true", help="no Glasgow fix (to reproduce event 2)")
    a, rest = ap.parse_known_args()
    sys.argv = [sys.argv[0]] + rest
    return a


A = parse()
sys.path.insert(0, os.getcwd())          # the OBI software folder, for `import obi`


def stamp(t=None):
    t = time.time() if t is None else t
    return f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t))}.{int(t * 1000) % 1000:03d}"


class ObiLog(logging.Handler):
    """Replaces the StreamHandler OBI's logsetup gives its QueueListener."""

    def __init__(self):
        super().__init__(logging.NOTSET)
        self.ring = collections.deque(maxlen=A.trace_lines)
        if A.log_dir:
            os.makedirs(A.log_dir, exist_ok=True)
            self.out = logging.handlers.RotatingFileHandler(
                os.path.join(A.log_dir, "obi.log"), maxBytes=int(A.log_mb * 1e6), backupCount=5,
                encoding="utf-8")
            self.out.setFormatter(logging.Formatter("%(message)s"))
        else:
            self.out = logging.StreamHandler(sys.stdout)
            self.out.setFormatter(logging.Formatter("%(message)s"))

    def line(self, record):
        # OBI's QueueHandler has already formatted the record ("T: socket: ..."): add the time.
        try:
            msg = record.getMessage()
        except Exception as e:  # noqa: BLE001
            msg = f"(unformattable log record: {e})"
        return f"{stamp(record.created)} {msg}"

    def emit(self, record):
        text = self.line(record)
        if record.levelno < logging.DEBUG:
            self.ring.append(text)
            if not A.trace:
                return
        self.write(text)

    def write(self, text):
        rec = logging.LogRecord("obi", logging.INFO, "", 0, text, None, None)
        try:
            self.out.emit(rec)
            self.out.flush()
        except Exception:  # noqa: BLE001 - logging must never end the applet
            pass

    def dump_ring(self, why):
        if not A.log_dir or not self.ring:
            return None
        d = os.path.join(A.log_dir, "crashes")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, f"{datetime.datetime.now():%Y-%m-%d_%H%M%S}_obi_trace.log")
        with open(p, "w", encoding="utf-8") as f:
            f.write(f"# last {len(self.ring)} TRACE lines of the OBI applet before: {why}\n")
            f.write("\n".join(self.ring) + "\n")
        return p


HANDLER = ObiLog()


class Tee:
    """print() output of OBI (e.g. "Started OBI server") into the log too, timestamped."""

    def __init__(self, stream, tag):
        self.stream, self.tag, self.buf = stream, tag, ""

    def write(self, s):
        try:
            if self.stream is not None:
                self.stream.write(s)
                self.stream.flush()
        except Exception:  # noqa: BLE001
            pass
        self.buf += s
        while "\n" in self.buf:
            ln, self.buf = self.buf.split("\n", 1)
            if ln.strip():
                HANDLER.write(f"{stamp()} {self.tag}: {ln}")
        return len(s)

    def flush(self):
        pass


if A.log_dir:
    sys.stdout = Tee(sys.stdout, "P")


def say(msg):
    HANDLER.write(f"{stamp()} L: obi_launch: {msg}")


# --- 1. the Glasgow fix -------------------------------------------------------------------
from glasgow.support import endpoint      # noqa: E402

if not A.stock:
    async def _refill(self):
        self._future = future = asyncio.Future()
        self._check_future()
        try:
            self._buffer = await future
        except ConnectionError as e:          # was (BrokenPipeError, ConnectionResetError)
            if not isinstance(e, (BrokenPipeError, ConnectionResetError)):
                self._log(logging.WARNING, "client connection ended with %s (%s): treated as end-of-stream "
                          "(obi_launch fix; unpatched Glasgow exits here, event 2)", type(e).__name__, e)
            self._buffer = None
        if self._buffer is None:
            self._buffer = b""
            self._log(TRACE, "recv end-of-stream")
            self._recv_epoch += 1
            if self._cancel_on_eof:
                raise asyncio.CancelledError
            else:
                raise EOFError

    endpoint.ServerEndpoint._refill = _refill

# --- 4. bitstream reload --------------------------------------------------------------------
if A.reload:
    from glasgow.hardware.assembly import HardwareAssembly
    _start = HardwareAssembly.start

    async def start(self, device=None, *, reload_bitstream=False, **kw):
        return await _start(self, device, reload_bitstream=True, **kw)

    HardwareAssembly.start = start

# --- 2. logging: our handler instead of OBI's StreamHandler(stdout) ---------------------------
import obi.support.logsetup as logsetup  # noqa: E402

logsetup.StreamHandler = lambda stream=None: HANDLER

# --- run, 3. crash capture --------------------------------------------------------------------
say(f"starting the OBI applet server, pid {os.getpid()}, in {os.getcwd()}; "
    f"Glasgow fix {'OFF (--stock)' if A.stock else 'on'}; bitstream reload {'yes' if A.reload else 'no'}; "
    f"TRACE {'to the log' if A.trace else f'last {A.trace_lines} lines kept for a crash'}")
code = 0
try:
    runpy.run_module("obi.launch", run_name="__main__", alter_sys=True)
    say("the applet server returned (no error)")
except KeyboardInterrupt:
    say("stopped (Ctrl+C)")
except SystemExit as e:
    code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    say(f"exit({e.code})")
except BaseException as e:  # noqa: BLE001 - this is the crash we want on record
    code = 1
    tb = traceback.format_exc()
    first = f"{type(e).__name__}: {e}"
    if isinstance(e, BaseExceptionGroup):
        leaves = []

        def walk(g):
            for x in g.exceptions:
                walk(x) if isinstance(x, BaseExceptionGroup) else leaves.append(x)
        walk(e)
        first = "; ".join(f"{type(x).__name__}: {x}" for x in leaves) or first
    p = HANDLER.dump_ring(first)
    say(f"CRASH: {first}")
    for ln in tb.rstrip().splitlines():
        HANDLER.write(f"{stamp()} L: obi_launch: | {ln}")
    if p:
        say(f"last TRACE lines saved in {p}")
    print(f"OBI applet CRASH: {first}\n{tb}", file=sys.stderr, flush=True)
sys.exit(code)
