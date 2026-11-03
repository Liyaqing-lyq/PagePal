"""蜡笔手绘风咕咕头像 + 童趣报错插画（PIL 程序化，与 doodles.png 同一笔触）。

产物（frontend/static/assets/）：
  owl-crayon.png    蜡笔涂鸦风咕咕小头像（透明底）
  oops-crayon.png   报错插画：咕咕和撕破的书页（透明底）
"""
import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

OUT = Path(__file__).resolve().parents[1] / "frontend" / "static" / "assets"

INK = (75, 58, 40, 255)        # 暖棕勾线
CREAM = (255, 246, 227, 255)   # 奶油白身体
BLUE = (94, 151, 201, 255)     # 蓝围巾
BLUE_D = (63, 121, 171, 255)
ORANGE = (240, 150, 70, 255)   # 橘嘴巴/脚
SUN = (245, 195, 86, 255)      # 阳光黄
RED = (217, 119, 107, 255)


def _wob(d, pts, color, width, wobble=1.8, passes=2, seed=0, fill=None):
    """多笔画抖动轮廓；fill 时先铺一块抖动填充再描边。"""
    rnd = random.Random(seed)
    if fill:
        for p in range(passes):
            path = [(x + rnd.uniform(-wobble, wobble), y + rnd.uniform(-wobble, wobble))
                    for (x, y) in pts]
            d.polygon(path, fill=fill)
    for p in range(passes):
        path = [(x + rnd.uniform(-wobble, wobble), y + rnd.uniform(-wobble, wobble))
                for (x, y) in pts]
        d.line(path + [path[0]], fill=color, width=width, joint="curve")


def _blob(cx, cy, rx, ry, n=42, seed=0):
    rnd = random.Random(seed)
    return [(cx + rx * (1 + rnd.uniform(-.04, .04)) * math.cos(t / n * math.tau),
             cy + ry * (1 + rnd.uniform(-.04, .04)) * math.sin(t / n * math.tau))
            for t in range(n)]


def _star(d, x, y, r, color, seed, width=5):
    rnd = random.Random(seed)
    pts = []
    for k in range(10):
        ang = -math.pi / 2 + k * math.pi / 5
        rad = r if k % 2 == 0 else r * .45
        pts.append((x + rad * math.cos(ang) + rnd.uniform(-1.5, 1.5),
                    y + rad * math.sin(ang) + rnd.uniform(-1.5, 1.5)))
    d.line(pts + [pts[0]], fill=color, width=width, joint="curve")


def draw_owl(scale=1.0, panic=False):
    """咕咕本体：蜡笔线稿 + 平涂。panic=True 时加慌张表情/汗滴/歪围巾。"""
    W = H = 560
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx, cy = W / 2, H / 2 + 18

    # 身体（头身一体的圆滚滚猫头鹰）
    _wob(d, _blob(cx, cy, 150, 158, seed=1), INK, 7, wobble=2.2, seed=2, fill=CREAM)
    # 耳朵小揪揪
    _wob(d, [(cx - 92, cy - 120), (cx - 66, cy - 186), (cx - 34, cy - 138)],
         INK, 6, wobble=2, seed=3, fill=CREAM)
    _wob(d, [(cx + 92, cy - 120), (cx + 66, cy - 186), (cx + 34, cy - 138)],
         INK, 6, wobble=2, seed=4, fill=CREAM)
    # 肚皮浅色椭圆
    _wob(d, _blob(cx, cy + 52, 92, 92, seed=5), (222, 200, 164, 255), 4,
         wobble=2, seed=6, passes=1, fill=(252, 240, 216, 255))

    # 大眼睛（简笔：白圆 + 黑点）
    for sx in (-1, 1):
        ex, ey = cx + sx * 62, cy - 34
        _wob(d, _blob(ex, ey, 52, 52, seed=7 + sx), INK, 6, wobble=2, seed=8 + sx,
             fill=(255, 255, 255, 255))
        pr = 13 if not panic else 9
        d.ellipse([ex - pr, ey - pr, ex + pr, ey + pr], fill=INK)
        # 高光小点
        d.ellipse([ex - pr + 4, ey - pr + 2, ex - pr + 12, ey - pr + 10],
                  fill=(255, 255, 255, 230))
    # 眉毛（panic 时八字眉）
    if panic:
        _wob(d, [(cx - 96, cy - 106), (cx - 40, cy - 92)], INK, 6, wobble=1.6, seed=20)
        _wob(d, [(cx + 40, cy - 92), (cx + 96, cy - 106)], INK, 6, wobble=1.6, seed=21)
    # 嘴巴：橘色小三角（panic 时张开的 "o"）
    if panic:
        _wob(d, _blob(cx, cy + 16, 22, 26, seed=22), INK, 5, wobble=1.6, seed=23,
             fill=ORANGE)
    else:
        _wob(d, [(cx - 26, cy + 6), (cx + 26, cy + 6), (cx, cy + 40)],
             INK, 5, wobble=1.8, seed=24, fill=ORANGE)

    # 蓝围巾：脖子一圈 + 垂下的一角
    _wob(d, _blob(cx, cy + 108, 118, 34, n=30, seed=25), INK, 5, wobble=2, seed=26,
         fill=BLUE)
    _wob(d, [(cx + 58, cy + 124), (cx + 96, cy + 178), (cx + 52, cy + 196),
             (cx + 18, cy + 150)], INK, 5, wobble=2, seed=27, fill=BLUE)
    # 围巾纹路
    for k in range(3):
        _wob(d, [(cx - 92 + k * 6, cy + 112 + k * 10), (cx + 88 - k * 6, cy + 106 + k * 10)],
             BLUE_D, 4, wobble=1.6, seed=28 + k, passes=1)

    # 小翅膀（panic 时一只举起来）
    if panic:
        _wob(d, _blob(cx + 152, cy - 66, 44, 62, n=26, seed=31), INK, 5,
             wobble=2, seed=32, fill=CREAM)
    else:
        _wob(d, _blob(cx + 148, cy + 34, 36, 66, n=26, seed=33), INK, 5,
             wobble=2, seed=34, fill=CREAM)
    _wob(d, _blob(cx - 148, cy + 34, 36, 66, n=26, seed=35), INK, 5,
         wobble=2, seed=36, fill=CREAM)

    # 小脚爪
    for sx in (-1, 1):
        fx = cx + sx * 52
        _wob(d, [(fx - 16, cy + 156), (fx - 20, cy + 180), (fx - 4, cy + 158),
                 (fx + 2, cy + 180), (fx + 16, cy + 158), (fx + 20, cy + 180)],
             ORANGE, 5, wobble=1.5, seed=40 + sx, passes=1)

    # 星星点缀
    _star(d, cx - 176, cy - 96, 13, SUN, 50)
    _star(d, cx + 186, cy + 92, 11, SUN, 51)
    _star(d, cx + 196, cy - 130, 9, BLUE, 52)
    if panic:
        # 汗滴 + 惊叹号
        _wob(d, [(cx - 186, cy - 60), (cx - 194, cy - 40), (cx - 182, cy - 34),
                 (cx - 174, cy - 48), (cx - 186, cy - 60)], BLUE, 4,
             wobble=1.4, seed=60, passes=1, fill=BLUE)
        _wob(d, [(cx + 210, cy - 60), (cx + 210, cy - 18)], RED, 8, wobble=1.6, seed=61)
        d.ellipse([cx + 204, cy - 2, cx + 218, cy + 12], fill=RED)
    return img


def draw_oops():
    """报错插画：慌张咕咕 + 一张被撕成两半的书页 + 滚落的胶棒。"""
    W, H = 760, 560
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    owl = draw_owl(panic=True).resize((430, 430))
    img.alpha_composite(owl, (18, 60))

    d = ImageDraw.Draw(img)
    PAPER = (255, 250, 238, 255)
    rnd = random.Random(99)

    # 撕成两半的书页（锯齿撕口）
    lx, ly, lw, lh = 430, 90, 150, 190
    top_pts = [(lx, ly), (lx + lw, ly)]
    tear = [(lx + lw * k / 7, ly + lh / 2 + rnd.uniform(-16, 16)) for k in range(8)]
    left_half = top_pts[:2] + tear[::-1] + [(lx, ly + lh), (lx, ly)]
    _wob(d, left_half, INK, 5, wobble=1.6, seed=70, fill=PAPER)
    right_half = [(lx, ly), (lx + lw, ly), (lx + lw, ly + lh),
                  (lx + lw * 6.5 / 7, ly + lh / 2 + rnd.uniform(-16, 16))] + \
                 [(lx + lw * k / 7, ly + lh / 2 + rnd.uniform(-16, 16)) for k in range(6, -1, -1)]
    _wob(d, right_half, INK, 5, wobble=1.6, seed=71, fill=PAPER)
    # 页面上的"字"：几条歪歪扭扭的短线
    for k in range(3):
        _wob(d, [(lx + 24, ly + 36 + k * 30), (lx + 108, ly + 30 + k * 30 + rnd.uniform(-8, 8))],
             (154, 139, 120, 255), 4, wobble=2.4, seed=72 + k, passes=1)
    # 撕开的右半页飞远一点、转个角度
    half2 = img.crop((lx - 12, ly - 12, lx + lw + 14, ly + lh + 14)).rotate(
        14, expand=True, resample=Image.BICUBIC)
    img.paste((0, 0, 0, 0), (lx - 12, ly - 12, lx + lw + 14, ly + lh + 14))
    img.alpha_composite(half2, (lx + 66, ly + 60))

    # 滚落的胶棒
    gx, gy = 620, 380
    _wob(d, _blob(gx, gy, 46, 24, n=26, seed=80), INK, 5, wobble=1.6, seed=81, fill=SUN)
    _wob(d, _blob(gx - 34, gy, 14, 22, n=20, seed=82), INK, 4, wobble=1.4, seed=83,
         fill=(252, 240, 216, 255))

    # 头顶冒出的小星星/问号
    _star(d, 660, 110, 14, SUN, 90)
    _star(d, 700, 170, 10, BLUE, 91)
    # 运动线：纸张飞走的弧线
    _wob(d, [(400, 300), (450, 260), (520, 250)], (154, 139, 120, 200), 4,
         wobble=2.5, seed=92, passes=1)

    img = img.filter(ImageFilter.GaussianBlur(.5))
    return img


if __name__ == "__main__":
    draw_owl().save(OUT / "owl-crayon.png", optimize=True)
    print("saved", OUT / "owl-crayon.png")
    draw_oops().save(OUT / "oops-crayon.png", optimize=True)
    print("saved", OUT / "oops-crayon.png")
