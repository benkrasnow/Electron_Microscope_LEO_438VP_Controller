"""Generate report/old_system_block_diagram.html (old LEO 438VP control system)."""
import sys

OUT = sys.argv[1]
S = []          # svg body parts, drawn in order


def esc(t):
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def text(x, y, t, cls="t", anchor="start", rot=None):
    tr = f' transform="rotate({rot} {x} {y})"' if rot is not None else ""
    S.append(f'<text x="{x}" y="{y}" class="{cls}" text-anchor="{anchor}"{tr}>{esc(t)}</text>')


def box(x, y, w, h, title, lines=(), cls="bx", tcls="tt", dy=19, lh=16):
    S.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" class="{cls}"/>')
    if title:
        text(x + 12, y + dy, title, tcls)
    for i, ln in enumerate(lines):
        text(x + 12, y + dy + 18 + i * lh, ln, "t")


def wire(pts, cls, arrow="end"):
    d = "M" + " L".join(f"{x},{y}" for x, y in pts)
    S.append(f'<path d="{d}" class="halo"/>')
    m = ""
    k = cls.split()[0]
    if arrow in ("end", "both"):
        m += f' marker-end="url(#a-{k})"'
    if arrow in ("start", "both"):
        m += f' marker-start="url(#s-{k})"'
    S.append(f'<path d="{d}" class="w {cls}"{m}/>')


def pipe(pts):
    d = "M" + " L".join(f"{x},{y}" for x, y in pts)
    S.append(f'<path d="{d}" class="pipe"/>')


def valve(x, y, vertical=True, cls="valve", dashed=False):
    s = 9
    if vertical:   # flow vertical: triangles point up/down
        p = f"{x-s},{y-s} {x+s},{y-s} {x-s},{y+s} {x+s},{y+s}"
    else:
        p = f"{x-s},{y-s} {x-s},{y+s} {x+s},{y-s} {x+s},{y+s}"
    S.append(f'<polygon points="{p}" class="{cls}{" unk" if dashed else ""}"/>')


def tag(x, y, t, cls):
    w = 9 + 7.5 * len(t)
    S.append(f'<rect x="{x}" y="{y-12}" width="{w}" height="17" rx="8" class="tag {cls}"/>')
    text(x + w / 2, y + 1, t, f"tagt {cls}", "middle")


def gauge(x, y, t):
    S.append(f'<circle cx="{x}" cy="{y}" r="11" class="bx"/>')
    text(x, y + 4, t, "ts", "middle")


# ------------------------------------------------------------------ PC
box(20, 40, 320, 800, "Pentium PC · Windows 98", (), "pc", "th", 26)
box(36, 78, 135, 40, "LEO-32", ("main UI, all control",), "sw", "tt", 18, 0)
box(185, 78, 139, 40, "hpapp32", ("VP panel, polls COM2",), "sw", "tt", 18, 0)
S.append('<rect x="36" y="130" width="288" height="690" rx="6" class="isa"/>')
text(48, 152, "ISA image-processor (IP) board", "tt")
box(52, 166, 272, 66, "TMS34020 GSP", ("system control, display, 2 UARTs",))
box(52, 286, 272, 100, "ADSP-21xx DSP", ("remote register bus to the EO board",))
box(52, 640, 272, 86, "Video ADC + frame store", ("contrast = video amplifier gain", "capture limit 1024 × 768"))
# internal: UART B from the GSP down the left side of the board
wire([(52, 214), (44, 214), (44, 486), (324, 486)], "int", None)
text(60, 480, "UART B (GSP)", "ts")
box(52, 752, 272, 56, "COM2 · RS-232", ("serial port on the IP board, DE-9",))

# ------------------------------------------------------------------ boards
box(420, 150, 280, 136, "EHT / gun supply (M08)",
    ("accelerating voltage 1–30 kV", "tungsten filament, emission (bias)",
     "SE collector bias", "PM HV (brightness), scintillator HV"))
box(420, 296, 280, 160, "EO board (Condensed EO Control)",
    ("", "", "", "", "scan generator: X ramp, Y per line", "lens + stig DACs, scan-coil weights",
     "external scan input ±10 V"), dy=19, lh=16)
for i, t in enumerate(("F1 frame gate", "F2 line gate", "F3 register writes 3.69 Mbit/s", "F4 read replies")):
    text(432, 338 + i * 14, t, "ts")
box(420, 472, 280, 66, "Stage board (comms CPU)", ("5-axis motor drive",))
box(560, 552, 140, 26, "", (), "bx")
text(630, 569, "joystick", "t", "middle")
box(420, 600, 280, 100, "Vacuum board (vacuum CPU)",
    ("rotary, turbo, vent, Penning gauge", "state NSP → … → SPVR (ready)", "interlock relays"))
box(420, 726, 280, 210, "VP board (98/46, 68HC705C8)", ())
text(432, 768, "DE-9 RS-232 (PL2): in use", "t")
text(432, 800, "fiber TX1 / RX1, HFBR-1524 / 2524:", "t")
text(432, 816, "fitted but unused", "t")
text(432, 836, "DIP switch picks the port for its SCI", "ts")
text(432, 862, "V8, V14, gas valve, Pirani gauge", "t")
text(432, 878, "own state machine, comms watchdog", "t")
text(432, 894, "drives the SE / VPSE switchbox", "t")
# port glyphs on the VP board
S.append('<path d="M412,756 L428,756 L425,772 L415,772 Z" class="port cu"/>')
S.append('<rect x="414" y="792" width="12" height="9" class="port fib"/>')
S.append('<rect x="414" y="805" width="12" height="9" class="port fib"/>')

# ------------------------------------------------------------------ PC links
# UART A fiber pair -> EHT
wire([(324, 222), (420, 222)], "fib")
wire([(324, 234), (420, 234)], "fib", "start")
text(372, 214, "UART A", "ts", "middle")
# EO: 3 TX + 1 RX
for i, y in enumerate((334, 348, 362, 376)):
    wire([(324, y), (420, y)], "fib", "end" if i < 3 else "start")
text(372, 306, "3 TX + 1 RX", "ts", "middle")
# UART B -> stage
wire([(324, 486), (420, 486)], "fib")
wire([(324, 498), (420, 498)], "fib", "start")
text(372, 478, "UART B", "ts", "middle")
# stage -> vacuum cascade
wire([(452, 538), (452, 600)], "fib")
wire([(466, 538), (466, 600)], "fib", "start")
text(476, 573, "fiber pair, cascaded", "ts")
wire([(630, 552), (630, 538)], "drv")
# COM2 copper -> VP DE-9
wire([(324, 788), (370, 788), (370, 764), (412, 764)], "cu", "both")
text(346, 754, "RS-232 copper", "ts")
# unused fiber option
wire([(414, 796), (378, 796)], "fib unk", "end")
wire([(378, 809), (414, 809)], "fib unk", "end")

# ------------------------------------------------------------------ column
cx = 1170
# gun
S.append(f'<rect x="1110" y="70" width="120" height="104" rx="8" class="gun"/>')
S.append(f'<polyline points="1155,92 {cx},116 1185,92" class="fil"/>')
S.append(f'<path d="M1138,88 L1138,132 L1162,132 M1178,132 L1202,132 L1202,88" class="elec"/>')
S.append(f'<path d="M1132,156 L1162,156 M1178,156 L1208,156" class="elec"/>')
text(1244, 84, "Electron gun", "tt")
text(1244, 102, "tungsten filament", "t")
text(1244, 120, "Wehnelt (bias)", "t")
text(1244, 156, "anode", "t")
text(1244, 174, "shift / tilt: manual", "ts")
# column tube
S.append('<rect x="1144" y="174" width="52" height="316" class="tube"/>')
# beam
S.append(f'<path d="M{cx},116 L{cx},640" class="beam"/>')

def yoke(y, h, label, sub=None):
    S.append(f'<rect x="1112" y="{y}" width="32" height="{h}" rx="3" class="lens"/>')
    S.append(f'<rect x="1196" y="{y}" width="32" height="{h}" rx="3" class="lens"/>')
    text(1244, y + h / 2 + 4, label, "t")
    if sub:
        text(1244, y + h / 2 + 20, sub, "ts")

yoke(196, 24, "C1 condenser")
yoke(240, 24, "C2 condenser")
S.append('<path d="M1144,290 L1164,290 M1176,290 L1196,290" class="apt"/>')
text(1244, 294, "aperture, manual (30 / 50 µm)", "t")
yoke(306, 30, "scan coils A, B")
yoke(350, 18, "stigmator (octupole)")
S.append('<polygon points="1100,384 1144,384 1144,446 1158,470 1100,470" class="lens"/>')
S.append('<polygon points="1240,384 1196,384 1196,446 1182,470 1240,470" class="lens"/>')
text(1252, 432, "objective lens", "t")

# EO bus -> lenses
wire([(700, 392), (1070, 392)], "drv", None)
S.append('<path d="M1070,208 L1070,428" class="w drv"/>')
for y in (208, 252, 321, 359, 428):
    wire([(1070, y), (1110 if y != 428 else 1098, y)], "drv")
text(860, 384, "lenses, scan coils, stig", "ts")
# EHT -> gun
wire([(700, 172), (900, 172), (900, 110), (1108, 110)], "drv")
text(910, 102, "EHT 1–30 kV, filament, bias", "ts")

# chamber
S.append('<rect x="1000" y="470" width="340" height="250" rx="4" class="chamber"/>')
text(1330, 494, "specimen chamber", "tt", "end")
S.append('<rect x="1120" y="652" width="100" height="30" rx="3" class="bx"/>')
text(cx, 672, "stage X Y Z T R", "ts", "middle")
S.append('<rect x="1146" y="640" width="48" height="12" class="spec"/>')
# VPSE ring + light guide
S.append(f'<ellipse cx="{cx}" cy="500" rx="28" ry="7" class="det"/>')
text(1206, 516, "VPSE detector", "ts")
S.append('<path d="M1142,500 L1100,500 L1100,614 L960,614" class="lp"/>')
# SE (Everhart-Thornley) detector
S.append('<rect x="1050" y="538" width="9" height="44" class="scint"/>')
S.append('<path d="M1076,526 L1076,594" class="grid"/>')
S.append('<path d="M1050,560 L960,560" class="lp"/>')
text(1084, 590, "SE detector:", "ts")
text(1084, 604, "collector + scintillator", "ts")
# PMTs
box(870, 546, 90, 28, "", (), "pmt")
text(915, 565, "SE PMT", "ts", "middle")
box(870, 600, 90, 28, "", (), "pmt")
text(915, 619, "VPSE PMT", "ts", "middle")
# switchbox
box(770, 735, 130, 70, "PMT switchbox", ("relays: SE ↔ VPSE",), "bx", "tt", 22)
wire([(870, 560), (815, 560), (815, 735)], "vid")
wire([(870, 614), (845, 614), (845, 735)], "vid")
text(820, 548, "PMT signals", "ts")
# coax video to the IP board
wire([(770, 790), (740, 790), (740, 714), (324, 714)], "vid")
text(560, 708, "detector video (coax)", "ts", "middle")
# EHT detector supplies
wire([(700, 232), (1030, 232), (1030, 526), (1074, 526)], "drv")
wire([(700, 246), (1016, 246), (1016, 548), (1048, 548)], "drv")
text(1008, 300, "collector bias", "ts", "end")
text(1008, 314, "scintillator HV", "ts", "end")
wire([(700, 270), (785, 270), (785, 733)], "drv")
text(790, 446, "PM HV", "ts")
# VP -> switchbox relays
wire([(700, 776), (768, 776)], "drv")
# interlock relays -> EHT (hardware)
wire([(700, 612), (714, 612), (714, 282), (702, 282)], "ilk")
text(722, 560, "vacuum interlock", "ts ilkt")
# stage cable
wire([(700, 505), (990, 505), (990, 667), (1118, 667)], "drv")
text(860, 498, "stage motors", "ts")

# ------------------------------------------------------------------ vacuum
# turbo under the chamber via V8
pipe([(1300, 720), (1300, 800)])
valve(1300, 752)
tag(1314, 757, "VP", "vp")
text(1350, 740, "V8 chamber", "ts")
text(1350, 754, "isolation", "ts")
S.append('<rect x="1250" y="800" width="100" height="62" rx="6" class="pump"/>')
text(1300, 828, "turbo pump", "t", "middle")
tag(1278, 850, "VAC", "vac")
# column / gun pumping line from the turbo inlet
pipe([(1300, 784), (1470, 784), (1470, 200), (1228, 200)])
gauge(1470, 420, "Pe")
tag(1488, 425, "VAC", "vac")
text(1452, 448, "Penning", "ts", "end")
text(1484, 250, "gun / column pumping", "ts", "start", 90)
# backing line + rotary
pipe([(1300, 862), (1300, 920)])
valve(1300, 890, dashed=True)
text(1316, 894, "backing valve?", "ts")
S.append('<rect x="1100" y="920" width="260" height="58" rx="8" class="pump"/>')
text(1200, 948, "two-stage rotary pump", "t", "middle")
tag(1300, 966, "VAC", "vac")
# V14 VP rotary valve
pipe([(1200, 720), (1200, 920)])
valve(1200, 885)
tag(1214, 890, "VP", "vp")
text(1214, 912, "V14 VP valve", "ts")
# gas admit + vent
pipe([(1040, 720), (1040, 800)])
valve(1040, 762)
tag(1054, 767, "VP", "vp")
text(1040, 818, "gas in", "ts", "middle")
text(1054, 790, "gas valve", "ts")
pipe([(1124, 720), (1124, 856)])
valve(1124, 830)
tag(1138, 835, "VAC", "vac")
text(1124, 874, "vent (air)", "ts", "middle")
# Pirani on the chamber
pipe([(1340, 690), (1362, 690)])
gauge(1374, 690, "Pi")
tag(1390, 695, "VP", "vp")
# bundles from the boards
wire([(700, 690), (728, 690), (728, 1010), (1150, 1010), (1150, 982)], "drv bun")
text(740, 1002, "vacuum board drives the parts tagged VAC", "ts")
wire([(700, 912), (1186, 912)], "drv bun")
text(740, 904, "VP board drives the parts tagged VP", "ts")

svg = "\n".join(S)

HTML = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LEO 438VP old control system</title>
<meta name="claude:search" content="Block diagram of the original LEO 438VP scanning electron microscope control system. A Windows 98 PC with an ISA image-processor board drives the EHT, electron-optics, stage and vacuum boards over fiber, and the VP board over RS-232, alongside a drawing of the column, detectors and vacuum system. An engineering schematic in the style of a system block diagram.">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Outfit:wght@600&family=Inter:wght@400;600&display=swap" rel="stylesheet">
<style>
:root{{color-scheme:light dark;--bg:light-dark(#ffffff,#0b1726);--ink:light-dark(#10223a,#e4ecf5);--sky:#4fb3e8;
--panel:light-dark(#f2f7fb,#13243a);--line:light-dark(#9aa9b8,#4b607a);--fib:#e8730c;--cu:light-dark(#2f6fd0,#79a8ff);
--vid:light-dark(#8a3ec9,#c99af2);--ilk:light-dark(#c8371e,#ff7a62);--pipe:light-dark(#b9c2cc,#47586d);--muted:light-dark(#4d5f75,#a9b8c9)}}
:root[data-theme=light]{{color-scheme:light}}:root[data-theme=dark]{{color-scheme:dark}}
*{{box-sizing:border-box;min-width:0}}
body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 Inter,system-ui,sans-serif;overflow-x:clip}}
header{{background:var(--sky);color:#10223a;padding:28px 16px 24px}}
header div,main{{max-width:1240px;margin:0 auto}}
h1{{font:600 clamp(28px,4vw,44px)/1.05 Outfit,Inter,sans-serif;margin:0 0 10px}}
header p{{margin:0;max-width:70ch}}
main{{padding:20px 16px 48px}}
figure{{margin:0}}
.scroll{{overflow-x:auto}}
svg{{display:block;width:100%;min-width:900px;height:auto;color:var(--ink)}}
figcaption{{color:var(--muted);font-size:14px;margin-top:8px;max-width:80ch}}
.legend{{display:flex;flex-wrap:wrap;gap:8px 22px;margin:14px 0 4px;font-size:14px}}
.legend span{{display:inline-flex;align-items:center;gap:8px}}
.legend i{{display:inline-block;width:30px;height:0;border-top:3px solid}}
h2{{font:600 24px/1.2 Outfit,Inter,sans-serif;margin:34px 0 10px}}
table{{border-collapse:collapse;width:100%;font-size:15px}}
th,td{{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}}
th{{font-weight:600}}
ul{{padding-left:20px;max-width:80ch}}
/* svg */
.t{{font:12.5px Inter,sans-serif;fill:currentColor}}
.ts{{font:11.5px Inter,sans-serif;fill:var(--muted)}}
.tt{{font:600 13px Inter,sans-serif;fill:currentColor}}
.th{{font:600 16px Outfit,Inter,sans-serif;fill:currentColor}}
.ilkt{{fill:var(--ilk)}}
.bx,.sw{{fill:var(--panel);stroke:var(--line);stroke-width:1.2}}
.pc{{fill:none;stroke:currentColor;stroke-width:2}}
.isa{{fill:none;stroke:var(--line);stroke-width:1.2;stroke-dasharray:5 3}}
.halo{{fill:none;stroke:var(--bg);stroke-width:7}}
.w{{fill:none;stroke-width:2;stroke-linejoin:round}}
.fib{{stroke:var(--fib)}} .cu{{stroke:var(--cu)}} .drv{{stroke:currentColor;stroke-width:1.5}}
.vid{{stroke:var(--vid)}} .ilk{{stroke:var(--ilk);stroke-dasharray:6 4}} .int{{stroke:var(--line);stroke-width:1.4}}
.unk{{stroke-dasharray:4 3}} .bun{{stroke-width:4}}
.port.cu{{fill:var(--cu);stroke:none}} .port.fib{{fill:var(--fib);stroke:none}}
.gun{{fill:var(--panel);stroke:currentColor;stroke-width:1.5}}
.fil{{fill:none;stroke:var(--fib);stroke-width:2.5}}
.elec{{fill:none;stroke:currentColor;stroke-width:2.5}}
.tube{{fill:var(--panel);stroke:var(--line)}}
.beam{{fill:none;stroke:var(--sky);stroke-width:2;stroke-dasharray:3 3}}
.lens{{fill:var(--line);stroke:none}}
.apt{{fill:none;stroke:currentColor;stroke-width:3}}
.chamber{{fill:none;stroke:currentColor;stroke-width:2.5}}
.spec{{fill:var(--fib)}}
.det{{fill:none;stroke:var(--vid);stroke-width:3}}
.lp{{fill:none;stroke:var(--sky);stroke-width:5;opacity:.8}}
.scint{{fill:var(--sky)}}
.grid{{fill:none;stroke:currentColor;stroke-width:2;stroke-dasharray:3 3}}
.pmt{{fill:var(--panel);stroke:var(--vid);stroke-width:1.6}}
.pipe{{fill:none;stroke:var(--pipe);stroke-width:8;stroke-linejoin:round}}
.pump{{fill:var(--panel);stroke:currentColor;stroke-width:1.6}}
.valve{{fill:var(--bg);stroke:currentColor;stroke-width:1.6}} .valve.unk{{stroke-dasharray:3 2}}
.tag.vac{{fill:var(--cu)}} .tag.vp{{fill:var(--ilk)}}
.tagt{{font:600 10.5px Inter,sans-serif;fill:#fff}}
</style></head><body>
<header><div>
<h1>The original LEO 438VP control system</h1>
<p>One Windows 98 PC runs everything. Its ISA image-processor board talks to the EHT, electron-optics and stage boards over fiber, the stage board relays to the vacuum board over a second fiber pair, and the VP board hangs off the IP board's COM2 on copper RS-232, although it has a fiber port too.</p>
</div></header>
<main>
<div class="legend" aria-label="Line types">
<span><i style="border-color:var(--fib)"></i>fiber</span>
<span><i style="border-color:var(--cu)"></i>RS-232 copper</span>
<span><i style="border-color:currentColor"></i>power / drive cable</span>
<span><i style="border-color:var(--vid)"></i>detector signal</span>
<span><i style="border-color:var(--ilk);border-top-style:dashed"></i>hardware interlock</span>
<span><i style="border-color:var(--pipe);border-top-width:7px"></i>vacuum line</span>
<span><i style="border-color:var(--sky);border-top-width:5px"></i>light pipe</span>
</div>
<figure>
<div class="scroll">
<svg viewBox="0 0 1560 1040" role="img" aria-label="Block diagram: a Pentium PC with an ISA image-processor board connects by fiber to the EHT supply, the EO board (three transmit fibers, one receive) and the stage board, which is cascaded by fiber to the vacuum board. COM2 connects by RS-232 copper to the VP board, which also has an unused fiber port. On the right, the column with gun, condensers, aperture, scan coils, stigmator and objective, the chamber with SE and VPSE detectors, PMTs and switchbox, and the turbo, rotary pump and valves.">
<defs>
<marker id="a-fib" viewBox="0 0 10 10" refX="9" refY="5" markerUnits="userSpaceOnUse" markerWidth="10" markerHeight="10" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="var(--fib)"/></marker>
<marker id="s-fib" viewBox="0 0 10 10" refX="1" refY="5" markerUnits="userSpaceOnUse" markerWidth="10" markerHeight="10" orient="auto"><path d="M10,0 L0,5 L10,10 z" fill="var(--fib)"/></marker>
<marker id="a-cu" viewBox="0 0 10 10" refX="9" refY="5" markerUnits="userSpaceOnUse" markerWidth="10" markerHeight="10" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="var(--cu)"/></marker>
<marker id="s-cu" viewBox="0 0 10 10" refX="1" refY="5" markerUnits="userSpaceOnUse" markerWidth="10" markerHeight="10" orient="auto"><path d="M10,0 L0,5 L10,10 z" fill="var(--cu)"/></marker>
<marker id="a-drv" viewBox="0 0 10 10" refX="9" refY="5" markerUnits="userSpaceOnUse" markerWidth="10" markerHeight="10" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="currentColor"/></marker>
<marker id="a-vid" viewBox="0 0 10 10" refX="9" refY="5" markerUnits="userSpaceOnUse" markerWidth="10" markerHeight="10" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="var(--vid)"/></marker>
<marker id="a-ilk" viewBox="0 0 10 10" refX="9" refY="5" markerUnits="userSpaceOnUse" markerWidth="10" markerHeight="10" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="var(--ilk)"/></marker>
</defs>
{svg}
</svg>
</div>
<figcaption>Every remote board holds its last setting; the PC does all sequencing, ramps and safety ordering except the vacuum interlock relays, which are hardwired from the vacuum board to the EHT supply (EHT inhibit, PM HV, scintillator HV). Tags show which board drives each vacuum part. Drawn from the project's interface specifications; the layout is schematic, not physical.</figcaption>
</figure>

<h2>The five links</h2>
<div class="scroll"><table>
<thead><tr><th>Link</th><th>From the PC</th><th>Medium</th><th>Format</th></tr></thead>
<tbody>
<tr><td>EHT / gun supply (M08)</td><td>GSP UART A</td><td>fiber pair</td><td>9600 8N1 ASCII, <code>.X hex</code> CR</td></tr>
<tr><td>EO board</td><td>DSP remote register bus</td><td>3 TX fibers (F1 frame gate, F2 line gate, F3 data) + 1 RX (F4)</td><td>32-bit register frames at 3.6864 Mbit/s</td></tr>
<tr><td>Stage board</td><td>GSP UART B</td><td>fiber pair</td><td>9600 8N1 ASCII, <code>.XX args</code> CR LF</td></tr>
<tr><td>Vacuum board</td><td>through the stage board</td><td>fiber pair, cascaded</td><td>same link and command set (<code>.V…</code> group)</td></tr>
<tr><td>VP board</td><td>COM2 (hpapp32)</td><td>RS-232 copper on DE-9 PL2; fiber TX1 / RX1 fitted, chosen by DIP switch, unused</td><td>9600 8N1 ASCII, <code>XX a,b</code> CR LF, comms watchdog</td></tr>
</tbody></table></div>

<h2>What this drawing doesn't settle</h2>
<ul>
<li>The roughing and backing valve arrangement between the rotary pump, turbo and chamber is not confirmed; the dashed valve marks where one is expected.</li>
<li>The turbo sits under the chamber in this drawing; its real position and the gun pumping line route are schematic.</li>
<li>The VP state is believed to drive the switchbox relays (the VP board's <code>TO 7</code> actuates them). The switchbox routes both PM high voltage and the video signal; only PM channel 1 is used.</li>
<li>A backscatter detector is fitted but not connected, and there is no beam blanker, so neither is shown.</li>
</ul>
</main>
</body></html>
"""

with open(OUT, "w", encoding="utf-8", newline="\n") as f:
    f.write(HTML)
print("wrote", OUT, len(HTML))
