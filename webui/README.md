# LEO 438VP web control page

This is the operator interface for the microscope. It runs in **Chrome or Edge**. The bridge (`bridge.py`) is the SEM server: it owns the control box's USB port and relays OBI, and the page, Python scripts (`leo_client.py`) and, later, the MCP server are all its clients.

| Connection | Path | API |
|---|---|---|
| Control box (Teensy) | WebSocket `/api` → `bridge.py` → USB serial, protocol in `../firmware/PROTOCOL.md` | WebSocket |
| Imaging (OBI / Glasgow) | WebSocket `/obi` → `bridge.py` → OBI applet TCP socket (default `localhost:2224`) | WebSocket + Web Worker |
| Display | 8- or 16-bit frames drawn as WebGL2 textures | WebGL2 |

## Running it

1. Start the OBI applet (Glasgow) with its TCP endpoint enabled, as usual for OBI. Only the headless applet is needed, not the OBI GUI.
2. Run:
   ```
   python webui/bridge.py
   ```
   It needs pyserial for the control box (`pip install pyserial`); without it only imaging works. Options: `--port 8438`, `--obi-host`, `--obi-port 2224`, `--box-serial <USB serial number>` or `--box-port COM3` (skip the search), `--no-box` (imaging only). Its console reports the control box and OBI connecting and dropping.
3. Open **http://localhost:8438** in Chrome or Edge. The page must come from the bridge: opened from disk, the bridge refuses it.

**How the bridge finds the control box.** At start-up, and whenever it is unplugged or restarts, the bridge opens each Teensy (PJRC) serial port and listens for the box's `hello` line, which it sends as soon as a port is opened. It sends nothing while it looks, so another Teensy on the PC (the serial logger) never gets a byte. A port that stays silent three times is left alone until it is unplugged or the bridge restarts. The console prints the box's USB serial number; pass it as `--box-serial` to skip the search. The **Control box** button in the page shows the link: green connected, amber searching, red down or released. Clicking it releases the USB port (for every page and script) so that another program can open it, or connects again. Release it, or send `bootloader` first, before a firmware upload from the Arduino IDE.

**Several clients at once.** Any number of pages and scripts can be connected. They all see the same status and events; their commands go to the box one at a time, each reply only to its sender. The OBI applet serves one client at a time (a new connection drops the old one), so only one open page gets the imaging link: another page shows "OBI is in use by another open page" and connects once that page is closed.

**Security.** The bridge listens on 127.0.0.1 only, and refuses any request whose Host or Origin is not the bridge itself, so a web page from another site cannot drive the microscope through it. Every command still goes through the box's interlocks.

## Bridge API (scripts, MCP)

| Endpoint | Use |
|---|---|
| WebSocket `/api` | send `{"id":12,"cmd":"mag 2000"}`, get the reply with `"r":12`; receive every status (`st`), event (`ev`), trace (`tr`) line; `{"op":"box","on":false}` releases the port, `true` connects again; `{"t":"bridge","box":...}` reports the box link |
| `GET /api/status` | the latest status object (404 while the box is not connected) |
| `GET /api/box` | bridge state: `box` = `connected` / `searching` / `down` / `off`, `port`, `sn` |
| `POST /api/cmd` | body: one command line, or `{"cmd":"..."}`; returns the reply (`ok`, `err`, data) |

`leo_client.py` wraps the HTTP part for Python (standard library only):
```python
from leo_client import Leo
leo = Leo()
leo.cmd("mag 2000")                                     # raises LeoError with the interlock on a refusal
leo.wait(lambda s: s["eht"]["beam"] == "on", timeout=60)
```
Or from a shell: `python webui/leo_client.py status`, `python webui/leo_client.py "get btn.3"`. Image capture through the API comes with the job runner (the bridge will then acquire from OBI itself).

## Operator page

- **Top bar:** vacuum, beam and chamber-mode status chips, the running sequence, link indicators, clock, and a link to the Developer tools.
- **Image area:** the image, then two control columns to its right (both go under the image in a narrow window):
- **Scan column** (next to the image):
  - Live: Live / Freeze, scan speed (dwell time), live resolution.
  - Focus window: OBI rescans only a block of the live frame, for focusing and the stigmator. The block uses the live frame's own pixels (same resolution and scan step, set by Resolution), so "In place" just updates that part of the live image faster; nothing is zoomed. "Fill view" shows the block enlarged on screen (same scan, bigger display). Drag the yellow box to move it and its corners to size it; Shift+click the image centres it there; Esc or the button leaves. The window has its own dwell; the readout gives its pixel count and time per frame. The EO board and control box are unchanged (external scan): only the OBI raster region changes. Not yet checked on the real OBI: distortion at the start of each line at short dwells (if it shows, the window needs a few lead-in pixels per line).
  - Dwell lists (live, focus window and photo): every power-of-two number of OBI dwell units, 0.125 µs to 4.096 ms, plus the longest OBI takes (65535 units, 8.19 ms). They follow the dwell unit set in Developer → OBI.
  - Photo: size and dwell (with the time per frame), Capture; saves a 16-bit TIFF with all parameters in the TIFF description, readable by ImageJ / Fiji.
- **Detector column to the right of the image** (below it in a narrow window):
  - histogram of the raw OBI values over the full 16-bit range, with two draggable lines: left = black, right = white (drag between them to move both). They set the live display and are applied to saved TIFFs (the levels are recorded in the TIFF description);
  - PMT voltage (LEO-32's "brightness": PM HV channel 1 on the EHT set), slider and number box;
  - SE collector voltage, slider and number box;
  - probe current in pA (logarithmic slider). Optibeam is always on, so the condensers follow it; the Optibeam mode (Resolution / Depth / Auto) and the aperture fitted (30 / 50 µm) are in the Beam card.
- **Focus** (detector column, below the probe current): the working distance in mm, 2–100 mm. The box sets the objective for that WD, so moving it shows directly how the WD changes. Coarse: slider or number box. Fine: drag the spring-return handle below them; the WD follows the drag slowly (5 µm per pixel at 100× and below, finer at higher magnification; "Fine focus" in the preferences) and holds while you hold still. On release the handle springs back to the centre and the WD stays, so the next drag continues from there and it never runs out of travel.
- **Magnification** (below Focus): logarithmic slider (10× – 500 000×), number box and the same spring-return fine handle (0.4 % per pixel of drag).
  - Data bar: HFW, magnification, kV, WD, dwell, pixels, vacuum, frame rate.
- **Mouse on the image:**
  - wheel: focus (steps the WD; finer at higher magnification, "Focus / notch" in the preferences);
  - **Ctrl**+wheel: magnification;
  - **Alt** / **Shift**+wheel: stigmator X / Y;
  - double-click: move the stage to centre that point.
- **Side panels:**
  - Vacuum: pump, vent, HV / VP with target pressure.
  - Beam: beam on/off; EHT with presets, emission and filament (sliders), each with its target and, on the right, what is being sent to the supply now (the link has no read-back; it lags the target while ramping); Optibeam mode, aperture.
  - Image: stigmator XY pad (drag anywhere: the dot follows the drag, X right / Y up; "Fine" scales the movement down 10×; "Centre" = 2048 / 2048), focus wobble (amount and speed appear while it is on); rotation, tilt correction and beam shift under "Scan geometry".
  - Stage: positions, jog pad with step size, joystick sensitivity, go-to, initialise.

Every interlock lives on the control box. The page only asks for things, and shows the box's reason when a request is refused. Vent and VP changes ask for confirmation.

## Developer section

Open it with **Developer** in the top bar. Warnings and faults from the box also pop up as notifications; every event is in the traffic log there.

| Tab | Content |
|---|---|
| Settings | All runtime settings of the control box. Filter, edit (sent at once, stored in flash a few seconds later), reset to default, save now |
| Link traffic | Live trace of the EHT / stage-vacuum / VP links, events and USB commands, with filter, pause and save. Raw link commands (need `dbg.raw 1`; they bypass interlocks) |
| Console | Any control-box protocol command, with history (↑ / ↓) |
| OBI / imaging | Bridge and applet state, frame rate, data rate, resyncs; per-browser imaging parameters (dwell unit, live bit depth, HFW at 1×, wheel step sizes, centring direction); demo image source; OBI ExternalCtrl |
| Status JSON | The raw status object from the box |

Page preferences are kept in the browser (`localStorage`). Machine settings live in the control box.

## Files

| File | Content |
|---|---|
| `bridge.py` | SEM server: page files, `/api` (control box), `/obi` relay |
| `box_link.py` | bridge's control-box link: finds the box, owns the serial port, shares it between clients (pyserial) |
| `leo_client.py` | Python client for the bridge API |
| `index.html`, `css/app.css` | layout and styling |
| `js/app.js` | page logic: status rendering, controls, imaging, developer tools |
| (all scripts) | plain scripts, not ES modules, so the page also runs from `file://` |
| `js/box.js` | control-box client over the bridge's `/api` WebSocket (command ids, replies, telemetry, bridge / box link state) |
| `js/obi-worker.js` | Web Worker (started from a Blob of `obiWorkerMain`): OBI binary protocol (Synchronize / RasterRegion / RasterPixelRun / Flush), frame parsing with sync-cookie checks, demo source |
| `js/viewer.js` | WebGL2 display (8-bit and 16-bit textures, black / white levels applied in the shader) |
| `js/tiff.js` | 8/16-bit TIFF writer |
| `tools/mock_obi.py` | stand-in OBI TCP server for testing without a Glasgow (`--pace 0` = as fast as possible) |

## Tested (2026-11-14, without the microscope)

- Page → worker → bridge → `mock_obi.py` → frames. 512² 8-bit and 1024² 16-bit, zero resyncs.
- Unpaced throughput: **~75 fps of 1024×1024 16-bit (~150 MB/s)** through the bridge, worker and WebGL display. That is several times what the Glasgow's USB 2.0 link delivers, so neither the browser nor the bridge limits the frame rate.
- Status rendering, using a status line from the real control box.
- 2026-12-18: bridge `/api` with the real control box on COM3 (search by `hello`, `--box-serial`, status, commands, `list`, release / reconnect, page reconnecting to a restarted bridge, foreign Origin refused), `leo_client.py`, and imaging with the real OBI applet.

## Assumptions to check on the real OBI

- **Dwell unit 125 ns per count:** from the OBI source docstring; adjustable in Developer → OBI.
- **Sync markers in 8-bit mode:** assumed to be 4 bytes (`FF FF` + 16-bit cookie), as in 16-bit mode. If 8-bit live view shows resyncs, switch live to 16-bit in Developer → OBI.
- **Field mapping:** the frame is centred in the 14-bit DAC field with square pixels.
- **HFW at 1×:** set to 110 mm (from the original software). Calibrate it against a grid and update "HFW at 1×", because the OBI's external-scan amplitude may differ from the internal one.
- **Double-click centring direction:** depends on how the stage axes map to the image; flip it with the sign settings.
