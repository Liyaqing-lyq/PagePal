"""分镜拆分（方案 3）：把「两个地点同时发生」的一页拆成两个独立镜头。

为什么必须拆，而不是分屏：
`Qwen-Image-Edit-2509` 是单图编辑接口，没有姿态/构图控制。实测第 7 页
「花花在家、小满在草地」：
- 整页一次生成 → 连续 3 次只剩一个孩子；
- 左右各生成一次再拼 → 两半都变成同一片草地。
结论：让模型在一张图里同时处理两个不同场景，超出这个模型的能力。
把这一页**在时间轴上拆成两段**（各占一页配音的一半），每段只有一个人物、
一个地点、一个动作，就退化成已经验证成功的「短英文单场景」情形。

拆分的代价是片段数 +1：
- 关键帧 `keyframes/p007a_redraw.png`、`p007b_redraw.png`
- 视频片段 `clips/p007a.mp4`、`p007b.mp4`
- 音轨 `audio_split/p007a.wav`、`p007b.wav`（按两个分句字数比例切原音轨）
- 合成时两段相加 = 原页时长，全书总时长不变

产物：`structured/shot_plan.json`，人工可改（改 `audio_ratio` 可调整两段的配音分配）。
"""

import json
import shutil
import wave
from copy import copy
from pathlib import Path
from typing import Dict, List, Optional

_SIDES = (("a", "left", "左镜头"), ("b", "right", "右镜头"))
_MIN_RATIO, _MAX_RATIO = 0.35, 0.65


def _plan_path(book_dir: Path) -> Path:
    return Path(book_dir) / "structured" / "visual_plan.json"


def _out_path(book_dir: Path) -> Path:
    return Path(book_dir) / "structured" / "shot_plan.json"


def load_plans(book_dir: Path) -> Dict:
    p = _plan_path(book_dir)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _scene_boxes(page) -> List[List[float]]:
    """取出这一页的「场景区域」，按从左到右排序。

    第 7 页原页是左右两幅跨页图，OCR/VLM 阶段已经把两幅图分别标成
    region_type=scene（"花花的家" / "草地"）。拆镜头时各取自己那幅作参考图：
    既完整包含人物与背景，又让两个镜头来自同一张原页、画风同源。
    """
    regs = getattr(page, "image_regions", None) or []
    out = []
    for r in regs:
        if str(r.get("region_type") or "") != "scene":
            continue
        b = r.get("bbox")
        if not b or len(b) < 4:
            continue
        try:
            x0, y0, a, c = (float(v) for v in b[:4])
        except (TypeError, ValueError):
            continue
        x1, y1 = (a, c) if (a >= x0 and c >= y0) else (x0 + a, y0 + c)
        if x1 - x0 <= 0.05 or y1 - y0 <= 0.05:
            continue
        out.append([max(0.0, x0), max(0.0, y0), min(1.0, x1), min(1.0, y1)])
    out.sort(key=lambda bb: (bb[0] + bb[2]) / 2)
    return out


def _side_text(text: str, side: str) -> str:
    """整页的情绪字段常写成「花花：…；小满：…」，拆镜头后只留本镜头那半句。

    不裁的话，左镜头的提示词里会同时出现两个人的表情要求，模型很容易
    又画成两个人——正是方案 3 要避开的失败模式。
    """
    parts = [p.strip() for p in str(text or "").replace("；", ";").split(";")
             if p.strip()]
    if not parts:
        return ""
    if len(parts) >= 2:
        return parts[0] if side == "left" else parts[1]
    return parts[0]


def _ratio(left_cn: str, right_cn: str, text: str) -> float:
    """按两个分句的字数切配音，避免把半句话切到另一段去。"""
    l, r = len((left_cn or "").strip()), len((right_cn or "").strip())
    if l + r < 4:
        # 画面规划没给中文分句时，退回按原文分号切
        parts = [s for s in (text or "").replace(";", "；").split("；") if s.strip()]
        if len(parts) >= 2:
            l, r = len(parts[0]), len("；".join(parts[1:]))
    if l + r < 4:
        return 0.5
    return max(_MIN_RATIO, min(_MAX_RATIO, l / (l + r)))


def _characters_for(side_cn: str, page_names: List[str],
                    fallback: List[str], side: str) -> List[str]:
    """取这个镜头的主角。

    右半句常写成「小满在草地上……想和花花一起玩」，两个名字都出现，
    但真正出镜的只有句首的主语。所以按名字在句子里出现的先后取第一个，
    而不是把所有被提到的角色都算进来（否则两个镜头都会画成两个人）。
    """
    hits = sorted((side_cn.find(n), n) for n in page_names
                  if n and n in (side_cn or "") and side_cn.find(n) >= 0)
    if hits:
        # 「见面/两人/互相/拥抱」这类词说明这一格是本就把两人画在一起，
        # 此时两个都要出镜；「想和花花一起玩」只是提到对方，仍按单人处理。
        together = ("见面", "两人", "二人", "互相", "拥抱", "手拉手", "面对面")
        if len(hits) > 1 and any(w in (side_cn or "") for w in together):
            return [n for _, n in hits]
        return [hits[0][1]]
    # 中文分句里没点名时按左右均分，保证两个镜头都至少有一个人
    if not page_names:
        return fallback[:1]
    i = 0 if side == "left" else 1
    return [page_names[i % len(page_names)]]


def build(book_dir: Path, plans: Dict, pages_by_no: Dict[int, object],
          force: bool = False) -> Dict:
    """为所有 composition=split 的页生成两个独立镜头，写 shot_plan.json。"""
    out = _out_path(book_dir)
    cached: Dict = {}
    if out.exists():
        try:
            cached = json.loads(out.read_text(encoding="utf-8"))
        except Exception:
            cached = {}
    # force 只表示「重建本次涉及的页」，不是「清空所有页的拆分记录」：
    # 只跑 --pages 7 时若把 p010 之类的记录一起丢了，出片就会退回整页单镜头。
    if cached and not force:
        return cached

    # force 时按「本次加载到的页」增量更新：只跑 --pages 7 时不能把其它页的
    # 拆分记录清掉，也不能把已取消分屏的页留在表里。
    data: Dict[str, Dict] = dict(cached) if force else {}
    for key, plan in sorted(plans.items(), key=lambda kv: str(kv[0])):
        no = int(key)
        if no not in pages_by_no:
            continue
        if str(plan.get("composition") or "single").lower() != "split":
            data.pop(str(no), None)
            continue
        left_cn = str(plan.get("split_left_cn") or "")
        right_cn = str(plan.get("split_right_cn") or "")
        page = pages_by_no.get(no)
        if page is None:
            # 只处理部分页时（--pages 2,3），本次没加载的 split 页直接跳过，
            # 免得用空的 region 数据生成一份没有参考框的镜头表。
            continue
        names = list(getattr(page, "characters", None) or [])
        boxes = _scene_boxes(page)

        # 子镜头英文短指令缺失 → 说明是旧缓存，交给调用方 force 重建画面规划
        if not all(str(plan.get(f"split_{s}_en") or "").strip() for s in ("left", "right")):
            print(f"[shot_plan] 第{no}页缺子镜头英文指令，跳过（请先重建该页 visual_plan）")
            continue

        ratio = _ratio(left_cn, right_cn, "")
        shots = []
        for suffix, side, label in _SIDES:
            scene_en = str(plan.get(f"split_{side}_scene_en") or "").strip()
            action_en = str(plan.get(f"split_{side}_en") or "").strip()
            motion_en = str(plan.get(f"split_{side}_motion_en") or "").strip()
            scene_cn = (left_cn if side == "left" else right_cn).strip()
            shots.append({
                "clip_key": f"p{no:03d}{suffix}",
                "source_page_no": no,
                "label": label,
                "ref_side": side,
                "composition": "single",
                "scene_en": scene_en or str(plan.get("scene_en") or ""),
                "scene_cn": scene_cn or str(plan.get("scene_cn") or ""),
                "action_en": action_en,
                "action_cn": scene_cn,
                # 整页 emotion_en 常写成「A：…；B：…」，拆开后只留本镜头那半句；
                # 规划里单独给了 split_X_emotion_en 时优先用它（表情是最容易画错的一项）。
                "emotion_en": (str(plan.get(f"split_{side}_emotion_en") or "").strip()
                               or _side_text(plan.get("emotion_en"), side)),
                "emotion_show_cn": _side_text(plan.get("emotion_show_cn"), side),
                "motion_en": motion_en or str(plan.get("motion_en") or ""),
                # avoid / expression_override 必须一起带到镜头里：
                # imagegen 只读镜头自己的 plan，漏传等于这一页的禁忌和
                # "表情以文字为准"的约束全部失效（p007 曾经因此画成笑脸）。
                "avoid": str(plan.get("avoid") or ""),
                "expression_override": bool(plan.get("expression_override")),
                "count": None,
                "count_item": "",
                "characters": _characters_for(scene_cn, names, names, side),
                # 参考图直接取原页对应的「场景区域」（如左半幅"花花的家"）。
                # 早先按角色框并集裁，跨页时并集等于整页，人物只剩边角，
                # 生成出来就成了"贴墙站的陌生人"；两个镜头分别裁左右半页，
                # 画风又各随一半。改用场景区域后两个镜头同源同画风。
                "ref_box": ((boxes[0] if boxes else None) if side == "left"
                            else (boxes[1] if len(boxes) > 1 else None)),
                "audio_ratio": (ratio if side == "left" else 1.0 - ratio),
            })
        # 人工裁框覆盖：ref_boxes.json 里可以写 "10a"/"10b" 单独指定两个镜头的
        # 参考框。自动推 scene 框不一定对——第 10 页原页是左右两幅，区域标注却给出
        # 上下两条横带，照着裁就会把"底部整条"当右镜头，画出来还是分屏。
        try:
            rp = book_dir / "structured" / "ref_boxes.json"
            ov = json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else {}
        except Exception as e:
            print(f"[shot_plan] 读 ref_boxes.json 失败：{e}")
            ov = {}
        for sh in shots:
            # 键可能是 p010a 或 10a（去掉前导零才匹配得上）
            fix = (ov.get(sh["clip_key"])
                   or ov.get(sh["clip_key"][1:])
                   or ov.get(sh["clip_key"][1:].lstrip("0")))
            if isinstance(fix, list) and len(fix) >= 4:
                sh["ref_box"] = [float(v) for v in fix[:4]]
                print(f"[shot_plan] {sh['clip_key']} 使用人工裁框 {sh['ref_box']}")

        data[str(no)] = {"source_page_no": no,
                         "reason": "同一页两个地点同时发生，拆成两个独立单场景镜头",
                         "shots": shots}
        print(f"[shot_plan] 第{no}页拆成 2 个镜头："
              f"{shots[0]['clip_key']} / {shots[1]['clip_key']}"
              f"（配音 {ratio:.0%} / {1 - ratio:.0%}）")

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def load(book_dir: Path) -> Dict:
    p = _out_path(book_dir)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def split_wav(src: Path, book_dir: Path, clip_key: str,
              start_ratio: float, end_ratio: float) -> Optional[Path]:
    """按帧切出音轨的一段（保持原采样率/声道，不重编码）。"""
    try:
        with wave.open(str(src), "rb") as w:
            params = w.getparams()
            n = w.getnframes()
            a, b = int(n * start_ratio), int(n * end_ratio)
            w.setpos(a)
            pcm = w.readframes(max(1, b - a))
        d = Path(book_dir) / "audio_split"
        d.mkdir(parents=True, exist_ok=True)
        dst = d / f"{clip_key}.wav"
        with wave.open(str(dst), "wb") as o:
            o.setparams(params)
            o.writeframes(pcm)
        return dst
    except Exception as e:
        print(f"[shot_plan] 音轨切分失败 {src}: {e}")
        return None


def wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / float(w.getframerate() or 16000)
    except Exception:
        return 0.0


def expand(items: List[dict], book_dir: Path, shot_plan: Dict,
           enabled: bool = True) -> List[dict]:
    """把 (page, shot, audio, dur) 列表展开成「镜头」列表。

    每项返回 dict：page / shot / audio / dur / clip_key / plan / ref_side /
    label / source_page_no。`plan` 为 None 时 imagegen 走自己的画面规划缓存，
    非 None 时是本镜头的单场景规划（方案 3 的拆分页）。
    """
    out: List[dict] = []
    # 未拆分的页也要把 visual_plan 里的 motion_en 带进镜头：i2v 的提示词靠它
    # 描述这一页到底怎么动。漏传时 videogen 会退回"自然走动、微笑"的兜底，
    # 于是哭脸/怒脸在视频阶段被改成笑脸，人物数量也会被模型重排。
    vplans = load_plans(book_dir)
    for it in items:
        page, shot, audio, dur = it["page"], it["shot"], it["audio"], it["dur"]
        no = int(getattr(page, "page_no", 0))
        entry = shot_plan.get(str(no)) if enabled else None
        if not entry or not entry.get("shots"):
            p2 = copy(page)
            p2.clip_key = f"p{no:03d}"
            sh2 = dict(shot)
            vp = vplans.get(str(no)) or {}
            if not (sh2.get("motion_en") or "").strip():
                sh2["motion_en"] = str(vp.get("motion_en") or "").strip()
            # 画面里的人是谁、一共几个人、要不要严格锁死构图：i2v 只知道"动起来"，
            # 不知道故事里有几个人。第 8 页因此把背对镜头的花花画成转身，还补了
            # 一个凭空出现的孩子。这些约束必须跟着镜头一起传下去。
            for k in ("on_screen", "on_screen_count", "strict_frame", "no_i2v",
                      "count", "count_item", "count_layout", "count_lock",
                      "limb_lock"):
                if vp.get(k) not in (None, "", []):
                    sh2[k] = vp[k]
            out.append({"page": p2, "shot": sh2, "audio": Path(audio),
                        "dur": dur, "clip_key": f"p{no:03d}", "plan": None,
                        "ref_side": None, "ref_box": None,
                        "label": f"第{no}页", "source_page_no": no})
            continue

        acc = 0.0
        total = sum(float(s.get("audio_ratio") or 0.5) for s in entry["shots"]) or 1.0
        for s in entry["shots"]:
            r = float(s.get("audio_ratio") or 0.5) / total
            sub_audio = split_wav(Path(audio), book_dir, s["clip_key"], acc, acc + r)
            acc += r
            if not sub_audio:
                continue
            p2 = copy(page)
            p2.clip_key = s["clip_key"]
            p2.characters = s.get("characters") or list(getattr(page, "characters") or [])
            sh2 = dict(shot)
            sh2["motion_en"] = s.get("motion_en") or ""
            sh2["event"] = s.get("action_en") or shot.get("event") or ""
            sh2["narration"] = s.get("action_cn") or shot.get("narration") or ""
            sh2["duration_s"] = wav_duration(sub_audio)
            out.append({"page": p2, "shot": sh2, "audio": sub_audio,
                        "dur": wav_duration(sub_audio), "clip_key": s["clip_key"],
                        "plan": dict(s), "ref_side": s.get("ref_side"),
                        "ref_box": s.get("ref_box"),
                        "label": f"第{no}页·{s.get('label', '')}",
                        "source_page_no": no})
    return out


def apply_picks(book_dir: Path, picks: Dict[str, int], count: int = 4) -> Dict[str, Path]:
    """把人工挑中的候选复制成正式关键帧（方案 2）。

    picks: {"p002": 3, "p007a": 2, ...}，值从 1 开始。
    没在 picks 里的镜头保持原样不动，方便只返修少数几页。
    """
    cand = Path(book_dir) / "_candidates"
    kf = Path(book_dir) / "keyframes"
    kf.mkdir(parents=True, exist_ok=True)
    applied = {}
    for key, v in (picks or {}).items():
        try:
            n = int(v)
        except (TypeError, ValueError):
            continue
        if n < 1:
            continue
        src = cand / f"{key}_v{n}.png"
        if not src.exists():
            print(f"[shot_plan] 候选不存在，跳过：{src.name}")
            continue
        dst = kf / f"{key}_redraw.png"
        shutil.copyfile(src, dst)
        applied[key] = dst
        print(f"[shot_plan] 第 {key} 采用第 {n} 版 -> {dst.name}")
    return applied
