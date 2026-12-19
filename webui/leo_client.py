"""Python client for the LEO 438VP bridge API (standard library only).

The bridge (python webui/bridge.py) owns the control box; this talks to it over HTTP on
localhost, so a script can run alongside open web pages. Commands and status are those of
firmware/PROTOCOL.md; every command goes through the box's own interlocks.

    from leo_client import Leo
    leo = Leo()                       # http://localhost:8438
    print(leo.status()["eht"]["beam"])
    leo.cmd("mag 2000")
    leo.cmd("stage move 0.010 0")     # relative, mm
    leo.wait(lambda s: not s["stg"]["mv"], timeout=30)

Jobs (run by the bridge itself, unattended; format in job_runner.py):

    job = {"name": "series", "steps": [{"repeat": 10, "var": "i", "steps": [
               {"cmd": "stage move 0.010 - - - -"}, {"wait_for": "stage_idle"}, {"wait": 2},
               {"capture": {"size": "2048x2048", "dwell_us": 32}}]}]}
    print(leo.check_job(job))         # captures, time and disk estimate; refusals as LeoError
    leo.run_job(job); leo.job()       # progress; leo.abort_job()

Command line:  python leo_client.py status | python leo_client.py "get btn.3"
               python leo_client.py job | python leo_client.py run myjob.json | python leo_client.py abort
"""
import json
import sys
import time
import urllib.error
import urllib.request


class LeoError(RuntimeError):
    """The box refused a command (the message names the interlock), or the bridge is unreachable."""


class Leo:
    def __init__(self, url="http://127.0.0.1:8438", timeout=25):
        self.url = url.rstrip("/")
        self.timeout = timeout

    def _req(self, path, body=None, timeout=None):
        req = urllib.request.Request(self.url + path, data=body, method="POST" if body is not None else "GET")
        if body is not None:
            req.add_header("Content-Type", "text/plain; charset=utf-8")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            try:
                return json.loads(e.read().decode())
            except ValueError:
                raise LeoError(f"bridge: HTTP {e.code}") from None
        except (urllib.error.URLError, OSError) as e:
            raise LeoError(f"bridge not reachable at {self.url} ({e})") from None

    def box(self):
        """Bridge / control-box state: {"box": "connected"|"searching"|"down"|"off", "port": ..., ...}."""
        return self._req("/api/box")

    def status(self):
        """Latest status object (firmware/PROTOCOL.md section 4)."""
        s = self._req("/api/status")
        if s.get("t") != "st":
            raise LeoError(s.get("err", "no status"))
        return s

    def cmd(self, text, check=True):
        """Send one command line; returns the reply dict. Raises LeoError on a refusal if check."""
        r = self._req("/api/cmd", text.encode())
        if check and not r.get("ok"):
            raise LeoError(f"{text}: {r.get('err', 'refused')}")
        return r

    def get(self, name):
        return self.cmd(f"get {name}")["value"]

    def set(self, name, value):
        return self.cmd(f"set {name} {value}")

    def wait(self, cond, timeout=60.0, poll=0.25):
        """Wait until cond(status) is true; returns that status. Raises LeoError on timeout."""
        t0 = time.time()
        while True:
            s = self.status()
            if cond(s):
                return s
            if time.time() - t0 > timeout:
                raise LeoError(f"timed out after {timeout:.0f} s")
            time.sleep(poll)


    def image(self, size="1024x1024", dwell_us=1.0, bits=16, region=None, max_side=768, save=False):
        """One full-field (or region) image through the bridge's OBI connection, outside a job.
        Returns {"meta", "stats" (incl. "sharpness"), "png_b64" (preview), "file" if save}."""
        spec = {"size": size, "dwell_us": dwell_us, "bits": bits, "max_side": max_side, "save": save}
        if region is not None:
            spec["region"] = list(region)
        w, h = (int(v) for v in str(size).lower().split("x"))
        tmo = w * h * dwell_us * 1e-6 * 1.5 + 40
        r = self._req("/api/image", json.dumps(spec).encode(), timeout=tmo)
        if r.get("ok") is False:
            raise LeoError(r.get("err", "refused"))
        return r

    # ------------------------------------------------------------ autofocus / auto-stig
    def focus_state(self):
        """The current or last autofocus / auto-stig run (bridge focus_engine.py), without its frame."""
        r = self._req("/api/focus")
        r.pop("png_b64", None)
        return r

    def abort_focus(self):
        return self._job_req("/api/focus/abort")

    def autofocus(self, kind="focus", wait=True, timeout=180, **spec):
        """Run autofocus (kind "focus") or auto-stigmation ("stig") in the bridge and, with wait,
        return its final state ({"state": done|failed|aborted, "result", "log", ...}).
        spec: mode "fine"|"full", region [x0, y0, x1, y1] (fractions of the field; default the
        centre quarter), settle_ms, budget_ms, method (stig: auto|fft|hill-climb)."""
        spec = {k: v for k, v in dict(spec, kind=kind).items() if v is not None}
        r = self._job_req("/api/focus/start", spec)
        if not wait:
            return r
        t0 = time.time()
        while True:
            time.sleep(0.5)
            st = self.focus_state()
            if st.get("state") not in ("new", "running"):
                return st
            if time.time() - t0 > timeout:
                self.abort_focus()
                raise LeoError(f"{kind} did not finish within {timeout:.0f} s (aborted)")

    # ------------------------------------------------------------ jobs
    def _job_req(self, path, job=None):
        r = self._req(path, b"" if job is None else (job if isinstance(job, str) else json.dumps(job)).encode())
        if r.get("ok") is False:
            raise LeoError(r.get("err", "refused"))
        return r

    def check_job(self, job):
        """Dry run: {"captures", "est_s", "est", "gb", "commands_used", ...}; raises LeoError if the job is bad."""
        return self._job_req("/api/job/check", job)

    def run_job(self, job):
        return self._job_req("/api/job/start", job)

    def job(self):
        """The current or last job: {"state": running|paused|done|aborted|failed|none, "captures", "total", ...}."""
        return self._req("/api/job")

    def abort_job(self):
        return self._job_req("/api/job/abort")

    def pause_job(self):
        return self._job_req("/api/job/pause")

    def resume_job(self):
        return self._job_req("/api/job/resume")


if __name__ == "__main__":
    leo = Leo()
    arg = " ".join(sys.argv[1:]) or "status"
    words = sys.argv[1:]
    try:
        if arg in ("job", "abort", "pause", "resume"):
            out = leo.job() if arg == "job" else getattr(leo, arg + "_job")()
        elif len(words) == 2 and words[0] in ("run", "check"):
            with open(words[1], encoding="utf-8") as f:
                out = (leo.run_job if words[0] == "run" else leo.check_job)(f.read())
        else:
            out = leo.status() if arg == "status" else leo.box() if arg == "box" else leo.cmd(arg, check=False)
    except LeoError as e:
        sys.exit(str(e))
    print(json.dumps(out, indent=2))
