# LEO 438VP web control page

This is the operator interface for the microscope. It runs in **Chrome or Edge**. The bridge (`bridge.py`) is the SEM server: it owns the control box's USB port and relays OBI, and the page, Python scripts (`leo_client.py`) and, later, the MCP server are all its clients.

| Connection | Path | API |
|---|---|---|
| Control box (Teensy) | WebSocket `/api` → `bridge.py` → USB serial, protocol in `../firmware/PROTOCOL.md` | WebSocket |
| Imaging (OBI / Glasgow) | WebSocket `/obi` → `bridge.py` → OBI applet TCP socket (default `localhost:2224`) | WebSocket + Web Worker |
| Display | 8- or 16-bit frames drawn as WebGL2 textures | WebGL2 |

## Running it

**Usual way: the desktop shortcut "LEO 438VP"** (made by `powershell -ExecutionPolicy Bypass -File webui\tools\make_shortcut.ps1`). It starts the bridge without a console, starts the OBI applet server if it is not already running, and opens the page. If the bridge is already running it only brings its window forward and opens the page, so it is always safe to double-click.

**OBI crashes.** With `--start-obi` (the shortcut) the bridge watches OBI. If OBI crashes or wedges (sends no data), the bridge writes a record, restarts it with the bitstream reloaded (about 5 s), and a running job scans the failed frame again, so long acquisitions keep going. Live viewing is covered too: if the page scans live with OBI connected but gets no frame for three frame times plus 5 s (at least 8 s), it tells the bridge (`POST /api/obi/stalled`), which records a wedge and restarts OBI; the page reconnects by itself. At most once a minute. Every OBI start reloads the bitstream, since a wedged gateware otherwise survives a restart (Glasgow skips the download when the bitstream ID matches). Each event is in `webui/logs/obi_crashes.csv`, with its record in `webui/logs/crashes/`. Add each to [notes/OBI_USB_ERRORS.md](../notes/OBI_USB_ERRORS.md), which lists all the log files.

**The status window.** The bridge always opens a small window, however it was started (shortcut, console, a script, Claude), so a running bridge is always on the desktop / taskbar as "LEO 438VP bridge - :8438". It shows:

| Row | Shows |
|---|---|
| Page | the address; click to open it |
| Control box | connected (port, USB serial), searching, not found, released |
| OBI applet | listening or not on its port (checked without connecting, which would drop OBI's client), and whether a page or a job holds it |
| OBI folder | the OBI `software` folder (with `.venv`, `obi` and `microscope.toml`) that Start OBI and the watchdog use, where the setting came from, and any problem with it. **Change...** picks another folder (the repository folder works too: its `software` folder is found) |
| Clients | pages and scripts connected to `/api` |
| Job | the running or last job, frames and time left |

Buttons: **Open page**, **Release box / Connect box**, **Start OBI / Stop OBI** (the applet server, run by `webui/obi_launch.py` with the OBI folder's `.venv`, as `pdm server` does but with the Glasgow dropped-client fix, timestamped rotating `webui/logs/obi.log` and crash capture; `--obi-stock` runs it without the fix, `--obi-trace` keeps the large TRACE output; one started from a window survives a bridge restart and the new bridge takes it over; one started elsewhere is shown as such and left alone), **Restart** (after a code update: the bridge stops and starts again with the same options) and **Stop**. Closing the window stops the bridge (it asks first and warns when a job is running) and the OBI server it started. The window's log has what the console shows.

**The OBI folder** comes from, in this order:
1. `--obi-dir` on the command line;
2. the folder chosen with Change..., saved for this computer in `webui/bridge_settings.json` (git-ignored);
3. the default `C:\OBI823\Open-Beam-Interface\software`.

A new folder is used from the next Start OBI. If OBI is running, the window offers to restart it from the new folder, unless a job is running.

Only one bridge runs per port: a second start brings the running one's window forward and exits.

**Simulation, no hardware:** `python webui/bridge.py --sim` runs a simulated control box and SEM (`sim_box.py`, `tools/sem_sim.py`) on http://localhost:8448, with the simulated OBI on port 2234, so it can run beside the real bridge. The page, jobs, the MCP tools and autofocus / auto-stig all work against it. The simulated specimen has detail at every magnification, and the image blurs with defocus and astigmatism. A hidden true focus and stigmator centre (`--sim-seed`) are printed in the log, so the results can be checked. Nothing is sent to the COM ports or the Glasgow.

**From a console:**
```
python webui/bridge.py [--open] [--start-obi]
```
It needs pyserial for the control box (`pip install pyserial`); without it only imaging works. Options: `--port 8438`, `--obi-host`, `--obi-port 2224`, `--box-serial <USB serial number>` or `--box-port COM3` (skip the search), `--no-box` (imaging only), `--open` (open the page), `--start-obi` (start the OBI applet server if nothing listens on its port), `--obi-dir` (OBI software folder, default `C:\OBI823\Open-Beam-Interface\software`), `--no-window` (console only). OBI uses its own `microscope.toml` in that folder (local, not in OBI's git; for the LEO it is the FEI example with `yflip = true`).

Open **http://localhost:8438** in Chrome or Edge. The page must come from the bridge; opened from disk (`index.html`) it goes to http://localhost:8438 by itself when the bridge runs, else it says the bridge is not running.

**How the bridge finds the control box.** At start-up, and whenever it is unplugged or restarts, the bridge opens each Teensy (PJRC) serial port and listens for the box's `hello` line, which it sends as soon as a port is opened. It sends nothing while it looks, so another Teensy on the PC (the serial logger) never gets a byte. A port that stays silent three times is left alone until it is unplugged or the bridge restarts. The console prints the box's USB serial number; pass it as `--box-serial` to skip the search. The **Control box** button in the page shows the link: green connected, amber searching, red down or released. Clicking it releases the USB port (for every page and script) so that another program can open it, or connects again. Release it, or send `bootloader` first, before a firmware upload from the Arduino IDE.

**Several clients at once.** Any number of pages and scripts can be connected. They all see the same status and events; their commands go to the box one at a time, each reply only to its sender. The OBI applet serves one client at a time (a new connection drops the old one), so only one open page gets the imaging link: another page shows "OBI is in use by another open page" and connects once that page is closed.

**Security.** The bridge listens on the loopback addresses only (127.0.0.1 and ::1), and refuses any request whose Host or Origin is not the bridge itself, so a web page from another site cannot drive the microscope through it. Every command still goes through the box's interlocks.

## Bridge API (scripts, MCP)

| Endpoint | Use |
|---|---|
| WebSocket `/api` | send `{"id":12,"cmd":"mag 2000"}`, get the reply with `"r":12`; receive every status (`st`), event (`ev`), trace (`tr`) line; `{"op":"box","on":false}` releases the port, `true` connects again; `{"t":"bridge","box":...}` reports the box link |
| `GET /api/status` | the latest status object (404 while the box is not connected) |
| `GET /api/box` | bridge state: `box` = `connected` / `searching` / `down` / `off`, `port`, `sn` |
| `POST /api/cmd` | body: one command line, or `{"cmd":"..."}`; returns the reply (`ok`, `err`, data) |
| `POST /api/job/check` | body: a job (below). Dry run: captures, time and disk estimate, commands used; or `{"ok":false,"err":...}` |
| `POST /api/job/start` | check, then run the job in the bridge (one at a time) |
| `GET /api/job` | the current or last job: `state` (`running` / `paused` / `done` / `aborted` / `failed` / `none`), `captures` / `total`, `elapsed_s`, `left_s`, `step`, `out`, `error`, recent `log`. Also sent to every `/api` WebSocket as `{"t":"job",...}` about once a second |
| `POST /api/job/pause` / `resume` / `abort` | pause after the current step; abort stops a capture within about a second (frames saved so far stay) |
| `GET /api/job/preview.png` | the last captured frame, downscaled to ≤ 512 px with a 0.5–99.5 % stretch |
| `POST /api/focus/start` | autofocus or auto-stig (below): `{"kind": "focus" \| "stig", "mode": "fine" \| "full", "region": [x0, y0, x1, y1], ...}`; replies at once |
| `GET /api/focus` | the current or last run: `state` (`running` / `done` / `failed` / `aborted`), `phase`, `result`, the focus `curve` and `sweeps`, `stig_path`, `scan` (window pixels, dwell, ms per frame), `fps`, `log`. Also sent to every `/api` WebSocket as `{"t":"af",...}`, at up to 15 per second with the latest window frame (`png_b64`) |
| `POST /api/focus/abort` | stop it; WD and stigmators go back to where they were |

`leo_client.py` wraps the HTTP part for Python (standard library only):
```python
from leo_client import Leo
leo = Leo()
leo.cmd("mag 2000")                                     # raises LeoError with the interlock on a refusal
leo.wait(lambda s: s["eht"]["beam"] == "on", timeout=60)
```
Or from a shell: `python webui/leo_client.py status`, `python webui/leo_client.py "get btn.3"`, `python webui/leo_client.py run myjob.json`, `... job`, `... abort`.

### Jobs

A job is a JSON list of steps that the bridge runs on its own: it keeps going with the page closed, and the STOP button and every firmware interlock still apply. Example, an X fly-through:
```json
{"name": "x_flythrough",
 "vars": {"x0": 50.0, "step_mm": 0.010},
 "steps": [
   {"wait_for": "beam_on", "timeout": 10},
   {"repeat": 100, "var": "i", "steps": [
     {"cmd": "stage goto {x0 + i*step_mm:.4f} - - - -"},
     {"wait_for": "stage_idle", "timeout": 60},
     {"wait": 2},
     {"capture": {"size": "2048x2048", "dwell_us": 32}}
   ]}
 ]}
```

| Step | Does |
|---|---|
| `{"cmd": "..."}` | a control-box command (`firmware/PROTOCOL.md`). `{expr}` / `{expr:fmt}` insert values. A refusal stops the job, unless `"optional": true`. Not allowed: `raw`, `eo w`, `reboot`, `bootloader`, `default`, `save`, `tel`, `trace`, `list`, `time`, and `set` other than `op.*` |
| `{"wait": s}` | pause |
| `{"wait_for": "stage_idle" \| "beam_on" \| "idle" \| "vacuum_ready", "timeout": s}` | wait for the status (default timeout 120 s; failing it stops the job) |
| `{"let": {"x": "x0 + 0.1"}}` | set variables |
| `{"capture": {"size": "2048x1536", "dwell_us": 32, "bits": 16, "name": "frame_{n:04d}"}}` | full-field OBI frame, saved as a TIFF with the microscope state in its ImageDescription; `n` counts captures |
| `{"repeat": N, "var": "i", "steps": [...]}` | loop (nested up to 8 deep) |
| `{"log": "text {i}"}` | a line in the job log |
| `{"autofocus": {"mode": "fine", "on_fail": "continue"}}` | autofocus (below); sets the variables `af_wd` (mm) and `af_ok` (1 / 0). `mode` `fine` (default) is the touch-up and widens to a full search if needed; `full` searches wide first. Other options: `region`, `settle_ms`, `budget_ms`. If it fails, WD is restored and the job goes on (logged); `"on_fail": "stop"` ends the job instead |
| `{"autostig": {...}}` | auto-stigmation, same options plus `method` (`auto` / `fft` / `hill-climb`); also sets `stig_x`, `stig_y` |

Any step can carry `"when": "expr"`: it runs only if the expression is not 0. Example: autofocus every 10th frame of a series with `{"autofocus": {}, "when": "i % 10 == 0"}`.

Expressions: numbers, variables, `+ - * / // % **`, comparisons `== != < <= > >=` (1 or 0), `sin cos tan sqrt abs min max round floor ceil radians degrees pi`. Top-level options: `out` (folder; default `~/Pictures/LEO_jobs/<date>_<name>`), `scan_ext` (default true: `scan ext` first), `dwell_unit_ns` (125), `hfw1_mm` (110, for the pixel size in the metadata).

The output folder gets the frames, `job.json` (the job as run), `job.log` (every job message, timestamped) and `frames.csv` (one row per frame: time, stage position, magnification, WD, kV, focus, stigmators, probe current, and `obi_retries`). If a frame fails because OBI crashed or wedged, the job waits for the bridge to restart OBI and scans that frame again, up to `"obi_retries"` times (default 3). An animation from it: `ffmpeg -framerate 24 -i frame_%04d.tif -pix_fmt yuv420p -vf "scale=out_range=pc" fly.mp4` (for 16-bit frames with a narrow range, set the levels first, e.g. in ImageJ, *Image → Adjust → Brightness/Contrast*, then *Save As → Image Sequence*).

While a job runs it holds OBI (the applet serves one client): the page's live view pauses with "OBI taken by a running job" and resumes when the job ends. Developer → **Jobs** has an editor (kept in the browser), Check, Run, Pause / Resume, Abort, progress, the last frame and the log; the top bar's activity line shows the progress too.

For good series: approach the stage from the same side each time (backlash), wait for the stage to settle after a move (`wait` after `wait_for stage_idle`), and keep the brightness / contrast fixed during the series.

### Autofocus and auto-stig

These run in the bridge (`focus_engine.py`, measures in `focus_metrics.py`): the page's buttons, job steps and the MCP tools all use the same engine. Like a job, it takes OBI from the page. It scans a small window fast and changes WD and the stigmators through the box, then gives OBI back, and the live view resumes. While it runs, the page shows the window's frames in place (green outline) and a panel with the focus curve, the progress and the result.

**The window** is the focus window if it is on; otherwise a square in the centre, a quarter of the field's short side. Its pixel count and dwell are chosen so a frame takes at most "Autofocus frame" (50 ms by default, so over 15 frames/s), with the longest dwell that fits: up to 256 pixels on the long side, and at least 0.25 µs dwell. After every lens change, frames that began within "Autofocus settle" (100 ms by default) are not scored; they still go to the display. Both settings are in Developer → preferences.

**Autofocus**, the method most SEMs use:
- a through-focus sweep of a sharpness score;
- a parabola fit of log(score) around the peak (a Gaussian focus curve);
- finer sweeps around that peak.

The score is the RMS contrast in a spatial-frequency band, as a fraction of the mean brightness, so a PMT gain change cancels. The white-noise floor is first measured in the spectrum's corners and subtracted. Without that, a blurred-out image is mostly noise and scores high again. Each sweep uses the band that matches its step: coarse sweeps look at large features, which change over a wider range of defocus, and fine sweeps at fine detail. A peak counts only when it stands well above the curve's noise and spans at least three points.

The step sizes come from the depth of field, estimated from the window's pixel size and a 3 mrad beam convergence angle: DOF ≈ pixel / angle.
- **Touch-up** (`fine`): a sweep of ±5 DOF around the present WD, about 2 s. Use it for small specimen-height changes, for example between frames of a series. If the peak is not inside the sweep, it becomes a full search.
- **Full search** (`full`): ±30 DOF, widened up to ±100 DOF, and moved along when the peak is at an edge. Then the fine passes.

The last approach to the best WD is from below, the same direction as the sweeps, because of objective hysteresis. A touch-up that ends no sharper than it started keeps the starting WD.

**Auto-stig**, the through-focus method (Erasmus & Smith; Ong et al.):
1. Autofocus, as a touch-up that widens to a full search if needed. Its curve width sets the distance δ for the next step.
2. Take frames at WD − δ and WD + δ. With astigmatism the probe is a line one way below focus and the perpendicular way above it, so the two images are smeared in perpendicular directions. The 2θ moments of log(P_over / P_under), from the two power spectra, give an astigmatism vector (size and direction). The specimen's own directional texture is the same in both frames and cancels.
3. Calibrate: measure the vector at stig X + d and stig Y + d (d = 150 counts, doubled if the response is lost in noise). This gives the 2×2 matrix from the two stigmators to the vector: their axes and gains at this magnification. The stigmator axes do not need to be known beforehand.
4. Step both stigmators against the vector, and measure again (with more frame pairs as it gets small), until it is down to the noise.
5. Autofocus again, since correcting the astigmatism moves the best focus.

If the window has too little fine detail, or the calibration or the steps do not converge, it hill-climbs instead: 5-point parabola fits on stig X, then Y, with the step halved over 3 rounds. That is slower (about 25 s, against about 10–20 s).

Use it once per imaging condition (kV, aperture, probe current, a large WD change). After that, autofocus alone handles specimen-height changes.

Any failure or Stop puts WD and the stigmators back as they were. A running focus wobble is switched off during the run and back on afterwards. The beam state is not checked: without a beam (or with only noise) the run simply fails, with no focus peak found. The focus wobble stays as it is, for manual stigmation and aperture alignment: it runs free on the box, not in step with OBI's frames, so the engine steps the focus itself instead.

On the simulator, `tools/af_bench.py` runs trials with random hidden focus and stigmators. Results: autofocus within 0.1–0.3 DOF from 2–90 DOF away; auto-stig to within about 30 counts of the true centre from up to 400 counts off, in 10–25 s.

**To check on the real SEM:**
- the settle time the objective really needs (eddy currents, the EO link);
- the convergence angle, which sets the DOF used for the step sizes;
- the real frame rate with OBI's per-frame turnaround;
- the stigmator step sizes against `Data.vac`'s limits;
- whether the score's band suits real specimens and noise.

## MCP server (Claude controls the SEM)

`mcp_server.py` lets Claude (or another MCP client) run the microscope in plain language: "take a 2048 px image at 32 µs", "focus on the particle in the upper left", "make a 100-frame fly-through along X in 10 µm steps". It is a client of the bridge (which must be running) and talks to it over HTTP with `leo_client.py`, so every command goes through the bridge and the box's interlocks, alongside the open page.

Setup: `pip install mcp` (version 2), then register it:
- **Claude Code** (also the Code tab of the desktop app): sessions opened in this repository pick it up from `.mcp.json` (Claude Code asks once before starting it). For every folder: `claude mcp add --scope user leo-sem -- python "<repo>\webui\mcp_server.py"` (done on DESKTOP-5L6IUON; the desktop app's own copy of the CLI is under `%APPDATA%\Claude\claude-code\<version>\...\claude.exe`).
- **Claude desktop app, chat**: in `%APPDATA%\Claude\claude_desktop_config.json` add `"mcpServers": {"leo-sem": {"command": "C:\\Python310\\python.exe", "args": ["<repo>\\webui\\mcp_server.py"]}}`, then restart the app (done on DESKTOP-5L6IUON).

| Tool | Does |
|---|---|
| `get_status` | vacuum, VP, beam / EHT, optics (mag, field width, WD, stig, probe current), stage, sequence, board init |
| `get_image` | one image (size, dwell, 8 / 16 bit, optional `region` [x0, y0, x1, y1] of the field scanned at full size); returns a ≤ 768 px preview plus metadata and statistics (percentiles, clipping, **sharpness**); `save` writes a TIFF to `~/Pictures/LEO_snapshots` |
| `set_optics` | mag, WD (= focus), stigmators, probe current, rotation, beam shift, PMT, collector, kV, emission |
| `move_stage` | relative or absolute, waits for the stage to stop |
| `autofocus` | WD sweep with a sharpness measure, sets the best WD, returns the curve (and whether the best was at the edge) |
| `send_command` | any other protocol command (`obeam depth`, `wobble 20`, `get op.mag`, ...) |
| `stop` | the red STOP (`safe`) and abort of a running job; always allowed |
| `check_job`, `run_job`, `job_status`, `pause_job`, `abort_job` | jobs (above); `job_status` can include the last frame |

Resources: `leo://protocol` (firmware/PROTOCOL.md) and `leo://jobs` (the job format).

Safety tiers:
- **Always allowed:** status, images, optics, stage moves, jobs without the commands below, and STOP.
- **`confirm=true` needed:** pump, vent, `beam on`, `eht ...`, `vp ...`, `init`, `stage home`, filament current (`fil`, `set op.fil_ma`), condenser DACs. This also covers a job that sends any of them. The tool refuses at first and tells Claude to ask you. The server's instructions tell Claude never to set it on its own initiative.
- **Never:** raw link commands, EO register writes, reboot / bootloader, settings administration, `set` other than `op.*`.

The MCP client normally asks you before each tool call as well.

`POST /api/image` (bridge) is the single-image call behind `get_image`, `Leo().image(...)` in Python. It takes OBI from a page like a job does (a few ms; live view resumes) and is refused while a job runs.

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
| Jobs | Job editor, Check / Run / Pause / Abort, progress, last frame and log (see Jobs above) |
| OBI / imaging | Bridge and applet state, frame rate, data rate, resyncs; per-browser imaging parameters (dwell unit, live bit depth, HFW at 1×, wheel step sizes, centring direction); demo image source; OBI ExternalCtrl |
| Status JSON | The raw status object from the box |

Page preferences are kept in the browser (`localStorage`). Machine settings live in the control box.

## Files

| File | Content |
|---|---|
| `bridge.py` | SEM server: page files, `/api` (control box), `/obi` relay, jobs; single instance |
| `bridge_window.py` | the bridge's status window (tkinter) and the OBI applet server it can start |
| `tools/make_shortcut.ps1` | makes the desktop shortcut "LEO 438VP" |
| `tools/obi_stress.py` | stress test of the OBI applet / Glasgow link, for [notes/OBI_USB_ERRORS.md](../notes/OBI_USB_ERRORS.md) |
| `obi_launch.py` | starts the OBI applet: Glasgow dropped-client fix (event 2 of the notes), timestamped rotating log, crash capture, `--reload` |
| `obi_service.py` | the bridge's OBI service: start / stop, log tail, watchdog, crash records, recovery for jobs |
| `tools/make_icon.py`, `icons/` | draws the LEO 438VP icon (a stylized SEM column) used by the shortcut, the bridge window and the page |
| `box_link.py` | bridge's control-box link: finds the box, owns the serial port, shares it between clients (pyserial) |
| `leo_client.py` | Python client for the bridge API |
| `mcp_server.py` | MCP server: tools for status, images, optics, stage, autofocus, commands with safety tiers, jobs |
| `job_runner.py` | jobs: format and checking, the run engine, bridge-side OBI capture, TIFF / preview writing |
| `focus_engine.py` | autofocus and auto-stig: window and dwell choice, sweeps, peak fits, stigmator calibration and correction, restore on failure |
| `focus_metrics.py` | sharpness score (noise-corrected band contrast), astigmatism vector from a through-focus pair, peak fit (numpy) |
| `sim_box.py` | `bridge.py --sim`: simulated control box, and the simulated OBI server |
| `tools/sem_sim.py` | simulated SEM optics: specimen, defocus and astigmatism blur, stigmator axes, noise, lens settling (`python tools/sem_sim.py` self-tests the measures) |
| `tools/af_bench.py` | bench test of autofocus / auto-stig on the simulator, no bridge needed |
| `index.html`, `css/app.css` | layout and styling |
| `js/app.js` | page logic: status rendering, controls, imaging, developer tools |
| (all scripts) | plain scripts, not ES modules, so the page also runs from `file://` |
| `js/box.js` | control-box client over the bridge's `/api` WebSocket (command ids, replies, telemetry, bridge / box link state) |
| `js/obi-worker.js` | Web Worker (started from a Blob of `obiWorkerMain`): OBI binary protocol (Synchronize / RasterRegion / RasterPixelRun / Flush), frame parsing with sync-cookie checks, demo source |
| `js/viewer.js` | WebGL2 display (8-bit and 16-bit textures, black / white levels applied in the shader) |
| `js/tiff.js` | 8/16-bit TIFF writer |
| `tools/mock_obi.py` | stand-in OBI TCP server for testing without a Glasgow (`--pace 0` = as fast as possible; `--sim` renders the simulated SEM following a bridge's status; `--stall-after N` stops sending after N frames, like a wedged gateware) |

## Tested (2026-11-14, without the microscope)

- Page → worker → bridge → `mock_obi.py` → frames. 512² 8-bit and 1024² 16-bit, zero resyncs.
- Unpaced throughput: **~75 fps of 1024×1024 16-bit (~150 MB/s)** through the bridge, worker and WebGL display. That is several times what the Glasgow's USB 2.0 link delivers, so neither the browser nor the bridge limits the frame rate.
- Status rendering, using a status line from the real control box.
- 2026-12-18: bridge `/api` with the real control box on COM3 (search by `hello`, `--box-serial`, status, commands, `list`, release / reconnect, page reconnecting to a restarted bridge, foreign Origin refused), `leo_client.py`, and imaging with the real OBI applet.
- 2026-12-18: jobs with the real box and real OBI applet (no SEM, so the image is noise): 16- and 8-bit captures (TIFFs read back with Pillow, metadata, `frames.csv`, preview), capture time ≈ scan time, abort of a 34 s frame stopping at once with the next job clean, refused commands stopping the job (`optional` continuing), OBI taken from a live page and given back.
- 2026-12-18: MCP server through an MCP client (stdio) with the real box and OBI applet: every tool, refusals with their reasons (raw, `set dbg.*`, `pump` / `beam on` / a job with `vent` without confirm), region images, autofocus sweep, job start and status with its preview while the page's live view gave OBI up and took it back. Found and fixed on the way: `localhost` costing 2 s per request on Windows (the bridge now listens on ::1 too), a restart from the console-less bridge leaving a window without a server. One `LIBUSB_ERROR_IO` from the Glasgow ended the OBI applet once (not reproduced in the next ~30 images): recorded, with leads and a test plan, in [notes/OBI_USB_ERRORS.md](../notes/OBI_USB_ERRORS.md), where every such error is to be logged.
- 2026-12-18: autofocus and auto-stig on the simulator (`bridge.py --sim`), from the page (with and without the focus window), the API, a job (an `autostig` step, then an `autofocus` step every second frame with `when`) and the MCP client. Autofocus at 15 frames/s, 2 s for a touch-up, 8–10 s for a full search, ending within 1 µm of the hidden true focus (DOF 7 µm). Auto-stig reaching the true centre within about 30 counts. The live view resumed afterwards.
- 2026-12-18: status window: started from a console, from a background shell and from the shortcut (pythonw); second start brings it forward; Start OBI, Restart with the new bridge taking over the OBI server it started (stand-in OBI on a spare port); OBI shown as listening without connecting to it.

## Assumptions to check on the real OBI

- **Dwell unit 125 ns per count:** from the OBI source docstring; adjustable in Developer → OBI.
- **Sync markers in 8-bit mode:** 4 bytes (`FF FF` + 16-bit cookie), as in 16-bit mode: confirmed with the real applet by the job runner's 8-bit captures (2026-12-18).
- **Abort:** OBI runs its commands in order and Abort only ends the raster region that is executing, so it cannot overtake Run commands already queued. The job runner therefore sends each frame in ~0.25 s slices, ~1 s ahead. (The page's live view sends whole small frames, which finish quickly anyway.)
- **Field mapping:** the frame is centred in the 14-bit DAC field with square pixels.
- **HFW at 1×:** set to 110 mm (from the original software). Calibrate it against a grid and update "HFW at 1×", because the OBI's external-scan amplitude may differ from the internal one.
- **Double-click centring direction:** depends on how the stage axes map to the image; flip it with the sign settings.
