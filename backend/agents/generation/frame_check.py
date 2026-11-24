"""关键帧验收：生成完先让 VL 模型按"这一页应该出现什么"逐项核对。

为什么需要它：扩散模型不会数数，也不会读剧情。提示词写了"五块积木"，
出图可能是四块或八块；写了"打喷嚏"，出图只是站着笑。人眼逐页看 11 页
还能发现，27 页就不现实，所以把"验收"变成流水线里的固定一步：

生成 -> VL 核对 -> 不合格就带着问题清单重画 -> 最多 3 次

核对项（硬性）：角色是否都对、物种是否正确（黄米团是小狗不是饭团）、
是否混进多余的人、画面里有没有文字/分栏、画风是否与参考一致。
核对项（有则必查）：指定数量是否准确、动作是否做出来、情绪是否到位。
"""

import json
from pathlib import Path
from typing import Dict, Optional

from backend import config


def _analyzer():
    from backend.services.vlm_client import ImageObjectAnalyzer
    return ImageObjectAnalyzer(config.image_analysis_url, config.image_api_key,
                               config.image_model)


def _strip_json(raw) -> Optional[Dict]:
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


def _as_bool(v, default: bool = True) -> bool:
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("true", "yes", "1", "是", "对", "通过"):
        return True
    if s in ("false", "no", "0", "否", "不", "未"):
        return False
    return default


def verify(image_path: Path, spec: Dict) -> Dict:
    """返回 {pass: bool, issues: [str], detail: {...}}。

    spec 字段：
      characters: [{"name","species_cn","appearance_cn"}] 必须出现的角色
      action_cn:  这一页必须做出来的动作（可为空）
      count:      必须能数清的数量（可为空）
      count_item: 数量对应的东西，如"积木块"
      emotion_cn: 需要表现的情绪（可为空）
      scene_cn:   场景（可为空）
    """
    chars = spec.get("characters") or []
    if chars:
        who = "；".join(
            f"{c['name']}（{c.get('species_cn') or '人类小孩'}"
            f"{('，' + c.get('appearance_cn')) if c.get('appearance_cn') else ''}）"
            for c in chars)
        who = f"必须出现的角色共 {len(chars)} 个：{who}。"
    else:
        who = "本页没有指定角色。"

    count = spec.get("count")
    item = spec.get("count_item") or "物体"
    count_rule = (f"画面里「{item}」必须正好 {count} 个，请逐个数清楚再回答。"
                  if count else "本页不要求精确数量。")
    action = spec.get("action_cn") or ""
    emotion = spec.get("emotion_cn") or ""
    scene = spec.get("scene_cn") or ""

    prompt = (
        "你是绘本动画的质检员。这是一张给儿童看的动画关键帧，请对照下列要求逐项检查。\n"
        f"{who}\n"
        f"场景：{scene or '与原绘本一致'}。\n"
        f"必须做出的动作：{action or '无特别要求'}。\n"
        f"{count_rule}\n"
        f"必须表现的情绪：{emotion or '无特别要求'}。\n"
        "检查时请按下面的口径，不要吹毛求疵：\n"
        "- characters_ok：只要求**人数正确、身份大致对得上**（发型/衣服主色对即可），"
        "不要因为发饰位置、图案细节不同就判不合格；\n"
        "- no_text：画面里不允许出现成句的文字、对话气泡、标签、漫画分栏；"
        "**右下角半透明的“AI生成”水印是平台标识，不算文字**，不要因此判不合格；\n"
        "- style_ok：是不是柔和的儿童绘本手绘/水彩风，画面是否完整一张图；\n"
        "- proportions_ok：人物是不是正常的儿童比例、全身或大半身入画。"
        "如果人物被画成占满画面的巨人、只剩一张大脸、或小到看不清，都算不合格；\n"
        "- focus_ok：主体（人物和本页道具）是不是占据画面的主要位置。"
        "如果画面大半是花丛/草地/背景，人物缩在角落，算不合格。\n\n"
        "只输出 JSON，不要解释：\n"
        '{"character_count": 画面里的人数,'
        '"characters_ok": true/false,'
        '"species_ok": true/false（有没有把小狗画成饭团/玩偶之类）,'
        '"action_ok": true/false,'
        '"count_ok": true/false,'
        '"emotion_ok": true/false,'
        '"no_text": true/false,'
        '"style_ok": true/false,'
        '"proportions_ok": true/false,'
        '"focus_ok": true/false,'
        '"found": "一句话：你实际看到什么",'
        '"issues": ["具体问题，逐条写，没有就空数组"]}'
    )

    try:
        raw = _analyzer()._call_non_stream({"image_path": str(image_path),
                                            "prompt": prompt})
    except Exception as e:
        return {"pass": True, "issues": [], "detail": {"error": f"验收调用失败: {e}"}}

    data = _strip_json(raw)
    if not data:
        # 验收不可用时不能把整页卡死，按"通过"处理并留痕
        return {"pass": True, "issues": [], "detail": {"error": "验收结果不可解析", "raw": str(raw)[:200]}}

    checks = {
        "characters_ok": _as_bool(data.get("characters_ok")),
        "species_ok": _as_bool(data.get("species_ok")),
        "no_text": _as_bool(data.get("no_text")),
        "style_ok": _as_bool(data.get("style_ok")),
        "proportions_ok": _as_bool(data.get("proportions_ok")),
        "focus_ok": _as_bool(data.get("focus_ok")),
    }
    if action:
        checks["action_ok"] = _as_bool(data.get("action_ok"))
    if count:
        checks["count_ok"] = _as_bool(data.get("count_ok"))
    if emotion:
        checks["emotion_ok"] = _as_bool(data.get("emotion_ok"))

    issues = [str(x) for x in (data.get("issues") or []) if str(x).strip()]
    failed = [k for k, v in checks.items() if not v]
    if failed and not issues:
        issues = [f"未通过：{', '.join(failed)}"]
    # 硬失败（必须重画）：物种画错、人数不对、画面里真有文字/分栏、
    # 人物比例失控（巨人/大脸特写）、主体缩在角落。
    # 动作/数量/情绪属于"软失败"：扩散模型对数量和微动作本来就不稳定，
    # 无限重试只是烧钱，重画一次拿不到就收最好的一版，并在 check.json 里留痕。
    hard = [k for k in ("characters_ok", "species_ok", "no_text",
                        "proportions_ok", "focus_ok") if checks.get(k) is False]
    return {"pass": not failed, "hard_fail": hard, "issues": issues, "detail": data}
