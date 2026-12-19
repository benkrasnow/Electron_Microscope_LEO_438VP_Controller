"""Start the OBI applet (like `pdm server`) with a fix for the Windows crash of event 2
(notes/OBI_USB_ERRORS.md), applied in memory: nothing in the OBI or Glasgow install is changed.

The bug: glasgow.support.endpoint.ServerEndpoint._refill treats only BrokenPipeError and
ConnectionResetError as a client hanging up. On Windows a client that closes its connection
while the applet is still sending to it ends with ConnectionAbortedError (WinError 10053); that
one escapes, ends the TaskGroup in attach_to_pipe and so the whole applet. The fix catches every
ConnectionError (its subclasses are exactly those three plus ConnectionRefusedError).

Run it with the OBI venv's Python, from the OBI software folder (it reads microscope.toml there):

    cd C:\\OBI823\\Open-Beam-Interface\\software
    .venv\\Scripts\\python.exe "<repo>\\webui\\tools\\obi_launch_patched.py" [--reload]

--reload loads the FPGA bitstream again even if the device already has it. Use it when the applet
starts but returns no data (frames time out): after event 2 the gateware stayed wedged across
applet restarts, because Glasgow skips the download when the bitstream ID matches.
"""
import asyncio
import logging
import os
import runpy
import sys

sys.path.insert(0, os.getcwd())          # the OBI software folder, for `import obi`

from glasgow.support import endpoint     # noqa: E402

TRACE = getattr(logging, "TRACE", 5)


async def _refill(self):
    self._future = future = asyncio.Future()
    self._check_future()
    try:
        self._buffer = await future
    except ConnectionError as e:          # was (BrokenPipeError, ConnectionResetError)
        if not isinstance(e, (BrokenPipeError, ConnectionResetError)):
            self._log(logging.INFO, "client connection ended with %s: treated as end-of-stream "
                      "(patched; unpatched Glasgow exits here)", type(e).__name__)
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

if "--reload" in sys.argv:
    sys.argv.remove("--reload")
    from glasgow.hardware.assembly import HardwareAssembly
    _start = HardwareAssembly.start

    async def start(self, device=None, *, reload_bitstream=False, **kw):
        return await _start(self, device, reload_bitstream=True, **kw)

    HardwareAssembly.start = start
    print("obi_launch_patched: bitstream will be reloaded", flush=True)
print("obi_launch_patched: ServerEndpoint._refill patched (ConnectionError = end of stream)", flush=True)
runpy.run_module("obi.launch", run_name="__main__", alter_sys=True)
