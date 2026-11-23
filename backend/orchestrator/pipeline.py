"""冷链路流水线执行器：理解 -> 记忆构建 -> 生成 -> 索引 -> 就绪。
节点按序执行、页内失败自动降级不阻塞后续页；每个节点走 TraceBus 留痕。
（后续如换 LangGraph，节点函数签名不变，直接平移。）"""

import os
import time
import wave
from pathlib import Path
from typing import List, Optional

from backend import config
from backend.orchestrator.trace import TraceBus
from backend.schemas import PageData, CharacterCard, StoryBible, VideoSegment
from backend.storage.store import Store


def _wav_duration(path) -> float:
    """让动画片段长度跟真实配音对齐，避免 6 秒动画被 -stream_loop 循环重复。"""
    if not path:
        return 0.0
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() / float(w.getframerate() or 16000)
    except Exception:
        return 0.0


class ColdPipeline:
    def __init__(self, bus: Optional[TraceBus] = None):
        self.bus = bus or TraceBus()
        # 延迟导入，避免循环依赖
        from backend.agents.understanding import ocr_agent, vlm_agent, character_card, storybook
        from backend.agents.generation import storyboard, imagegen, videogen, voice, compose
        from backend.agents.safety.guard import ContentGuard
        from backend.index.video_index import get_index
        self.ocr = ocr_agent
        self.vlm = vlm_agent
        self.card = character_card
        self.bible = storybook
        self.storyboard = storyboard
        self.imagegen = imagegen
        self.videogen = videogen
        self.voice = voice
        self.compose = compose
        self.guard = ContentGuard()
        self.index = get_index()   # 全局单例：冷链路写入即对热链路问答可见

    # ---------- 主入口 ----------
    def run(self, book_id: str, page_images: List[Path], out_dir: Optional[Path] = None) -> dict:
        t0 = time.time()
        out_dir = Path(out_dir) if out_dir else config.OUTPUT_DIR / book_id
        out_dir.mkdir(parents=True, exist_ok=True)

        self.bus.emit("pipeline", "start", book_id=book_id, pages=len(page_images))

        # 0. 归一化产物目录：把原始页图收进本书目录，产物整包可迁移、可复现
        page_images = self._stage_pages(page_images, out_dir)

        # 1. 内容理解
        pages = self.understand(book_id, page_images)
        store = Store(config.DATA_DIR)
        for p in pages:
            store.save_page(book_id, p.model_dump())

        # 2. 记忆构建：角色资产卡 + 故事圣经
        cards = self.build_memory(book_id, pages)

        # 3. 逐页生成（分镜 -> 画面 -> 视频 -> 配音 -> 合成），页间流水并行由 videogen 内部调度
        bible = self.bible.load(book_id)
        # 亲子声线（创新点⑩）默认只作用于热链路朗读：阅读页选中家长音色后，
        # 点"朗读"会用该声音现场合成，可以随时切回系统声音。
        # 冷链路的成片音轨是"烙死"的，一旦用家长音色渲染，切换音色就失效
        # （用户反馈：切了声音，放出来还是家长的声音）。所以默认用系统音色；
        # 要录一版"家长亲自讲"的成片时，设 PAGEPAL_NARRATOR_CLONE=1 再跑。
        narrator_voice = None
        if os.environ.get("PAGEPAL_NARRATOR_CLONE", "").lower() in ("1", "true", "yes"):
            voices = Store(config.DATA_DIR).voices()
            narrator_voice = voices[-1].get("uri") if voices else None
        segments = self.generate(book_id, pages, cards, bible, out_dir,
                                 narrator_voice=narrator_voice)

        # 4. 索引与安全过滤
        for seg in segments:
            g = self.guard.check(seg.caption + " " + seg.vlm_scene)
            if not g.passed:
                self.bus.emit("safety", "block", segment_id=seg.segment_id, hits=g.hits)
        self.index.rebuild(book_id, segments)

        cost = round(time.time() - t0, 1)
        self.bus.emit("pipeline", "ok", book_id=book_id, cost_s=cost,
                      segments=len(segments), ready=True)

        # 冷链路成功：注册进书架，前端立即可见
        from datetime import datetime
        raw_title = getattr(bible, "title", None) or f"绘本 {book_id[-6:]}"
        Store(config.DATA_DIR).upsert_book({
            "book_id": book_id,
            "name": str(raw_title).split("\n")[0].strip()[:20] or f"绘本 {book_id[-6:]}",
            "pages": len(pages),
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "out_dir": str(out_dir),
        })
        return {"book_id": book_id, "pages": len(pages), "segments": len(segments),
                "cost_s": cost, "out_dir": str(out_dir), "trace_id": self.bus.run_id}

    # ---------- 各阶段 ----------
    def _stage_pages(self, page_images: List[Path], out_dir: Path) -> List[Path]:
        """原图若在本书目录外，复制进 out_dir/pages：媒体接口只开放 output 目录，
        同时保证一本书的产物是自包含的（拷走即可复现阅读与识别）。"""
        import shutil
        target_dir = out_dir / "pages"
        staged = []
        for i, p in enumerate(page_images, 1):
            p = Path(p)
            try:
                p.resolve().relative_to(out_dir.resolve())
                staged.append(p)
                continue
            except ValueError:
                pass
            target_dir.mkdir(parents=True, exist_ok=True)
            dst = target_dir / f"page{i:03d}{p.suffix or '.png'}"
            if not dst.exists():
                shutil.copyfile(p, dst)
            staged.append(dst)
        return staged

    def understand(self, book_id: str, page_images: List[Path]) -> List[PageData]:
        pages: List[PageData] = []
        for p in page_images:
            with self.bus.step("ocr", page=p.name, book_id=book_id):
                ocr_result = self.ocr.extract(p)
            with self.bus.step("vlm", page=p.name, book_id=book_id):
                try:
                    vlm_result = self.vlm.describe_page(p, ocr_result)
                except Exception as e:
                    # 上游抖动三次重试仍失败时，不能让整本书在最后一页全盘报废。
                    # 这一页退化为纯文字理解（画面区域置空），其余页照常推进；
                    # 轨迹里留 fallback 事件，事后能一眼看出哪页降级了。
                    self.bus.emit("vlm", "fallback", page=p.name,
                                  msg=f"视觉理解不可用，改用文字理解：{type(e).__name__}: {str(e)[:130]}")
                    vlm_result = self.vlm._by_text_llm(ocr_result)
            page = PageData(book_id=book_id, page_no=len(pages) + 1,
                            image_path=str(p), **{**ocr_result, **vlm_result})
            g = self.guard.check(page.vlm_description)
            if not g.passed:
                self.bus.emit("safety", "block", page=page.page_no, hits=g.hits)
            pages.append(page)
        return pages

    def build_memory(self, book_id: str, pages: List[PageData]) -> List[CharacterCard]:
        with self.bus.step("character_card", book_id=book_id, pages=len(pages)):
            cards = self.card.build_cards(pages)
        with self.bus.step("storybook", book_id=book_id, pages=len(pages)):
            bible = self.bible.build_and_save(pages)
        self.bus.emit("storybook", "ok", foreshadows=len(bible.unresolved()),
                     timeline=len(bible.timeline))
        return cards

    def generate(self, book_id, pages, cards, bible, out_dir,
                 narrator_voice: Optional[str] = None) -> List[VideoSegment]:
        # 阶段一：分镜 / 画面 / 配音（有页序依赖：本页首帧参考上一页尾帧）
        plan = []
        prev_keyframe = None
        book_lang = self.storyboard.detect_lang(pages)
        if book_lang != "zh":
            self.bus.emit("storyboard", "lang", lang=book_lang)
        for page in pages:
            with self.bus.step("storyboard", page=page.page_no):
                shot = self.storyboard.make_shot(page, bible, lang=book_lang)  # 推进/回收时间线
            with self.bus.step("imagegen", page=page.page_no, retry_cap=config.image_max_retry):
                keyframe = self.imagegen.generate(page, shot, cards, out_dir,
                                                   prev_frame=prev_keyframe)
            with self.bus.step("voice", page=page.page_no):
                audio = self.voice.render(shot, out_dir, narrator_voice=narrator_voice)
            plan.append({"page": page, "shot": shot, "keyframe": keyframe, "audio": audio})
            prev_keyframe = keyframe
            self.bible.tick(bible, page, shot)                          # 翻页更新圣经

        # 阶段二：把理解层的区域数据变成动画。
        # redraw（纯文生图重绘）必须配 i2v：画面已经是 AI 重新画的、不含印刷
        # 正文，只有真图生视频才能让它"动起来"，分镜裁切/抠像都退回"拿插画做动画"。
        # auto：中文带正文文字的书走分镜动画（真 i2v 会毁教学文字）；
        #       英文单页插画 / 无字书仍走 i2v。
        mode = config.animation_mode
        if os.environ.get("KEYFRAME_MODE", "").strip().lower() == "redraw":
            mode = "i2v"
        elif mode == "auto":
            mode = "layered" if book_lang == "zh" else "i2v"
        with self.bus.step("videogen", pages=len(plan)):
            if mode == "layered":
                from backend.agents.generation import animator
                for it in plan:
                    dur = _wav_duration(it.get("audio"))
                    if dur > 0:
                        it["shot"]["duration_s"] = dur
                self.bus.emit("videogen", "progress",
                              msg=f"[director] 角色抠像动画：{len(plan)} 页，"
                                  f"逐页抠出人物做独立表演（背景/文字静止），"
                                  f"抠图失败的页自动退回分镜镜头")
                clips = animator.generate_batch(
                    [(p["page"], p["shot"], p["keyframe"]) for p in plan],
                    out_dir,
                    log=lambda m: self.bus.emit("videogen", "progress", msg=m))
            else:
                clips = self.videogen.generate_batch(
                    [(p["page"], p["shot"], p["keyframe"]) for p in plan],
                    out_dir, fallback=config.video_fallback,
                    log=lambda m: self.bus.emit("videogen", "progress", msg=m))
        shots = [(p["page"], p["shot"], clips.get(p["page"].page_no), p["audio"])
                 for p in plan]

        with self.bus.step("compose", pages=len(pages)):
            final = self.compose.merge(shots, out_dir)

        return self.index.segments_from_composition(book_id, final, shots)
