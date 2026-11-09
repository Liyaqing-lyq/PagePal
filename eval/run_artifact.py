"""冷链路产物体检：不花一分钱，纯本地核对"一本书有没有真的做出来"。

用法：
    python eval/run_artifact.py                # 体检书架上所有书
    python eval/run_artifact.py --book book_i2v_full

逐页检查（按产物阶段自动选择适用项，不适用的记为跳过）：
  1. 页图 pages/ 里有这一页（兼容 page1.png / page_001.png / 截图原名）
  2. 关键帧 keyframes/pNNN_a0.png（旧版流水线没有此产物 → 跳过，不计失败）
  3. 片段 merged/pNNN.mp4 优先，退而用 clips/pNNN.mp4
  4. 片段时长 2~30s；merged 片段必须带音轨（clips 是无声中间产物，不强制）
  5. 配音 audio/pNNN.wav 存在、时长 > 0.3s、平均音量 > -50dB
  6. segments.json 覆盖每一页，且每页有 caption
整本：
  7. final.mp4 存在、可解码、时长与各页片段之和偏差 ≤ max(2s, 10%)
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import imageio_ffmpeg
    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    FFMPEG = "ffmpeg"

MIN_AUDIO_S = 0.3
SILENCE_DB = -50.0
MIN_FRAME = 512


def probe(path: Path) -> dict:
    """用 ffmpeg -i 读时长/分辨率/有无音轨（环境里没有 ffprobe）。"""
    if not path.exists():
        return {"ok": False, "err": "文件不存在"}
    p = subprocess.run([FFMPEG, "-i", str(path)], capture_output=True, text=True,
                       encoding="utf-8", errors="ignore")
    err = p.stderr or ""
    dur = None
    m = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", err)
    if m:
        dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    w = h = None
    mv = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", err)
    if mv:
        w, h = int(mv.group(1)), int(mv.group(2))
    return {"ok": dur is not None, "dur": dur, "w": w, "h": h,
            "audio": "Audio:" in err}


def mean_volume(path: Path):
    p = subprocess.run([FFMPEG, "-i", str(path), "-af", "volumedetect",
                        "-f", "null", "-"], capture_output=True, text=True,
                       encoding="utf-8", errors="ignore")
    m = re.search(r"mean_volume: (-?\d+\.?\d*) dB", p.stderr or "")
    return float(m.group(1)) if m else None


def find_page_img(pages_dir: Path, i: int):
    """页图命名没有统一规范，按几种常见写法找。"""
    if not pages_dir.exists():
        return None
    cands = [f"p{i:03d}", f"page_{i:03d}", f"page{i}", f"page-{i}", f"{i:03d}", str(i)]
    files = sorted(pages_dir.iterdir(), key=lambda p: p.name)
    for c in cands:
        for f in files:
            if f.stem.lower() == c.lower():
                return f
    # 兜底：按文件名排序取第 i 个（"屏幕截图 xxx.png" 这类原始名）
    imgs = [f for f in files if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")]
    return imgs[i - 1] if len(imgs) >= i else None


def check_book(bid: str, pages: int) -> dict:
    out = ROOT / "output" / bid
    rows = []
    for i in range(1, pages + 1):
        tag = f"p{i:03d}"
        fails, skips, notes = [], [], []

        if not find_page_img(out / "pages", i):
            fails.append("缺页图")

        kf = out / "keyframes" / f"{tag}_a0.png"
        if kf.exists():
            try:
                from PIL import Image
                with Image.open(kf) as im:
                    kw, kh = im.size
                if min(kw, kh) < MIN_FRAME:
                    notes.append(f"关键帧偏小 {kw}x{kh}")
            except Exception as e:
                fails.append(f"关键帧坏 {type(e).__name__}")
        elif (out / "keyframes").exists() and any((out / "keyframes").iterdir()):
            fails.append("缺本页关键帧")
        else:
            skips.append("无关键帧（旧版流水线）")

        merged = out / "merged" / f"{tag}.mp4"
        clip = merged if merged.exists() else out / "clips" / f"{tag}.mp4"
        if not clip.exists():
            fails.append("缺动画片段")
            info = {"ok": False, "dur": None}
        else:
            info = probe(clip)
            if not info["ok"]:
                fails.append("片段不可读")
            else:
                if not (2.0 <= (info["dur"] or 0) <= 30.0):
                    fails.append(f"时长异常 {info['dur']:.1f}s")
                if clip is merged and not info["audio"]:
                    fails.append("合成片段无音轨")
                elif clip is not merged and not info["audio"]:
                    skips.append("clips 无声（正常）")

        wav = out / "audio" / f"{tag}.wav"
        wav_dur = None
        if not wav.exists():
            fails.append("缺配音")
        else:
            wv = probe(wav)
            wav_dur = wv["dur"]
            if not wv["ok"] or (wav_dur or 0) < MIN_AUDIO_S:
                fails.append("配音过短")
            else:
                mv = mean_volume(wav)
                if mv is not None and mv < SILENCE_DB:
                    fails.append(f"配音静音 {mv}dB")

        rows.append({"page": i, "ok": not fails, "fails": fails, "skips": skips,
                     "notes": notes,
                     "stage": "merged" if clip is merged else "clips",
                     "clip_dur": round(info["dur"], 2) if info.get("dur") else None,
                     "res": f"{info.get('w')}x{info.get('h')}" if info.get("w") else None,
                     "wav_dur": round(wav_dur, 2) if wav_dur else None})

    final = out / "final.mp4"
    fin = probe(final) if final.exists() else {"ok": False, "dur": None}
    merged_rows = [r for r in rows if r["stage"] == "merged"]
    total = sum(r["clip_dur"] or 0 for r in merged_rows)
    if not merged_rows:
        final_ok, final_note = fin["ok"], "无 merged 片段，仅校验可读"
    elif not fin["ok"]:
        final_ok, final_note = False, "final.mp4 不可读"
    else:
        gap = abs((fin["dur"] or 0) - total)
        final_ok = gap <= max(2.0, total * 0.1)
        final_note = f"整本 {fin['dur']:.1f}s vs 片段合计 {total:.1f}s"

    seg_ok, seg_note = True, ""
    segp = out / "structured" / "segments.json"
    if segp.exists():
        data = json.loads(segp.read_text(encoding="utf-8"))
        segs = data if isinstance(data, list) else data.get("segments", [])
        covered = {s.get("page_no") for s in segs}
        missing = [i for i in range(1, pages + 1) if i not in covered]
        empty_cap = [s.get("page_no") for s in segs if not (s.get("caption") or "").strip()]
        if missing:
            seg_ok, seg_note = False, f"缺页 {missing}"
        if empty_cap:
            seg_ok, seg_note = False, (seg_note + "；" if seg_note else "") + f"无画面描述 {empty_cap}"
    else:
        seg_ok, seg_note = False, "缺 segments.json"

    return {"book_id": bid, "pages": pages, "pages_ok": sum(r["ok"] for r in rows),
            "rows": rows, "final_ok": final_ok, "final_note": final_note,
            "final_dur": round(fin["dur"], 1) if fin.get("dur") else None,
            "segments_ok": seg_ok, "segments_note": seg_note}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", default="")
    args = ap.parse_args()

    shelf = json.loads((ROOT / "data" / "bookshelf.json").read_text(encoding="utf-8"))
    books = shelf.get("books", [])
    if args.book:
        books = [b for b in books if b["book_id"] == args.book]
    if not books:
        print("书架上没有书")
        return 1

    reports = [check_book(b["book_id"], int(b.get("pages") or 0)) for b in books]
    (ROOT / "eval" / "artifact_report.json").write_text(
        json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["# 冷链路产物体检", "",
             "- 检查项：页图 / 关键帧 / 动画片段 / 片段时长 / 音轨 / 配音 / 配音非静音 / 分段覆盖 / 整本合成",
             "- 说明：clips 是无声中间产物，音轨只在 merged 上强制要求；无关键帧的旧书记为跳过，不计失败。",
             ""]
    for r in reports:
        lines += [f"## {r['book_id']}　**{r['pages_ok']}/{r['pages']} 页通过**"
                  f"　整本合成{'✅' if r['final_ok'] else '❌'}（{r['final_note']}）"
                  f"　分段{'✅' if r['segments_ok'] else '❌ ' + r['segments_note']}", "",
                  "| 页 | 阶段 | 时长 | 分辨率 | 配音 | 判定 | 问题 |", "|---|---|---|---|---|---|---|"]
        for row in r["rows"]:
            issue = "、".join(row["fails"]) or ("；".join(row["skips"] + row["notes"]) or "—")
            lines.append(f"| {row['page']} | {row['stage']} | {row['clip_dur'] or '—'}s | "
                         f"{row['res'] or '—'} | {row['wav_dur'] or '—'}s | "
                         f"{'✅' if row['ok'] else '❌'} | {issue} |")
        lines.append("")
    (ROOT / "eval" / "artifact_report.md").write_text("\n".join(lines), encoding="utf-8")

    for r in reports:
        print(f"{r['book_id']}: {r['pages_ok']}/{r['pages']} 页通过 | final={'OK' if r['final_ok'] else 'FAIL'} "
              f"({r['final_note']}) | segments={'OK' if r['segments_ok'] else r['segments_note']}")
        for b in [x for x in r["rows"] if not x["ok"]]:
            print(f"   ❌ p{b['page']}: {'、'.join(b['fails'])}")
    print(f"\n报告：{ROOT/'eval'/'artifact_report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
