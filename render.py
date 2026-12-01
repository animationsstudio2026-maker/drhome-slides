"""
TikTok carousel generator v2 - turns content.json into polished slides.
Free, offline, no AI.   Run:  python render.py        (all days)
                              python render.py 5      (just day 5)
Output: output/day-01/01.jpg ... + caption.txt

Requires: pip install pillow
"""
import json, os, sys, random
from PIL import Image, ImageDraw, ImageFont, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
S = 2                       # supersampling: draw at 2x, downscale = crisp edges
W, H = 1080, 1920           # final size, TikTok full-screen 9:16
MARGIN = 100
F_BOLD = os.path.join(HERE, "fonts", "Poppins-Bold.ttf")
F_MED = os.path.join(HERE, "fonts", "Poppins-Medium.ttf")
F_EMOJI = os.path.join(HERE, "fonts", "NotoColorEmoji.ttf")

THEMES = [  # top, bottom, text, accent, card, muted, blob
    dict(top="#FFF6EC", bot="#FFE3CC", fg="#2B1D14", acc="#FF6B35", card="#FFFFFF", muted="#6B5B50", blob="#FFC9A3"),
    dict(top="#EAFBF5", bot="#C9F0E2", fg="#0F2E25", acc="#0FA37F", card="#FFFFFF", muted="#4A6B61", blob="#9FE3CB"),
    dict(top="#1B2140", bot="#0D1127", fg="#FFFFFF", acc="#FFCB47", card="#252C52", muted="#B9C0E0", blob="#3B4690"),
    dict(top="#FFF0F5", bot="#FFD6E6", fg="#3A1426", acc="#E8457C", card="#FFFFFF", muted="#7A5566", blob="#FFB3CE"),
    dict(top="#EEF3FF", bot="#D3E0FF", fg="#121A3D", acc="#3D63F5", card="#FFFFFF", muted="#525C80", blob="#A9BEFF"),
]


def hexrgb(h, a=255):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) + (a,)


def F(path, size):
    return ImageFont.truetype(path, int(size * S))


def emoji_img(ch, size):
    """Noto emoji renders only at 109px; render then scale."""
    f = ImageFont.truetype(F_EMOJI, 109)
    im = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
    ImageDraw.Draw(im).text((10, 10), ch, font=f, embedded_color=True)
    im = im.crop(im.getbbox())
    k = size * S / max(im.size)
    return im.resize((int(im.width * k), int(im.height * k)), Image.LANCZOS)


def wrap(d, text, fnt, max_w):
    words, lines, line = text.split(), [], ""
    for w in words:
        t = (line + " " + w).strip()
        if d.textlength(t, font=fnt) <= max_w * S:
            line = t
        else:
            if line:
                lines.append(line)
            line = w
    return lines + ([line] if line else [])


def fit(d, text, path, max_w, max_h, start, minimum=36, lh=1.12):
    size = start
    while size > minimum:
        f = F(path, size)
        lines = wrap(d, text, f, max_w)
        if len(lines) * size * lh <= max_h:
            return f, lines, size
        size -= 3
    f = F(path, minimum)
    return f, wrap(d, text, f, max_w), minimum


def text_center(d, lines, f, size, y, color, lh=1.12, x_center=W / 2):
    for ln in lines:
        w = d.textlength(ln, font=f) / S
        d.text(((x_center - w / 2) * S, y * S), ln, font=f, fill=color)
        y += size * lh
    return y


def shadow_box(img, box, radius, fill, blur=28, offset=14, alpha=60):
    x0, y0, x1, y1 = [v * S for v in box]
    sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([x0, y0 + offset * S, x1, y1 + offset * S],
                                         radius * S, fill=(0, 0, 0, alpha))
    sh = sh.filter(ImageFilter.GaussianBlur(blur * S))
    img.alpha_composite(sh)
    ImageDraw.Draw(img).rounded_rectangle([x0, y0, x1, y1], radius * S, fill=fill)


def background(t, seed):
    w, h = W * S, H * S
    top, bot = hexrgb(t["top"]), hexrgb(t["bot"])
    grad = Image.new("RGBA", (1, 256))
    for i in range(256):
        grad.putpixel((0, i), tuple(int(top[c] + (bot[c] - top[c]) * i / 255) for c in range(3)) + (255,))
    img = grad.resize((w, h))
    # soft blobs
    rnd = random.Random(seed)
    blobs = Image.new("RGBA", (w // 4, h // 4), hexrgb(t["blob"], 0))
    bd = ImageDraw.Draw(blobs)
    for _ in range(3):
        r = rnd.randint(110, 190)
        cx, cy = rnd.randint(0, w // 4), rnd.choice([rnd.randint(0, 200), rnd.randint(h // 4 - 200, h // 4)])
        bd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=hexrgb(t["blob"], 150))
    blobs = blobs.filter(ImageFilter.GaussianBlur(60)).resize((w, h), Image.BICUBIC)
    img.alpha_composite(blobs)
    # light grain for a printed, non-flat look
    noise = Image.effect_noise((w // 2, h // 2), 18).convert("L").resize((w, h))
    grain = Image.merge("RGBA", [noise, noise, noise, Image.new("L", (w, h), 10)])
    img.alpha_composite(grain)
    return img


def progress(d, t, idx, total):
    seg_w, gap, y = 92, 10, 120
    x = (W - (total * seg_w + (total - 1) * gap)) / 2
    for i in range(total):
        c = hexrgb(t["acc"]) if i <= idx else hexrgb(t["fg"], 40)
        d.rounded_rectangle([x * S, y * S, (x + seg_w) * S, (y + 10) * S], 5 * S, fill=c)
        x += seg_w + gap


def pill(img, d, text, cx, y, t, size=34, filled=True, pad=(34, 16)):
    f = F(F_BOLD, size)
    w = d.textlength(text, font=f) / S
    box = [cx - w / 2 - pad[0], y, cx + w / 2 + pad[0], y + size * 1.4 + pad[1] * 2]
    if filled:
        d.rounded_rectangle([v * S for v in box], 999, fill=hexrgb(t["acc"]))
        col = hexrgb(t["card"]) if t["card"] != "#FFFFFF" or t["fg"] != "#FFFFFF" else hexrgb("#FFFFFF")
        col = hexrgb("#FFFFFF") if t["fg"] != "#FFFFFF" else hexrgb("#141833")
    else:
        d.rounded_rectangle([v * S for v in box], 999, outline=hexrgb(t["fg"], 90), width=3 * S)
        col = hexrgb(t["fg"])
    d.text(((cx - w / 2) * S, (y + pad[1] + size * 0.05) * S), text, font=f, fill=col)
    return box


def footer(img, d, t, handle):
    f = F(F_MED, 32)
    msg = f"{handle}  •  Follow for more"
    w = d.textlength(msg, font=f) / S
    d.text(((W - w) / 2 * S, (H - 400) * S), msg, font=f, fill=hexrgb(t["muted"]))


def hook_slide(c, t, total, handle, seed):
    img = background(t, seed)
    d = ImageDraw.Draw(img)
    progress(d, t, 0, total)
    # tilted "save this" sticker
    st = Image.new("RGBA", (420 * S, 120 * S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(st)
    sd.rounded_rectangle([0, 0, 400 * S, 96 * S], 999, fill=hexrgb(t["fg"]))
    fs = F(F_BOLD, 34)
    txt = "SAVE THIS ONE"
    tw = sd.textlength(txt, font=fs)
    sd.text(((400 * S - tw) / 2, 22 * S), txt, font=fs, fill=hexrgb(t["top"]))
    st = st.rotate(5, expand=True, resample=Image.BICUBIC)
    img.alpha_composite(st, (int((W - 470) * S), int(210 * S)))
    # emoji in a card circle
    cx, cy, r = W / 2, 500, 135
    shadow_box(img, [cx - r, cy - r, cx + r, cy + r], r, hexrgb(t["card"]), blur=30, offset=16, alpha=55)
    e = emoji_img(c.get("emoji", "✨"), 150)
    img.alpha_composite(e, (int(cx * S - e.width / 2), int(cy * S - e.height / 2)))
    # headline with marker highlight on last line
    f, lines, s = fit(d, c["hook"], F_BOLD, W - 2 * MARGIN, 560, 118)
    y = 720
    for i, ln in enumerate(lines):
        w = d.textlength(ln, font=f) / S
        if i == len(lines) - 1:
            hl = Image.new("RGBA", img.size, (0, 0, 0, 0))
            ImageDraw.Draw(hl).rounded_rectangle(
                [((W - w) / 2 - 18) * S, (y + s * 0.45) * S, ((W + w) / 2 + 18) * S, (y + s * 1.08) * S],
                14 * S, fill=hexrgb(t["acc"], 120 if t["fg"] != "#FFFFFF" else 80))
            img.alpha_composite(hl)
        d.text(((W - w) / 2 * S, y * S), ln, font=f, fill=hexrgb(t["fg"]))
        y += s * 1.12
    if c.get("sub"):
        fs2, ls2, ss2 = fit(d, c["sub"], F_MED, W - 2 * MARGIN, 140, 50)
        y = text_center(d, ls2, fs2, ss2, y + 40, hexrgb(t["acc"]))
    pill(img, d, f"SWIPE FOR ALL {len(c['tips'])}", W / 2, 1390, t, size=38)
    footer(img, d, t, handle)
    return img


def tip_slide(n, title, body, t, idx, total, handle, seed):
    img = background(t, seed + n)
    d = ImageDraw.Draw(img)
    progress(d, t, idx, total)
    # giant ghost number
    fg_num = F(F_BOLD, 420)
    num = f"{n:02d}"
    w = d.textlength(num, font=fg_num) / S
    d.text(((W - w) / 2 * S, 150 * S), num, font=fg_num, fill=hexrgb(t["acc"], 45))
    # measure content to size the card
    inner = W - 2 * MARGIN - 100
    ft, lt, st = fit(d, title, F_BOLD, inner, 300, 84)
    fb, lb, sb = fit(d, body, F_MED, inner, 380, 50, lh=1.35)
    card_h = 96 + 120 + len(lt) * st * 1.12 + 50 + len(lb) * sb * 1.35 + 80
    top = max(520, 900 - card_h / 2)
    box = [MARGIN - 10, top, W - MARGIN + 10, top + card_h]
    shadow_box(img, box, 48, hexrgb(t["card"]))
    # number badge
    bx, by, br = W / 2, top + 80 + 50, 52
    d.ellipse([(bx - br) * S, (by - br) * S, (bx + br) * S, (by + br) * S], fill=hexrgb(t["acc"]))
    fn = F(F_BOLD, 54)
    bb = d.textbbox((0, 0), str(n), font=fn)
    d.text((bx * S - (bb[2] - bb[0]) / 2 - bb[0], by * S - (bb[3] - bb[1]) / 2 - bb[1]), str(n), font=fn,
           fill=hexrgb("#FFFFFF") if t["fg"] != "#FFFFFF" else hexrgb("#141833"))
    y = text_center(d, lt, ft, st, top + 80 + 130, hexrgb(t["fg"]))
    d.rounded_rectangle([(W / 2 - 50) * S, (y + 30) * S, (W / 2 + 50) * S, (y + 38) * S], 4 * S, fill=hexrgb(t["acc"], 160))
    text_center(d, lb, fb, sb, y + 72, hexrgb(t["muted"]), lh=1.35)
    if idx == total - 2:
        pill(img, d, "ONE MORE TIP", W / 2, top + card_h + 70, t, size=36, filled=False)
    footer(img, d, t, handle)
    return img


def cta_slide(c, t, total, handle, cta, seed):
    img = background(t, seed + 99)
    d = ImageDraw.Draw(img)
    progress(d, t, total - 1, total)
    # profile "avatar"
    cx, cy, r = W / 2, 470, 120
    d.ellipse([(cx - r - 10) * S, (cy - r - 10) * S, (cx + r + 10) * S, (cy + r + 10) * S], fill=hexrgb(t["acc"]))
    shadow_box(img, [cx - r, cy - r, cx + r, cy + r], r, hexrgb(t["card"]), blur=10, offset=0, alpha=0)
    e = emoji_img(c.get("emoji", "✨"), 130)
    img.alpha_composite(e, (int(cx * S - e.width / 2), int(cy * S - e.height / 2)))
    d = ImageDraw.Draw(img)
    fh = F(F_BOLD, 44)
    w = d.textlength(handle, font=fh) / S
    d.text(((W - w) / 2 * S, (cy + r + 40) * S), handle, font=fh, fill=hexrgb(t["fg"]))
    f, lines, s = fit(d, cta["title"], F_BOLD, W - 2 * MARGIN, 420, 104)
    y = text_center(d, lines, f, s, 760, hexrgb(t["fg"]))
    # big follow button with shadow
    bw, bh = 600, 150
    bx0, by0 = (W - bw) / 2, y + 60
    shadow_box(img, [bx0, by0, bx0 + bw, by0 + bh], 75, hexrgb(t["acc"]), blur=24, offset=16, alpha=70)
    d = ImageDraw.Draw(img)
    fb = F(F_BOLD, 64)
    label = "+  Follow"
    w = d.textlength(label, font=fb) / S
    d.text(((W - w) / 2 * S, (by0 + 30) * S), label, font=fb,
           fill=hexrgb("#FFFFFF") if t["fg"] != "#FFFFFF" else hexrgb("#141833"))
    hand = emoji_img("👆", 110)
    img.alpha_composite(hand, (int((bx0 + bw - 70) * S), int((by0 + bh - 20) * S)))
    fs = F(F_MED, 46)
    sub = cta.get("sub", "")
    w = d.textlength(sub, font=fs) / S
    d.text(((W - w) / 2 * S, (by0 + bh + 110) * S), sub, font=fs, fill=hexrgb(t["acc"]))
    fm = F(F_MED, 36)
    row = "Save  •  Share  •  Follow"
    w = d.textlength(row, font=fm) / S
    d.text(((W - w) / 2 * S, (by0 + bh + 190) * S), row, font=fm, fill=hexrgb(t["muted"]))
    return img


def finish(img):
    return img.convert("RGB").resize((W, H), Image.LANCZOS)


def main():
    data = json.load(open(os.path.join(HERE, "content.json"), encoding="utf-8"))
    handle = data.get("handle", "@yourhandle")
    tags = " ".join(data.get("hashtags_base", []))
    cta = data.get("cta", {"title": "Follow for a new hack every day", "sub": "Part 2 drops tomorrow"})
    only = int(sys.argv[1]) if len(sys.argv) > 1 else None
    for i, c in enumerate(data["carousels"], start=1):
        if only and i != only:
            continue
        t = THEMES[(i - 1) % len(THEMES)]
        total = len(c["tips"]) + 2
        folder = os.path.join(HERE, "output", f"day-{i:02d}")
        os.makedirs(folder, exist_ok=True)
        slides = [hook_slide(c, t, total, handle, i)]
        for n, (title, body) in enumerate(c["tips"], start=1):
            slides.append(tip_slide(n, title, body, t, n, total, handle, i))
        slides.append(cta_slide(c, t, total, handle, cta, i))
        for k, s in enumerate(slides, start=1):
            finish(s).save(os.path.join(folder, f"{k:02d}.jpg"), quality=95, subsampling=0)
        ht = " ".join(c.get("hashtags", data.get("hashtags_base", []))[:5])  # TikTok max = 5
        caption = f"{c['caption']}\n\nFollow for more 🔔 New hack every day!\n\n{ht}"
        open(os.path.join(folder, "caption.txt"), "w", encoding="utf-8").write(caption + "\n")
        print(f"day-{i:02d}: {len(slides)} slides")
    print("Done")


if __name__ == "__main__":
    main()
