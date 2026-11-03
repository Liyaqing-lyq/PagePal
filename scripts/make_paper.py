"""纸张纹理 + 儿童手绘涂鸦素材生成（PIL，程序化、可离线复现）。

产物（写到 frontend/static/assets/）：
  paper.png        无缝米色纸张纹理：纤维丝 + 颗粒噪点 + 轻微色斑
  paper-dark.png   同款深一点的纹理（暗色环境用）
  doodles.png      手绘蜡笔涂鸦散点层（透明底）：星星/爱心/云朵/太阳/
                   气球/螺旋/彩虹，线条带手抖抖动，铺满后低透明度当背景装饰
"""
import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

OUT = Path(__file__).resolve().parents[1] / "frontend" / "static" / "assets"
OUT.mkdir(parents=True, exist_ok=True)
TILE = 512


def _noise_layer(size, strength, seed):
    """细颗粒噪点：用随机灰点直接铺，比混合高斯快也不需要 numpy。"""
    rnd = random.Random(seed)
    img = Image.new("L", (size, size), 0)
    px = img.load()
    for _ in range(size * size * 2):
        x, y = rnd.randrange(size), rnd.randrange(size)
        v = px[x, y] + rnd.randint(-strength, strength)
        px[x, y] = max(0, min(255, v + (strength // 2)))
    return img.filter(ImageFilter.GaussianBlur(.4))


def make_paper(path, base=(246, 238, 219), seed=7, grain=16, fibers=260, blotch=18):
    """无缝纸纹：底色 + 纤维丝（四向翻转拼接保证无缝）+ 噪点 + 色斑。"""
    size = TILE
    img = Image.new("RGB", (size, size), base)
    d = ImageDraw.Draw(img)
    rnd = random.Random(seed)

    # 纤维：短弧线，画在四分之一画布再镜像拼接 -> 完全无缝
    fiber = Image.new("RGBA", (size // 2, size // 2), (0, 0, 0, 0))
    fd = ImageDraw.Draw(fiber)
    for _ in range(fibers // 2):
        x, y = rnd.uniform(0, size), rnd.uniform(0, size)
        x, y = x % (size // 2), y % (size // 2)
        l = rnd.uniform(4, 14)
        a = rnd.uniform(0, math.pi)
        c = rnd.choice([(196, 176, 140), (214, 198, 168), (180, 160, 126)])
        al = rnd.randint(18, 46)
        fd.line([(x, y), (x + l * math.cos(a), y + l * math.sin(a))],
                fill=c + (al,), width=1)
    for i in range(2):
        for j in range(2):
            img.paste(fiber, (i * size // 2, j * size // 2), fiber)

    # 色斑：大而极淡的椭圆，让纸有局部深浅
    for _ in range(blotch):
        x, y = rnd.uniform(0, size), rnd.uniform(0, size)
        r = rnd.uniform(30, 110)
        c = rnd.choice([(232, 216, 186), (222, 204, 170), (240, 228, 200)])
        blob = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        bd = ImageDraw.Draw(blob)
        bd.ellipse([x - r, y - r * .6, x + r, y + r * .6],
                   fill=c + (rnd.randint(10, 26),))
        blob = blob.filter(ImageFilter.GaussianBlur(22))  # 软边，像纸的深浅不像污渍
        img = Image.alpha_composite(img.convert("RGBA"),
                                    blob).convert("RGB")

    # 颗粒：加噪点层
    noise = _noise_layer(size, grain, seed + 1)
    img = Image.composite(
        Image.blend(img, Image.new("RGB", (size, size), (120, 100, 70)), .0),
        img, _invert_safe(noise)) if False else img  # 保底不变
    # 简单可靠的做法：把噪点以 screen/soft-light 感觉叠上去
    from PIL import ImageChops
    gray = Image.new("RGB", (size, size), (255, 255, 255))
    noise_rgb = Image.merge("RGB", (noise, noise, noise))
    img = ImageChops.subtract(img, noise_rgb.point(lambda v: v // 4))
    img = ImageChops.add(img, noise_rgb.point(
        lambda v: v // 6 if v > 128 else 0))

    img.save(OUT / path, optimize=True)
    print("saved", OUT / path)


def _invert_safe(im):
    return im.point(lambda v: 255 - v)


# ---------------- 手绘蜡笔涂鸦（透明底散点层） ----------------
def _wobble_line(d, pts, color, width, wobble=1.6, passes=2, seed=None):
    """多笔画抖动线：每一段加一点随机偏移，像蜡笔手抖。"""
    rnd = random.Random(seed) if seed else random
    for p in range(passes):
        path = []
        for (x, y) in pts:
            path.append((x + rnd.uniform(-wobble, wobble),
                         y + rnd.uniform(-wobble, wobble)))
        d.line(path, fill=color, width=width, joint="curve")


def _star(d, x, y, r, color, seed):
    rnd = random.Random(seed)
    pts = []
    for k in range(10):
        ang = -math.pi / 2 + k * math.pi / 5
        rad = r if k % 2 == 0 else r * .45
        pts.append((x + rad * math.cos(ang), y + rad * math.sin(ang)))
    _wobble_line(d, pts, color, 5, wobble=2, seed=seed)


def _heart(d, x, y, s, color, seed):
    rnd = random.Random(seed)
    pts = []
    for k in range(28):
        t = k / 27 * math.tau
        hx = 16 * math.sin(t) ** 3
        hy = 13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)
        pts.append((x + hx * s, y - hy * s))
    _wobble_line(d, pts, color, 5, wobble=1.6, seed=seed)


def _cloud(d, x, y, w, color, seed):
    rnd = random.Random(seed)
    pts = []
    for k in range(30):
        t = k / 29 * math.tau
        # 云 = 底部平、上缘三团弧
        if math.sin(t) > -.2:
            r = w * (.55 + .3 * math.sin(3 * t + 1.2))
        else:
            r = w * .55
        pts.append((x + r * math.cos(t), y + r * math.sin(t) * .6))
    _wobble_line(d, pts, color, 5, wobble=1.8, seed=seed)


def _sun(d, x, y, r, color, seed):
    _wobble_line(d, [(x + r * .8 * math.cos(a), y + r * .8 * math.sin(a))
                     for a in [t / 24 * math.tau for t in range(25)]],
                color, 5, wobble=1.6, seed=seed)
    rnd = random.Random(seed)
    for k in range(8):
        a = k / 8 * math.tau
        _wobble_line(d, [(x + r * 1.05 * math.cos(a), y + r * 1.05 * math.sin(a)),
                         (x + r * 1.45 * math.cos(a), y + r * 1.45 * math.sin(a))],
                     color, 4, wobble=1.4, seed=seed + k)


def _swirl(d, x, y, r, color, seed):
    pts = []
    for k in range(60):
        t = k / 59 * 3 * math.pi
        rad = r * k / 59
        pts.append((x + rad * math.cos(t), y + rad * math.sin(t)))
    _wobble_line(d, pts, color, 4, wobble=1.2, seed=seed)


def _balloon(d, x, y, r, color, seed):
    rnd = random.Random(seed)
    _wobble_line(d, [(x + r * math.cos(a / 26 * math.tau) * .85,
                      y + r * math.sin(a / 26 * math.tau)) for a in range(27)],
                 color, 5, wobble=1.5, seed=seed)
    _wobble_line(d, [(x + r * .12, y + r), (x + rnd.uniform(-6, 6), y + r * 1.5)],
                 color, 3, wobble=2.2, seed=seed)
    _wobble_line(d, [(x - 8, y + r * 1.5), (x + 8, y + r * 1.5),
                     (x, y + r * 1.72), (x - 8, y + r * 1.5)],
                 color, 3, wobble=1.4, seed=seed + 3)


def _rainbow(d, x, y, r, colors, seed):
    for i, c in enumerate(colors):
        rr = r - i * 11
        pts = [(x + rr * math.cos(a / 16 * math.pi), y + rr * math.sin(a / 16 * math.pi))
               for a in range(17)]
        _wobble_line(d, pts, c, 6, wobble=1.5, seed=seed + i)


def make_doodles(path, w=1200, h=1500, seed=42):
    """整页散点涂鸦：稀疏、低饱和蜡笔色，旋转各异，适合叠在背景上。"""
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    rnd = random.Random(seed)

    pal = [(94, 151, 201, 120), (229, 174, 126, 120), (245, 195, 86, 125),
           (217, 119, 107, 105), (168, 198, 134, 115), (154, 132, 214, 105),
           (94, 151, 201, 110), (230, 160, 80, 115)]
    spots = []
    # 星星 x18
    for i in range(18):
        spots.append(("star", rnd.uniform(20, w - 20), rnd.uniform(20, h - 20),
                      rnd.uniform(9, 17)))
    for i in range(9):
        spots.append(("heart", rnd.uniform(20, w - 20), rnd.uniform(20, h - 20),
                      rnd.uniform(.7, 1.15)))
    for i in range(6):
        spots.append(("cloud", rnd.uniform(80, w - 80), rnd.uniform(60, h - 60),
                      rnd.uniform(30, 48)))
    for i in range(5):
        spots.append(("sun", rnd.uniform(50, w - 50), rnd.uniform(50, h - 50),
                      rnd.uniform(14, 22)))
    for i in range(7):
        spots.append(("swirl", rnd.uniform(30, w - 30), rnd.uniform(30, h - 30),
                      rnd.uniform(12, 26)))
    for i in range(6):
        spots.append(("balloon", rnd.uniform(40, w - 40), rnd.uniform(60, h - 60),
                      rnd.uniform(16, 24)))
    for i in range(2):
        spots.append(("rainbow", rnd.uniform(150, w - 150), rnd.uniform(120, h - 120),
                      rnd.uniform(46, 62)))

    for i, (kind, x, y, r) in enumerate(spots):
        c = pal[i % len(pal)]
        s = seed + i * 7
        if kind == "star":    _star(d, x, y, r, c, s)
        elif kind == "heart": _heart(d, x, y, r, c, s)
        elif kind == "cloud": _cloud(d, x, y, r, c, s)
        elif kind == "sun":   _sun(d, x, y, r, c, s)
        elif kind == "swirl": _swirl(d, x, y, r, c, s)
        elif kind == "balloon": _balloon(d, x, y, r, c, s)
        elif kind == "rainbow":
            _rainbow(d, x, y, r, [(217, 119, 107, 115), (245, 195, 86, 120),
                                   (168, 198, 134, 115), (94, 151, 201, 115)], s)
    # 轻微模糊 = 蜡笔颗粒感
    img = img.filter(ImageFilter.GaussianBlur(.6))
    img.save(OUT / path, optimize=True)
    print("saved", OUT / path)


if __name__ == "__main__":
    make_paper("paper.png", base=(246, 238, 219), seed=7, grain=18)
    make_paper("paper-dark.png", base=(233, 222, 198), seed=21, grain=22)
    make_doodles("doodles.png")
