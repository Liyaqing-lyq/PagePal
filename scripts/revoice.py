"""只重渲染配音、其它阶段全部复用：把"烙"进音轨的家长克隆音色换回系统音色。

背景：冷链路原本会自动用最新注册的家长音色渲染旁白，而且 _cloud_tts 里一个
`":" in uri` 的分支让角色台词也全用了家长音色——整页（包括刺猬、兔子的对话）
都是家长一个人的声音。切音色只影响现场合成，改不了已经烙在音频文件里的声音。

本脚本的做法：对指定书重新跑 storyboard（分镜是 LLM 生成，会稍有差异，反而
更贴近"系统音色+分角色配音"的正常形态），用默认音色重出 audio/pNNN.wav，
然后重合成 final.mp4、重算时间戳；旁白文本若有变化，同步回写 segments.json
的 caption，保证字幕、问答索引与新音轨一致。

用法：
    python scripts/revoice.py test_hedgehog            # 一本
    python scripts/revoice.py test_hedgehog test_balloon test_raindrop
    python scripts/revoice.py --clone test_hedgehog    # 反向：重渲染成家长音色
"""

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import config                                        # noqa: E402
from backend.agents.understanding import storybook, character_card  # noqa: E402
from backend.agents.generation import storyboard, voice, compose  # noqa: E402
from backend.schemas import PageData                               # noqa: E402
from backend.storage.store import Store                            # noqa: E402


def load_pages(bid: str):
    pages = []
    for f in sorted((config.OUTPUT_DIR / bid / "structured").glob("page_*.json")):
        pages.append(PageData(**json.loads(f.read_text(encoding="utf-8"))))
    return pages


def revoice(bid: str, narrator_voice: str | None = None) -> str:
    out = config.OUTPUT_DIR / bid
    pages = load_pages(bid)
    if not pages:
        return "无 structured/page_*.json，跳过"
    bible = storybook.load(bid)
    cards = character_card.load_cards(bid)

    new_caption, done = {}, 0
    t0 = time.time()
    for page in pages:
        shot = storyboard.make_shot(page, bible, cards)
        shot["page_no"] = page.page_no
        audio = voice.render(shot, out, narrator_voice=narrator_voice)
        if not audio or not audio.exists():
            print(f"   第{page.page_no}页配音失败，保留旧音轨")
            continue
        done += 1
        new_caption[page.page_no] = shot.get("narration", "")
        storybook.tick(bible, page, shot)   # 只推内存里的时间线，不回写圣经

    # 旁白文本若有变化，回写字幕与索引源，避免"听到的和看到的不一致"
    segp = out / "structured" / "segments.json"
    captions_changed = 0
    if segp.exists():
        segs = json.loads(segp.read_text(encoding="utf-8"))
        for s in segs:
            cap = new_caption.get(s.get("page_no"))
            if cap and cap != s.get("caption"):
                s["caption"] = cap
                captions_changed += 1
        if captions_changed:
            segp.write_text(json.dumps(segs, ensure_ascii=False, indent=1),
                            encoding="utf-8")

    # 新音轨时长会变：重合成 + 重算时间戳
    shots = []
    for clip in sorted((out / "clips").glob("p*.mp4")):
        pno = int(clip.stem[1:])
        wav = out / "audio" / f"p{pno:03d}.wav"
        if wav.exists():
            shots.append((SimpleNamespace(page_no=pno), {"duration_s": 6}, clip, wav))
    final = compose.merge(shots, out, fade=True, transition="xfade") if shots else None
    try:
        from scripts.reindex_timestamps import fix_book
        print("   ", fix_book(bid))
    except Exception as e:
        print(f"   时间戳重算跳过: {e}")

    elapsed = round((time.time() - t0) / 60, 1)
    return (f"重配 {done}/{len(pages)} 页，旁白改写 {captions_changed} 段，"
            f"成片 {final.name if final else '失败'}，耗时 {elapsed} 分钟")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    narrator_voice = None
    if "--clone" in sys.argv:
        voices = Store(config.DATA_DIR).voices()
        if not voices:
            print("还没注册过家长音色，--clone 无对象")
            return
        narrator_voice = voices[-1]["uri"]
        print(f"使用最新注册音色: {voices[-1]['name']} ({narrator_voice[:24]}…)")
    if not args:
        print("用法: python scripts/revoice.py [--clone] <book_id> [book_id...]")
        return
    for bid in args:
        print(f"\n=== {bid} ===")
        print(revoice(bid, narrator_voice=narrator_voice))


if __name__ == "__main__":
    main()
