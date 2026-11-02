"""角色资产卡 Agent：跨页跟踪角色，产出风格一致性约束源（创新点②）。
每本绘本只构建一次，之后每次文生图都注入：参考图 + 配色 + 画风 prompt。"""

import json
from pathlib import Path
from typing import List

from PIL import Image

from backend import config
from backend.agents.base import LLMClient
from backend.schemas import CharacterCard, PageData


def _crop_regions(book_id: str, pages: List[PageData], out_dir: Path) -> dict:
    """按 bbox 从原页裁出角色参考图，同名角色多页投票保留最清晰的几张。"""
    crops: dict = {}
    for page in pages:
        img_path = Path(page.image_path)
        if not img_path.exists():
            continue
        img = Image.open(img_path)
        w, h = img.size
        for region in page.image_regions:
            if region.region_type != "character" or not region.name:
                continue
            x, y, rw, rh = region.bbox
            box = (int(x * w), int(y * h),
                   int((x + rw) * w), int((y + rh) * h))
            if box[2] - box[0] < 16 or box[3] - box[1] < 16:
                continue
            crop_path = out_dir / f"ref_{region.name}_{page.page_no}.jpg"
            img.crop(box).save(crop_path, quality=92)
            crops.setdefault(region.name, []).append((crop_path, page.page_no))
    return crops


def build_cards(pages: List[PageData]) -> List[CharacterCard]:
    book_id = pages[0].book_id
    out_dir = config.OUTPUT_DIR / book_id / "cards"
    out_dir.mkdir(parents=True, exist_ok=True)

    crops = _crop_regions(book_id, pages, out_dir)

    # 汇总各角色出现页，让文本模型提炼外观特征与画风约束
    llm = LLMClient(system_prompt="你是儿童绘本美术指导，擅长提炼角色设定与画风关键词。")
    cards: List[CharacterCard] = []
    for name, refs in crops.items():
        appear_pages = sorted(p for _, p in refs)
        desc = "；".join(
            next((pg.vlm_description for pg in pages if pg.page_no == p), "") for p in appear_pages[:3]
        )
        style = llm.call(
            f"绘本角色“{name}”，出现于第 {appear_pages} 页。相关画面描述：{desc}\n"
            f"请给出：1) identity_tokens 外观特征(英文逗号分隔，用于文生图)；"
            f"2) style_prompt 画风约束(中文一句话)。"
            f"只输出 JSON：{{\"identity_tokens\":\"...\",\"style_prompt\":\"...\"}}",
            max_new_token=256,
        )
        tokens, style_prompt = "", "温馨水彩绘本画风"
        try:
            data = json.loads(style[0].split("```")[-2].replace("json", "").strip()
                              if "```" in style[0] else style[0])
            tokens, style_prompt = data.get("identity_tokens", ""), data.get("style_prompt", style_prompt)
        except Exception:
            pass
        cards.append(CharacterCard(
            book_id=book_id,
            character_id=f"{book_id}_{name}",
            name=name,
            ref_images=[str(p) for p, _ in refs[:3]],
            style_prompt=style_prompt,
            identity_tokens=tokens,
            first_seen_page=appear_pages[0] if appear_pages else None,
        ))

    _save(book_id, cards, out_dir)
    return cards


def load_cards(book_id: str) -> List[CharacterCard]:
    path = config.OUTPUT_DIR / book_id / "cards" / "cards.json"
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return [CharacterCard(**c) for c in data]


def _save(book_id: str, cards: List[CharacterCard], out_dir: Path):
    path = out_dir / "cards.json"
    path.write_text(json.dumps([c.model_dump() for c in cards],
                               ensure_ascii=False, indent=2), encoding="utf-8")
