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

Command line:  python leo_client.py status | python leo_client.py "get btn.3"
"""
import json
import sys
import time
import urllib.error
import urllib.request


class LeoError(RuntimeError):
    """The box refused a command (the message names the interlock), or the bridge is unreachable."""


class Leo:
    def __init__(self, url="http://localhost:8438", timeout=25):
        self.url = url.rstrip("/")
        self.timeout = timeout

    def _req(self, path, body=None):
        req = urllib.request.Request(self.url + path, data=body, method="POST" if body is not None else "GET")
        if body is not None:
            req.add_header("Content-Type", "text/plain; charset=utf-8")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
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


if __name__ == "__main__":
    leo = Leo()
    arg = " ".join(sys.argv[1:]) or "status"
    try:
        out = leo.status() if arg == "status" else leo.box() if arg == "box" else leo.cmd(arg, check=False)
    except LeoError as e:
        sys.exit(str(e))
    print(json.dumps(out, indent=2))
