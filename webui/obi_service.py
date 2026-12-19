"""The OBI applet server as a service of the bridge: start / stop, log, watchdog, crash records.

- start(): runs obi_launch.py (Glasgow fix, timestamped rotating logs/obi.log, crash capture) with
  the OBI venv's Python in the OBI software folder. Its pid goes to logs/obi.pid, so OBI keeps
  running when the bridge restarts and the next bridge takes it over. Its console output (only
  start-up prints and crash tracebacks) goes to logs/obi_console.log.
- The log's non-trace lines are copied into the bridge log (logs/bridge.log), timestamped.
- Watchdog (when auto is on: --start-obi): if OBI exits or its port closes without stop() being
  asked for, a crash record is written and OBI is started again with the bitstream reloaded, at
  most MAX_RESTARTS times in RESTART_WINDOW_S.
- recover(reason, wedged): for a job whose frame failed. A frame that timed out while OBI still
  listens means the gateware is wedged: OBI is restarted with the bitstream reloaded. Then it
  waits until OBI listens again.
- Every crash, wedge and recovery gets a line in logs/obi_crashes.csv and (crashes, wedges) a
  record file in logs/crashes/ with the context (who had OBI, the job and its step), the tails of
  obi.log and obi_console.log, and the trace file obi_launch saved. Copy what matters into
  notes/OBI_USB_ERRORS.md.
"""
import collections
import csv
import datetime
import os
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOGS = os.path.join(HERE, "logs")
CREATE_NO_WINDOW = 0x08000000
MAX_RESTARTS = 6
RESTART_WINDOW_S = 1800
START_TIMEOUT_S = 120


def port_listening(port):
    """True if something listens on 127.0.0.1:port. Binds instead of connecting, because a
    connection to the OBI applet would drop the client it is serving."""
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def pid_alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True,
                       text=True, creationflags=CREATE_NO_WINDOW)
    # Only a Python process counts: a pid left in obi.pid may since belong to another program.
    return f'"{pid}"' in r.stdout and "python" in r.stdout.lower()


SETTINGS = os.path.join(HERE, "bridge_settings.json")     # per computer, git-ignored


def load_settings():
    try:
        import json
        with open(SETTINGS, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(**kw):
    import json
    d = load_settings()
    d.update(kw)
    tmp = SETTINGS + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2)
    os.replace(tmp, SETTINGS)


def check_obi_dir(path):
    """(errors, warnings) for an OBI software folder: errors mean OBI cannot start from it."""
    errors, warnings = [], []
    if not path:
        return ["no folder set"], warnings
    if not os.path.isdir(path):
        return [f"folder not found: {path}"], warnings
    if not os.path.exists(os.path.join(path, ".venv", "Scripts", "python.exe")):
        errors.append("no .venv\\Scripts\\python.exe (run `pdm install` there)")
    if not os.path.exists(os.path.join(path, "obi", "launch.py")):
        errors.append("no obi\\launch.py (not the OBI 'software' folder)")
    if not os.path.exists(os.path.join(path, "microscope.toml")):
        warnings.append("no microscope.toml (OBI needs the microscope profile there)")
    return errors, warnings


def find_obi_dir(path):
    """The OBI software folder at or just below path (so the repository folder works too)."""
    for p in (path, os.path.join(path, "software")):
        if os.path.isdir(p) and not check_obi_dir(p)[0]:
            return p
    return path


def tail_lines(path, n):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 400 * n))
            return f.read().decode("utf-8", "replace").splitlines()[-n:]
    except OSError:
        return []


class ObiService:
    def __init__(self, obi_dir, port, log, auto=False, stock=False, trace=False, context=None):
        self.dir, self.port, self.log = obi_dir, port, log
        self.auto, self.stock, self.trace = auto, stock, trace
        self.context = context or (lambda: {})
        # One pid file per OBI port: a bridge adopts only an OBI on its own port (a test bridge on
        # another port must never take over, and then restart, the main bridge's OBI).
        self.pidfile = os.path.join(LOGS, "obi.pid" if int(port) == 2224 else f"obi_{int(port)}.pid")
        self.logfile = os.path.join(LOGS, "obi.log")
        self.consfile = os.path.join(LOGS, "obi_console.log")
        self.csvfile = os.path.join(LOGS, "obi_crashes.csv")
        self.lock = threading.RLock()
        self.proc = None
        self.pid = None
        self.started_t = None
        self.started_dir = None        # the folder the running OBI was started from
        self.stopping = False          # stop() asked: an exit is expected
        self.restarts = collections.deque()
        self.gave_up = False
        self.state = "idle"            # idle / starting / running / restarting / down / gave up
        self.crashes = 0
        self.last_event = ""
        self._was_listening = False
        self._alive_t = 0
        self._alive = False
        self._tailing = None
        try:
            lines = open(self.pidfile, encoding="utf-8").read().splitlines()
            pid = int(lines[0].strip())
            if pid_alive(pid):
                self.pid, self._alive, self._alive_t, self.started_t = pid, True, time.time(), time.time()
                self.started_dir = lines[1].strip() if len(lines) > 1 else None
                self.state = "running"
                self.log(f"OBI: took over the applet server started earlier (pid {pid})")
                self._tail(from_end=True)
        except (OSError, ValueError):
            pass
        threading.Thread(target=self._watch, daemon=True, name="obi-watchdog").start()

    # ------------------------------------------------------------ basics
    def python(self):
        if not self.dir:
            return None
        p = os.path.join(self.dir, ".venv", "Scripts", "python.exe")
        return p if os.path.exists(p) else None

    def running(self):
        """The applet server started (or taken over) by this bridge is alive."""
        with self.lock:
            if self.proc is not None:
                return self.proc.poll() is None
            if self.pid is None:
                return False
            if time.time() - self._alive_t > 2:
                self._alive_t, self._alive = time.time(), pid_alive(self.pid)
            return self._alive

    def listening(self):
        return port_listening(self.port)

    def status_text(self):
        s = {"restarting": "restarting after a crash", "gave up": "crashed too often: not restarted",
             "starting": "starting..."}.get(self.state, "")
        if self.crashes:
            s += (", " if s else "") + f"{self.crashes} crash{'es' if self.crashes != 1 else ''} / wedge" \
                 f"{'s' if self.crashes != 1 else ''} this session (logs/obi_crashes.csv)"
        return s

    def start(self, reload=True, why=""):
        # Always reload the bitstream: Glasgow skips it when the ID matches, and gateware left
        # wedged by an earlier run (accepts commands, sends no data) survives a plain restart.
        with self.lock:
            py = self.python()
            if py is None:
                self.log(f"OBI: no .venv\\Scripts\\python.exe in {self.dir or '(no --obi-dir)'}")
                return False
            if self.running():
                return True
            os.makedirs(LOGS, exist_ok=True)
            cmd = [py, "-u", os.path.join(HERE, "obi_launch.py"), "--log-dir", LOGS]
            if reload:
                cmd.append("--reload")
            if self.stock:
                cmd.append("--stock")
            if self.trace:
                cmd.append("--trace")
            self.log(f"OBI: starting the applet server{' with the bitstream reloaded' if reload else ''}"
                     f"{f' ({why})' if why else ''}; log in logs/obi.log")
            with open(self.consfile, "ab") as out:
                out.write(f"\n==== {datetime.datetime.now():%Y-%m-%d %H:%M:%S} {' '.join(cmd)}\n".encode())
                out.flush()
                self.proc = subprocess.Popen(cmd, cwd=self.dir, stdout=out, stderr=subprocess.STDOUT,
                                             stdin=subprocess.DEVNULL,
                                             creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
            self.pid = self.proc.pid
            self.started_t = time.time()
            self.started_dir = self.dir
            self.stopping = False
            self.state = "starting"
            with open(self.pidfile, "w", encoding="utf-8") as f:
                f.write(f"{self.pid}\n{self.dir}\n")
            self._tail(from_end=True)
            return True

    def stop(self):
        with self.lock:
            self.stopping = True
            if self.running():
                self.log(f"OBI: stopping the applet server (pid {self.pid})")
                if os.name == "nt":
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.pid)], capture_output=True,
                                   creationflags=CREATE_NO_WINDOW)
                else:
                    os.kill(self.pid, 15)
                if self.proc is not None:
                    try:
                        self.proc.wait(10)
                    except subprocess.TimeoutExpired:
                        pass
            self.proc, self.pid = None, None
            self.state = "idle"
            try:
                os.remove(self.pidfile)
            except OSError:
                pass

    def wait_ready(self, timeout=START_TIMEOUT_S, stop=None):
        t_end = time.time() + timeout
        while time.time() < t_end:
            if stop is not None and stop():
                return False
            if self.proc is not None and self.proc.poll() is not None:
                return False                       # the one we started has died already
            if self.listening() and (self.pid is None or self.running()):
                return True
            time.sleep(0.5)
        return False

    # ------------------------------------------------------------ log tail
    def _tail(self, from_end):
        """Copy obi.log's lines into the bridge log; follows the file across rotation."""
        pid = self.pid

        def run():
            pos = None
            while self.pid == pid and pid is not None:
                try:
                    size = os.path.getsize(self.logfile)
                    if pos is None:
                        pos = size if from_end else 0
                    if size < pos:          # rotated
                        pos = 0
                    if size > pos:
                        with open(self.logfile, "rb") as f:
                            f.seek(pos)
                            data = f.read()
                            pos = f.tell()
                        for line in data.decode("utf-8", "replace").splitlines():
                            line = line.rstrip()
                            if line and "recv waits" not in line:
                                self.log(f"OBI: {line[24:] if line[:2] == '20' else line}")
                except OSError:
                    pass
                time.sleep(0.5)
        threading.Thread(target=run, daemon=True, name="obi-log").start()

    # ------------------------------------------------------------ records
    def record(self, kind, detail, exit_code=None):
        """A crash / wedge / start failure: record file + CSV line. Returns the record path."""
        now = datetime.datetime.now()
        ctx = {}
        try:
            ctx = self.context() or {}
        except Exception as e:  # noqa: BLE001
            ctx = {"context_error": str(e)}
        up = time.time() - self.started_t if self.started_t else None
        obi_tail = tail_lines(self.logfile, 200)
        cons_tail = tail_lines(self.consfile, 80)
        err = next((ln.split("CRASH: ", 1)[1] for ln in reversed(obi_tail) if "CRASH: " in ln), "")
        trace = next((ln.split("saved in ", 1)[1] for ln in reversed(obi_tail)
                      if "last TRACE lines saved in" in ln), "")
        d = os.path.join(LOGS, "crashes")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{now:%Y-%m-%d_%H%M%S}_{kind}.log")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"OBI {kind} record, {now:%Y-%m-%d %H:%M:%S}\n")
            f.write(f"detail: {detail}\n")
            f.write(f"error: {err or '(no CRASH line in obi.log: killed, native crash, or not obi_launch)'}\n")
            f.write(f"pid {self.pid}, exit code {exit_code}, uptime "
                    f"{'?' if up is None else f'{up:.0f} s'}, restarts in the last 30 min {len(self.restarts)}\n")
            f.write(f"python {sys.version.split()[0]} (bridge), OBI dir {self.dir}, "
                    f"launcher {'stock (--stock)' if self.stock else 'obi_launch.py with the Glasgow fix'}\n")
            for k, v in ctx.items():
                f.write(f"{k}: {v}\n")
            f.write(f"trace file: {trace or '(none)'}\n")
            f.write("next: add an event to notes/OBI_USB_ERRORS.md (template at its end)\n")
            f.write("\n---- obi.log, last 200 lines\n" + "\n".join(obi_tail) + "\n")
            f.write("\n---- obi_console.log, last 80 lines\n" + "\n".join(cons_tail) + "\n")
        self.csv_row(now, kind, up, exit_code, err or detail, ctx, path)
        self.crashes += 1
        self.last_event = f"{now:%H:%M:%S} {kind}: {err or detail}"
        self.log(f"OBI {kind.upper()}: {err or detail} - record in logs/crashes/{os.path.basename(path)}")
        return path

    def csv_row(self, now, kind, up, exit_code, text, ctx, path=""):
        os.makedirs(LOGS, exist_ok=True)
        new = not os.path.exists(self.csvfile)
        try:
            with open(self.csvfile, "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["time", "kind", "uptime_s", "exit_code", "error_or_detail", "obi_owner", "job",
                                "job_step", "job_captures", "record"])
                w.writerow([f"{now:%Y-%m-%d %H:%M:%S}", kind, "" if up is None else round(up),
                            "" if exit_code is None else exit_code, text, ctx.get("obi_owner", ""),
                            ctx.get("job", ""), ctx.get("job_step", ""), ctx.get("job_captures", ""),
                            os.path.basename(path)])
        except OSError as e:
            self.log(f"OBI: could not write {self.csvfile}: {e}")

    # ------------------------------------------------------------ restart policy
    def _may_restart(self):
        now = time.time()
        while self.restarts and now - self.restarts[0] > RESTART_WINDOW_S:
            self.restarts.popleft()
        if len(self.restarts) >= MAX_RESTARTS:
            if not self.gave_up:
                self.gave_up = True
                self.state = "gave up"
                self.log(f"OBI: {MAX_RESTARTS} restarts within {RESTART_WINDOW_S // 60} min: not restarting it "
                         "again (press Start OBI when the cause is fixed)")
            return False
        self.restarts.append(now)
        return True

    def restart(self, why):
        """Restart with the bitstream reloaded (after a crash or wedge). Returns True when it listens."""
        with self.lock:
            if not self._may_restart():
                return False
            self.state = "restarting"
            if self.running():
                self.stop()
            self.proc, self.pid = None, None
            t0 = time.time()
            for _ in range(20):                    # let Windows release the port and the USB device
                if not self.listening():
                    break
                time.sleep(0.5)
            if not self.start(reload=True, why=why):
                self.state = "down"
                return False
        ok = self.wait_ready()
        now = datetime.datetime.now()
        if ok:
            self.state = "running"
            self.log(f"OBI: back after {time.time() - t0:.0f} s")
            self.csv_row(now, "recovered", None, None, f"listening again after {time.time() - t0:.0f} s ({why})",
                         {})
        else:
            self.state = "down"
            self.record("start-failed", f"not listening {START_TIMEOUT_S} s after a restart ({why})",
                        None if self.proc is None else self.proc.poll())
        return ok

    def recover(self, reason, wedged, stop=None):
        """Called (in a thread) by a job whose frame failed; True once OBI listens again."""
        if self.listening() and wedged:
            self.record("wedge", f"a frame got no data while OBI was listening: {reason}")
            if self.python() is None or (self.pid is None and not self.auto):
                self.log("OBI: wedged, but it was not started by this bridge: restart it with --reload by hand")
                return False
            return self.restart("wedged: no data")
        # It crashed or is crashing: the watchdog records it and restarts it (if auto); otherwise
        # someone may start it again by hand. Wait for it to listen again, running if it is ours.
        self.log("OBI: waiting for it to come back" + ("" if self.auto else
                 " (no --start-obi: the watchdog does not restart it; start it by hand)"))
        t_end = time.time() + START_TIMEOUT_S + 30
        time.sleep(1.5)                            # let the watchdog see the exit first
        while time.time() < t_end:
            if stop is not None and stop():
                return False
            if self.state == "gave up":
                return False
            if self.state not in ("restarting", "starting") and self.listening() and \
                    (self.pid is None or self.running()):
                return True
            time.sleep(0.5)
        return False

    # ------------------------------------------------------------ watchdog
    def _watch(self):
        while True:
            time.sleep(1.0)
            try:
                self._watch_once()
            except Exception as e:  # noqa: BLE001 - the watchdog must keep running
                self.log(f"OBI watchdog error: {type(e).__name__}: {e}")

    def _watch_once(self):
        with self.lock:
            mine = self.pid is not None
            alive = self.running() if mine else False
            stopping = self.stopping
            code = None if self.proc is None else self.proc.poll()
        listening = self.listening()
        if mine and alive and listening and self.state == "starting":
            self.state = "running"
        if mine and alive and not listening and self.state == "starting" and \
                time.time() - (self.started_t or 0) > START_TIMEOUT_S:
            self.record("start-failed", f"running but not listening {START_TIMEOUT_S} s after start")
            self.state = "down"
        if mine and not alive and not stopping and self.state != "restarting":
            self.record("crash", "the applet server process ended", code)
            with self.lock:
                self.proc, self.pid = None, None
                self.state = "down"
                try:
                    os.remove(self.pidfile)
                except OSError:
                    pass
            if self.auto:
                threading.Thread(target=self.restart, args=("after a crash",), daemon=True).start()
        elif not mine and self._was_listening and not listening and self.auto and not stopping:
            self.record("crash", "the OBI port closed (applet server started elsewhere)")
            threading.Thread(target=self.restart, args=("started elsewhere, then gone",), daemon=True).start()
        self._was_listening = listening
