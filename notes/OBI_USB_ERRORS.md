# OBI / Glasgow USB errors: log for root-causing

The OBI applet server (`pdm server` = `python -m obi.launch`) sometimes dies, with a USB error from the Glasgow or (event 2) a network error. They have happened before, on this setup, before this log was started.

**Status (2026-12-18).** One cause is found, and fixed in the launcher the bridge now uses (`webui/obi_launch.py`): on Windows, a client hanging up while the applet is still sending to it ends the applet (event 2, [Glasgow bug](#cause-found-glasgow-serverendpoint-on-windows-event-2)). Both events came right after a client was dropped and another connected at once. The `LIBUSB_ERROR_IO` of event 1 is not explained yet.

**For long acquisitions** the bridge now records and recovers from OBI failures by itself (see [Crash records and recovery](#crash-records-and-recovery-2026-12-18)). Each crash or wedge leaves a record in `webui/logs/crashes/` and a line in `webui/logs/obi_crashes.csv`. **Copy each one into [Events](#events) here**, with what the record can't know: the SEM state, setup changes, anything seen on the screen. Each occurrence gets an entry below, with everything known at the time, so that a pattern can be found and the cause fixed. Add new events at the end of [Events](#events), using the [template](#template-for-a-new-event).

## Setup (as of 2026-12-18, PC DESKTOP-5L6IUON)

| Item | Value |
|---|---|
| Host | DESKTOP-5L6IUON, Windows 10 Home 10.0.19043 |
| Glasgow | revC3, serial `C3-20240228T165424Z`, VID:PID `20B7:9DB1`, firmware string "git 4fe35360" |
| Windows driver | **libusb-win32**: service `libusb0`, driver 1.4.0.0, device class "libusb-win32 devices" (not WinUSB). Installed with Zadig on the OBI team's advice (see [History](#history-before-this-log)) |
| USB attachment | Port 8 of the root hub (`USB\ROOT_HUB30\5&112c06cf&0&0`), no external hub, on a **Renesas USB 3.0 xHCI controller** (`PCI\VEN_1912&DEV_0014`, uPD720201/uPD720202) with the Microsoft xHCI driver. The Renesas card was added on purpose, to keep the Glasgow off the built-in Intel USB, which had proven flaky in certain conditions |
| Other USB devices | The Teensies (control box 6154750 = COM3, logger 2065850 = COM4) are behind external hubs (VID 045B and VID 35D6). The PC also has an Intel xHCI controller (`PCI\VEN_8086&DEV_A12F`) |
| OBI software | `C:\OBI823\Open-Beam-Interface`, git `401d19b8bd22267088693e303e7031efdb4ef905` ("launch: use float instead of int for voltage argument"), with local modifications: `software/obi/gui/components/scan_parameters.py`, `software/obi/gui/main.py`, `software/obi/macros/frame_buffer.py`, `software/obi/macros/vector.py`, `software/obi/transfer/abc.py`, `software/obi/transfer/tcp.py`; also untracked `software/glasgow/` and several "- Copy.py" files |
| OBI config | `software/microscope.toml` (local): FEI DB example plus `yflip = true` (the LEO profile) |
| Python (OBI venv) | 3.13.4, `glasgow 0.1.dev2617+g8b02130.d20250823`, python `libusb1 3.3.1`, libusb 1.0.28.11946, amaranth 0.5.7 |
| Gateware | bitstream ID `ac543cbee10d28291bcd073ab21c53b0` (already loaded at start: "device already has bitstream ID"); ports A and B at 5.0 V |
| Clients | `webui/bridge.py`: relays the page's live view, and takes OBI itself for jobs and single images (`job_runner.ObiCapture`). One TCP client at a time; a new connection drops the old one |

## History before this log

From the user, and from the user's correspondence with the OBI developers (Nanographs) in 2024–2026. These are summaries, not quotes.

- **Driver choice.**
  - **Dec 2024 (OBI developers):** OBI on Windows is less well supported than on Mac/Linux. Glasgow has driver-latency limits on Windows, and on some computers they had to try different drivers to find one that works best with Glasgow. A libusb error when first running the server means a different driver is needed.
  - **Dec 2024, first setup:** with the default driver, the Glasgow benchmark worked, but starting a live scan failed with `LIBUSB_ERROR_IO` in `setInterfaceAltSetting`, called from Glasgow's `demultiplexer.reset`.
  - **The OBI developers' advice:** install **libusb-win32** for the Glasgow with Zadig, as the driver that works best for them on Windows. They also suggested removing the `_packets_per_xfer = 128` tweak in `launch.py`. Removing that tweak didn't help; switching to libusb-win32 did (Jan 2025).
  - This is the opposite of Glasgow's own documentation, which says WinUSB. Neither choice is tested on this setup, so both get stress-tested here.
- **USB controller.** The Renesas card was added to keep the Glasgow off the Intel USB, which had been flaky in certain conditions.
- **Intermittent crash, 2025–2026.**
  - **Jan 2025:** the OBI GUI sometimes hung in live scanning.
  - **July 2026:** an intermittent crash, where the OBI GUI window suddenly closed, with no message.
  - The OBI developers had not seen it on Mac and planned to reproduce it on Windows.
  - On 2026-07-20 the user sent them the server and GUI logs of one crash ("Jul20c"), a log of a different failure ("Jul20a") and a Zadig screenshot. No later reply was found.
  - **The Jul20c logs, read 2026-12-18** (local copies, git-ignored: `webui/logs/2026-07-20c_OBI_server.log` and `2026-07-20c_OBI_GUI.log`). They show **a different failure from event 2: the GUI died, not the server.**
    - **GUI log:** a 16-bit live scan, in chunks of 1041 pixels (2082 bytes). Each chunk is answered in full. The log ends in the middle of the normal loop, after "sender: tokens=1", with no exception and no traceback. The GUI process ended without a Python error, which points to a native crash (Qt, or a C extension) or a hard exit rather than a Python exception.
    - **Server log:** a steady stream of the same 5-byte command, `c0 04 10 00 3f`, and pixel replies. Then "connection from [::1]:50251 lost" and "recv end-of-stream", after which the server waits for the next client.
    - **The server survived.** The GUI's death reached it as a clean end-of-stream (a socket close by Windows when the process exited), not as `ConnectionAbortedError`. Little was being sent at that moment: replies are small and paced by the GUI.
    - So the July crash is **not** event 2's bug, and not a USB error. It is a GUI-side crash. It doesn't affect the new web UI, which doesn't use the OBI GUI.
    - The lines starting with `>` in those files are artifacts of copying from the console.
    - The Jul20a log, of the other failure mode, was not downloaded.

## Events

### 1. 2026-12-18 16:27:51 PST: `LIBUSB_ERROR_IO` on a bulk OUT submit, applet server exited

**What happened.**
- The applet server crashed out with `glasgow.support.usb.Error: LIBUSB_ERROR_IO [-1]`, raised inside Glasgow's `endpoint.forward_out` → `inout_pipe.flush()` → `bulk_write`.
- The error came from libusb's `transfer.submit()`, not from a completed transfer. So the host→device (OUT) bulk transfer was refused when it was submitted, before any data moved.
- The exception isn't handled anywhere, so the whole `obi.launch` process exited (code 1). The TCP port 2224 closed with it.
- The time is the last write of the applet's output file.

**Context.**
- **Uptime:** the applet server had been running since about 15:55, so about 32 minutes. It was started by Claude in the background with `pdm server`.
- **Before the crash:** it had served 16 TCP connections without trouble, including:
  - several minutes of live view at about 6–15 fps (512² 8-bit);
  - jobs: 16- and 8-bit captures up to 2048×2048, and aborts of a 34 s frame;
  - the first sliced-frame captures;
  - a page being displaced by a job and reconnecting.
- **The failing connection (17th, from `[::1]:6967`):** the first image of an MCP-server test. The test called `get_image` 512×512, 16-bit, 1 µs dwell, full field, `save=true`, through `POST /api/image` of bridge pid 5108, which had started 28 s earlier (16:27:23).
  - The bridge sends a frame as Synchronize, RasterRegion, RasterPixelRun commands of ≤ 65536 px, then Synchronize and Flush, in slices of about 0.25 s, keeping about 1 s queued ahead.
  - For this frame (0.26 s) all of it went in the first write: about 50 bytes.
- **The connection just before** (`[::1]:6736`) was dropped right before this one. Its client isn't known: the bridge didn't log OBI connections yet. It may have been the web page's live view, displaced mid-frame by the image request (the hand-over closes the page's TCP socket while the applet may still be streaming that frame). Not confirmed.
- **Other activity in the minute before:**
  - Claude was starting and stopping bridges. There were test bridges on port 8445, which used a stand-in OBI on 2233 and never touched the Glasgow.
  - A previous bridge (pid 13240) had died in a restart bug, and pid 5108 replaced it.
- **The SEM:** no beam (images were noise). Control box connected on COM3; stage and vacuum links down.

**After the crash.**
- The Glasgow stayed enumerated, with status OK.
- There were no USB / Kernel-PnP events in the Windows System log in the two hours around it.
- Running `pdm server` again worked at once, without unplugging anything: the bitstream was still loaded.
- The next ~30 images were fine: 512² and 256² region scans, and autofocus sweeps of 128² images, at 30 ms each once the bridge's 2 s `localhost` delay was fixed. So were jobs and a live page being displaced and given OBI back.
- Not reproduced so far.

**Full traceback** (OBI applet output; the `T:` trace and "recv waits" lines left out):
```
I: socket: : new connection from [::1]:6736
I: socket: : connection from [::1]:6736 lost
I: socket: : new connection from [::1]:6967
D: root: Logger is shutting down
  + Exception Group Traceback (most recent call last):
  |   File "<frozen runpy>", line 198, in _run_module_as_main
  |   File "<frozen runpy>", line 88, in _run_code
  |   File "C:\OBI823\Open-Beam-Interface\software\obi\launch.py", line 30, in <module>
  |     asyncio.run(main())
  |   File "C:\Python313\Lib\asyncio\runners.py", line 195, in run
  |     return runner.run(main)
  |   File "C:\Python313\Lib\asyncio\runners.py", line 118, in run
  |     return self._loop.run_until_complete(task)
  |   File "C:\Python313\Lib\asyncio\base_events.py", line 725, in run_until_complete
  |     return future.result()
  |   File "C:\OBI823\Open-Beam-Interface\software\obi\support\logsetup.py", line 57, in wrapper
  |     await loop.create_task(func(*args, **kwargs))
  |   File "C:\OBI823\Open-Beam-Interface\software\obi\launch.py", line 27, in main
  |     await iface.server()
  |   File "C:\OBI823\Open-Beam-Interface\software\obi\applet\open_beam_interface\__init__.py", line 633, in server
  |     await endpoint.attach_to_pipe(self.pipe)
  |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\glasgow\support\endpoint.py", line 234, in attach_to_pipe
  |     async with asyncio.TaskGroup() as group:
  |   File "C:\Python313\Lib\asyncio\taskgroups.py", line 71, in __aexit__
  |     return await self._aexit(et, exc)
  |   File "C:\Python313\Lib\asyncio\taskgroups.py", line 173, in _aexit
  |     raise BaseExceptionGroup(
  | ExceptionGroup: unhandled errors in a TaskGroup (1 sub-exception)
  +-+---------------- 1 ----------------
    | Traceback (most recent call last):
    |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\glasgow\support\usb\libusb1.py", line 51, in wrapper
    |     return await f(*args, **kwargs)
    |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\glasgow\support\usb\libusb1.py", line 304, in _perform_transfer
    |     transfer.submit()
    |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\usb1\__init__.py", line 832, in submit
    |     raiseUSBError(result)
    |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\usb1\__init__.py", line 121, in raiseUSBError
    |     raise __STATUS_TO_EXCEPTION_DICT.get(value, __USBError)(value)
    | usb1.USBErrorIO: LIBUSB_ERROR_IO [-1]
    |
    | The above exception was the direct cause of the following exception:
    |
    | Traceback (most recent call last):
    |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\glasgow\support\endpoint.py", line 229, in forward_out
    |     await inout_pipe.flush()
    |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\glasgow\hardware\assembly.py", line 395, in flush
    |     await self._out_tasks.wait_all()
    |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\glasgow\support\task_queue.py", line 95, in wait_all
    |     await self.poll()
    |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\glasgow\support\task_queue.py", line 71, in poll
    |     await self._done.popleft()
    |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\glasgow\hardware\assembly.py", line 311, in _out_task
    |     await self._parent.device.bulk_write(self._out_ep_address, data)
    |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\glasgow\hardware\device.py", line 274, in bulk_write
    |     await self.usb_device.bulk_transfer_out(endpoint, data)
    |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\glasgow\support\usb\libusb1.py", line 339, in bulk_transfer_out
    |     await self._perform_transfer(Direction.Out, setup)
    |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\glasgow\support\usb\libusb1.py", line 53, in wrapper
    |     map_error(err)
    |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\glasgow\support\usb\libusb1.py", line 45, in map_error
    |     raise Error(str(error)) from error
    | glasgow.support.usb.Error: LIBUSB_ERROR_IO [-1]
    +------------------------------------
[exited with code 1]
```

### 2. 2026-12-18 17:02:17 PST: `ConnectionAbortedError` (WinError 10053) from a dropped client, applet server exited; gateware wedged afterwards

**What happened.**
- Found by the first trial run of `webui/tools/obi_stress.py` (all patterns), 1 min 49 s and 89 cycles in, on cycle #89 (`drop`).
- That cycle started a 2048² 16-bit frame (about 2 s) and closed the TCP connection 0.1–1.5 s later, without an Abort. Then it connected again at once (0 or 10 ms).
- The applet logged "connection from [127.0.0.1]:7754 lost" and "new connection from [127.0.0.1]:7755", received the new client's first 40 bytes, and exited.
- **The exception:** `ConnectionAbortedError: [WinError 10053] An established connection was aborted by the software in your host machine`. It came from the proactor's `WSASend` of data for the *old* socket, delivered through `ServerEndpoint._refill` to `forward_out` → TaskGroup in `attach_to_pipe`, so the whole applet exited (code 1).
- The previous 17 `drop` cycles of that run were fine.

**Context.**
- **The applet:** stock `pdm server`, running since about 16:28, so about 34 minutes. Before the test it served the bridge (pid 7912), whose page link closed at 16:59:21.
- **The test:** the stress test was the only client. Stats before the crash: small 17, large 15, abort 19, drop 17 (plus the failing one), burst 20, all ok.
- **The SEM:** state unchanged from event 1 (images are noise).
- **Windows:** no USB / Kernel-PnP events in the System log.

**After the crash.**
- **Restarting the applet did not help.** After a `pdm server` restart it accepted connections and commands, but returned no data: 27 `drop` cycles and two plain frames all timed out.
- Glasgow had skipped loading the bitstream ("device already has bitstream ID"), so the gateware kept the state it had when the applet died mid-stream. It was **wedged**.
- **What fixed it:** starting the applet with the bitstream reloaded (`--reload` of the launcher, now `webui/obi_launch.py`). No replug was needed.
- In event 1, by contrast, a plain restart worked.

**Cause: found.** See [below](#cause-found-glasgow-serverendpoint-on-windows-event-2).

**Traceback** (OBI applet output; the `T:` trace lines left out; full output kept locally in `webui/logs/obi_event2_2026-12-18_1702.log`):
```
I: socket: : connection from [127.0.0.1]:7754 lost
I: socket: : new connection from [127.0.0.1]:7755
D: root: Logger is shutting down
  + Exception Group Traceback (most recent call last):
  |   ... (same frames as event 1, down to)
  |   File "C:\OBI823\Open-Beam-Interface\software\.venv\Lib\site-packages\glasgow\support\endpoint.py", line 234, in attach_to_pipe
  |     async with asyncio.TaskGroup() as group:
  | ExceptionGroup: unhandled errors in a TaskGroup (1 sub-exception)
  +-+---------------- 1 ----------------
    | Traceback (most recent call last):
    |   File "...\glasgow\support\endpoint.py", line 225, in forward_out
    |     data = await self.recv()
    |   File "...\glasgow\support\endpoint.py", line 162, in recv
    |     await self._refill()
    |   File "...\glasgow\support\endpoint.py", line 145, in _refill
    |     self._buffer = await future
    |   File "C:\Python313\Lib\asyncio\proactor_events.py", line 402, in _loop_writing
    |     self._write_fut = self._loop._proactor.send(self._sock, data)
    |   File "C:\Python313\Lib\asyncio\windows_events.py", line 543, in send
    |     ov.WSASend(conn.fileno(), buf, flags)
    | ConnectionAbortedError: [WinError 10053] An established connection was aborted by the software in your host machine
    +------------------------------------
[exited with code 1]
```

### 3. 2026-12-18 ~20:36 PST: gateware wedged at start-up, no crash; the page showed "No image"

- **Situation:** the user restarted everything: Claude, the bridge from the desktop shortcut, and OBI started by the bridge at 20:36:04. The Glasgow was not unplugged.
- **Symptoms:** every indicator was green. The page connected to OBI (20:37:14), but no frames arrived. A 256² 1 µs `/api/image` at 20:38:42 timed out after 15 s: the connection was accepted, but no data came back. No error in `obi.log`.
- **Log clue:** at start, OBI printed `device already has bitstream ID ac543cbee10d28291bcd073ab21c53b0`. Glasgow skips the FPGA download when the ID matches, so the gateware kept its state from before the restart. That state was most likely left by an earlier session: the stress tests, or the bridge restarts earlier that evening.
- **Why the watchdog missed it:** OBI was alive and listening. A wedge is only detected when a job's frame times out, and no job was running.
- **Fix (commit f5674a3):** `ObiService.start()` now always passes `--reload`, so every start reloads the bitstream (a few seconds). Unplugging the Glasgow also clears it.
- **Detection added the same evening:** the page reports "connected, scanning live, no frame for three frame times plus 5 s (at least 8 s)" to the bridge (`POST /api/obi/stalled`). The bridge writes a wedge record (`obi_owner` page) and restarts OBI with the bitstream reloaded, at most once a minute. Tested with `mock_obi.py --stall-after 40` behind a test bridge. Chrome throttles timers in hidden tabs, so a background tab may report later.
- **Found while testing:** a second bridge (for a test, on another port) adopted the main bridge's OBI through the shared `logs/obi.pid`, so its recovery could have restarted the real OBI. Fixed: the pid file is now per OBI port (`obi.pid` for 2224, `obi_<port>.pid` otherwise).
- **Open:** what wedged the gateware this time, given that no crash was recorded.

## Cause found: Glasgow `ServerEndpoint` on Windows (event 2)

- **Where:** `glasgow/support/endpoint.py`, `ServerEndpoint`.
  - `connection_lost(exc)` queues the socket's exception.
  - `_refill()` turns it into end-of-stream only for `except (BrokenPipeError, ConnectionResetError)`, added upstream in May 2025 ("treat -EPIPE / -ECONNRESET as disconnection").
- **Why Windows:** a client that closes while the applet is still writing to it ends, on Windows, with **`ConnectionAbortedError`** (WinError 10053). On Linux/macOS it is usually EPIPE or ECONNRESET, which are caught.
- **What follows:** the uncaught error escapes `forward_out`, the TaskGroup cancels everything, and the applet exits. If that happens mid-frame, the gateware is left wedged until the bitstream is reloaded.
- **Upstream is not fixed:** as of 2026-12-18 the same `except` line is on Glasgow `main`.
- **When it happens:** every time a client hangs up while a frame is streaming, which the bridge does on purpose when a job or image displaces the live page. Whether it fires is a race (it needs a write still pending on the old socket), so it is rare per drop.
- **The fix:** catch `ConnectionError` (whose subclasses are those two, plus `ConnectionAbortedError` and `ConnectionRefusedError`) in `_refill`. It is applied in memory by the launcher (then `webui/tools/obi_launch_patched.py`, now `webui/obi_launch.py`, which the bridge uses); the OBI/Glasgow install is unchanged. The launcher logs a warning, "client connection ended with ConnectionAbortedError … treated as end-of-stream", each time the fix catches one: **search `obi.log` for "treated as end-of-stream"** to see whether it has happened.
- **Tests of the patched applet (17:10–17:27, after `--reload`):**
  - 183 `drop` cycles in 7 min: 0 failures;
  - 423 cycles of all patterns in 9 min: 0 failures, 0.89 GB.
  - The patched branch never fired in those runs, so they show the patch does no harm, **not** that it fixes the crash. That needs the error to occur under the patch: longer runs, which will log it when it does.
- **Is it the July 2026 "GUI suddenly closes" crash?** No. The Jul20c logs show the GUI process dying and the server surviving (see [History](#history-before-this-log)).
- **Could event 1 be related?** Both came right after a drop and an immediate reconnect, so the dropped-client path is the leading suspect for event 1 as well. But event 1's error was a USB submit failure, not a socket error, so it is still open.

## Hypotheses for the USB error of event 1 (ranked; update as events come in)

1. **A client dropped mid-stream, followed at once by a new client.**
   - The failing connection came right after the previous client was dropped, in event 1 (possibly the live page being displaced) and in event 2.
   - Event 2 shows this path is fragile on Windows. In event 1 the applet may still have had IN data queued for the old client while OUT commands arrived from the new one.
   - Against it: the same hand-over happened many times without trouble (200+ drops in the stress test).
   - **Test:** the stress test's `drop` pattern, for hours, on the patched applet, so that event 2's crash can't mask anything else.
2. **The libusb-win32 kernel driver.**
   - The Glasgow is bound to `libusb0.sys` 1.4.0.0. libusb-1.0 drives it through its "libusb0" backend, the least-tested Windows backend.
   - A `LIBUSB_ERROR_IO` at *submit* time on Windows usually comes from the backend or driver rejecting the request, not from the bus.
   - **But:** libusb-win32 is the driver Nanographs recommended, and the default driver failed outright here in Dec 2024 (see [History](#history-before-this-log)). Glasgow's documentation says WinUSB.
   - **Test:** compare libusb-win32, WinUSB and libusbK, each installed with Zadig, under the same stress test. Zadig can switch back.
3. **The USB controller.**
   - The Glasgow sits directly on the root hub of the Renesas uPD720201/202. Such add-in controllers have a mixed record with bulk transfers under the Microsoft xHCI driver.
   - **But:** the Renesas was added because the Intel USB was flaky in certain conditions, so neither is known good.
   - **Test:** run the same stress test on each, and also try updating the Renesas firmware.
4. **Electrical: transients or ground from the SEM side.**
   - The Glasgow's ports run at 5 V into the scan and video cabling.
   - Against it: the device didn't re-enumerate or reset, and the bitstream stayed loaded. The SEM had no beam or EHT at the time.
   - Keep it in mind if events turn out to line up with EHT switching, pumping, or the stage moving.

## Root-causing plan

- **Stress test: `webui/tools/obi_stress.py` (written 2026-12-18).** It talks to the applet directly, so nothing else may use OBI while it runs: close the page's live view, and run no job. It picks at random among five patterns:

  | Pattern | What it does |
  |---|---|
  | `small` | 30 small frames on one connection (128–512², 8/16-bit) |
  | `large` | one 1024² or 2048² frame, sent in slices |
  | `abort` | a 2 s frame aborted part-way, then a frame on the same connection |
  | `drop` | a 2 s frame whose connection is closed mid-stream, then a new connection 0–100 ms later (the hand-over of events 1 and 2) |
  | `burst` | 5–20 connect / tiny frame / disconnect cycles |

  - **Log:** one line per cycle in `webui/logs/obi_stress_<date>_<time>.log`, with a summary every 10 min and at the end. The header records the Glasgow's driver, port and controller, read from Windows.
  - **If the applet dies,** the log says so. With `--wait-restart` the test waits for it to be restarted and then goes on.
  - **Options:** `--label` names the configuration under test; `--patterns`, `--hours` / `--minutes` and `--seed` choose what runs.
  - **Run:**
    ```
    python webui/tools/obi_stress.py --label "libusb0, Renesas port 8, patched" --hours 2 --wait-restart
    ```
  - **Matrix:** start the applet with `webui/obi_launch.py`, the normal way now (so event 2 can't hide anything else), and run for hours in each configuration: driver (libusb-win32 / WinUSB / libusbK) × controller (Renesas / Intel). The error rate per configuration then says which one is to blame. Then run the stock applet once more, long enough to catch event 2 again, as the baseline for the patch.
- **Launcher and watchdog: done** (2026-12-18), see the next section. The stock applet, without the fix, for a baseline run: start the bridge with `--obi-stock`.
- **Report upstream:**
  - **Event 2 now:** a one-line fix for Glasgow's `ServerEndpoint._refill` on Windows (catch `ConnectionError`), plus the wedged-gateware observation.
  - **To the OBI developers:** the July crash they were looking at is a GUI-side death with no Python traceback; the server survived it (from the Jul20c logs).
  - **Event 1:** once the driver × controller runs say something.
- **Avoid the trigger in the bridge.** Before closing a displaced client's OBI socket, it could send Abort and read until the applet is quiet, so that no write is pending when it closes. That would also need the page's own disconnects (tab closed) to be survivable, which only the Glasgow fix gives.

## Crash records and recovery (2026-12-18)

**How OBI is started now.** The bridge (`--start-obi`, as the desktop shortcut does, or Start OBI in its window) runs `webui/obi_launch.py` with the OBI venv's Python, through `webui/obi_service.py`. The launcher does four things, all in memory; the OBI and Glasgow install is unchanged:
- it applies the event-2 fix;
- every log line gets a millisecond timestamp;
- TRACE lines stay in memory (the last 4000 of them), so `obi.log` grows by kilobytes, not gigabytes;
- a crash is logged with its traceback, and the in-memory TRACE lines are saved next to it.

**Logs** (all in `webui/logs/`, git-ignored):

| File | What it holds |
|---|---|
| `obi.log` | the applet's log, timestamped, without TRACE; rotates at 20 MB (5 old files kept: `obi.log.1` …) |
| `obi_console.log` | the applet's console: start-up prints and crash tracebacks, with a header per start |
| `bridge.log` | the bridge, timestamped: OBI hand-overs (page connected / closed, taken for a job or image), OBI's log lines, crashes, restarts, job messages |
| `obi_crashes.csv` | one line per crash, wedge, failed start and recovery: time, kind, uptime, exit code, error, who had OBI, the job, its step and frame count, record file |
| `crashes/<time>_<kind>.log` | the record of one event: the error, pid, exit code, uptime, who had OBI and the job context, the tails of `obi.log` and `obi_console.log`, and the trace file |
| `crashes/<time>_obi_trace.log` | the last 4000 TRACE lines before a crash, saved by the launcher (only for a crash with a Python exception) |
| `<job folder>/job.log`, `frames.csv` | every job message, timestamped; per frame an `obi_retries` column |

**The watchdog** (on with `--start-obi`). It checks once a second.
- **Crash:** the applet process ends, or OBI's port closes, without Stop OBI being pressed. The watchdog writes a crash record and starts OBI again with the bitstream reloaded. That takes about 4–5 s.
- **Wedge:** a job's frame gets no data within its timeout (1.5 × scan time + 15 s) while OBI still listens. The job asks for recovery, the service writes a wedge record, kills OBI and starts it again with the bitstream reloaded.
- **Limit:** at most 6 restarts in 30 min. Then it stops trying, says so in the window, and waits for Start OBI.
- **The job** scans the failed frame again once OBI is back, up to `"obi_retries"` times per frame (default 3). Nothing else is repeated: the stage and optics stay where they were. If OBI does not come back, the job fails with the reason.
- **The page's live view** reconnects by itself every 2 s.
- **The bridge window's OBI row** shows restarts and the number of crashes and wedges this session.

**Tested 2026-12-18** on the real Glasgow, with a 50-frame job (512², 1 µs):
- OBI's process was killed after 10 frames: crash record with the job's context, OBI back in 4 s, frame 10 scanned again, 50 of 50 saved, 6 s lost.
- OBI's process was frozen (suspended), so it listened but sent nothing, like event 2's wedge: frame 8 timed out after 15 s, wedge record, OBI killed and back in 4 s, 50 of 50 saved.
- A real event-2 crash under the patched launcher has not happened in testing (see above); if it does, the launcher's warning appears in `obi.log` instead of a crash.

**Not covered:** an OBI started by hand (`pdm server`) has none of this: no timestamps, no crash record, and no restart unless the bridge has `--start-obi`, in which case it starts its own OBI after the hand-started one dies. Single images (`/api/image`, MCP `get_image`) are not retried: they report the error, and the next call finds OBI restarted.

## Template for a new event

```
### N. YYYY-MM-DD HH:MM:SS: <error name>, <what it did>
What happened: error and where it was raised (copy the full traceback below); did the applet exit?
Context: applet uptime and number of connections; what the failing connection was doing (page live
  view / job / single image; size, bits, dwell); what happened just before (drops, restarts, other
  clients); the SEM state (beam, EHT, kV, pumping, stage moving); bridge.log lines around it.
After: was the device still enumerated? Windows System log (USB, Kernel-PnP) entries? Did a plain
  restart work, or did it need a replug or a power cycle? Was the bitstream still loaded?
Setup changes since the last event: driver, USB port / controller, OBI or glasgow version, cables,
  stock or patched launcher.
Record: webui/logs/crashes/<file> and its obi_crashes.csv line; did the watchdog recover it, and
  what did the job lose?
Full traceback.
```
