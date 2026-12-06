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
        if len(ls) * s * lh <= max_h: return f, ls, s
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
    n = Image.effect_noise((w // 2, h // 2), 22).convert("L").resize((w, h))
    img.alpha_composite(Image.merge("RGBA", [n, n, n, Image.new("L", (w, h), 9)]))
    return img


def frame(d, inset=48, a=110):
    d.rectangle([inset * S, inset * S, (W - inset) * S, (H - inset) * S], outline=ga(a), width=2 * S)


def arrow(d, cx, y, length=220, a=255, width=5):
    x0, x1 = cx - length / 2, cx + length / 2
    d.line([(x0 * S, y * S), (x1 * S, y * S)], fill=ga(a), width=width * S)
    d.line([((x1 - 34) * S, (y - 26) * S), (x1 * S, y * S), ((x1 - 34) * S, (y + 26) * S)], fill=ga(a), width=width * S, joint="curve")


def progress(d, idx, total):
    seg, gap, y = 70, 12, 130
    x = (W - (total * seg + (total - 1) * gap)) / 2
    for i in range(total):
        d.line([(x * S, y * S), ((x + seg) * S, y * S)], fill=ga(230) if i <= idx else iv(45), width=3 * S)
        x += seg + gap


EMOJI = "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"


def emoji(img, ch, cx, cy, size):
    """Paste a colour emoji centred at (cx, cy) in layout px. Silently skips if unavailable."""
    if not ch or not os.path.exists(EMOJI): return
    try:
        f = ImageFont.truetype(EMOJI, 109)
        t = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
        ImageDraw.Draw(t).text((80, 80), ch, font=f, embedded_color=True, anchor="mm")
        bb = t.getbbox()
        if not bb: return
        t = t.crop(bb); k = size * S / max(t.size)
        t = t.resize((max(1, int(t.width * k)), max(1, int(t.height * k))), Image.LANCZOS)
        img.alpha_composite(t, (int(cx * S - t.width / 2), int(cy * S - t.height / 2)))
    except Exception:
        pass


def footer(d, brand):
    if brand and not brand.startswith("@yourhandle"):
        tracked(d, brand.upper(), F(SANS_SB, 24), H - 430, iv(120), track=4)


def hook(c, total, brand, seed):
    img = bg(seed, veins=True, glow=(0.8, 0.12)); d = ImageDraw.Draw(img)
    frame(d); progress(d, 0, total)
    emoji(img, c.get("hook_emoji"), W / 2, 300, 110)
    tracked(d, c["label"], F(SANS_SB, 28), 400, ga(255), track=7)
    d.line([((W / 2 - 40) * S, 456 * S), ((W / 2 + 40) * S, 456 * S)], fill=ga(200), width=2 * S)
    f, ls, s = fit(d, c["q"], SERIF_B, W - 2 * M - 20, 470, 104)
    y = lines(d, ls, f, s, 530, iv(), "center", lh=1.12)
    d.line([((W / 2 - 70) * S, (y + 40) * S), ((W / 2 + 70) * S, (y + 40) * S)], fill=ga(255), width=3 * S)
    f2, ls2, s2 = fit(d, c["a"], SERIF_I, W - 2 * M - 40, 260, 66)
    y = lines(d, ls2, f2, s2, y + 90, ga(255), "center", lh=1.2)
    arrow(d, W / 2, y + 110, length=260, width=6)
    tracked(d, "SWIPE", F(SANS_SB, 24), y + 170, iv(150), track=8)
    footer(d, brand)
    return img


def idea(n, head, body, total, brand, seed, em=None):
    img = bg(seed + n, glow=(0.15 if n % 2 else 0.85, 0.1)); d = ImageDraw.Draw(img)
    progress(d, n - 1, total)
    d.text((M * S, 360 * S), f"{n:02d}", font=F(SERIF_B, 120), fill=ga(255))
    d.line([(M * S, 530 * S), ((M + 120) * S, 530 * S)], fill=ga(200), width=3 * S)
    emoji(img, em, W - M - 70, 430, 120)
    fh, lh_, sh = fit(d, head, SERIF_SB, W - 2 * M, 520, 82)
    y = lines(d, lh_, fh, sh, 600, iv(), lh=1.16)
    fb, lb, sb = fit(d, body, SANS, W - 2 * M - 40, 340, 42, lh=1.45)
    lines(d, lb, fb, sb, y + 50, iv(200), lh=1.45)
    arrow(d, W - M - 60, H - 520, length=110, a=180, width=4)
    footer(d, brand)
    return img


def takeaway(text, total, brand, seed):
    img = bg(seed + 50, glow=(0.5, 0.35)); d = ImageDraw.Draw(img)
    progress(d, total - 2, total)
    emoji(img, "💡", W / 2, 430, 100)
    tracked(d, "THE TAKEAWAY", F(SANS_SB, 30), 520, ga(255), track=8)
    f, ls, s = fit(d, text, SERIF_I, W - 2 * M - 100, 520, 74, lh=1.25)
    bh = len(ls) * s * 1.25 + 140
    top = 620
    d.rectangle([(M - 10) * S, top * S, (W - M + 10) * S, (top + bh) * S], outline=ga(200), width=2 * S)
    lines(d, ls, f, s, top + 70, iv(), "center", lh=1.25)
    tracked(d, "SAVE THIS", F(SANS_SB, 26), top + bh + 70, iv(150), track=8)
    footer(d, brand)
    return img


def final(c, total, brand, seed):
    img = bg(seed + 99, veins=True, glow=(0.5, 0.3)); d = ImageDraw.Draw(img)
    frame(d); progress(d, total - 1, total)
    f, ls, s = fit(d, "Follow to learn how money really works.", SERIF_B, W - 2 * M - 40, 420, 92)
    y = lines(d, ls, f, s, 600, iv(), "center", lh=1.15)
    d.line([((W / 2 - 70) * S, (y + 40) * S), ((W / 2 + 70) * S, (y + 40) * S)], fill=ga(255), width=3 * S)
    sub = c["series"] or "New lesson every day"
    fi = F(SERIF_I, 58); w = d.textlength(sub, font=fi) / S
    d.text(((W - w) / 2 * S, (y + 90) * S), sub, font=fi, fill=ga(255))
    bw, bh, by = 460, 120, y + 250
    bx = (W - bw) / 2
    d.rounded_rectangle([bx * S, by * S, (bx + bw) * S, (by + bh) * S], 60 * S, outline=ga(255), width=3 * S)
    fb = F(SANS_SB, 44); t = "+  FOLLOW"; w = d.textlength(t, font=fb) / S
    d.text(((W - w) / 2 * S, (by + 32) * S), t, font=fb, fill=ga(255))
    footer(d, brand)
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
        ems = c.get("emojis") or [None] * len(c["slides"])
        imgs += [idea(n, h, b, total, brand, i, ems[n - 2] if n - 2 < len(ems) else None)
                 for n, (h, b) in enumerate(c["slides"], 2)]
        imgs += [takeaway(c["takeaway"], total, brand, i), final(c, total, brand, i)]
        for k, im in enumerate(imgs, 1): save(im, os.path.join(out, f"{k:02d}.jpg"))
        cap = c["caption"] + "\n\n" + cta
        if c.get("nfa"): cap += "\nNot financial advice. Education only."
        cap += "\n\n" + " ".join(c["hashtags"][:5])
        open(os.path.join(out, "caption.txt"), "w", encoding="utf-8").write(cap + "\n")
        print(f"post-{i:02d}: {len(imgs)} slides")


if __name__ == "__main__":
    main()
