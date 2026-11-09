"""造三本测试绘本（程序化绘制，零外部依赖、零额度）。

三本各自压一个薄弱环节：
  1. 小刺猬的伞   3 页 / 900x700 / 多角色（刺猬、兔子）→ 测角色资产卡与多角色区分
  2. 小雨滴旅行记 2 页 / 900x700 / 每页约 100 字长文 → 测 OCR 多行、朗读切分、字幕对时
  3. 红气球       3 页 / 无字 / 竖版 + 方图混排   → 测无字绘本、非标准画幅进图生视频

用法：python scripts/make_test_books.py
输出：test_books/<书名拼音>/page1.png ...
"""

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "test_books"

FONT_KAI = "C:/Windows/Fonts/simkai.ttf"
FONT_HEI = "C:/Windows/Fonts/simhei.ttf"

SS = 2  # 超采样倍数，画完缩小做抗锯齿


# ---------------- 基础画具 ----------------
def canvas(w, h, top="#BFDDF3", bottom="#EAF4FB"):
    im = Image.new("RGB", (w * SS, h * SS), top)
    d = ImageDraw.Draw(im)
    for y in range(h * SS):
        t = y / (h * SS)
        c = tuple(int(top[i:i + 2], 16) * (1 - t) + int(bottom[i:i + 2], 16) * t
                  for i in (1, 3, 5))
        d.line([(0, y), (w * SS, y)], fill=tuple(int(v) for v in c))
    return im, d


def ground(d, w, h, top_ratio=0.72, color="#9BD08A", darker="#7FBF74"):
    y = h * top_ratio * SS
    d.rectangle([0, y, w * SS, h * SS], fill=color)
    d.ellipse([-w * SS * 0.2, y - 40 * SS, w * SS * 0.55, y + 40 * SS], fill=darker)


def cloud(d, x, y, s=1.0, color="#FFFFFF"):
    """s 直接是缩放倍数（1.0 ≈ 140px 宽的云）。"""
    for dx, dy, r in ((0, 0, 46), (44, -14, 55), (96, 4, 42), (48, 22, 48)):
        d.ellipse([(x + (dx - r) * s) * SS, (y + (dy - r) * s) * SS,
                   (x + (dx + r) * s) * SS, (y + (dy + r) * s) * SS], fill=color)


def sun(d, x, y, r, color="#FFD166"):
    d.ellipse([(x - r) * SS, (y - r) * SS, (x + r) * SS, (y + r) * SS], fill=color)
    for i in range(10):
        a = i * math.pi / 5
        d.line([((x + math.cos(a) * r * 1.15) * SS, (y + math.sin(a) * r * 1.15) * SS),
                ((x + math.cos(a) * r * 1.45) * SS, (y + math.sin(a) * r * 1.45) * SS)],
               fill=color, width=5 * SS)


def rain(d, w, h, n=90, seed=7):
    import random
    random.seed(seed)
    for _ in range(n):
        x = random.uniform(0, w)
        y = random.uniform(0, h * 0.72)
        d.line([(x * SS, y * SS), ((x - 6) * SS, (y + 22) * SS)],
               fill="#8FB8D8", width=3 * SS)


def tree(d, x, y, s=1.0):
    d.rectangle([(x - 14 * s) * SS, (y - 30 * s) * SS, (x + 14 * s) * SS, y * SS], fill="#A9744F")
    for dx, dy, r in ((0, -70, 62), (-40, -46, 44), (40, -46, 44)):
        d.ellipse([(x + (dx - r) * s) * SS, (y + (dy - r) * s) * SS,
                   (x + (dx + r) * s) * SS, (y + (dy + r) * s) * SS], fill="#6FBF73")


def hedgehog(d, x, y, s=1.0):
    """小刺猬：棕色身体 + 尖刺 + 浅色脸 + 一点腮红。"""
    body = "#B07A52"
    d.ellipse([(x - 78 * s) * SS, (y - 46 * s) * SS, (x + 78 * s) * SS, (y + 46 * s) * SS], fill=body)
    for i in range(14):
        a = math.pi + i * math.pi / 13
        bx, by = x + math.cos(a) * 70 * s, y + math.sin(a) * 36 * s
        d.line([(bx * SS, by * SS), ((bx + math.cos(a) * 26 * s) * SS,
                                     (by + math.sin(a) * 26 * s) * SS)],
               fill="#7A4E33", width=6 * SS)
    d.ellipse([(x - 70 * s) * SS, (y - 20 * s) * SS,
               (x - 30 * s) * SS, (y + 24 * s) * SS], fill="#F2D9C4")
    d.ellipse([(x - 56 * s) * SS, (y - 8 * s) * SS, (x - 48 * s) * SS, (y) * SS], fill="#3B2A20")
    d.ellipse([(x - 46 * s) * SS, (y + 8 * s) * SS, (x - 40 * s) * SS, (y + 14 * s) * SS], fill="#E8A38C")


def rabbit(d, x, y, s=1.0):
    """小兔子：白身体 + 两只长耳朵 + 粉鼻子。"""
    # 耳朵压进头部一点，避免看起来悬空
    for dx in (-14, 14):
        d.ellipse([(x + dx - 11) * s * SS, (y - 104 * s) * SS,
                   (x + dx + 11) * s * SS, (y - 18 * s) * SS], fill="#FFFFFF")
        d.ellipse([(x + dx - 6) * s * SS, (y - 94 * s) * SS,
                   (x + dx + 6) * s * SS, (y - 30 * s) * SS], fill="#F6C6CF")
    d.ellipse([(x - 40 * s) * SS, (y - 40 * s) * SS, (x + 40 * s) * SS, (y + 36 * s) * SS], fill="#FFFFFF")
    d.ellipse([(x - 18 * s) * SS, (y - 8 * s) * SS, (x - 10 * s) * SS, (y) * SS], fill="#3B2A20")
    d.ellipse([(x + 9 * s) * SS, (y - 8 * s) * SS, (x + 17 * s) * SS, (y) * SS], fill="#3B2A20")
    d.ellipse([(x - 5 * s) * SS, (y + 10 * s) * SS, (x + 6 * s) * SS, (y + 18 * s) * SS], fill="#E88FA0")


def mushroom_umbrella(d, x, y, s=1.0):
    d.rectangle([(x - 6 * s) * SS, y * SS, (x + 6 * s) * SS, (y + 70 * s) * SS], fill="#E8D5B7")
    d.pieslice([(x - 78 * s) * SS, (y - 70 * s) * SS, (x + 78 * s) * SS, (y + 34 * s) * SS],
               180, 360, fill="#E2645A")
    for dx, dy in ((-40, -30), (0, -40), (40, -30)):
        d.ellipse([(x + dx - 11 * s) * SS, (y + dy - 11 * s) * SS,
                   (x + dx + 11 * s) * SS, (y + dy + 11 * s) * SS], fill="#FBEFE3")


def girl(d, x, y, s=1.0):
    """小女孩：比例放大，远看也认得出。"""
    hr = 26
    d.polygon([((x - 34 * s) * SS, (y - 100 * s) * SS), ((x + 34 * s) * SS, (y - 100 * s) * SS),
               ((x + 46 * s) * SS, y * SS)], fill="#F2A7B8")
    d.polygon([((x - 34 * s) * SS, (y - 100 * s) * SS), ((x + 34 * s) * SS, (y - 100 * s) * SS),
               ((x - 46 * s) * SS, y * SS)], fill="#F2A7B8")
    d.ellipse([(x - hr * s) * SS, (y - (100 + hr) * s) * SS,
               (x + hr * s) * SS, (y - (100 - hr) * s) * SS], fill="#F6D9B8")
    d.pieslice([(x - (hr + 6) * s) * SS, (y - (100 + hr + 12) * s) * SS,
                (x + (hr + 6) * s) * SS, (y - (100 - 6) * s) * SS], 180, 360, fill="#5B4636")
    d.ellipse([(x - 13 * s) * SS, (y - 107 * s) * SS, (x - 4 * s) * SS, (y - 98 * s) * SS], fill="#3B2A20")
    d.ellipse([(x + 4 * s) * SS, (y - 107 * s) * SS, (x + 13 * s) * SS, (y - 98 * s) * SS], fill="#3B2A20")
    d.ellipse([(x - 7 * s) * SS, (y - 91 * s) * SS, (x + 7 * s) * SS, (y - 82 * s) * SS], fill="#E88FA0")


def balloon(d, x, y, r=48, color="#E14B4B", string_to=(0, 0)):
    d.line([(x * SS, (y + r) * SS), (string_to[0] * SS, string_to[1] * SS)],
           fill="#8A8A8A", width=2 * SS)
    d.ellipse([(x - r) * SS, (y - r * 1.15) * SS, (x + r) * SS, (y + r * 1.15) * SS], fill=color)
    d.polygon([(x * SS, (y + r * 1.1) * SS), ((x - 7) * SS, (y + r * 1.35) * SS),
               ((x + 7) * SS, (y + r * 1.35) * SS)], fill=color)
    d.ellipse([(x - r * 0.55) * SS, (y - r * 0.8) * SS,
               (x - r * 0.15) * SS, (y - r * 0.35) * SS], fill="#FFFFFF")


def rainbow(d, cx, base_y, radii=(190, 220, 250, 280), colors=("#E2645A", "#F2B23E", "#6FBF73", "#5E97C9")):
    for r, c in zip(radii, colors):
        d.arc([(cx - r) * SS, (base_y - r) * SS, (cx + r) * SS, (base_y + r) * SS],
              180, 360, fill=c, width=16 * SS)


def caption(im, text, font_path=FONT_KAI, size=34, margin=28):
    """底部文字条：纸色圆角块 + 楷体字，自动换行居中。长文自动缩字号。"""
    w, h = im.size          # 已是超采样后的尺寸，不可再乘 SS
    if len(text) > 60:
        size = 30
    fs = size * SS
    font = ImageFont.truetype(font_path, fs)
    d = ImageDraw.Draw(im)
    max_w = w - margin * 2 * SS

    lines, cur, cur_w = [], "", 0.0
    for ch in text:
        if ch == "\n":
            lines.append(cur)
            cur, cur_w = "", 0.0
            continue
        cw = d.textlength(ch, font=font)
        if cur and cur_w + cw > max_w:
            lines.append(cur)
            cur, cur_w = ch, cw
        else:
            cur += ch
            cur_w += cw
    if cur:
        lines.append(cur)

    pad = 16 * SS
    lh = int(fs * 1.45)
    box_h = lh * len(lines) + pad * 2
    top = h - box_h - margin * SS
    d.rounded_rectangle([margin * SS, top, w - margin * SS, h - margin * SS],
                        radius=18 * SS, fill="#FFF9EF", outline="#E8DCC8", width=2 * SS)
    for i, line in enumerate(lines):
        tw = d.textlength(line, font=font)
        d.text(((w - tw) / 2, top + pad + i * lh), line, font=font, fill="#4A3B2A")


def save(im, w, h, path):
    im.resize((w, h), Image.LANCZOS).save(path, quality=95)


# ---------------- 三本书 ----------------
def book_hedgehog():
    """3 页，多角色，雨天/晴天对比。"""
    d1 = OUT / "小刺猬的伞"
    d1.mkdir(parents=True, exist_ok=True)
    W, H = 900, 700

    im, dr = canvas(W, H, "#A9C6DD", "#DCE9F2")
    ground(dr, W, H, 0.74)
    for x in (150, 420, 700):
        tree(dr, x, H * 0.74, 0.8)
    rain(dr, W, H)
    hedgehog(dr, 340, H * 0.72, 0.85)
    mushroom_umbrella(dr, 340, H * 0.56, 1.0)
    caption(im, "下雨了。小刺猬多多撑起一把蘑菇伞，慢慢往家走。")
    save(im, W, H, d1 / "page1.png")

    im, dr = canvas(W, H, "#9FBDD6", "#D3E3EF")
    ground(dr, W, H, 0.74)
    tree(dr, 720, H * 0.74, 0.9)
    rain(dr, W, H, n=70, seed=11)
    hedgehog(dr, 300, H * 0.72, 0.85)
    mushroom_umbrella(dr, 320, H * 0.56, 1.0)
    rabbit(dr, 520, H * 0.72, 0.9)
    caption(im, "路边，小兔子跳跳浑身都湿了。多多把伞往她那边挪了挪。")
    save(im, W, H, d1 / "page2.png")

    im, dr = canvas(W, H, "#CFE7F7", "#F4FAFD")
    ground(dr, W, H, 0.74)
    rainbow(dr, 450, H * 0.74)
    sun(dr, 760, 110, 52)
    hedgehog(dr, 330, H * 0.72, 0.8)
    rabbit(dr, 470, H * 0.72, 0.8)
    caption(im, "雨停了，天边挂起一道彩虹。多多和跳跳一起回家去。")
    save(im, W, H, d1 / "page3.png")
    return d1


def book_raindrop():
    """2 页，每页约 100 字，测长文本。"""
    d2 = OUT / "小雨滴旅行记"
    d2.mkdir(parents=True, exist_ok=True)
    W, H = 900, 700

    im, dr = canvas(W, H, "#BFDDF3", "#EAF4FB")
    ground(dr, W, H, 0.8, "#9BD08A")
    cloud(dr, 250, 110, 1.3)
    cloud(dr, 620, 90, 1.0)
    rain(dr, W, H, n=120, seed=3)
    dr.polygon([(320 * SS, H * 0.62 * SS), (600 * SS, H * 0.62 * SS),
                (820 * SS, H * 0.86 * SS), (140 * SS, H * 0.86 * SS)], fill="#7FB6D9")
    caption(im, "我是一颗小雨滴，住在高高的云朵里。风一吹，我就从云上跳下来，"
                "落在树叶上，又顺着叶尖滑进小溪。小溪唱着歌，带我往山下跑。")
    save(im, W, H, d2 / "page1.png")

    im, dr = canvas(W, H, "#CFE7F7", "#FDF6E9")
    ground(dr, W, H, 0.8, "#8CC9B8")
    sun(dr, 150, 120, 58)
    cloud(dr, 660, 100, 1.1)
    dr.rectangle([0, H * 0.8 * SS, W * SS, H * 0.95 * SS], fill="#5EA9C9")
    for i in range(6):
        dr.arc([(i * 160 - 40) * SS, (H * 0.82) * SS, (i * 160 + 120) * SS, (H * 0.88) * SS],
               200, 340, fill="#BEE3F0", width=4 * SS)
    caption(im, "小溪流进小河，小河流进大河，最后我看见了蓝色的大海。"
                "太阳把我晒得暖暖的，我又轻轻飞起来，回到云朵妈妈的怀里。")
    save(im, W, H, d2 / "page2.png")
    return d2


def book_balloon():
    """3 页，完全无字，画幅不统一（横 / 竖 / 方）。"""
    d3 = OUT / "红气球"
    d3.mkdir(parents=True, exist_ok=True)

    # p1 900x700 横版：公园里牵气球
    W, H = 900, 700
    im, dr = canvas(W, H, "#CFE7F7", "#F2FAFD")
    ground(dr, W, H, 0.76)
    tree(dr, 130, H * 0.76, 1.0)
    girl(dr, 420, H * 0.74, 1.0)
    balloon(dr, 470, H * 0.30, 52, "#E14B4B", (432, H * 0.70))
    sun(dr, 780, 100, 46)
    save(im, W, H, d3 / "page1.png")

    # p2 700x900 竖版：气球飞高，小鸟
    W, H = 700, 900
    im, dr = canvas(W, H, "#BFDDF3", "#FDF6E9")
    ground(dr, W, H, 0.86)
    girl(dr, 300, H * 0.84, 1.0)
    balloon(dr, 400, H * 0.22, 60, "#E14B4B", (318, H * 0.80))
    for bx, by in ((180, 240), (250, 200), (520, 300)):
        dr.arc([(bx - 22) * SS, (by - 12) * SS, (bx) * SS, (by + 12) * SS], 200, 340,
               fill="#5B4636", width=4 * SS)
        dr.arc([(bx) * SS, (by - 12) * SS, (bx + 22) * SS, (by + 12) * SS], 200, 340,
               fill="#5B4636", width=4 * SS)
    save(im, W, H, d3 / "page2.png")

    # p3 900x900 方图：气球挂在树上
    W, H = 900, 900
    im, dr = canvas(W, H, "#DCEBF7", "#FFF7EA")
    ground(dr, W, H, 0.84)
    tree(dr, 430, H * 0.84, 1.6)
    balloon(dr, 520, H * 0.34, 58, "#E14B4B", (470, H * 0.62))
    girl(dr, 250, H * 0.82, 1.0)
    save(im, W, H, d3 / "page3.png")
    return d3


def main():
    OUT.mkdir(exist_ok=True)
    dirs = [book_hedgehog(), book_raindrop(), book_balloon()]
    for d in dirs:
        files = sorted(d.glob("*.png"))
        sizes = {Image.open(f).size for f in files}
        print(f"{d.name}: {len(files)} 页 {sizes}")


if __name__ == "__main__":
    main()
