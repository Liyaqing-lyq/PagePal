#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建「中英文绘本交互演示站」（纯静态，可离线运行 / 一键发布）。

从项目内既有数据生成，不改动任何原文件：
  data/scene_index.json                 演示清单、场景标签、文字框、热点、标准答案
  output/<book>/structured/segments.json 逐页时间轴
  output/<book>/pages_edit/pageNNN.png  原页图（转 JPEG 减小体积）
  output/<book>/final.mp4                成片
  data/bookshelf.json                    时长与版本信息

产出目录（默认项目同级 pagepal-live/）：
  index.html          演示站单页
  demo_data.js         内联的两本书数据
  videos/<alias>.mp4  两本成片
  pages/<alias>/pNNN.jpg 压缩页图

用法：
    python -m scripts.build_live_demo
    python -m scripts.build_live_demo --out D:/some/where
"""
import argparse
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

BOOKS = [
    {
        "id": "book_e317cdf3_redraw",
        "alias": "jimu",
        "title": "一起搭积木吧",
        "subtitle": "中文绘本 · 11 页 / 14 镜头",
        "lang": "zh",
        "icon": "🧱",
    },
    {
        "id": "cinema",
        "alias": "cinema",
        "title": "Kung Fu Charlie",
        "subtitle": "英文绘本 · 27 页",
        "lang": "en",
        "icon": "🎬",
    },
]


def _load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _timeline(book_id):
    f = ROOT / "output" / book_id / "structured" / "segments.json"
    d = _load(f)
    arr = d if isinstance(d, list) else d.get("segments", [])
    return {str(s["page_no"]): float(s.get("t_start") or 0.0) for s in arr}


def _page_image(out, book_id, no):
    for sub in ("pages_edit", "pages", "pages_clean"):
        p = out / sub / f"page{int(no):03d}.png"
        if p.is_file():
            return p
    return None


def build(out_dir):
    from PIL import Image

    out_dir = Path(out_dir)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "videos").mkdir(parents=True)
    (out_dir / "pages").mkdir(parents=True)

    index = _load(ROOT / "data" / "scene_index.json")["books"]
    shelf = {b["book_id"]: b for b in _load(ROOT / "data" / "bookshelf.json")["books"]}
    vp_path = ROOT / "data" / "voice_presets.json"
    voice_presets = _load(vp_path)["books"] if vp_path.is_file() else {}
    books = []

    for spec in BOOKS:
        bid, alias = spec["id"], spec["alias"]
        src_out = ROOT / "output" / bid
        bi = index[bid]
        times = _timeline(bid)
        scenes = bi.get("scenes") or {}

        # 成片
        final = src_out / "final.mp4"
        video_rel = f"videos/{alias}.mp4"
        shutil.copyfile(final, out_dir / video_rel)

        # 页图（压缩成 JPEG，保持原像素尺寸供叠加层对齐）
        pdir = out_dir / "pages" / alias
        pdir.mkdir(parents=True, exist_ok=True)
        pages = []
        for key in sorted(scenes.keys(), key=lambda x: int(x)):
            src = _page_image(src_out, bid, key)
            if not src:
                continue
            dst = pdir / f"p{int(key):03d}.jpg"
            with Image.open(src) as im:
                w, h = im.size
                im.convert("RGB").save(dst, "JPEG", quality=82, optimize=True)
            cap = scenes[key].get("caption_en" if spec["lang"] == "en" else "caption_zh") or ""
            pages.append({
                "no": int(key),
                "img": f"pages/{alias}/p{int(key):03d}.jpg",
                "t": round(times.get(str(key), 0.0), 2),
                "w": w, "h": h,
                "caption": str(cap)[:90],
            })

        # 热点按页聚合
        hotspots = {}
        for key, sc in scenes.items():
            hs = sc.get("hotspots") or []
            if hs:
                hotspots[str(int(key))] = hs

        meta = shelf.get(bid, {})
        books.append({
            "id": bid,
            "title": spec["title"],
            "subtitle": spec["subtitle"],
            "lang": spec["lang"],
            "icon": spec["icon"],
            "duration": meta.get("duration_sec") or 0,
            "size_mb": round(final.stat().st_size / 1048576, 2),
            "version": meta.get("video_version", ""),
            "video": video_rel,
            "pages": pages,
            "scenes": {str(int(k)): {"tags": v.get("tags") or []} for k, v in scenes.items()},
            "marks": bi.get("text_marks") or {},
            "hotspots": hotspots,
            "qa": bi.get("qa") or {},
            "demo": bi.get("demo") or [],
            # 50 步脚本编译出的语音预设白名单（含中英双语答案）
            "presets": (voice_presets.get(bid, {}).get("presets") or []),
        })
        print(f"  {bid}: {len(pages)} 页图 / {len(bi.get('demo') or [])} 演示步骤 / "
              f"{final.stat().st_size/1048576:.2f} MB 成片")

    data_js = "window.DEMO_DATA = " + json.dumps(
        {"books": books}, ensure_ascii=False, separators=(",", ":")) + ";\n"
    (out_dir / "demo_data.js").write_text(data_js, encoding="utf-8")

    tpl = (ROOT / "frontend" / "live_demo" / "index.html").read_text(encoding="utf-8")
    (out_dir / "index.html").write_text(tpl, encoding="utf-8")

    # 纯标准库的 Range 服务器（MP4 跳转必需）+ 空依赖声明，便于作为 Python HTTP 服务发布
    shutil.copyfile(ROOT / "frontend" / "live_demo" / "serve.py", out_dir / "serve.py")
    # 与主系统共用同一份预设白名单与容错匹配器，线上自由指令也走 50 步脚本
    for js in ("voice_presets.js", "voice_control.js"):
        shutil.copyfile(ROOT / "frontend" / "static" / js, out_dir / js)
    (out_dir / "requirements.txt").write_text(
        "# PagePal 演示站仅依赖 Python 标准库，无需安装第三方包\n", encoding="utf-8")

    total = sum(f.stat().st_size for f in out_dir.rglob("*") if f.is_file())
    print(f"\n输出目录: {out_dir}")
    print(f"文件数  : {sum(1 for f in out_dir.rglob('*') if f.is_file())}")
    print(f"总大小  : {total/1048576:.2f} MB")
    print("本地预览: python -m http.server 8080 --directory " + str(out_dir))
    return out_dir


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT.parent / "pagepal-live"))
    args = ap.parse_args()
    build(args.out)


if __name__ == "__main__":
    main()
