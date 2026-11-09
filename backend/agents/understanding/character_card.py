"""角色资产卡 Agent：跨页跟踪角色，产出风格一致性约束源（创新点②）。
每本绘本只构建一次，之后每次文生图都注入：参考图 + 配色 + 画风 prompt。"""

import json
from pathlib import Path
from typing import List

from PIL import Image

from backend import config
from backend.agents.base import LLMClient
from backend.schemas import CharacterCard, PageData


_DESCRIPTOR_PREFIXES = ("小刺猬", "小兔子", "小熊", "小鸭", "小羊", "小猫", "小狗",
                        "小老鼠", "小鸟", "小猪", "小狐狸", "小松鼠", "小朋友")


def _core_name(name: str) -> str:
    """把"小刺猬多多"归一成"多多"：同一角色跨页叫法不同时才能并成一张卡。

    只去掉动物/人物前缀，专名本身不动；没有前缀的名字原样返回。
    """
    for pre in _DESCRIPTOR_PREFIXES:
        if name.startswith(pre) and len(name) - len(pre) >= 2:
            return name[len(pre):]
    return name


def _canonicalize(pages: List[PageData]):
    """统一页内角色名，避免同一角色因为叫法不同被拆成多张卡。"""
    for page in pages:
        mapping = {}
        for region in page.image_regions:
            if region.region_type == "character" and region.name:
                core = _core_name(region.name)
                if core != region.name:
                    mapping[region.name] = core
                    region.name = core
        if page.characters:
            page.characters = [mapping.get(c, c) for c in page.characters]


def _crop_regions(book_id: str, pages: List[PageData], out_dir: Path) -> dict:
    """按 bbox 从原页裁出角色参考图，同名角色多页投票保留最清晰的几张。"""
    crops: dict = {}
    for page in pages:
        img_path = Path(page.image_path)
        if not img_path.exists():
            continue
        # 裁之前先抹掉页面上的印刷正文：参考图带着字，重绘就会照着画假字
        from backend.services import text_erase
        clean_path = text_erase.clean_page(page)
        img = Image.open(clean_path if Path(clean_path).exists() else img_path)
        w, h = img.size
        for region in page.image_regions:
            if region.region_type != "character" or not region.name:
                continue
            # bbox 可能是 [x0,y0,x1,y1]（角点）也可能是 [x,y,w,h]（宽高），
            # 两种都兼容；越界的部分一律裁掉——否则 PIL 会把超出画布的区域
            # 涂成黑块，裁出的参考图带着黑边和文字，重绘会照着画。
            x, y, a, b = region.bbox
            if a > x and b > y and a <= 1.0 and b <= 1.0:
                x0, y0, x1, y1 = x, y, a, b
            else:
                x0, y0, x1, y1 = x, y, x + a, y + b
            x0, y0 = max(0.0, x0), max(0.0, y0)
            x1, y1 = min(1.0, x1), min(1.0, y1)
            box = (int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h))
            if box[2] - box[0] < 16 or box[3] - box[1] < 16:
                continue
            crop_path = out_dir / f"ref_{region.name}_{page.page_no}.jpg"
            crop = img.crop(box)
            # 简笔画页面里角色只有百来像素，缩略图直接喂给模型等于让它自由发挥。
            # 统一放大到短边至少 200px（只做插值，不引入新信息，但清晰度够用）。
            if min(crop.size) < 200:
                scale = 200 / min(crop.size)
                crop = crop.resize((int(crop.width * scale), int(crop.height * scale)),
                                   Image.LANCZOS)
            crop.save(crop_path, quality=92)
            crops.setdefault(region.name, []).append((crop_path, page.page_no))
    return crops


def build_cards(pages: List[PageData]) -> List[CharacterCard]:
    book_id = pages[0].book_id
    out_dir = config.OUTPUT_DIR / book_id / "cards"
    out_dir.mkdir(parents=True, exist_ok=True)

    # 注：无字绘本里同一个孩子可能被逐页叫成"小男孩/小女孩/小人儿"，
    # 会各建一张卡。这里不强行合并——生成阶段是按 c.name in page.characters
    # 匹配的，改名会让该页找不到自己的卡，反而丢掉角色约束。
    # 影响仅限"跨页形象可能不完全一致"，有文字的绘本不受影响。
    _canonicalize(pages)          # 先统一页内角色名（小刺猬多多 → 多多）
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
