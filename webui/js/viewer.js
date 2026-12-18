// WebGL2 image display: 8-bit or 16-bit frames uploaded as textures, display window (black / white
// level) and gamma applied in the fragment shader, aspect-correct fit in the canvas.

const VS = `#version 300 es
in vec2 p; out vec2 uv; uniform vec2 scale, offset;
void main() { uv = vec2(p.x * 0.5 + 0.5, 0.5 - p.y * 0.5); gl_Position = vec4(p * scale + offset, 0.0, 1.0); }`;

const FS8 = `#version 300 es
precision highp float; in vec2 uv; out vec4 o; uniform sampler2D t; uniform float lo, hi, gam;
void main() { float v = texture(t, uv).r; v = clamp((v - lo) / max(hi - lo, 1e-6), 0.0, 1.0); o = vec4(vec3(pow(v, gam)), 1.0); }`;

const FS16 = `#version 300 es
precision highp float; precision highp usampler2D; in vec2 uv; out vec4 o; uniform usampler2D t; uniform float lo, hi, gam;
void main() { float v = float(texture(t, uv).r) / 65535.0; v = clamp((v - lo) / max(hi - lo, 1e-6), 0.0, 1.0); o = vec4(vec3(pow(v, gam)), 1.0); }`;

class Viewer {
  constructor(canvas) {
    this.c = canvas;
    const gl = this.gl = canvas.getContext("webgl2", { antialias: false, preserveDrawingBuffer: true });
    if (!gl) throw new Error("WebGL2 not available");
    this.p8 = this.prog(FS8);
    this.p16 = this.prog(FS16);
    const vb = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, vb);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    this.tex = gl.createTexture();
    this.w = 0; this.h = 0; this.bits = 8;
    // Focus window: a second image drawn over the main one, at a rectangle given as fractions
    // (x, y, w, h) of the main image.
    this.otex = gl.createTexture();
    this.ov = null;                 // {w, h, bits, rect}
    this.lo = 0; this.hi = 1; this.gamma = 1;
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    new ResizeObserver(() => this.draw()).observe(canvas);
  }

  prog(fs) {
    const gl = this.gl, p = gl.createProgram();
    for (const [type, src] of [[gl.VERTEX_SHADER, VS], [gl.FRAGMENT_SHADER, fs]]) {
      const s = gl.createShader(type);
      gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
      gl.attachShader(p, s);
    }
    gl.bindAttribLocation(p, 0, "p");
    gl.linkProgram(p);
    return p;
  }

  upload(tex, w, h, bits, data) {
    const gl = this.gl;
    gl.bindTexture(gl.TEXTURE_2D, tex);
    if (bits === 16) {
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.R16UI, w, h, 0, gl.RED_INTEGER, gl.UNSIGNED_SHORT, new Uint16Array(data));
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
    } else {
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, w, h, 0, gl.RED, gl.UNSIGNED_BYTE, new Uint8Array(data));
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    }
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  }

  setFrame(w, h, bits, data) {
    this.upload(this.tex, w, h, bits, data);
    this.w = w; this.h = h; this.bits = bits;
    this.draw();
  }

  setOverlay(w, h, bits, data, rect) {
    this.upload(this.otex, w, h, bits, data);
    this.ov = { w, h, bits, rect };
    this.draw();
  }
  moveOverlay(rect) { if (this.ov) { this.ov.rect = rect; this.draw(); } }
  clearOverlay() { if (this.ov) { this.ov = null; this.draw(); } }

  setWindow(lo, hi, gamma = 1) { this.lo = lo; this.hi = hi; this.gamma = gamma; this.draw(); }

  // Image rectangle inside the canvas, in CSS pixels (used for overlays and click mapping).
  imageRect() {
    const cw = this.c.clientWidth, ch = this.c.clientHeight;
    if (!this.w) return { x: 0, y: 0, w: cw, h: ch };
    const s = Math.min(cw / this.w, ch / this.h);
    const w = this.w * s, h = this.h * s;
    return { x: (cw - w) / 2, y: (ch - h) / 2, w, h };
  }

  draw() {
    const gl = this.gl, c = this.c, dpr = devicePixelRatio || 1;
    const W = Math.round(c.clientWidth * dpr), H = Math.round(c.clientHeight * dpr);
    if (c.width !== W || c.height !== H) { c.width = W; c.height = H; }
    gl.viewport(0, 0, W, H);
    gl.clearColor(0, 0, 0, 1);
    gl.clear(gl.COLOR_BUFFER_BIT);
    if (!this.w) return;
    const r = this.imageRect(), cw = c.clientWidth, ch = c.clientHeight;
    this.quad(this.tex, this.bits, r.w / cw, r.h / ch, 0, 0);
    if (this.ov) {
      // Rectangle in CSS pixels, then centre and half-size in clip space.
      const o = this.ov.rect, x = r.x + o.x * r.w, y = r.y + o.y * r.h, w = o.w * r.w, h = o.h * r.h;
      this.quad(this.otex, this.ov.bits, w / cw, h / ch, ((x + w / 2) / cw) * 2 - 1, 1 - ((y + h / 2) / ch) * 2);
    }
  }

  quad(tex, bits, sx, sy, ox, oy) {
    const gl = this.gl, p = bits === 16 ? this.p16 : this.p8;
    gl.useProgram(p);
    gl.uniform2f(gl.getUniformLocation(p, "scale"), sx, sy);
    gl.uniform2f(gl.getUniformLocation(p, "offset"), ox, oy);
    gl.uniform1f(gl.getUniformLocation(p, "lo"), this.lo);
    gl.uniform1f(gl.getUniformLocation(p, "hi"), this.hi);
    gl.uniform1f(gl.getUniformLocation(p, "gam"), 1 / this.gamma);
    gl.uniform1i(gl.getUniformLocation(p, "t"), 0);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }
}
