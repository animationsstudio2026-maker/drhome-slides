"""
Luxury wealth carousel generator. Free, offline, no AI.
  python render.py        -> all carousels in content.json
  python render.py 3      -> just carousel 3
Output: output/post-NN/01.jpg ... + caption.txt      (pip install pillow)
"""
import json, os, sys, math, random
from PIL import Image, ImageDraw, ImageFont, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
S, W, H = 2, 1080, 1920
M = 100                                  # side margin
BLACK, CHAR, IVORY, GOLD = (11, 11, 11), (26, 26, 26), (245, 240, 230), (201, 162, 39)
FD = os.path.join(HERE, "fonts")
SERIF_B = os.path.join(FD, "playfair-display-latin-700-normal.woff")
SERIF_SB = os.path.join(FD, "playfair-display-latin-600-normal.woff")
SERIF_I = os.path.join(FD, "playfair-display-latin-600-italic.woff")
SANS = os.path.join(FD, "montserrat-latin-500-normal.woff")
SANS_SB = os.path.join(FD, "montserrat-latin-600-normal.woff")


def F(p, s): return ImageFont.truetype(p, int(s * S))
def ga(a): return GOLD + (a,)
def iv(a=255): return IVORY + (a,)


def wrap(d, text, f, max_w):
    out, line = [], ""
    for w in text.split():
        t = (line + " " + w).strip()
        if d.textlength(t, font=f) <= max_w * S: line = t
        else:
            if line: out.append(line)
            line = w
    return out + ([line] if line else [])


def fit(d, text, path, max_w, max_h, start, lo=30, lh=1.18):
    s = start
    while s > lo:
        f = F(path, s); ls = wrap(d, text, f, max_w)
        if len(ls) * s * lh <= max_h and all(d.textlength(l, font=f) <= max_w * S for l in ls): return f, ls, s
        s -= 2
    f = F(path, lo); return f, wrap(d, text, f, max_w), lo


def lines(d, ls, f, s, y, col, align="left", lh=1.18, x=M, spacing=0):
    for ln in ls:
        w = d.textlength(ln, font=f) / S
        xx = (W - w) / 2 if align == "center" else x
        d.text((xx * S, y * S), ln, font=f, fill=col)
        y += s * lh
    return y


def tracked(d, text, f, y, col, track=6, center=True, x=M):
    ws = [d.textlength(c, font=f) / S for c in text]
    total = sum(ws) + track * (len(text) - 1)
    xx = (W - total) / 2 if center else x
    for c, w in zip(text, ws):
        d.text((xx * S, y * S), c, font=f, fill=col); xx += w + track


def bg(seed, veins=False, glow=(0.75, 0.2)):
    w, h = W * S, H * S
    g = Image.new("RGBA", (1, 256))
    for i in range(256):
        t = i / 255
        g.putpixel((0, i), tuple(int(CHAR[c] + (BLACK[c] - CHAR[c]) * t) for c in range(3)) + (255,))
    img = g.resize((w, h))
    # warm gold glow
    gl = Image.new("RGBA", (w // 8, h // 8), GOLD + (0,))
    gd = ImageDraw.Draw(gl)
    cx, cy, r = glow[0] * w / 8, glow[1] * h / 8, 70
    gd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=ga(40))
    img.alpha_composite(gl.filter(ImageFilter.GaussianBlur(40)).resize((w, h), Image.BICUBIC))
    if veins:  # silk / marble-like gold strands
        rnd = random.Random(seed)
        vl = Image.new("RGBA", (w // 2, h // 2), GOLD + (0,))
        vd = ImageDraw.Draw(vl)
        for k in range(7):
            amp, freq, ph = rnd.uniform(40, 140), rnd.uniform(0.002, 0.006), rnd.uniform(0, 6)
            base = rnd.uniform(0.55, 1.0) * h / 2
            pts = [(x, base + amp * math.sin(x * freq + ph) - x * rnd.uniform(0.2, 0.5)) for x in range(0, w // 2, 6)]
            vd.line(pts, fill=ga(rnd.randint(18, 45)), width=rnd.choice([1, 2, 3]))
        img.alpha_composite(vl.filter(ImageFilter.GaussianBlur(1.5)).resize((w, h), Image.BICUBIC))
    n = Image.effect_noise((w // 2, h // 2), 18).convert("L").resize((w, h))
    img.alpha_composite(Image.merge("RGBA", [n, n, n, Image.new("L", (w, h), 9)]))
    return img


def avatar(img, cx, cy, r):
    p = os.path.join(HERE, "profile.jpg")
    if os.path.exists(p):
        a = Image.open(p).convert("RGBA"); k = min(a.size); a = a.crop(((a.width - k) // 2, (a.height - k) // 2, (a.width + k) // 2, (a.height + k) // 2))
        a = a.resize((int(2 * r * S), int(2 * r * S)), Image.LANCZOS)
        m = Image.new("L", a.size, 0); ImageDraw.Draw(m).ellipse([0, 0, a.width - 1, a.height - 1], fill=255)
        img.paste(a, (int((cx - r) * S), int((cy - r) * S)), m)
    else:
        d = ImageDraw.Draw(img); d.ellipse([(cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S], fill=GOLD + (255,))
        f = F(SERIF_B, r * 0.95); t = "WE"; w = d.textlength(t, font=f) / S
        d.text(((cx - w / 2) * S, (cy - r * 0.62) * S), t, font=f, fill=BLACK + (255,))
    d = ImageDraw.Draw(img); d.ellipse([(cx - r - 4) * S, (cy - r - 4) * S, (cx + r + 4) * S, (cy + r + 4) * S], outline=GOLD + (255,), width=3 * S)


def topbar(d, idx, total, brand, img=None):
    y = 130; r = 38
    if img is not None: avatar(img, M + r, y, r); d = ImageDraw.Draw(img)
    b = brand.upper() if brand and not brand.startswith("@yourhandle") else ""
    if b: tracked(d, b, F(SANS_SB, 30), y - 20, iv(235), track=5, center=False, x=M + 2 * r + 30)
    d.line([(M * S, (y + 70) * S), ((W - M) * S, (y + 70) * S)], fill=(60, 52, 36, 255), width=1 * S)


def swipe(d, y, label=None):
    x0, x1, cy = M, M + 230, y + 14
    d.line([(x0 * S, cy * S), ((x1 - 6) * S, cy * S)], fill=GOLD + (255,), width=10 * S)
    d.line([((x1 - 46) * S, (cy - 40) * S), (x1 * S, cy * S), ((x1 - 46) * S, (cy + 40) * S)], fill=GOLD + (255,), width=10 * S, joint="curve")


def kicker(d, text, y, col=None, x=M):
    d.line([(x * S, (y + 15) * S), ((x + 48) * S, (y + 15) * S)], fill=col or ga(255), width=2 * S)
    tracked(d, text, F(SANS_SB, 24), y, col or ga(255), track=6, center=False, x=x + 68)


def hook(c, total, brand, seed):
    img = bg(seed, glow=(0.9, 0.05)); d = ImageDraw.Draw(img)
    topbar(d, 1, total, brand, img); d = ImageDraw.Draw(img)
    global CUR
    CUR = img
    hi = c.get("hook_img")
    if hi:
        hi = [hi] if isinstance(hi, str) else hi
        x = M + 140
        for h in hi: pic(h, x, 470, 280 if len(hi) == 1 else 230); x += 300
        d = ImageDraw.Draw(img)
    f, ls, s = fit(d, c["q"], SERIF_B, W - 2 * M, 620, 112, lh=1.08)
    y = lines(d, ls, f, s, 700, iv(), lh=1.08)
    f2, ls2, s2 = fit(d, c["a"], SERIF_I, W - 2 * M, 200, 60, lh=1.2)
    y = lines(d, ls2, f2, s2, y + 50, ga(255), lh=1.2)
    swipe(d, H - 260)
    return img


# ---------- diagrams ----------
def mx(col, a, base=(19, 19, 19)):
    """Solid colour = col at alpha a over the dark background (PIL draw doesn't blend)."""
    return tuple(int(base[i] + (col[i] - base[i]) * a / 255) for i in range(3)) + (255,)


VX0, VX1, VY0, VY1 = M, W - M - 40, 860, 1600
CUR = None
IMGD = os.path.join(HERE, "img")


def pic(name, cx, cy, size):
    p = os.path.join(IMGD, name + ".png")
    if not name or not os.path.exists(p) or CUR is None: return
    im = Image.open(p).convert("RGBA"); k = size * S / max(im.size)
    im = im.resize((int(im.width * k), int(im.height * k)), Image.LANCZOS)
    sh = Image.new("RGBA", (im.width + 80 * S, im.height + 80 * S), (0, 0, 0, 0))
    a = im.split()[3].point(lambda v: v * 0.55); blk = Image.new("RGBA", im.size, (0, 0, 0, 255)); blk.putalpha(a)
    sh.paste(blk, (40 * S, 52 * S), blk); sh = sh.filter(ImageFilter.GaussianBlur(14 * S))
    CUR.alpha_composite(sh, (int(cx * S - im.width / 2 - 40 * S), int(cy * S - im.height / 2 - 40 * S)))
    CUR.alpha_composite(im, (int(cx * S - im.width / 2), int(cy * S - im.height / 2)))     # visual zone (keeps clear of TikTok's right rail)
DIM = (120, 112, 98, 255)


def ctext(d, t, f, cx, y, col):
    w = d.textlength(t, font=f) / S
    d.text(((cx - w / 2) * S, y * S), t, font=f, fill=col)


def wrapc(d, t, f, cx, y, col, maxw, lh):
    for ln in wrap(d, t, f, maxw):
        ctext(d, ln, f, cx, y, col); y += lh
    return y


def tag(d, text="EXAMPLE"):
    f = F(SANS_SB, 20); w = sum(d.textlength(c, font=f) / S for c in text) + 4 * (len(text) - 1)
    x = VX1 - w - 30
    yb = VY1 + 20
    d.rounded_rectangle([x * S, yb * S, (VX1) * S, (yb + 44) * S], 22 * S, outline=mx(GOLD, 160), width=1 * S)
    tracked(d, text, f, yb + 12, mx(GOLD, 230), track=4, center=False, x=x + 15)


def v_flow(d, v):
    st = [x if isinstance(x, list) else [x, None] for x in v["steps"]]; n = len(st); h = 150; gap = 50
    tot = n * h + (n - 1) * gap; y = VY0 + (VY1 - VY0 - tot) / 2
    f = F(SANS_SB, 34)
    for i, (t, im) in enumerate(st):
        last = i == n - 1
        d.rounded_rectangle([VX0 * S, y * S, VX1 * S, (y + h) * S], 22 * S,
                            fill=mx(GOLD, 255) if last else mx(IVORY, 14), outline=None if last else mx(GOLD, 120), width=2 * S)
        if im: pic(im, VX0 + 80, y + h / 2, 112)
        else:
            d.ellipse([(VX0 + 54) * S, (y + h / 2 - 26) * S, (VX0 + 106) * S, (y + h / 2 + 26) * S], outline=BLACK + (255,) if last else mx(GOLD, 255), width=2 * S)
            ctext(d, str(i + 1), F(SANS_SB, 26), VX0 + 80, y + h / 2 - 17, BLACK + (255,) if last else mx(GOLD, 255))
        d = ImageDraw.Draw(CUR)
        ls = wrap(d, t, f, VX1 - VX0 - 190); yy = y + h / 2 - len(ls) * 22
        for ln in ls:
            d.text(((VX0 + 160) * S, yy * S), ln, font=f, fill=BLACK + (255,) if last else mx(IVORY, 255)); yy += 44
        if not last:
            cx = VX0 + 80; d.line([(cx * S, (y + h + 8) * S), (cx * S, (y + h + gap - 8) * S)], fill=mx(GOLD, 200), width=2 * S)
            d.line([((cx - 10) * S, (y + h + gap - 20) * S), (cx * S, (y + h + gap - 8) * S), ((cx + 10) * S, (y + h + gap - 20) * S)], fill=mx(GOLD, 200), width=2 * S)
        y += h + gap


def v_vs(d, v):
    (lt, lv), (rt, rv) = v["left"][:2], v["right"][:2]
    li, ri = (v["left"][2:] or [None])[0], (v["right"][2:] or [None])[0]
    mid = (VX0 + VX1) / 2; cw = (VX1 - VX0 - 40) / 2; y0, y1 = VY0 + 40, VY1 - 40
    d.rounded_rectangle([VX0 * S, y0 * S, (VX0 + cw) * S, y1 * S], 26 * S, outline=mx(IVORY, 70), width=2 * S)
    d.rounded_rectangle([(VX1 - cw) * S, y0 * S, VX1 * S, y1 * S], 26 * S, fill=mx(GOLD, 255))
    for cx, t, val, col, sub in ((VX0 + cw / 2, lt, lv, mx(IVORY, 255), mx(IVORY, 150)), (VX1 - cw / 2, rt, rv, BLACK + (255,), (70, 55, 20, 255))):
        tracked(d, t.upper(), F(SANS_SB, 24), y0 + 70, sub, track=4, center=False, x=cx - (sum(d.textlength(c, font=F(SANS_SB, 24)) / S for c in t.upper()) + 4 * (len(t) - 1)) / 2)
        im = li if cx < mid else ri
        top = y0 + 120
        if im: pic(im, cx, top + 95, 190); top += 210
        f, ls, sz = fit(d, val, SERIF_B, cw - 60, y1 - top - 40, 96 if not im else 72, lo=34, lh=1.1)
        yy = (top + y1) / 2 - len(ls) * sz * 1.1 / 2
        for ln in ls: ctext(d, ln, f, cx, yy, col); yy += sz * 1.1
    r = 44; d.ellipse([(mid - r) * S, ((y0 + y1) / 2 - r) * S, (mid + r) * S, ((y0 + y1) / 2 + r) * S], fill=BLACK + (255,), outline=mx(GOLD, 255), width=2 * S)
    ctext(d, "VS", F(SANS_SB, 26), mid, (y0 + y1) / 2 - 17, mx(GOLD, 255))
    if v.get("example"): tag(d)


def v_receipt(d, v):
    rows = v["rows"]; rw = 560; x0 = (VX0 + VX1) / 2 - rw / 2; x1 = x0 + rw
    h = 150 + 66 * len(rows) + (110 if v.get("total") else 0); y0 = VY0 + (VY1 - VY0 - h) / 2; y1 = y0 + h
    paper = (246, 242, 233, 255); ink = (30, 28, 24, 255)
    pts = [(x0, y0), (x1, y0), (x1, y1)]
    k = 14; xs = x1
    while xs > x0: pts.append((xs - k / 2, y1 - 12)); xs -= k; pts.append((max(xs, x0), y1))
    pts.append((x0, y0)); d.polygon([(px * S, py * S) for px, py in pts], fill=paper)
    tracked(d, v.get("title", "RECEIPT").upper(), F(SANS_SB, 24), y0 + 45, ink, track=6, center=False, x=x0 + 40)
    y = y0 + 110; f = F(SANS, 32)
    for it, pr in rows:
        d.text(((x0 + 40) * S, y * S), it, font=f, fill=ink)
        w = d.textlength(pr, font=f) / S; d.text(((x1 - 40 - w) * S, y * S), pr, font=f, fill=ink); y += 66
    if v.get("total"):
        for xx in range(int(x0 + 40), int(x1 - 40), 14): d.line([(xx * S, (y + 10) * S), ((xx + 7) * S, (y + 10) * S)], fill=ink, width=1 * S)
        t, pr = v["total"]; fb = F(SANS_SB, 36)
        d.text(((x0 + 40) * S, (y + 35) * S), t, font=fb, fill=ink)
        w = d.textlength(pr, font=fb) / S; d.text(((x1 - 40 - w) * S, (y + 35) * S), pr, font=fb, fill=(150, 110, 10, 255))
    if v.get("example", True): tag(d)


def v_check(d, v):
    items = v["items"]; n = len(items); rh = 120; y = VY0 + (VY1 - VY0 - n * rh) / 2; f = F(SANS_SB, 36)
    for ok, t in items:
        d.rounded_rectangle([VX0 * S, (y + 18) * S, VX1 * S, (y + rh - 18) * S], 20 * S, fill=mx(IVORY, 10), outline=mx(IVORY, 40), width=1 * S)
        cx, cy = VX0 + 60, y + rh / 2
        if ok:
            d.ellipse([(cx - 26) * S, (cy - 26) * S, (cx + 26) * S, (cy + 26) * S], fill=mx(GOLD, 255))
            d.line([((cx - 12) * S, cy * S), ((cx - 3) * S, (cy + 10) * S), ((cx + 13) * S, (cy - 10) * S)], fill=BLACK + (255,), width=4 * S, joint="curve")
        else:
            d.ellipse([(cx - 26) * S, (cy - 26) * S, (cx + 26) * S, (cy + 26) * S], outline=mx(IVORY, 110), width=2 * S)
            d.line([((cx - 10) * S, (cy - 10) * S), ((cx + 10) * S, (cy + 10) * S)], fill=mx(IVORY, 140), width=3 * S)
            d.line([((cx - 10) * S, (cy + 10) * S), ((cx + 10) * S, (cy - 10) * S)], fill=mx(IVORY, 140), width=3 * S)
        d.text(((VX0 + 110) * S, (cy - 22) * S), t, font=f, fill=mx(IVORY, 255) if ok else mx(IVORY, 140))
        y += rh


def v_big(d, v):
    cy = (VY0 + VY1) / 2
    f, ls, sz = fit(d, v["text"], SERIF_B, VX1 - VX0, 330, 260, lo=80, lh=1.0)
    y = cy - len(ls) * sz / 2 - 60
    for ln in ls: ctext(d, ln, f, (VX0 + VX1) / 2, y, mx(GOLD, 255)); y += sz
    d.line([(((VX0 + VX1) / 2 - 60) * S, (y + 30) * S), (((VX0 + VX1) / 2 + 60) * S, (y + 30) * S)], fill=mx(IVORY, 90), width=2 * S)
    wrapc(d, v["sub"], F(SANS_SB, 34), (VX0 + VX1) / 2, y + 60, mx(IVORY, 200), VX1 - VX0 - 80, 48)
    if v.get("example"): tag(d)


def v_split(img, d, v):
    parts = v["parts"]; tot = sum(p for _, p in parts); cx, cy, r = VX0 + 220, (VY0 + VY1) / 2, 200
    cols = [GOLD, (230, 214, 170), (120, 96, 40), (90, 90, 90)]
    a0 = -90
    for i, (lab, p) in enumerate(parts):
        a1 = a0 + 360 * p / tot
        d.pieslice([(cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S], a0, a1, fill=cols[i % 4] + (255,))
        a0 = a1
    d.ellipse([(cx - r * 0.58) * S, (cy - r * 0.58) * S, (cx + r * 0.58) * S, (cy + r * 0.58) * S], fill=(20, 20, 20, 255))
    y = cy - len(parts) * 90 / 2
    for i, (lab, p) in enumerate(parts):
        x = cx + r + 70
        d.rounded_rectangle([x * S, (y + 14) * S, (x + 34) * S, (y + 48) * S], 8 * S, fill=cols[i % 4] + (255,))
        d.text(((x + 56) * S, y * S), f"{round(100 * p / tot)}%", font=F(SERIF_B, 48), fill=mx(IVORY, 255))
        d.text(((x + 56) * S, (y + 56) * S), lab, font=F(SANS, 26), fill=mx(IVORY, 170))
        y += 100
    if v.get("example", True): tag(d)


def v_timeline(d, v):
    ev = v["events"]; n = len(ev); x = VX0 + 60; y0 = VY0 + 60; step = (VY1 - VY0 - 120) / max(n - 1, 1)
    d.line([(x * S, y0 * S), (x * S, (y0 + step * (n - 1)) * S)], fill=mx(GOLD, 150), width=2 * S)
    for i, e in enumerate(ev):
        yr, t = e[0], e[1]; im = e[2] if len(e) > 2 else None
        y = y0 + step * i; r = 16 if i < n - 1 else 22
        if im: pic(im, VX1 - 90, y, 140); d = ImageDraw.Draw(CUR)
        d.ellipse([(x - r) * S, (y - r) * S, (x + r) * S, (y + r) * S], fill=mx(GOLD, 255))
        d.text(((x + 60) * S, (y - 44) * S), yr, font=F(SERIF_B, 56), fill=mx(GOLD, 255))
        d.text(((x + 60) * S, (y + 22) * S), t, font=F(SANS, 32), fill=mx(IVORY, 200))


def v_notify(d, v):
    pw, ph = 470, 560; x0 = (VX0 + VX1) / 2 - pw / 2; y0 = VY0 + 10
    d.rounded_rectangle([x0 * S, y0 * S, (x0 + pw) * S, (y0 + ph + 60) * S], 60 * S, outline=mx(IVORY, 120), width=3 * S)
    d.rounded_rectangle([(x0 + pw / 2 - 60) * S, (y0 + 22) * S, (x0 + pw / 2 + 60) * S, (y0 + 50) * S], 14 * S, fill=mx(IVORY, 60))
    ctext(d, v.get("time", "9:41"), F(SANS_SB, 64), x0 + pw / 2, y0 + 90, mx(IVORY, 220))
    y = y0 + 210
    for app, msg in v["cards"]:
        d.rounded_rectangle([(x0 + 24) * S, y * S, (x0 + pw - 24) * S, (y + 140) * S], 26 * S, fill=mx(IVORY, 235))
        d.text(((x0 + 50) * S, (y + 18) * S), app.upper(), font=F(SANS_SB, 20), fill=(120, 100, 60, 255))
        yy = y + 52
        for ln in wrap(d, msg, F(SANS_SB, 26), pw - 110)[:2]:
            d.text(((x0 + 50) * S, yy * S), ln, font=F(SANS_SB, 26), fill=BLACK + (255,)); yy += 34
        y += 160


def v_cal(d, v):
    hi = set(v.get("hi", [])); mark = v.get("mark"); cols = 7; cw = (VX1 - VX0) / cols; ch = 78
    y = VY0 + 40
    tracked(d, v.get("title", "").upper(), F(SANS_SB, 26), y, mx(GOLD, 255), track=5, center=False, x=VX0); y += 70
    for i, dn in enumerate("MTWTFSS"): ctext(d, dn, F(SANS_SB, 22), VX0 + cw * (i + .5), y, mx(IVORY, 110))
    y += 50
    for dnum in range(1, v.get("days", 31) + 1):
        i = (dnum - 1 + v.get("start", 0)); cx = VX0 + cw * (i % 7 + .5); cy = y + ch * (i // 7)
        if dnum == mark:
            d.ellipse([(cx - 32) * S, (cy - 8) * S, (cx + 32) * S, (cy + 56) * S], fill=mx(GOLD, 255)); col = BLACK + (255,)
        elif dnum in hi:
            d.ellipse([(cx - 32) * S, (cy - 8) * S, (cx + 32) * S, (cy + 56) * S], outline=mx(GOLD, 200), width=2 * S); col = mx(IVORY, 255)
        else: col = mx(IVORY, 120)
        ctext(d, str(dnum), F(SANS_SB, 28), cx, cy + 6, col)
    if v.get("note"):
        rows = (v.get("days", 31) + v.get("start", 0) + 6) // 7
        wrapc(d, v["note"], F(SANS_SB, 28), (VX0 + VX1) / 2, y + rows * ch + 20, mx(GOLD, 255), VX1 - VX0, 40)


def visual(img, d, v):
    global CUR
    if not v: return
    CUR = img
    global VY0
    VY0 = 860
    hero = v.get("img")
    if hero:
        hero = [hero] if isinstance(hero, str) else hero
        n = len(hero); sz = 230 if n == 1 else 190; gap = 60
        x = (VX0 + VX1) / 2 - (n * sz + (n - 1) * gap) / 2
        for h in hero: pic(h, x + sz / 2, VY0 + sz / 2, sz); x += sz + gap
        VY0 = VY0 + sz + 50
    d = ImageDraw.Draw(img)
    t = v["t"]
    if t == "split": v_split(img, d, v)
    else: {"flow": v_flow, "vs": v_vs, "receipt": v_receipt, "check": v_check, "big": v_big,
           "timeline": v_timeline, "notify": v_notify, "cal": v_cal}[t](d, v)


def idea(n, head, body, total, brand, seed, em=None, vis=None):
    img = bg(seed + n, glow=(0.85 if n % 2 else 0.15, 0.08)); d = ImageDraw.Draw(img)
    topbar(d, n, total, brand, img); d = ImageDraw.Draw(img)
    if not vis:
        ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
        fn = F(SERIF_B, 400); t = f"{n - 1:02d}"; w = d.textlength(t, font=fn) / S
        ImageDraw.Draw(ov).text(((W - M - w + 20) * S, 330 * S), t, font=fn, fill=ga(34))
        img.alpha_composite(ov); d = ImageDraw.Draw(img)
        kicker(d, f"POINT {n - 1:02d}", 820)
        fh, lh_, sh = fit(d, head, SERIF_SB, W - 2 * M, 400, 92, lh=1.1)
        y = lines(d, lh_, fh, sh, 900, iv(), lh=1.1)
        fb, lb, sb = fit(d, body, SANS, W - 2 * M - 60, 320, 42, lh=1.5)
        lines(d, lb, fb, sb, y + 50, iv(185), lh=1.5)
    else:
        kicker(d, f"POINT {n - 1:02d}", 300)
        fh, lh_, sh = fit(d, head, SERIF_SB, W - 2 * M, 270, 84, lh=1.1)
        y = lines(d, lh_, fh, sh, 370, iv(), lh=1.1)
        fb, lb, sb = fit(d, body, SANS, W - 2 * M - 40, 900 - y - 60, 40, lo=28, lh=1.45)
        lines(d, lb, fb, sb, y + 30, iv(185), lh=1.45)
        visual(img, d, vis)
    swipe(d, H - 260)
    return img


def takeaway(text, total, brand, seed):
    img = bg(seed + 50, glow=(0.5, 0.2)); d = ImageDraw.Draw(img)
    topbar(d, total - 1, total, brand, img); d = ImageDraw.Draw(img)
    top, bot = 560, H - 520
    d.rounded_rectangle([M * S, top * S, (W - M) * S, bot * S], 28 * S, fill=IVORY + (255,))
    kicker(d, "THE TAKEAWAY", top + 90, col=(150, 115, 20, 255), x=M + 70)
    global CUR
    CUR = img; pic("light_bulb", W - M - 90, top + 20, 150); d = ImageDraw.Draw(img)
    f, ls, s = fit(d, text, SERIF_SB, W - 2 * M - 140, bot - top - 300, 72, lh=1.2)
    lines(d, ls, f, s, top + 190, BLACK + (255,), lh=1.2, x=M + 70)
    tracked(d, "SAVE THIS FOR LATER", F(SANS_SB, 22), bot - 110, (110, 100, 85, 255), track=5, center=False, x=M + 70)
    return img


def final(c, total, brand, seed):
    img = bg(seed + 99, glow=(0.5, 0.3)); d = ImageDraw.Draw(img)
    topbar(d, total, total, brand, img); d = ImageDraw.Draw(img)
    kicker(d, (c["series"] or "New lesson every day").upper(), 640)
    f, ls, s = fit(d, "Serious about money?", SERIF_B, W - 2 * M, 400, 118, lh=1.05)
    y = lines(d, ls, f, s, 720, iv(), lh=1.05)
    f2, ls2, s2 = fit(d, "Follow to learn more.", SERIF_I, W - 2 * M, 200, 76, lh=1.15)
    y = lines(d, ls2, f2, s2, y + 20, ga(255), lh=1.15)
    bw, bh, by = 420, 116, y + 90
    d.rounded_rectangle([M * S, by * S, (M + bw) * S, (by + bh) * S], 58 * S, fill=ga(255))
    fb = F(SANS_SB, 36); t = "FOLLOW"; w = sum(d.textlength(ch, font=fb) / S for ch in t) + 6 * (len(t) - 1)
    tracked(d, t, fb, by + 36, BLACK + (255,), track=6, center=False, x=M + (bw - w) / 2)
    return img


def save(img, path):
    img.convert("RGB").resize((W, H), Image.LANCZOS).save(path, quality=95, subsampling=0)


def main():
    data = json.load(open(os.path.join(HERE, "content.json"), encoding="utf-8"))
    brand, cta = data.get("brand", ""), data.get("cta", "Follow to be rich 📈")
    only = int(sys.argv[1]) if len(sys.argv) > 1 else None
    for i, c in enumerate(data["carousels"], 1):
        if only and i != only: continue
        total = len(c["slides"]) + 3
        out = os.path.join(HERE, "output", f"post-{i:02d}"); os.makedirs(out, exist_ok=True)
        imgs = [hook(c, total, brand, i)]
        vis = c.get("visuals") or [None] * len(c["slides"])
        imgs += [idea(n, h, b, total, brand, i, None, vis[n - 2] if n - 2 < len(vis) else None)
                 for n, (h, b) in enumerate(c["slides"], 2)]
        imgs += [takeaway(c["takeaway"], total, brand, i), final(c, total, brand, i)]
        for k, im in enumerate(imgs, 1): save(im, os.path.join(out, f"{k:02d}.jpg"))
        cap = c["caption"] + "\n\n" + cta
        if c.get("nfa"): cap += "\nNot financial advice. Education only."
        cap += "\n\n" + " ".join(c["hashtags"][:6])
        open(os.path.join(out, "caption.txt"), "w", encoding="utf-8").write(cap + "\n")
        print(f"post-{i:02d}: {len(imgs)} slides")


if __name__ == "__main__":
    main()
