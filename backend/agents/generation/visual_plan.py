"""画面规划：把「这一页的文字和剧情」翻译成可直接照着画的要点。

为什么要多这一步：
- 关键帧提示词如果只塞一句"小满和花花搭积木"，模型只会画两个孩子站着；
  用户看到的就是"一块一块搭的动作没体现""打喷嚏没体现""吵架神态没体现"。
- 数字感知页要求"三块、四块、五块"必须能数出来，提示词必须明确数量，
  而且要指定画在哪个位置（前景特写）才好数。
- 有的页是两个地点同时发生（花花在家、小满在草地），一句自然语言描述
  会被画成"两个人都在草地"。实测「分屏」也救不了：整页生成只剩一个孩子，
  左右各生成一次又变成两片一样的草地。所以 `composition=split` 现在只是
  **标记**，真正的处理在 `shot_plan.py`：把这一页拆成两个独立镜头，
  各自一张图、各自一段视频、各自一段配音（方案 3）。

产出（缓存到 structured/visual_plan.json，每页一条）：
  composition  single | split
  scene_cn     场景
  action_cn    具体可见的动作（谁、做什么、身体怎么动）
  count        需要数清的数量（无则 null）
  count_item   数量的对象
  emotion_show 用表情/姿态怎么表现情绪
  motion_en    给图生视频的英文动作指令
  avoid        这一页最容易画错的地方
  split_*_en   split 页两个独立镜头的英文执行指令（方案 3 用）
"""

import json
from pathlib import Path
from typing import Dict, List

from backend.agents.base import LLMClient
from backend.agents.understanding.visual_bible import count_hint, get as vb_get

_SYSTEM = (
    "你是绘本动画的画面指导。你的任务是把一页绘本的文字与剧情，翻译成"
    "**画师能直接执行**的要点：画什么场景、角色在做什么动作、画面里要有几个什么东西、"
    "情绪怎么用表情和姿态表现。不要写文学化的抒情句，只写看得见的东西。"
)

_SCHEMA = """{
  "composition": "single 或 split（同一页两个地点同时发生时才用 split）",
  "scene_cn": "本页场景，一句话中文",
  "scene_en": "the setting in English, one short phrase",
  "split_left_cn": "split 时左半边的场景与人物，否则空字符串",
  "split_right_cn": "split 时右半边的场景与人物，否则空字符串",
  "split_left_en": "split 时【左镜头】的一句英文执行指令：谁、在哪、做什么。必须是一个独立单场景，例如 'Huahua sits alone on the floor at home, stacking wooden blocks with a lonely expression'，否则空字符串",
  "split_right_en": "split 时【右镜头】的一句英文执行指令，格式同上，否则空字符串",
  "split_left_scene_en": "左镜头场景英文短语，例如 'a warm living room with wooden blocks'，否则空字符串",
  "split_right_scene_en": "右镜头场景英文短语，否则空字符串",
  "split_left_motion_en": "左镜头给图生视频的一句英文动作指令，否则空字符串",
  "split_right_motion_en": "右镜头给图生视频的一句英文动作指令，否则空字符串",
  "action_cn": "具体可见的动作：谁、做什么、身体各部位怎么动",
  "action_en": "English, 1-2 sentences, the exact visible action: who does what, with body parts (e.g. the taller girl sneezes hard with her mouth wide open, one leg stretched out knocking the block castle over)",
  "count": 需要数清的数量（整数，没有就 null）,
  "count_item": "数量的对象，例如 积木块",
  "emotion_show_cn": "情绪怎么表现：表情+身体姿态",
  "emotion_en": "English, how the emotion shows on faces and bodies",
  "motion_en": "英文，给图生视频用的具体动作指令，一句话",
  "avoid": "这一页最容易画错的地方"
}"""

_SPLIT_FIELDS = ("split_left_en", "split_right_en", "split_left_scene_en",
                 "split_right_scene_en", "split_left_motion_en", "split_right_motion_en")


def _cache_path(book_dir: Path) -> Path:
    return Path(book_dir) / "structured" / "visual_plan.json"


def _load(book_dir: Path) -> Dict:
    p = _cache_path(book_dir)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(book_dir: Path, data: Dict) -> None:
    p = _cache_path(book_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def needs_split_upgrade(plan: Dict) -> bool:
    """旧缓存没有子镜头的英文字段时，需要重算这一页（方案 3 依赖它）。"""
    return (str(plan.get("composition") or "single").lower() == "split"
            and not all(str(plan.get(k) or "").strip() for k in _SPLIT_FIELDS))


def build_page(book_dir: Path, page, shot: Dict, bible: Dict,
               names: List[str], force: bool = False) -> Dict:
    """生成单页画面规划（带缓存）。"""
    cache = _load(book_dir)
    key = str(getattr(page, "page_no", 0))
    old = cache.get(key)
    if old and not force and not needs_split_upgrade(old):
        return old
    force = force or bool(old and needs_split_upgrade(old))

    chars = []
    for n in names:
        info = vb_get(bible, n)
        if info:
            chars.append(f"{n}（{info.get('species_cn')}，{info.get('appearance_cn')}）")
        else:
            chars.append(n)

    event = (getattr(page, "narrative_event", "") or shot.get("event") or "").strip()
    text = (getattr(page, "ocr_text", "") or "").strip()
    emotion = (getattr(page, "emotion", "") or "").strip()
    scene = (getattr(page, "scene", "") or "").strip()
    vlm = (getattr(page, "vlm_description", "") or "").strip()
    hint = count_hint(f"{event} {text}")

    prompt = (
        f"第 {getattr(page, 'page_no', 0)} 页。\n"
        f"原文：{text}\n"
        f"画面描述：{vlm}\n"
        f"剧情事件：{event}\n"
        f"场景：{scene}；情绪：{emotion}\n"
        f"出场角色：{'、'.join(chars)}\n"
        f"原文里提到的数量（供参考）：{hint}\n\n"
        "请特别注意：\n"
        "1. action_cn / action_en 只写**这一页最重要的一个动作**，最多两句；"
        "不要把两个动作混在一句里（实测'打喷嚏'和'摆第8块积木'混写，结果两个都没画出来）；\n"
        "2. 如果原文出现数字（三块、四块、五块…），count 取**这一页最终达到**的那个数，"
        "并说明 count_item；但**不要把数数动作写进 action**——数数由 count 字段单独表达，"
        "action 只写情节动作（例如'打喷嚏踢倒城堡'，而不是'把第8块积木摆好'）；\n"
        "3. 如果两个人物分别在不同地点（一个在家、一个在草地），composition 用 split，"
        "并分别写清左右两边。**split 时六个 split_*_en 字段必须全部填写**："
        "每个镜头只写一个人物、一个地点、一个动作，写成可直接照着画的短英文句子，"
        "不要写'分屏''左右两半'这类排版词（这两个镜头会各自独立生成，不需要拼在一起）；\n"
        "4. emotion_show_cn 要落到眉毛、眼睛、嘴巴、手和身体姿态上。\n\n"
        f"只输出 JSON：\n{_SCHEMA}"
    )
    plan = LLMClient(system_prompt=_SYSTEM).call_json(prompt, max_new_token=800) or {}
    if not isinstance(plan, dict):
        plan = {}

    plan.setdefault("composition", "single")
    plan.setdefault("scene_cn", scene or vlm)
    plan.setdefault("scene_en", "")
    plan.setdefault("split_left_cn", "")
    plan.setdefault("split_right_cn", "")
    for k in _SPLIT_FIELDS:
        plan.setdefault(k, "")
    plan.setdefault("action_cn", event)
    plan.setdefault("action_en", "")
    plan.setdefault("count", hint)
    plan.setdefault("count_item", "积木块" if "积木" in f"{text}{event}" else "")
    plan.setdefault("emotion_show_cn", emotion)
    plan.setdefault("emotion_en", "")
    plan.setdefault("motion_en", "")
    plan.setdefault("avoid", "")
    # 模型爱把 count 写成字符串
    try:
        plan["count"] = int(plan["count"]) if plan["count"] not in (None, "", "null") else None
    except Exception:
        plan["count"] = hint

    cache[key] = plan
    _save(book_dir, cache)
    print(f"[visual_plan] 第{page.page_no}页：{plan.get('action_cn', '')[:40]} "
          f"| comp={plan.get('composition')} | count={plan.get('count')}")
    return plan
