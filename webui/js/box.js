// Control-box client: talks to the box through the bridge (WebSocket /api, bridge.py owns the
// USB serial port). Commands go out with an id; the box's JSON lines come back and are dispatched:
// replies resolve the matching promise, "st" / "ev" / "tr" / "set" go to listeners.
// Same events as before: link, status, event, trace, hello, reply, sent, bridge.

class BoxClient extends EventTarget {
  constructor(url) {
    super();
    this.url = url;
    this.ws = null;
    this.nextId = 1;
    this.waiting = new Map();
    this.bridgeUp = false;          // WebSocket to the bridge open
    this.boxState = "unknown";      // bridge's view: connected / searching / down / off
    this.boxMsg = "";
    this.connected = false;         // bridge up and box connected
    this.listBuf = null;
    this.open();
  }

  open() {
    let ws;
    try { ws = this.ws = new WebSocket(this.url); } catch { setTimeout(() => this.open(), 2000); return; }
    ws.onopen = () => { this.bridgeUp = true; this.emit("bridge", this.info()); };
    ws.onclose = () => {
      if (this.ws !== ws) return;
      this.ws = null; this.bridgeUp = false;
      this.setBox("unknown", "bridge not running");
      this.emit("bridge", this.info());
      setTimeout(() => this.open(), 2000);
    };
    ws.onerror = () => {};
    ws.onmessage = (ev) => { if (typeof ev.data === "string") this.handle(ev.data); };
  }

  info() { return { bridge: this.bridgeUp, box: this.boxState, msg: this.boxMsg }; }

  setBox(state, msg) {
    const was = this.connected;
    this.boxState = state; this.boxMsg = msg || "";
    this.connected = this.bridgeUp && state === "connected";
    if (!this.connected) {
      for (const [, w] of this.waiting) { clearTimeout(w.timer); w.reject(new Error("control box not connected")); }
      this.waiting.clear(); this.listBuf = null;
    }
    if (was !== this.connected) this.emit("link", { connected: this.connected, why: this.boxMsg });
  }

  // Ask the bridge to release the serial port (another program can then use it) or to connect again.
  release() { this.ws && this.ws.readyState === 1 && this.ws.send(JSON.stringify({ op: "box", on: false })); }
  reconnect() { this.ws && this.ws.readyState === 1 && this.ws.send(JSON.stringify({ op: "box", on: true })); }

  handle(line) {
    let m;
    try { m = JSON.parse(line); } catch { this.emit("raw", { line }); return; }
    if (m.t === "bridge") { this.setBox(m.box, m.msg); this.emit("bridge", this.info()); return; }
    if (m.t === "set" && this.listBuf) { this.listBuf.push(m); return; }
    if ("r" in m && this.waiting.has(m.r)) {
      const w = this.waiting.get(m.r);
      this.waiting.delete(m.r);
      clearTimeout(w.timer);
      if (w.list) { m.items = this.listBuf; this.listBuf = null; }
      m.ok ? w.resolve(m) : w.reject(Object.assign(new Error(m.err || "refused"), { reply: m }));
      this.emit("reply", { cmd: w.cmd, reply: m });
      return;
    }
    if (m.t === "st") this.emit("status", m);
    else if (m.t === "ev") this.emit("event", m);
    else if (m.t === "tr") this.emit("trace", m);
    else if (m.t === "hello") this.emit("hello", m);
    else this.emit("other", m);
  }

  // Send one command line; resolves with the JSON reply, rejects with its "err".
  cmd(text, timeoutMs = 3000) {
    if (!this.connected) return Promise.reject(new Error(this.bridgeUp ? `control box not connected (${this.boxMsg || this.boxState})` : "bridge not running"));
    const id = this.nextId++;
    const isList = /^list\b/.test(text);
    if (isList) this.listBuf = [];
    const p = new Promise((resolve, reject) => {
      const timer = setTimeout(() => { this.waiting.delete(id); reject(new Error("no reply")); }, isList ? 15000 : timeoutMs);
      this.waiting.set(id, { resolve, reject, timer, cmd: text, list: isList });
    });
    this.ws.send(JSON.stringify({ id, cmd: text }));
    this.emit("sent", { text });
    return p;
  }

  emit(type, detail) { this.dispatchEvent(new CustomEvent(type, { detail })); }
}
