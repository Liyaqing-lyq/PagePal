#!/usr/bin/env python
"""批量给候选关键帧打分，把「挑图」从几十张压缩到几次确认。

为什么需要：每个镜头 4 张候选里，常混进限流兜底出来的纯文生图产物——
人物长相完全跑偏（红发陌生人、故事里没有的棕色怪物）、画风变成扁平矢量。
人眼逐张看 12 个镜头不现实，所以先用 VL 模型筛一遍。

**这里的口径必须比生成时的准入验收宽松**：
- 生成时：严格，任何硬项不过就重画；
- 挑图时：只淘汰「明显不是这一页」的（人数错、身份错、不是水彩绘本风、有分栏文字），
  动作/情绪/数量的细微差异只扣分不淘汰——因为那正是几张候选之间的差别所在，
  也正是需要人最后拍板的地方。

拆出来的镜头（p007a/p007b/p010a/p010b）只按该镜头的角色名单验收，不拿整页人数去卡。

用法：
    ./.venv/Scripts/python.exe -m scripts.score_candidates --book book_e317cdf3
    ./.venv/Scripts/python.exe -m scripts.score_candidates --book book_e317cdf3 --pages 2,7
"""

import argparse
import json
from pathlib import Path
from typing import Dict, List

from backend import config
from backend.agents.understanding import visual_bible as vb

SOFT_KEYS = ("action_ok", "emotion_ok", "count_ok", "composition_ok")


def _load(out: Path, name: str) -> Dict:
    """视觉圣经在书目录根下，画面规划在 structured/ 下，两个位置都试。"""
    for p in (out / "structured" / name, out / name):
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
    return {}


def _analyzer():
    from backend.services.vlm_client import ImageObjectAnalyzer
    return ImageObjectAnalyzer(config.image_analysis_url, config.image_api_key,
                               config.image_model)


def _strip_json(raw):
    if isinstance(raw, dict):
        return None if raw.get("error") else raw
    text = str(raw or "")
    for block in (text, text[text.find("{"): text.rfind("}") + 1]):
        try:
            data = json.loads(block)
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    return None


def _as_bool(v, default=True) -> bool:
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("true", "yes", "1", "是", "对", "通过"):
        return True
    if s in ("false", "no", "0", "否", "不", "未"):
        return False
    return default


def _shot_spec(out: Path, key: str, pages: Dict, plans: Dict,
               bible: Dict, shots: Dict) -> Dict:
    """构造这一镜头的验收规格。拆出来的镜头只认自己那份角色名单。"""
    no = int(key[1:4])
    plan = plans.get(str(no)) or {}
    page = pages.get(str(no)) or {}
    side = key[4:] if len(key) > 4 else ""

    names: List[str] = list(page.get("characters") or [])
    action = plan.get("action_cn") or ""
    emotion = plan.get("emotion_show_cn") or ""
    scene = plan.get("scene_cn") or ""
    count, item = plan.get("count"), plan.get("count_item") or ""

    if side in ("a", "b"):
        s = "left" if side == "a" else "right"
        action = plan.get(f"split_{s}_cn") or action
        scene = plan.get(f"split_{s}_cn") or scene
        count, item = None, ""          # 分镜头不继承整页的数量要求
        emotion = ""
        # 关键：用 shot_plan 里该镜头自己的角色，避免"单人镜头被要求出现两个人"
        for sh in (shots.get(str(no)) or {}).get("shots") or []:
            if sh.get("clip_key") == key and sh.get("characters"):
                names = list(sh["characters"])
                break

    chars = []
    for n in names:
        info = vb.get(bible, n) or {}
        chars.append({"name": n,
                      "species_cn": info.get("species_cn") or "人类小孩"})
    return {"names": names, "characters": chars, "action_cn": action,
            "count": count, "count_item": item, "emotion_cn": emotion,
            "scene_cn": scene}


def _prompt(spec: Dict) -> str:
    n = len(spec["names"])
    who = ("画面里必须正好有 %d 个小孩/角色：%s。" % (n, "、".join(spec["names"]))
           if n else "本镜头没有指定角色。")
    count_rule = (f"画面里「{spec['count_item']}」是否正好 {spec['count']} 个？"
                  if spec["count"] else "本镜头不要求精确数量。")
    return (
        "你是绘本动画的选片员。下面这张图是给儿童看的动画关键帧，请判断它是否"
        "「画的就是这一页」，只输出 JSON。\n"
        f"{who}\n"
        f"场景：{spec['scene_cn'] or '与原绘本一致'}。\n"
        f"应该做的动作：{spec['action_cn'] or '无特别要求'}。\n"
        f"{count_rule}\n"
        f"应该表现的情绪：{spec['emotion_cn'] or '无特别要求'}。\n\n"
        "判断口径（重要，不要吹毛求疵）：\n"
        "- count_ok：人数是否与上面一致（拆出来的单人镜头就只应有 1 人）；\n"
        "- identity_ok：角色是不是这本绘本里的孩子——只看大致特征"
        "（黑发双丸子头/小辫子、红或粉色系衣服、一个小狗）。"
        "**发饰的位置、图案细节、衣服花纹不同都不算不合格**；\n"
        "- species_ok：小狗要还是狗，不能画成饭团、玩偶、大怪物；\n"
        "- style_ok：是否柔和的儿童绘本水彩手绘风（有墨线、纸纹、淡彩），"
        "而不是扁平矢量/3D/照片；\n"
        "- single_ok：是不是一整张单场景画面，没有分格、分栏、拼贴、图文排版；\n"
        "- no_text：有没有成句文字、对话气泡、标签。"
        "右下角半透明「AI生成」水印不算；\n"
        "- proportions_ok：人物是否正常儿童比例、全身或大半身入画，"
        "不是大头特写、不是巨人；\n"
        "- action_ok：上面写的动作有没有做出来（动作不完全是常见情况，如实回答即可）；\n"
        "- emotion_ok：情绪是否到位；\n"
        "- composition_ok：人物和本页道具是否占据画面主要位置，不是缩在角落。\n\n"
        '{"count_ok": true/false, "identity_ok": true/false, "species_ok": true/false,'
        '"style_ok": true/false, "single_ok": true/false, "no_text": true/false,'
        '"proportions_ok": true/false, "action_ok": true/false,'
        '"emotion_ok": true/false, "composition_ok": true/false,'
        '"found": "一句话：你实际看到什么",'
        '"issues": ["主要问题，最多两条"]}'
    )


def _evaluate(img: Path, spec: Dict) -> Dict:
    try:
        raw = _analyzer()._call_non_stream({"image_path": str(img),
                                            "prompt": _prompt(spec)})
    except Exception as e:
        return {"usable": True, "score": 0, "hard_fail": [],
                "issues": [f"评分调用失败: {e}"], "found": ""}

    data = _strip_json(raw)
    if not data:
        return {"usable": True, "score": 0, "hard_fail": [],
                "issues": ["评分结果不可解析"], "found": ""}

    checks = {k: _as_bool(data.get(k)) for k in
              ("count_ok", "identity_ok", "species_ok", "style_ok",
               "single_ok", "no_text", "proportions_ok",
               "action_ok", "emotion_ok", "composition_ok")}
    # 只有"根本不是这一页"才算淘汰；动作/情绪只扣分
    hard = [k for k in ("count_ok", "identity_ok", "species_ok", "style_ok",
                        "single_ok", "no_text", "proportions_ok") if not checks[k]]
    pts = sum(1 for k in SOFT_KEYS if checks[k])
    return {"usable": not hard, "score": pts, "hard_fail": hard,
            "checks": checks,
            "issues": [str(x) for x in (data.get("issues") or [])][:2],
            "found": str(data.get("found") or "")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--pages", default="", help="只评这几页，如 2,7")
    args = ap.parse_args()

    out = Path(args.out) if args.out else Path("output") / f"{args.book}_redraw"
    cand = out / "_candidates"
    if not cand.exists():
        raise SystemExit(f"没有候选目录：{cand}")

    plans = _load(out, "visual_plan.json")
    bible = _load(out, "visual_bible.json")
    shots = _load(out, "shot_plan.json")
    pages = {}
    for p in (Path("output") / args.book / "structured").glob("page_*.json"):
        try:
            pages[str(int(p.stem.split("_")[-1]))] = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
    only = {int(x) for x in args.pages.split(",") if x.strip()} if args.pages else None

    scores: Dict[str, Dict] = {}
    for f in sorted(cand.glob("*_v*.png")):
        key, ver = f.stem.rsplit("_v", 1)[0], f.stem.rsplit("_v", 1)[1]
        try:
            no = int(key[1:4])
        except ValueError:
            continue
        if only and no not in only:
            continue

        res = _evaluate(f, _shot_spec(out, key, pages, plans, bible, shots))
        scores.setdefault(key, {})[ver] = {"file": f.name, **res}
        print(f"[{'OK ' if res['usable'] else 'FAIL'}] {f.name:<16} {res['score']:>2}分  "
              f"{'/'.join(res['hard_fail']) or '':<28} {(res['issues'] or [''])[0][:54]}")

    picks: Dict[str, str] = {}
    print()
    for key, vers in sorted(scores.items()):
        usable = [(v, d) for v, d in vers.items() if d["usable"]]
        if not usable:
            print(f"[warn] {key} 没有可用候选：{len(vers)} 张全部不合格，需重跑")
            continue
        best = max(usable, key=lambda x: (x[1]["score"], -int(x[0])))
        picks[key] = best[0]
        others = [v for v, _ in usable if v != best[0]]
        print(f"[pick] {key} -> v{best[0]}（{best[1]['score']}分）"
              f"{'，其余可用：v' + ',v'.join(others) if others else ''}")

    (cand / "scores.json").write_text(
        json.dumps({"scores": scores, "recommend": picks}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    print(f"\n评分表: {cand / 'scores.json'}")
    print(json.dumps(picks, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
