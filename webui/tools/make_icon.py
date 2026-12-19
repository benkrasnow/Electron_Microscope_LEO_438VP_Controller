"""Draw the LEO 438VP icon (a stylized SEM column) and write webui/icons/leo438vp.ico + .png.

    python webui/tools/make_icon.py

The column: electron gun on top, two condenser lenses, the conical objective pole piece, and a
cut-away specimen chamber in which the beam converges onto a sample. Drawn at 4x and reduced
for each icon size (16..256 px).
"""
import os

from PIL import Image, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "icons")
S = 1024                     # master size


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(len(a)))


def metal(w, h, dark=(92, 104, 120), light=(232, 238, 245)):
    """Horizontal cylinder shading: dark edges, a bright band left of centre."""
    im = Image.new("RGBA", (w, h))
    px = im.load()
    for x in range(w):
        u = x / max(1, w - 1)
        t = max(0.0, 1 - abs(u - 0.38) / 0.62) ** 1.6
        c = lerp(dark, light, t) + (255,)
        for y in range(h):
            px[x, y] = c
    return im


def paste_shape(base, tex, mask_draw):
    """Paste texture `tex` (full canvas size) through a mask drawn by mask_draw(ImageDraw)."""
    m = Image.new("L", base.size, 0)
    mask_draw(ImageDraw.Draw(m))
    base.paste(tex, (0, 0), m)


def column_tex(x0, x1, **kw):
    t = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    t.paste(metal(x1 - x0, S, **kw), (x0, 0))
    return t


def draw():
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    # Background: rounded square, deep blue gradient.
    bg = Image.new("RGBA", (S, S))
    bd = ImageDraw.Draw(bg)
    for y in range(S):
        bd.line([(0, y), (S, y)], fill=lerp((22, 44, 82), (8, 14, 30), y / S) + (255,))
    m = Image.new("L", (S, S), 0)
    ImageDraw.Draw(m).rounded_rectangle([24, 24, S - 24, S - 24], radius=200, fill=255)
    im.paste(bg, (0, 0), m)
    cx = S // 2

    # Specimen chamber (cut away): metal frame, dark interior.
    ch = (cx - 330, 610, cx + 330, 905)
    paste_shape(im, column_tex(ch[0], ch[2], dark=(70, 80, 96), light=(190, 200, 214)),
                lambda d: d.rounded_rectangle(ch, radius=70, fill=255))
    inner = (ch[0] + 42, ch[1] + 40, ch[2] - 42, ch[3] - 44)
    ImageDraw.Draw(im).rounded_rectangle(inner, radius=38, fill=(6, 12, 26, 255))

    # Sample stub on its holder.
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([cx - 120, 818, cx + 120, 846], radius=10, fill=(120, 132, 150, 255))
    paste_shape(im, column_tex(cx - 46, cx + 46, dark=(110, 96, 70), light=(236, 214, 160)),
                lambda dd: dd.rectangle([cx - 46, 776, cx + 46, 822], fill=255))

    # Beam: cone from the pole piece tip converging on the sample, with a glow and a spark.
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    g = ImageDraw.Draw(glow)
    tip_y, spot_y = 640, 776
    g.polygon([(cx - 34, tip_y), (cx + 34, tip_y), (cx + 5, spot_y), (cx - 5, spot_y)], fill=(70, 220, 255, 150))
    g.ellipse([cx - 60, spot_y - 30, cx + 60, spot_y + 30], fill=(90, 230, 255, 170))
    glow = glow.filter(ImageFilter.GaussianBlur(14))
    im.alpha_composite(glow)
    d = ImageDraw.Draw(im)
    d.polygon([(cx - 16, tip_y), (cx + 16, tip_y), (cx + 3, spot_y), (cx - 3, spot_y)], fill=(170, 245, 255, 255))
    d.ellipse([cx - 22, spot_y - 12, cx + 22, spot_y + 12], fill=(235, 255, 255, 255))

    # Column body (gun to objective).
    body = (cx - 96, 210, cx + 96, 520)
    paste_shape(im, column_tex(body[0], body[2]), lambda dd: dd.rectangle(body, fill=255))
    # Objective pole piece: cone tapering to the beam exit.
    obj = [(cx - 150, 500), (cx + 150, 500), (cx + 40, 648), (cx - 40, 648)]
    paste_shape(im, column_tex(cx - 150, cx + 150), lambda dd: dd.polygon(obj, fill=255))
    # Condenser lenses: wider rings with a dark gap above and below.
    for y in (285, 405):
        ring = (cx - 136, y, cx + 136, y + 62)
        paste_shape(im, column_tex(ring[0], ring[2], dark=(60, 70, 86), light=(205, 214, 228)),
                    lambda dd, r=ring: dd.rounded_rectangle(r, radius=16, fill=255))
        dd = ImageDraw.Draw(im)
        dd.line([(ring[0] + 10, y + 31), (ring[2] - 10, y + 31)], fill=(40, 50, 64, 255), width=6)
    # Electron gun: rounded cap with a dark insulator band.
    gun = (cx - 118, 98, cx + 118, 228)
    paste_shape(im, column_tex(gun[0], gun[2], dark=(78, 90, 108), light=(245, 248, 252)),
                lambda dd: dd.rounded_rectangle(gun, radius=58, fill=255))
    d = ImageDraw.Draw(im)
    d.rectangle([cx - 118, 196, cx + 118, 214], fill=(36, 46, 60, 255))
    return im


def main():
    os.makedirs(OUT, exist_ok=True)
    master = draw()
    sizes = [256, 128, 64, 48, 32, 24, 16]
    imgs = [master.resize((n, n), Image.LANCZOS) for n in sizes]
    imgs[0].save(os.path.join(OUT, "leo438vp.ico"), sizes=[(n, n) for n in sizes], append_images=imgs[1:])
    imgs[0].save(os.path.join(OUT, "leo438vp.png"))
    print("wrote", os.path.normpath(os.path.join(OUT, "leo438vp.ico")))


if __name__ == "__main__":
    main()
