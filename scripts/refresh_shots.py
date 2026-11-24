#!/usr/bin/env python
"""只给指定镜头重跑图生视频，并核对数学页的积木数。

为什么单独一个脚本
------------------
`no_i2v` 能把数学页的积木数 100% 保住，但代价是那一页变成缓慢推拉的静帧，
用户明确要求「还是要动画效果」。这个脚本把动画放回来，同时用 VLM 在**视频中段
抽帧**重新数一遍积木：块数变了就重提交，直到合格为止；始终不合格才降级推拉。

    ./.venv/Scripts/python.exe -m scripts.refresh_shots --book book_e317cdf3 \
        --clips p002,p003,p012
    ... --clips p002 --no-final      # 只出片段，不重合成

注意：不会重绘关键帧。关键帧先用 gen_count_ok.py / pick_frames.py 定稿。
"""

import argparse
import os
import shutil
import tempfile
from pathlib import Path

import cv2
from PIL import Image

# videogen._prompt 靠这个开关区分「AI 重绘帧（可以让角色动）」和
# 「原画直通帧（必须连印刷文字一起锁死）」。不设会走错分支，动画起不来。
os.environ["KEYFRAME_MODE"] = "ref"

from backend import config
from backend.agents.generation import compose, story_check, videogen
from scripts.redraw_animate import prepare


def mid_frame(clip: Path, dst: Path, frac: float = 0.55):
    """抽视频中段一帧，用来检查 i2v 有没有偷偷改掉画面。"""
    cap = cv2.VideoCapture(str(clip))
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1)
    cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(n * frac)))
    ok, fr = cap.read()
    cap.release()
    if not ok:
        return None
    Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB)).save(dst)
    return dst


def hard_errors(errors):
    """把「人数 / 积木数 / 多余肢体」当硬错误；表情微浮动交给 story_check 的 warn。

    第 12 页曾被生成出三只手，i2v 也可能在动起来时补一只手——这类硬伤和
    数字画错同级，必须让视频重提交，不能只看人数和积木。
    """
    return [e for e in errors
            if any(w in e for w in ("积木", "人数", "没数到", "没画出来", "宠物",
                                    "多余肢体", "第三只手", "多出一只手"))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True)
    ap.add_argument("--clips", required=True, help="逗号分隔，如 p002,p003,p012")
    ap.add_argument("--tries", type=int, default=2, help="不合格最多重提交几次")
    ap.add_argument("--no-final", action="store_true", help="只出片段，不重合成")
    args = ap.parse_args()

    keys = {x.strip() for x in args.clips.replace("，", ",").split(",") if x.strip()}
    book = args.book
    out = Path(config.OUTPUT_DIR) / f"{book}_redraw"
    expanded, _cards, out = prepare(book, out, None, False)
    data = story_check.load_book(book)
    tmp = Path(tempfile.mkdtemp(prefix="refresh_shots_"))
    best = {}

    pending = [it for it in expanded if it["clip_key"] in keys]
    for it in pending:
        clip = out / "clips" / f"{it['clip_key']}.mp4"
        if clip.exists():
            best[it["clip_key"]] = tmp / f"best_{it['clip_key']}.mp4"
            shutil.copy2(clip, best[it["clip_key"]])

    for attempt in range(1, args.tries + 1):
        batch = [(it["page"], it["shot"],
                  out / "keyframes" / f"{it['clip_key']}_redraw.png")
                 for it in pending]
        print(f"\n=== 第 {attempt} 轮：提交 {len(batch)} 个镜头 ===")
        videogen.generate_batch(batch, out, fallback="kenburns", log=print)

        failed = []
        for it in pending:
            key = it["clip_key"]
            clip = out / "clips" / f"{key}.mp4"
            frame = mid_frame(clip, tmp / f"{key}_mid.png") if clip.exists() else None
            if not frame:
                failed.append(key)
                print(f"  {key}: 抽帧失败")
                continue
            facts = story_check.facts_for(data, key)
            res = story_check.inspect_image(frame, facts)
            seen = res.get("seen") or {}
            bad = hard_errors(res.get("errors") or [])
            print(f"  {key}: 中段帧 人数={seen.get('people')} "
                  f"积木={seen.get('count_seen')} "
                  + ("✗ " + "；".join(bad) if bad else "✓ 数字保住了"))
            if bad:
                failed.append(key)
            elif clip.exists():
                # 每一轮合格的都留一份，后面重提交失败也不会把好的覆盖掉
                best[key] = tmp / f"best_{key}.mp4"
                shutil.copy2(clip, best[key])
        if not failed:
            break
        pending = [it for it in pending if it["clip_key"] in failed]
        print(f"  待重提交：{', '.join(failed)}")

    # 恢复每台镜头最后一次合格的片段
    for key, src in best.items():
        if src.exists():
            shutil.copy2(src, out / "clips" / f"{key}.mp4")
    print(f"\n[refresh] 已定稿 {len(best)} 个片段")

    if args.no_final:
        return
    shots = []
    for it in expanded:
        clip = out / "clips" / f"{it['clip_key']}.mp4"
        if clip.exists():
            shots.append((it["page"], it["shot"], clip, it["audio"]))
    final = compose.merge(shots, out, transition="xfade")
    if final and Path(final).exists():
        print(f"[refresh] 成片 {Path(final).stat().st_size / 1024 / 1024:.1f} MB → {final}")


if __name__ == "__main__":
    main()
