"""Рендер PnL-карточки 1600x900: арт слева, токен, крупный +% и подпись справа."""
import io, os, random
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
BIG = os.path.join(HERE, "assets", "LilitaOne-Regular.ttf")
TXT = os.path.join(HERE, "assets", "OpenSans-Bold.ttf")
W, H = 1600, 900
# категория -> (фон сверху, фон снизу, цвет крупного числа сверху, снизу)
THEMES = {
    "0-99": ((70, 8, 14), (10, 2, 4), (255, 120, 120), (230, 30, 40)),
    "100-199": ((10, 60, 28), (2, 14, 8), (170, 255, 170), (30, 210, 60)),
    "200-499": ((8, 54, 70), (2, 12, 18), (170, 245, 255), (30, 190, 235)),
    "500-999": ((74, 52, 6), (16, 10, 2), (255, 235, 150), (240, 175, 20)),
    "1000+": ((54, 20, 84), (10, 4, 20), (235, 190, 255), (170, 70, 255)),
}

def _font(path: str, size: int, bold: bool = False):
    f = ImageFont.truetype(path, size)
    if bold:
        try:
            f.set_variation_by_axes([100, 800])
        except Exception:
            pass
    return f

def _fit(draw, text: str, path: str, size: int, maxw: int, bold: bool = False):
    while size > 30:
        f = _font(path, size, bold)
        if draw.textlength(text, font=f) <= maxw:
            return f
        size -= 4
    return _font(path, 30, bold)

def _gradient(top, bottom):
    g = Image.new("RGB", (1, H))
    for y in range(H):
        t = y / (H - 1)
        g.putpixel((0, y), tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    return g.resize((W, H))

def _gradient_text(txt: str, font, c1, c2):
    tmp = Image.new("L", (W, 400), 0)
    d = ImageDraw.Draw(tmp)
    bb = d.textbbox((0, 0), txt, font=font)
    d.text((-bb[0], -bb[1]), txt, font=font, fill=255)
    mask = tmp.crop((0, 0, bb[2] - bb[0], bb[3] - bb[1]))
    col = Image.new("RGB", mask.size)
    for y in range(mask.height):
        t = y / max(1, mask.height - 1)
        ImageDraw.Draw(col).line([(0, y), (mask.width, y)], fill=tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3)))
    return col, mask

def render(name: str, symbol: str, pct: float, category: str, called: str, age: str, art_path: str | None = None) -> bytes:
    top, bot, c1, c2 = THEMES.get(category, THEMES["100-199"])
    if pct < 0:
        top, bot, c1, c2 = THEMES["0-99"]
    img = _gradient(top, bot)
    art = None
    if art_path:
        try:
            art = Image.open(art_path).convert("RGB")
        except Exception:
            art = None
    if art:
        bg = art.resize((W, H), Image.BICUBIC).filter(ImageFilter.GaussianBlur(40))
        img = Image.blend(img, bg, 0.22)
    # рамка
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((60, 55, W - 60, H - 55), 36, outline=c2, width=3)
    if art:
        # арт маленький и с текстом сверху/снизу: берём середину карточки, чуть смягчаем и растворяем в фоне
        aw, ah = art.size
        mid = art.crop((0, int(ah * 0.26), aw, int(ah * 0.84)))
        h = H - 110
        w = int(mid.width * h / mid.height)
        a = mid.resize((w, h), Image.LANCZOS).filter(ImageFilter.GaussianBlur(2.2))
        fade = Image.new("L", (w, h), 255)
        fd = ImageDraw.Draw(fade)
        for x in range(w):
            fd.line([(x, 0), (x, h)], fill=int(255 * min(1.0, (w - x) / (w * 0.45))))
        x0 = 70
        img.paste(a, (x0, 55), fade)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((60, 55, W - 60, H - 55), 36, outline=c2, width=3)
    d = ImageDraw.Draw(img)
    right = W - 110
    left_edge = 700
    maxw = right - left_edge
    # тикер
    label = (symbol or name or "").upper()
    f = _fit(d, label, BIG, 120, maxw)
    d.text((right, 190), label, font=f, fill="white", anchor="ra")
    # процент
    s = f"{pct:+,.0f}%" if abs(pct) >= 10 else f"{pct:+.1f}%"
    fb = _fit(d, s, BIG, 330, maxw)
    col, mask = _gradient_text(s, fb, c1, c2)
    glow = Image.new("RGB", mask.size, c2)
    gm = Image.new("L", (mask.width + 160, mask.height + 160), 0)
    gm.paste(mask, (80, 80))
    gm = gm.filter(ImageFilter.GaussianBlur(28)).point(lambda v: int(v * 0.55))
    px, py = right - mask.width, 400
    img.paste(Image.new("RGB", gm.size, c2), (px - 80, py - 80), gm)
    img.paste(col, (px, py), mask)
    d = ImageDraw.Draw(img)
    sub = (called + " | " if called else "") + age
    fs = _fit(d, sub, TXT, 54, maxw, bold=True)
    d.text((right, 720), sub, font=fs, fill=(235, 235, 235), anchor="ra")
    d.text((W - 90, H - 12), "Pnl", font=_font(TXT, 28), fill=(170, 170, 170), anchor="rd")
    out = io.BytesIO()
    img.save(out, "JPEG", quality=92)
    return out.getvalue()
