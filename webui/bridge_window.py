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
from tkinter import filedialog, messagebox, ttk

BG, PANEL, FG, MUTED = "#12161c", "#1a2029", "#dde3ea", "#8a96a5"
OK, WARN, BAD, OFF = "#3fb950", "#d29922", "#f85149", "#59636e"
CREATE_NO_WINDOW = 0x08000000


from obi_service import check_obi_dir, find_obi_dir, port_listening, save_settings  # noqa: E402


class StatusWindow:
    def __init__(self, args, loop, call, on_exit, on_restart):
        """call(fn) runs fn() in the bridge loop thread; on_exit() / on_restart() end the bridge."""
        self.args, self.loop, self.call = args, loop, call
        self.on_exit, self.on_restart = on_exit, on_restart
        self.lines = collections.deque(maxlen=400)
        self.new_lines = collections.deque()
        self.obi = args.obi                  # obi_service.ObiService (None for a remote OBI)
        self.t0 = time.time()
        self.obi_listen = False
        self.obi_checked = 0
        self.show_req = False

        r = self.root = tk.Tk()
        r.title(f"LEO 438VP bridge - :{args.port}" + ("  (SIMULATION)" if getattr(args, "sim", False) else ""))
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
                                          ("obidir", "OBI folder"), ("clients", "Clients"), ("job", "Job")]):
            c = tk.Canvas(grid, width=12, height=12, bg=PANEL, highlightthickness=0)
            c.create_oval(2, 2, 11, 11, fill=OFF, outline="", tags="d")
            c.grid(row=i, column=0, padx=(10, 4), pady=4)
            tk.Label(grid, text=label, bg=PANEL, fg=MUTED, font=("Segoe UI", 9), width=11, anchor="w").grid(
                row=i, column=1, sticky="w")
            v = tk.Label(grid, text="-", bg=PANEL, fg=FG, font=("Segoe UI", 9), anchor="w", justify="left")
            v.grid(row=i, column=2, sticky="w", padx=(0, 10))
            self.rows[key] = (c, v)
            if key == "obidir":
                self.b_dir = ttk.Button(grid, text="Change...", command=self.change_obi_dir, padding=(6, 0))
                self.b_dir.grid(row=i, column=3, sticky="e", padx=(0, 8), pady=2)
                v.configure(wraplength=360)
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
        mine = self.obi is not None and self.obi.running()
        extra = self.obi.status_text() if self.obi is not None else ""
        extra = f"\n{extra}" if extra else ""
        if self.obi_listen is None:
            self.set_row("obi", OFF, f"{a.obi_host}:{a.obi_port} (remote, not checked) - {used}")
        elif self.obi_listen:
            self.set_row("obi", WARN if extra else OK, f"listening on :{a.obi_port} - {used}"
                         + ("" if mine else " (started elsewhere)") + extra)
        else:
            busy = self.obi is not None and self.obi.state in ("starting", "restarting")
            self.set_row("obi", WARN if busy else BAD, (self.obi.state + "..." if busy else
                         f"not running (nothing on :{a.obi_port})") + extra)
        can_start = self.obi is not None and self.obi.python() is not None
        self.b_obi.configure(text="Stop OBI" if mine else "Start OBI",
                             state="normal" if mine or (can_start and not self.obi_listen) else "disabled")

        self.show_obi_dir()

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
        if self.obi is None:
            return
        if self.obi.running():
            self.obi.stop()
        else:
            self.obi.gave_up = False
            self.obi.restarts.clear()
            self.obi.start(why="Start OBI pressed")
        self.obi_checked = 0

    # ------------------------------------------------------------ OBI folder
    def show_obi_dir(self):
        a = self.args
        d = a.obi_dir
        if self.obi is None:
            self.set_row("obidir", OFF, f"{d or '(none)'} - not used (OBI at {a.obi_host}, not on this computer)")
            self.b_dir.configure(state="disabled")
            return
        errors, warnings = check_obi_dir(d)
        src = {"--obi-dir": "from --obi-dir", "saved": "saved", "default": "default",
               "none": "not set"}.get(getattr(a, "obi_dir_source", ""), "")
        if errors:
            self.set_row("obidir", BAD, f"{d or '(none)'}\n{'; '.join(errors)}: press Change...")
        else:
            col = WARN if warnings else OK
            note = f"\n{'; '.join(warnings)}" if warnings else ""
            if self.obi.running() and self.obi.started_dir and \
                    os.path.normcase(self.obi.started_dir) != os.path.normcase(d):
                col, note = WARN, note + f"\nOBI running now is from {self.obi.started_dir} (Stop / Start OBI to switch)"
            self.set_row("obidir", col, f"{d}  ({src}){note}")
        self.b_dir.configure(state="normal")

    def change_obi_dir(self):
        a = self.args
        start = a.obi_dir if a.obi_dir and os.path.isdir(a.obi_dir) else os.path.expanduser("~")
        p = filedialog.askdirectory(parent=self.root, initialdir=start, mustexist=True,
                                    title="OBI software folder (the one with .venv and microscope.toml)")
        if not p:
            return
        p = find_obi_dir(os.path.normpath(p))
        errors, warnings = check_obi_dir(p)
        if errors:
            if not messagebox.askyesno("OBI folder", f"{p}\n\nOBI cannot start from this folder:\n- "
                                       + "\n- ".join(errors) + "\n\nUse it anyway?", icon="warning",
                                       parent=self.root):
                return
        elif warnings:
            messagebox.showwarning("OBI folder", f"{p}\n\n" + "\n".join(warnings), parent=self.root)
        if a.obi_dir and os.path.normcase(p) == os.path.normcase(a.obi_dir):
            return
        old = a.obi_dir
        try:
            save_settings(obi_dir=p)
        except OSError as e:
            messagebox.showerror("OBI folder", f"Could not save the setting: {e}", parent=self.root)
            return
        a.obi_dir, a.obi_dir_source = p, "saved"
        self.obi.dir = p
        self.add_log(f"OBI folder set to {p} (was {old or 'none'}); saved in webui/bridge_settings.json")
        if a.log is not self.add_log:
            a.log(f"OBI folder set to {p} (was {old or 'none'})")
        msg = ""
        if "--obi-dir" in sys.argv:
            msg = ("This bridge was started with --obi-dir, which overrides the saved folder: remove it from "
                   "the shortcut or command line to use the new folder after a restart.\n\n")
        if self.obi.running():
            if self._job_running():
                messagebox.showinfo("OBI folder", msg + "A job is running: OBI keeps running from the old folder. "
                                    "Stop and Start OBI after the job to switch.", parent=self.root)
            elif messagebox.askyesno("OBI folder", msg + "OBI is running from the old folder. Restart it from the "
                                     "new folder now?", parent=self.root):
                self.obi.stop()
                self.obi.start(why="OBI folder changed")
        elif msg:
            messagebox.showinfo("OBI folder", msg, parent=self.root)
        self.obi_checked = 0

    def _job_running(self):
        j = self.args.job
        return j is not None and j.state in ("running", "paused")

    def _confirm_end(self, what):
        msg = f"{what} the bridge? Open pages lose the control box and imaging until it is back; " \
              "the microscope keeps running."
        if self._job_running():
            msg = f"A job ({self.args.job.name}) is running and will be aborted.\n\n" + msg
        if self.obi is not None and self.obi.running() and what == "Stop":
            msg += "\n\nThe OBI applet server started from this window stops too."
        return messagebox.askokcancel(f"{what} the bridge?", msg, icon="warning" if self._job_running() else "question",
                                      parent=self.root)

    def close(self):
        if not self._confirm_end("Stop"):
            return
        if self.obi is not None:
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
