#!/usr/bin/env python
"""「生成 → 数一遍 → 不合格就重画」的闭环（数学启蒙页专用）。

为什么需要
----------
绘本里"三块、四块、五块"这种数字不是装饰，是给孩子的数学引导，画错等于教错。
但生图模型数不准：要 5 块画 7 块、要 9 块画 6 块，靠人工挑 4 张经常挑不出来。
把 `story_check` 的核对结果直接接到生成循环上，就能自动重画到画对为止：

    生成一张 → VLM 数人数/块数/表情 → 全部命中就定稿
                              ↘ 有硬错误 → 换一张再来（最多 N 次）

命中后同步做色调对齐，再写入 keyframes/<key>_redraw.png，后续 i2v 直接可用。

    ./.venv/Scripts/python.exe -m scripts.gen_count_ok --book book_e317cdf3 --pages 2,3,12
    ./.venv/Scripts/python.exe -m scripts.gen_count_ok --book xxx --pages 2 --tries 10
"""

import argparse
import json
import os
import shutil
import time
from pathlib import Path

# 必须和 pick_frames.py 一致走「以原页为参考重绘」。上一轮漏了这行，
# 环境变量落到 .env 里的 redraw，8 次全是纯文生图，块数从没画对过。
os.environ["KEYFRAME_MODE"] = "ref"
os.environ["PAGEPAL_CANDIDATE"] = "1"

from backend.agents.generation import imagegen, story_check
from scripts import harmonize as hm
from scripts.redraw_animate import prepare


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True)
    ap.add_argument("--pages", required=True, help="逗号分隔，如 2,3,12")
    ap.add_argument("--tries", type=int, default=8, help="每页最多尝试几次")
    ap.add_argument("--sleep", type=float, default=15, help="两次生成之间的间隔（避限流）")
    ap.add_argument("--no-harmonize", action="store_true")
    args = ap.parse_args()

    pages = {int(x) for x in args.pages.replace("，", ",").split(",") if x.strip().isdigit()}
    out = Path("output") / f"{args.book}_redraw"
    expanded, cards, out = prepare(args.book, out, pages, False)
    expanded = [it for it in expanded if it["page"].page_no in pages]
    if not expanded:
        raise SystemExit("没有匹配的镜头")

    data = story_check.load_book(args.book)
    ref = hm._default_ref(out) if not args.no_harmonize else None
    cand = out / "_candidates"
    cand.mkdir(parents=True, exist_ok=True)

    report = {}
    for it in expanded:
        key = it["clip_key"]
        facts = story_check.facts_for(data, key)
        print(f"\n=== {key} 目标：{facts.get('people_expected')} 人 / "
              f"{facts.get('count_item') or '-'}{facts.get('count') or '-'} / "
              f"{facts.get('emotion')} / 不许眼泪={facts.get('no_tears')} ===")
        best, best_err, last_err = None, None, []
        for attempt in range(1, args.tries + 1):
            frame = imagegen.generate(it["page"], it["shot"], cards, out,
                                      prev_frame=None, plan_override=it["plan"],
                                      key_prefix=key, ref_side=it["ref_side"],
                                      ref_box=it.get("ref_box"))
            if not frame or not Path(frame).exists() or "_fb" in Path(frame).name:
                print(f"  [{attempt}] 生成失败/兜底文生图，重试")
                time.sleep(max(args.sleep, 15))
                continue
            probe = cand / f"{key}_probe.png"
            shutil.copyfile(frame, probe)
            res = story_check.inspect_image(probe, facts)
            seen = res.get("seen") or {}
            last_err = res.get("errors") or []
            print(f"  [{attempt}] 人数={seen.get('people')} 块数={seen.get('count_seen')} "
                  f"表情={seen.get('expression')} 泪={seen.get('tears')}"
                  + (f"  ✗ {'；'.join(last_err)}" if last_err else "  ✓ 命中"))
            if not last_err:
                best = probe
                break
            if best_err is None:
                best_err = probe
            time.sleep(args.sleep)

        src = best or best_err
        if not src:
            print(f"[{key}] 全部失败，保持原关键帧不动")
            report[key] = {"ok": False}
            continue
        dst = out / "keyframes" / f"{key}_redraw.png"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        if ref and ref.exists() and not args.no_harmonize:
            hm.harmonize(dst, ref, dst)
        # 命中的那张也存进候选池，方便人工回看
        n = 1
        while (cand / f"{key}_v{n}.png").exists():
            n += 1
        shutil.copyfile(dst, cand / f"{key}_v{n}.png")
        report[key] = {"ok": bool(best), "file": str(dst), "version": n,
                       "errors": [] if best else last_err}
        print(f"[{key}] {'定稿' if best else '未命中，暂用最接近的一张'} -> {dst.name}")

    (out / "structured" / "count_ok.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n结果：", json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
