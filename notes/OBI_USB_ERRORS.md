# OBI / Glasgow USB errors: log for root-causing

The OBI applet server (`pdm server` = `python -m obi.launch`) sometimes dies with a USB error from the Glasgow. They have happened before, on this setup, before this log was started. Each occurrence gets an entry below, with everything known at the time, so that a pattern can be found and the cause fixed. Add new events at the end of [Events](#events), using the [template](#template-for-a-new-event).

## Setup (as of 2026-12-18, PC DESKTOP-5L6IUON)

| Item | Value |
|---|---|
| Host | DESKTOP-5L6IUON, Windows 10 Home 10.0.19043 |
| Glasgow | revC3, serial `C3-20240228T165424Z`, VID:PID `20B7:9DB1`, firmware string "git 4fe35360" |
| Windows driver | **libusb-win32**: service `libusb0`, driver 1.4.0.0, device class "libusb-win32 devices" (not WinUSB) |
| USB attachment | Port 8 of the root hub (`USB\ROOT_HUB30\5&112c06cf&0&0`), no external hub, on a **Renesas USB 3.0 xHCI controller** (`PCI\VEN_1912&DEV_0014`, uPD720201/uPD720202) with the Microsoft xHCI driver |
| Other USB devices | The Teensies (control box 6154750 = COM3, logger 2065850 = COM4) are behind external hubs (VID 045B and VID 35D6). The PC also has an Intel xHCI controller (`PCI\VEN_8086&DEV_A12F`) |
| OBI software | `C:\OBI823\Open-Beam-Interface`, git `401d19b8bd22267088693e303e7031efdb4ef905` ("launch: use float instead of int for voltage argument"), with local modifications: `software/obi/gui/components/scan_parameters.py`, `software/obi/gui/main.py`, `software/obi/macros/frame_buffer.py`, `software/obi/macros/vector.py`, `software/obi/transfer/abc.py`, `software/obi/transfer/tcp.py`; also untracked `software/glasgow/` and several "- Copy.py" files |
| OBI config | `software/microscope.toml` (local): FEI DB example plus `yflip = true` (the LEO profile) |
| Python (OBI venv) | 3.13.4, `glasgow 0.1.dev2617+g8b02130.d20250823`, python `libusb1 3.3.1`, libusb 1.0.28.11946, amaranth 0.5.7 |
| Gateware | bitstream ID `ac543cbee10d28291bcd073ab21c53b0` (already loaded at start: "device already has bitstream ID"); ports A and B at 5.0 V |
| Clients | `webui/bridge.py`: relays the page's live view, and takes OBI itself for jobs and single images (`job_runner.ObiCapture`). One TCP client at a time; a new connection drops the old one |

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

## Hypotheses (ranked; update as events come in)

1. **The libusb-win32 kernel driver.**
   - The Glasgow is bound to `libusb0.sys` 1.4.0.0. libusb-1.0 drives it through its "libusb0" backend, which is the least-tested Windows backend.
   - Glasgow's own documentation tells Windows users to install **WinUSB**, with Zadig.
   - A `LIBUSB_ERROR_IO` at *submit* time on Windows usually comes from the backend or driver rejecting the request, not from the bus.
   - **Test:** switch the Glasgow to WinUSB in Zadig, then run the stress test below. Note: other OBI tools on this PC must then also use WinUSB, which glasgow/libusb-1.0 handles natively.
2. **The Renesas uPD720201/202 xHCI controller.** These add-in or second controllers have a history of flaky bulk transfers under the Microsoft xHCI driver, and the Glasgow sits directly on its root hub. **Test:** move the Glasgow to a port on the Intel controller (the one the Teensy hubs use), or update the Renesas firmware and driver.
3. **A client dropped mid-stream, followed at once by a new client.**
   - The failing connection came right after the previous client was dropped (event 1, possibly the live page being displaced).
   - The applet may still have had IN data queued for the old client while OUT commands arrived from the new one.
   - Against it: the same hand-over happened several times without trouble.
   - **Test:** the stress test with drop/reconnect cycles.
4. **Electrical: transients or ground from the SEM side.**
   - The Glasgow's ports run at 5 V into the scan and video cabling.
   - Against it: the device didn't re-enumerate or reset, and the bitstream stayed loaded. The SEM had no beam or EHT at the time.
   - Keep it in mind if events turn out to line up with EHT switching, pumping, or the stage moving.

## Root-causing plan

- **Stress test (to write: `webui/tools/obi_stress.py`).** Hammer the applet with the patterns the bridge uses, logging each cycle with a timestamp:
  - many small frames on one connection;
  - large sliced frames;
  - Abort in the middle of a frame;
  - drop the connection mid-frame and reconnect at once;
  - all of these alternating.

  Run it for hours in each configuration: libusb-win32 vs WinUSB driver × Renesas vs Intel port. The error rate per configuration then says which one is to blame.
- **Watchdog (to add to the bridge window).** If the applet process exits, or port 2224 closes, log it with the OBI output tail and restart it, so a job loses one frame instead of the rest of the run. That needs OBI to be started from the window (Start OBI, or `--start-obi`), which captures its output in `webui/logs/obi.log`.
- **Report upstream** to Glasgow / OBI with this file, if WinUSB on the Intel controller still fails.

## Logging now in place (2026-12-18)

- **`webui/logs/bridge.log`.** The bridge, when started without a console, writes this file, with millisecond timestamps. It records:
  - each OBI hand-over: "page connected", "page link closed (reason)", "taken for a job / image (from a page)", "job / image done";
  - failed images;
  - job events.
- **`webui/logs/obi.log`.** An applet server started from the bridge window writes its output here. Its lines also go into `bridge.log`, timestamped.
- **A `pdm server` started by hand or by Claude** logs only to its console and has no timestamps. Prefer starting it from the bridge window, so the next event is fully recorded.

## Template for a new event

```
### N. YYYY-MM-DD HH:MM:SS: <error name>, <what it did>
What happened: error and where it was raised (copy the full traceback below); did the applet exit?
Context: applet uptime and number of connections; what the failing connection was doing (page live
  view / job / single image; size, bits, dwell); what happened just before (drops, restarts, other
  clients); the SEM state (beam, EHT, kV, pumping, stage moving); bridge.log lines around it.
After: was the device still enumerated? Windows System log (USB, Kernel-PnP) entries? Did a plain
  restart work, or did it need a replug or a power cycle? Was the bitstream still loaded?
Setup changes since the last event: driver, USB port / controller, OBI or glasgow version, cables.
Full traceback.
```
