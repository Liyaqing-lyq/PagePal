#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用清洗后的正文重录某几页的朗读音轨。

为什么需要单独一个脚本：音轨是流水线早期产物，`.json` 里的 `ocr_text` 已经
写死在磁盘上。改完清洗规则后，只重跑 OCR 不值得（要再花一遍 VL/OCR 的钱），
直接把"这一页该念什么"重新拼出来、重录，再覆盖 audio/ 与 audio_fix/ 即可。

    ./.venv/Scripts/python.exe -m scripts.fix_audio --book book_e317cdf3 --pages 11
    ./.venv/Scripts/python.exe -m scripts.fix_audio --book <book> --pages 2,5,11
"""

import argparse
import json
import shutil
import wave
from pathlib import Path
from types import SimpleNamespace

from backend import config
from backend.agents.generation import voice
from backend.services.text_clean import clean_ocr, speakable


def dur(p: Path) -> float:
    try:
        with wave.open(str(p)) as w:
            return w.getnframes() / float(w.getframerate() or 16000)
    except Exception:
        return 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True)
    ap.add_argument("--pages", default="", help="逗号分隔，如 11 或 2,5,11；留空=全部")
    ap.add_argument("--dry-run", action="store_true", help="只打印将要朗读的文本")
    args = ap.parse_args()

    book = config.OUTPUT_DIR / args.book
    pages = [int(x) for x in args.pages.replace("，", ",").split(",") if x.strip().isdigit()]
    narr = {}
    np = book / "narration.json"
    if np.exists():
        try:
            narr = json.loads(np.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"narration.json 解析失败：{e}")
    if not pages:
        pages = sorted(int(p.stem.split("_")[-1])
                       for p in (book / "structured").glob("page_*.json"))

    for no in pages:
        pj = book / "structured" / f"page_{no:03d}.json"
        if not pj.exists():
            print(f"第{no}页缺结构化数据，跳过")
            continue
        d = json.loads(pj.read_text(encoding="utf-8"))
        # 旁白优先用人工核定的 narration.json：OCR 结果里数字和句子常被插图
        # 打乱（第 2 页会念成"三块、小满、花花只好在家里玩"），而这本书是
        # 数学启蒙，数字念错等于教错。
        manual = (narr or {}).get(str(no), "").strip()
        if manual:
            text = speakable(manual)
            src = "narration.json"
        else:
            text = speakable(clean_ocr(d.get("ocr_text") or "", d.get("ocr_blocks") or []))
            src = "OCR"
        if not text:
            print(f"第{no}页清洗后为空，跳过")
            continue
        print(f"--- 第{no}页将朗读（{src}）---\n{text}")
        if args.dry_run:
            continue

        shot = {"page_no": no, "narration": text, "lines": [], "camera": "静"}
        wav = voice.render(shot, book)
        print(f"  新音轨: {wav} ({dur(Path(wav)):.2f}s)")
        fix = book / "audio_fix" / f"p{no:03d}.wav"
        if fix.parent.exists():
            shutil.copy2(wav, fix)
            print(f"  已同步: {fix} ({dur(fix):.2f}s)")


if __name__ == "__main__":
    main()
