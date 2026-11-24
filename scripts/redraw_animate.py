#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把一本书重出成「AI 重新绘制」的动画成片（不取插画任何像素）。

链路：文字/分镜/角色卡 → 以原绘本画面为参考重绘每页 → 真图生视频
      → 按原配音时长合成。不重跑 OCR/VLM/TTS，不碰原插画像素。

方案 2 + 3（用户选定）：
- 方案 3：`composition=split` 的页（如「花花在家、小满在草地」）自动拆成
  两个独立镜头，各自一张图、一段视频、半段配音，从根上避开分屏失败；
- 方案 2：先用 `scripts/pick_frames.py` 每个镜头出 4 张候选、人工挑，
  再用 `--picks picks.json` 应用挑选结果后出片。

常用：
    # 1) 出候选 + 总览图，然后编辑 output/<book>_redraw/picks.json
    ./.venv/Scripts/python.exe -m scripts.pick_frames --book book_e317cdf3 --count 4

    # 2) 应用挑选结果 → 图生视频 → 合成成片
    ./.venv/Scripts/python.exe -m scripts.redraw_animate --book book_e317cdf3 \
        --picks output/book_e317cdf3_redraw/picks.json

    # 不挑图、全自动重跑（不拆镜头可加 --no-split）
    ./.venv/Scripts/python.exe -m scripts.redraw_animate --book book_e317cdf3
"""

import argparse
import json
import os
import wave
from pathlib import Path
from types import SimpleNamespace

# ref：以原页插画区域为参考重新绘制（画面内容由提示词决定，能改动作/表情）。
# img2img 在普通页会把积木重绘成砖块、多格页画成"一个人出现好几次"，已弃用默认。
os.environ.setdefault("KEYFRAME_MODE", "ref")

from backend import config
from backend.agents.generation import (compose, imagegen, shot_plan,
                                       videogen, visual_plan)
from backend.agents.understanding import character_card
from backend.agents.understanding import visual_bible as vb


def wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() / float(w.getframerate() or 16000)
    except Exception:
        return 0.0


def build_items(book: str, out: Path, only, keep_cover: bool):
    """按原书结构化产物重建 [(page, shot, audio, dur)]。"""
    src = config.OUTPUT_DIR / book
    segs_path = src / "structured" / "segments.json"
    caps = {}
    if segs_path.exists():
        caps = {s["page_no"]: s.get("caption", "")
                for s in json.loads(segs_path.read_text(encoding="utf-8"))}

    pages_json = sorted((src / "structured").glob("page_*.json"))
    if not pages_json:
        raise SystemExit(f"找不到结构化产物：{src / 'structured'}")
    first_no = min((int(json.loads(p.read_text(encoding="utf-8")).get("page_no") or 0)
                    for p in pages_json), default=0)

    items = []
    for pj in pages_json:
        d = json.loads(pj.read_text(encoding="utf-8"))
        no = int(d.get("page_no") or 0)
        if not no or (only and no not in only):
            continue
        # PDF 首页通常是封面/版权页，没有情节，做成动画很奇怪
        if not keep_cover and not only and no == first_no:
            print(f"  第{no}页是封面/首页，跳过（--keep-cover 可保留）")
            continue
        audio = src / "audio_fix" / f"p{no:03d}.wav"
        if not audio.exists():
            audio = src / "audio" / f"p{no:03d}.wav"
        if not audio.exists():
            print(f"  第{no}页缺音轨，跳过")
            continue
        dur = wav_duration(audio)
        if dur <= 0:
            print(f"  第{no}页音轨时长为 0，跳过")
            continue
        page = SimpleNamespace(
            page_no=no,
            image_path=d.get("image_path") or "",
            ocr_text=d.get("ocr_text") or "",
            ocr_blocks=d.get("ocr_blocks") or [],
            image_regions=d.get("image_regions") or [],
            characters=d.get("characters") or [],
            scene=d.get("scene") or "",
            narrative_event=d.get("narrative_event") or "",
            vlm_description=d.get("vlm_description") or "",
            emotion=d.get("emotion") or "",
        )
        shot = {
            "page_no": no,
            "event": page.narrative_event or page.vlm_description,
            "narration": caps.get(no) or page.narrative_event,
            "lines": [],
            "camera": "推",
            "duration_s": dur,
        }
        items.append({"page": page, "shot": shot, "audio": audio, "dur": dur})
    return items


def prepare(book: str, out: Path, only, keep_cover: bool, split_shots: bool = True):
    """公共准备阶段：视觉圣经 → 画面规划 → 分镜拆分 → 展开成镜头列表。

    `scripts/pick_frames.py` 也调用它，保证「出候选」和「出片」看到的是同一份
    shot_plan，不会挑完图又按另一套镜头生成。
    """
    out.mkdir(parents=True, exist_ok=True)
    items = build_items(book, out, only, keep_cover)
    if not items:
        raise SystemExit("没有可处理的页（缺音轨或筛选为空）")

    cards = character_card.load_cards(book)
    bible = vb.build(out, cards, [it["page"] for it in items])

    # 逐页画面规划。旧的 split 页缓存缺子镜头英文指令，build_page 会自动重建。
    for it in items:
        names = vb.resolve_characters(list(it["page"].characters or []), bible)
        visual_plan.build_page(out, it["page"], it["shot"], bible, names)

    plans = shot_plan.load_plans(out)
    pages_by_no = {it["page"].page_no: it["page"] for it in items}
    sp = shot_plan.build(out, plans, pages_by_no, force=True)
    expanded = shot_plan.expand(items, out, sp, enabled=split_shots)
    print(f"[redraw] {book}: {len(items)} 页 → {len(expanded)} 个镜头"
          f"（KEYFRAME_MODE={os.environ.get('KEYFRAME_MODE')}，"
          f"拆镜头={'开' if split_shots else '关'}）")
    for it in expanded:
        print(f"    {it['clip_key']:<8} {it['label']:<14} 配音 {it['dur']:.2f}s"
              f"{'  [参考右半页]' if it['ref_side'] == 'right' else ''}")
    return expanded, cards, out


def generate_keyframes(expanded, cards, out: Path, resume: bool):
    keyframes = {}
    kf_dir = out / "keyframes"
    kf_dir.mkdir(parents=True, exist_ok=True)
    for it in expanded:
        key = it["clip_key"]
        target = kf_dir / f"{key}_redraw.png"
        if resume and target.exists() and target.stat().st_size > 0:
            keyframes[key] = target
            print(f"[redraw] {key} 复用已有关键帧")
            continue
        frame = imagegen.generate(it["page"], it["shot"], cards, out,
                                  prev_frame=None,
                                  plan_override=it["plan"],
                                  key_prefix=key,
                                  ref_side=it["ref_side"],
                                  ref_box=it.get("ref_box"))
        if frame and Path(frame).exists():
            try:
                Path(frame).replace(target)
            except Exception:
                target = Path(frame)
            keyframes[key] = target
            print(f"[redraw] {key} 重绘完成：{target.name}")
        else:
            print(f"[redraw] {key} 重绘失败，跳过")
    if not keyframes:
        raise SystemExit("没有任何镜头重绘成功")
    return keyframes


def make_video(expanded, out: Path, keyframes, no_final: bool):
    vid_items = [(it["page"], it["shot"], keyframes[it["clip_key"]])
                 for it in expanded if it["clip_key"] in keyframes]
    clips = videogen.generate_batch(vid_items, out, fallback="kenburns", log=print)
    if not clips:
        raise SystemExit("图生视频全部失败")
    if no_final:
        print("[redraw] 只出片段：", ", ".join(sorted(str(k) for k in clips if isinstance(k, str))))
        return None

    shots = []
    for it in expanded:
        clip = clips.get(it["clip_key"])
        if clip:
            shots.append((it["page"], it["shot"], clip, it["audio"]))
    if not shots:
        raise SystemExit("没有可合成的片段")
    final = compose.merge(shots, out, transition="xfade")
    print("[redraw] 成片:", final)
    if final and Path(final).exists():
        print("[redraw] 大小: %.1f MB" % (Path(final).stat().st_size / 1024 / 1024))
    return final


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True, help="output 下的书目录名")
    ap.add_argument("--out", default="", help="输出目录，默认 <book>_redraw")
    ap.add_argument("--pages", default="", help="只处理这几页，逗号分隔，如 7,8")
    ap.add_argument("--keep-cover", action="store_true")
    ap.add_argument("--no-final", action="store_true", help="只出片段，不合成")
    ap.add_argument("--resume", action="store_true", help="复用已存在的关键帧")
    ap.add_argument("--picks", default="", help="人工挑图结果 picks.json")
    ap.add_argument("--no-split", action="store_true",
                    help="关闭方案 3（不拆多场景页，退回整页生成）")
    args = ap.parse_args()

    only = {int(x) for x in args.pages.replace("，", ",").split(",")
            if x.strip().isdigit()}
    out = Path(args.out) if args.out else config.OUTPUT_DIR / (args.book + "_redraw")
    expanded, cards, out = prepare(args.book, out, only, args.keep_cover,
                                   split_shots=not args.no_split)

    if args.picks:
        p = Path(args.picks)
        if not p.exists():
            raise SystemExit(f"挑图文件不存在：{p}")
        picks = json.loads(p.read_text(encoding="utf-8"))
        shot_plan.apply_picks(out, picks)
        print(f"[redraw] 已应用 {len(picks)} 个挑选结果")

    keyframes = generate_keyframes(expanded, cards, out,
                                   resume=args.resume or bool(args.picks))
    make_video(expanded, out, keyframes, args.no_final)


if __name__ == "__main__":
    main()
