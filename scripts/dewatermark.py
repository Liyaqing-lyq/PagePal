"""批量去除页图上的赛题水印。

比赛素材每页都压着斜向水印（"仅供第二届…创新大赛 纸书智伴赛题参赛使用，
请勿外传"），它印在画面上、不是独立文字层，OCR 过滤只能让它不进旁白，
画面里却还看得见。这里用图像编辑模型逐页擦掉水印，**保留插画与正文文字**。

用法：
    python -m scripts.dewatermark jimu_tower [--workers 3] [--limit 2]

产物：output/<book>/pages_edit/pageNNN.png（与原图同尺寸，OCR 框仍然对得上）。
"""

import argparse
import base64
import json
import pathlib
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from PIL import Image

API = "https://api.siliconflow.cn/v1/images/generations"
MODEL = "Qwen/Qwen-Image-Edit"
PROMPT = (
    "Remove only the diagonal semi-transparent watermark text that repeats across "
    "this children's book page (it reads '仅供…创新大赛…纸书智伴…请勿外传'). "
    "Keep the illustration, every character, pose, color and composition exactly as is. "
    "Keep the printed story text unchanged. Do not add, rewrite or invent any words."
)


def _env(path=".env"):
    vals = {}
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            vals[k.strip()] = v.strip()
    return vals


def _edit(img_path: pathlib.Path, api_key: str, retries: int = 1) -> bool:
    src = Image.open(img_path).convert("RGB")
    size = src.size
    buf = BytesIO()
    src.save(buf, "PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    payload = {
        "model": MODEL,
        "prompt": PROMPT,
        "image": f"data:image/png;base64,{b64}",
    }
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                API, data=json.dumps(payload).encode(),
                headers={"Authorization": "Bearer " + api_key,
                         "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=240) as r:
                data = json.loads(r.read())
            items = data.get("images") or data.get("data") or []
            if not items:
                raise RuntimeError("返回里没有图片")
            item = items[0]
            url = item.get("url") if isinstance(item, dict) else item
            raw = urllib.request.urlopen(url, timeout=180).read()
            out_img = Image.open(BytesIO(raw)).convert("RGB")
            if out_img.size != size:
                # 编辑模型输出尺寸不固定，拉回原尺寸，保证 OCR 框坐标仍然适用
                out_img = out_img.resize(size, Image.LANCZOS)
            return out_img
        except Exception as e:
            if attempt >= retries:
                print(f"  [失败] {img_path.name}: {e}")
                return None
            time.sleep(2)
    return None


def main():
    ap = argparse.ArgumentParser(description="批量去页图水印")
    ap.add_argument("book_id")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 页，用于试效果")
    ap.add_argument("--force", action="store_true", help="已存在的也重做")
    args = ap.parse_args()

    root = pathlib.Path("output") / args.book_id
    src_dir = root / "pages"
    dst_dir = root / "pages_edit"
    dst_dir.mkdir(parents=True, exist_ok=True)
    files = sorted(src_dir.glob("*.png"), key=lambda p: p.stem)
    if args.limit:
        files = files[:args.limit]
    if not files:
        sys.exit(f"没有页图: {src_dir}")

    key = _env()["TEXT2IMAGE_API_KEY"]
    todo = [f for f in files if args.force or not (dst_dir / f.name).exists()]
    print(f"[dewatermark] {args.book_id}: {len(todo)}/{len(files)} 页待处理，"
          f"并发 {args.workers}")

    def work(f):
        res = _edit(f, key)
        if res is None:
            # 失败就复制原图，保证后续流程不断档（画面里会留有水印，但不至于缺页）
            res = Image.open(f).convert("RGB")
        res.save(dst_dir / f.name, "PNG")
        return f.name

    done = 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for name in pool.map(work, todo):
            done += 1
            print(f"  [{done}/{len(todo)}] {name}")
    print(f"[dewatermark] 完成 -> {dst_dir}")


if __name__ == "__main__":
    main()
