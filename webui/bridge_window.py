"""Status window for the bridge: shows that it is running and what it is connected to.

bridge.py opens it however it was started (console, desktop shortcut, a script, Claude), unless
--no-window. Tk runs in the main thread; the bridge's asyncio loop runs in a second thread and
the window reads its state every half second. Closing the window stops the bridge.
"""
import collections
import datetime
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser

import tkinter as tk
from tkinter import messagebox, ttk

BG, PANEL, FG, MUTED = "#12161c", "#1a2029", "#dde3ea", "#8a96a5"
OK, WARN, BAD, OFF = "#3fb950", "#d29922", "#f85149", "#59636e"
CREATE_NO_WINDOW = 0x08000000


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


class ObiProcess:
    """The OBI applet server (python -m obi.launch, as `pdm server`) started from the window.

    Its output goes to logs/obi.log and its process id to logs/obi.pid, so it keeps running
    when the bridge restarts and the new bridge takes it over (Stop OBI, its log lines)."""

    def __init__(self, obi_dir, log):
        self.dir, self.log = obi_dir, log
        self.logdir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
        self.pidfile = os.path.join(self.logdir, "obi.pid")
        self.logfile = os.path.join(self.logdir, "obi.log")
        self.proc = None
        self.pid = None
        self.alive_t = 0
        self.alive = False
        try:
            pid = int(open(self.pidfile).read().strip())
            if pid_alive(pid):
                self.pid, self.alive, self.alive_t = pid, True, time.time()
                self.log(f"OBI: took over the applet server started earlier (pid {pid})")
                self._tail(from_end=True)
        except (OSError, ValueError):
            pass

    def python(self):
        if not self.dir:
            return None
        p = os.path.join(self.dir, ".venv", "Scripts", "python.exe")
        return p if os.path.exists(p) else None

    def running(self):
        if self.proc is not None:
            return self.proc.poll() is None
        if self.pid is None:
            return False
        if time.time() - self.alive_t > 2:
            self.alive_t, self.alive = time.time(), pid_alive(self.pid)
            if not self.alive:
                self.pid = None
        return self.alive

    def start(self):
        py = self.python()
        if py is None:
            self.log(f"OBI: no .venv\\Scripts\\python.exe in {self.dir or '(no --obi-dir)'}")
            return
        os.makedirs(self.logdir, exist_ok=True)
        self.log(f"OBI: starting the applet server in {self.dir} (output in logs/obi.log)")
        out = open(self.logfile, "wb")
        self.proc = subprocess.Popen([py, "-u", "-m", "obi.launch"], cwd=self.dir, stdout=out,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
        out.close()
        self.pid = self.proc.pid
        with open(self.pidfile, "w") as f:
            f.write(str(self.pid))
        self._tail(from_end=False)

    def _tail(self, from_end):
        def run(pid):
            pos = None
            while self.pid == pid:
                try:
                    with open(self.logfile, "rb") as f:
                        if pos is None:
                            f.seek(0, 2 if from_end else 0)
                        else:
                            f.seek(pos)
                        data = f.read()
                        pos = f.tell()
                except OSError:
                    data = b""
                for line in data.decode("utf-8", "replace").splitlines():
                    line = line.rstrip()
                    if line and "recv waits" not in line and not line.startswith("T:"):
                        self.log(f"OBI: {line}")
                time.sleep(0.5)
        threading.Thread(target=run, args=(self.pid,), daemon=True).start()

    def stop(self):
        if self.running():
            self.log(f"OBI: stopping the applet server (pid {self.pid})")
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.pid)], capture_output=True,
                               creationflags=CREATE_NO_WINDOW)
            else:
                os.kill(self.pid, 15)
        self.proc, self.pid = None, None
        try:
            os.remove(self.pidfile)
        except OSError:
            pass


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


class StatusWindow:
    def __init__(self, args, loop, call, on_exit, on_restart):
        """call(fn) runs fn() in the bridge loop thread; on_exit() / on_restart() end the bridge."""
        self.args, self.loop, self.call = args, loop, call
        self.on_exit, self.on_restart = on_exit, on_restart
        self.lines = collections.deque(maxlen=400)
        self.new_lines = collections.deque()
        self.obi = ObiProcess(args.obi_dir, getattr(args, "log", None) or self.add_log)   # also into bridge.log
        self.t0 = time.time()
        self.obi_listen = False
        self.obi_checked = 0
        self.show_req = False

        r = self.root = tk.Tk()
        r.title(f"LEO 438VP bridge - :{args.port}")
        r.configure(bg=BG)
        r.geometry("560x470")
        r.minsize(460, 360)
        r.protocol("WM_DELETE_WINDOW", self.close)
        ico = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons", "leo438vp.ico")
        if os.path.exists(ico):
            try:
                r.iconbitmap(default=ico)
            except tk.TclError:
                pass
        st = ttk.Style(r)
        st.theme_use("clam")
        st.configure("TButton", background=PANEL, foreground=FG, bordercolor="#2b3440", padding=(10, 4))
        st.map("TButton", background=[("active", "#263040"), ("disabled", BG)], foreground=[("disabled", OFF)])

        head = tk.Frame(r, bg=BG)
        head.pack(fill="x", padx=14, pady=(12, 6))
        self.dot = tk.Canvas(head, width=16, height=16, bg=BG, highlightthickness=0)
        self.dot.create_oval(2, 2, 14, 14, fill=OK, outline="", tags="d")
        self.dot.pack(side="left")
        self.head = tk.Label(head, text="  Bridge running", bg=BG, fg=FG, font=("Segoe UI", 13, "bold"))
        self.head.pack(side="left")
        self.since = tk.Label(head, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9))
        self.since.pack(side="right")

        grid = tk.Frame(r, bg=PANEL)
        grid.pack(fill="x", padx=14)
        self.rows = {}
        for i, (key, label) in enumerate([("page", "Page"), ("box", "Control box"), ("obi", "OBI applet"),
                                          ("clients", "Clients"), ("job", "Job")]):
            c = tk.Canvas(grid, width=12, height=12, bg=PANEL, highlightthickness=0)
            c.create_oval(2, 2, 11, 11, fill=OFF, outline="", tags="d")
            c.grid(row=i, column=0, padx=(10, 4), pady=4)
            tk.Label(grid, text=label, bg=PANEL, fg=MUTED, font=("Segoe UI", 9), width=11, anchor="w").grid(
                row=i, column=1, sticky="w")
            v = tk.Label(grid, text="-", bg=PANEL, fg=FG, font=("Segoe UI", 9), anchor="w", justify="left")
            v.grid(row=i, column=2, sticky="w", padx=(0, 10))
            self.rows[key] = (c, v)
        grid.columnconfigure(2, weight=1)
        url = f"http://localhost:{args.port}/"
        self.rows["page"][1].configure(text=url, fg="#58a6ff", cursor="hand2")
        self.rows["page"][1].bind("<Button-1>", lambda e: self.open_page())
        self.rows["page"][0].itemconfigure("d", fill=OK)

        bar = tk.Frame(r, bg=BG)
        bar.pack(fill="x", padx=14, pady=8)
        self.b_open = ttk.Button(bar, text="Open page", command=self.open_page)
        self.b_box = ttk.Button(bar, text="Release box", command=self.toggle_box)
        self.b_obi = ttk.Button(bar, text="Start OBI", command=self.toggle_obi)
        self.b_restart = ttk.Button(bar, text="Restart", command=self.restart)
        self.b_stop = ttk.Button(bar, text="Stop", command=self.close)
        for b in (self.b_open, self.b_box, self.b_obi):
            b.pack(side="left", padx=(0, 6))
        self.b_stop.pack(side="right")
        self.b_restart.pack(side="right", padx=(0, 6))

        self.text = tk.Text(r, bg="#0b0e12", fg="#b8c2cd", font=("Consolas", 9), relief="flat", wrap="word",
                            height=10, padx=8, pady=6, insertbackground=FG)
        self.text.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        self.text.configure(state="disabled")
        r.after(200, self.tick)

    # ------------------------------------------------------------ log (any thread)
    def add_log(self, msg):
        line = f"{datetime.datetime.now():%H:%M:%S} {msg}"
        self.lines.append(line)
        self.new_lines.append(line)

    def _flush_log(self):
        if not self.new_lines:
            return
        self.text.configure(state="normal")
        while self.new_lines:
            self.text.insert("end", self.new_lines.popleft() + "\n")
        n = int(self.text.index("end-1c").split(".")[0])
        if n > 500:
            self.text.delete("1.0", f"{n - 400}.0")
        self.text.see("end")
        self.text.configure(state="disabled")

    # ------------------------------------------------------------ state
    def set_row(self, key, colour, text):
        c, v = self.rows[key]
        c.itemconfigure("d", fill=colour)
        v.configure(text=text)

    def tick(self):
        try:
            self.refresh()
        finally:
            self.root.after(500, self.tick)

    def refresh(self):
        a, box = self.args, self.args.box
        self._flush_log()
        up = time.time() - self.t0
        self.since.configure(text=f"pid {os.getpid()} - up {fmt_up(up)}")
        if getattr(a, "crashed", None):
            self.dot.itemconfigure("d", fill=BAD)
            self.head.configure(text="  Bridge STOPPED (error, see log): press Restart", fg=BAD)
        if self.show_req:
            self.show_req = False
            self.bring_forward()

        sn = f", USB {box.sn}" if box.sn else ""
        txt = {"connected": f"connected - {box.port}{sn}", "searching": "searching (plug in / power the box)",
               "down": "not found", "off": "released (Connect box to use it again)"}.get(box.state, box.state)
        if a.no_box:
            txt = "not used (--no-box)"
        elif box.msg and box.state != "connected" and box.msg not in txt:
            txt += f"\n{box.msg}"
        self.set_row("box", {"connected": OK, "searching": WARN, "off": OFF}.get(box.state, BAD), txt)
        self.b_box.configure(text="Release box" if box.state in ("connected", "searching") else "Connect box",
                             state="disabled" if a.no_box else "normal")

        if time.time() - self.obi_checked > 2:
            self.obi_checked = time.time()
            self.obi_listen = port_listening(a.obi_port) if a.obi_host in ("localhost", "127.0.0.1") else None
        owner = a.obi_owner()
        used = "in use by a job" if owner == "job" else "in use by a page" if owner is not None else "idle"
        mine = self.obi.running()
        if self.obi_listen is None:
            self.set_row("obi", OFF, f"{a.obi_host}:{a.obi_port} (remote, not checked) - {used}")
        elif self.obi_listen:
            self.set_row("obi", OK, f"listening on :{a.obi_port} - {used}" + ("" if mine else " (started elsewhere)"))
        else:
            self.set_row("obi", WARN if mine else BAD, "starting..." if mine else f"not running (nothing on :{a.obi_port})")
        can_start = self.obi.python() is not None
        self.b_obi.configure(text="Stop OBI" if mine else "Start OBI",
                             state="normal" if mine or (can_start and not self.obi_listen) else "disabled")

        n = len(box.clients)
        self.set_row("clients", OK if n else OFF, f"{n} page / script connection{'s' if n != 1 else ''}"
                     if n else "none (open the page)")

        j = a.job
        if j is None:
            self.set_row("job", OFF, "none")
        else:
            i = j.info()
            col = {"running": OK, "paused": WARN, "failed": BAD}.get(i["state"], OFF)
            t = f"{i['name']}: {i['state']}"
            if i["total"]:
                t += f" - {i['captures']}/{i['total']} frames"
            if i["left_s"] is not None and i["state"] in ("running", "paused"):
                t += f", {fmt_up(i['left_s'])} left"
            if i["error"]:
                t += f"\n{i['error'][:90]}"
            self.set_row("job", col, t)

    # ------------------------------------------------------------ actions
    def open_page(self):
        webbrowser.open(f"http://localhost:{self.args.port}/")

    def toggle_box(self):
        box = self.args.box
        if box.state in ("connected", "searching"):
            if not messagebox.askokcancel("Release the control box?",
                                          "The bridge closes its USB port, for every page and script, so another "
                                          "program (e.g. a firmware upload) can open it. The microscope keeps running.",
                                          parent=self.root):
                return
            self.call(box.release)
        else:
            self.call(box.connect)

    def toggle_obi(self):
        if self.obi.running():
            self.obi.stop()
        else:
            self.obi.start()
        self.obi_checked = 0

    def _job_running(self):
        j = self.args.job
        return j is not None and j.state in ("running", "paused")

    def _confirm_end(self, what):
        msg = f"{what} the bridge? Open pages lose the control box and imaging until it is back; " \
              "the microscope keeps running."
        if self._job_running():
            msg = f"A job ({self.args.job.name}) is running and will be aborted.\n\n" + msg
        if self.obi.running() and what == "Stop":
            msg += "\n\nThe OBI applet server started from this window stops too."
        return messagebox.askokcancel(f"{what} the bridge?", msg, icon="warning" if self._job_running() else "question",
                                      parent=self.root)

    def close(self):
        if not self._confirm_end("Stop"):
            return
        self.obi.stop()
        self.on_exit()
        self.root.after(100, self.root.destroy)

    def restart(self):
        if not self._confirm_end("Restart"):
            return
        self.on_restart()
        self.root.after(100, self.root.destroy)

    def bring_forward(self):
        r = self.root
        r.deiconify()
        r.lift()
        r.attributes("-topmost", True)
        r.after(300, lambda: r.attributes("-topmost", False))
        r.focus_force()

    def run(self):
        self.root.mainloop()


def fmt_up(s):
    s = int(s)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    return f"{s // 3600} h {s % 3600 // 60:02d} min"


if __name__ == "__main__":
    sys.exit("run bridge.py; it opens this window")
