#!/usr/bin/env python
"""画面故事逻辑检验 CLI。

    ./.venv/Scripts/python.exe -m scripts.check_story --book book_e317cdf3
    ./.venv/Scripts/python.exe -m scripts.check_story --book book_e317cdf3 --pages 2,3,8
    ./.venv/Scripts/python.exe -m scripts.check_story --book book_e317cdf3 --no-motion

硬错误会以 FAIL 标出并返回非 0 退出码，方便在出片流水线里做闸门：
    ... && python -m scripts.check_story --book xxx || echo "先修画面再合成"
"""

import argparse
import sys

from backend.agents.generation import story_check


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True)
    ap.add_argument("--pages", default="", help="只查这几页，如 2,3,8")
    ap.add_argument("--no-audio", action="store_true", help="跳过配音核对（省 ASR 调用）")
    ap.add_argument("--no-motion", action="store_true", help="跳过视频帧核对")
    ap.add_argument("--allow-fail", action="store_true", help="有 FAIL 也返回 0")
    args = ap.parse_args()

    pages = [int(x) for x in args.pages.replace("，", ",").split(",") if x.strip().isdigit()] or None
    payload = story_check.run(args.book, pages=pages,
                              do_audio=not args.no_audio,
                              do_motion=not args.no_motion)
    n = story_check.summary(payload)
    print(f"\n合计：OK {n.get('OK', 0)} / WARN {n.get('WARN', 0)} / FAIL {n.get('FAIL', 0)}")
    if n.get("FAIL") and not args.allow_fail:
        sys.exit(1)


if __name__ == "__main__":
    main()
