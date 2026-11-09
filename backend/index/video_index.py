"""多模态时间戳索引（创新点①证据链检索的载体）：
段级条目 = caption(分镜文本) + vlm_scene(画面描述) + asr_transcript(配音转写) + 时间戳。
召回双路：向量（embedding 服务可用时）+ BM25（jieba 分词），RRF 融合。
"""

import json
import math
from pathlib import Path
from typing import Dict, List, Optional

import jieba
from rank_bm25 import BM25Okapi

from backend import config
from backend.schemas import VideoSegment


class VideoIndex:
    def __init__(self):
        self.segments: Dict[str, List[VideoSegment]] = {}
        self._bm25: Dict[str, BM25Okapi] = {}
        self._embeddings: Dict[str, List[List[float]]] = {}
        self._q_vec_cache: Dict[tuple, List[float]] = {}

    # ---------- 构建 ----------
    def rebuild(self, book_id: str, segments: List[VideoSegment]):
        self.segments[book_id] = segments
        self._bm25[book_id] = self._build_bm25(segments)
        self._embeddings[book_id] = self._build_embeddings(segments)
        self._persist(book_id, segments)

    def _persist(self, book_id: str, segments: List[VideoSegment]):
        """段级索引落盘：服务重启后问答链路免重建（热链路低延迟的一部分）。"""
        try:
            path = config.OUTPUT_DIR / book_id / "structured" / "segments.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps([s.model_dump() for s in segments], ensure_ascii=False, indent=1),
                encoding="utf-8")
        except Exception:
            pass

    def _load_from_disk(self, book_id: str) -> bool:
        """首次访问某本书时从磁盘恢复索引；找不到返回 False。"""
        try:
            path = config.OUTPUT_DIR / book_id / "structured" / "segments.json"
            if not path.exists():
                return False
            raw = json.loads(path.read_text(encoding="utf-8"))
            segments = [VideoSegment(**r) for r in raw]
            self.segments[book_id] = segments
            self._bm25[book_id] = self._build_bm25(segments)
            # 语义路也一并恢复：否则重启后只剩词项召回，
            # "这个故事发生在什么时候"这类问法会直接掉进无证据降级
            self._embeddings[book_id] = (self._build_embeddings(segments)
                                         if len(segments) <= 40 else [])
            return True
        except Exception:
            return False

    def segments_from_composition(self, book_id, final, shots) -> List[VideoSegment]:
        """从合成产物切段建索引：一页一段，时标按该页配音的真实时长累加。

        早先用 shot["duration_s"]（分镜里的计划时长，通常写死 6s），
        与配音实际长度无关，导致"点出处跳过去"落到别的页上。
        现在以 audio/*.wav 的实际时长为准，并扣掉页间交叉淡化（0.3s）。
        """
        AUDIO_FADE = 0.3
        segments, t = [], 0.0
        for page, shot, clip, audio in shots:
            duration = _wav_seconds(audio) or float(shot.get("duration_s", 6)) or 6.0
            seg = VideoSegment(
                book_id=book_id,
                video_id=f"{book_id}_v1",
                segment_id=f"seg_p{page.page_no:03d}",
                t_start=round(max(t, 0.0), 2), t_end=round(max(t, 0.0) + duration, 2),
                page_no=page.page_no,
                caption=shot.get("narration", ""),
                vlm_scene=page.vlm_description,
                asr_transcript=" ".join(l.get("text", "") for l in shot.get("lines", [])),
                roles=page.characters,
            )
            segments.append(seg)
            # 下一页在前一页结束前 AUDIO_FADE 秒接班（与 compose 的 acrossfade 一致）
            t = max(t, 0.0) + duration - AUDIO_FADE
        return segments

    # ---------- 召回 ----------
    def search(self, book_id: str, query: str, top_k: Optional[int] = None):
        """RRF 融合向量与 BM25 两路，返回 [(segment, 归一化置信度)]。"""
        top_k = top_k or config.retrieval_top_k
        if book_id not in self.segments:
            # 服务重启后的首次访问：从磁盘恢复该书的段级索引
            if not self._load_from_disk(book_id):
                return []
        bm25_ranks = self._bm25_search(book_id, query, top_k * 3)
        vec_ranks = self._vector_search(book_id, query, top_k * 3)

        scores: Dict[str, float] = {}
        seg_map = {s.segment_id: s for s in self.segments.get(book_id, [])}
        for ranks in (bm25_ranks, vec_ranks):
            for rank, sid in enumerate(ranks):
                scores[sid] = scores.get(sid, 0.0) + 1.0 / (config.retrieval_rrf_k + rank + 1)
        if not scores:
            # 两路都空时的字面兜底：关键词子串命中，宁可召回弱也不要"无证据"
            scores = dict(self._keyword_hits(book_id, query))

        # 语义分：绘本语料小，RRF 归一化后名次差异被压平，排序主要由语义决定
        sims = self._query_sims(book_id, query)
        if sims:
            # 绝对门槛：语义上完全不沾边（如"书里有没有恐龙"）直接判无证据，
            # 这是"宁可无答、不可幻觉"的第一道闸
            if max(sims.values()) < config.embedding_sim_floor:
                return []
            max_rrf = max(scores.values()) or 1.0
            fused = {}
            for sid in set(scores) | set(sims):
                fused[sid] = (0.35 * (scores.get(sid, 0.0) / max_rrf)
                              + 0.65 * sims.get(sid, 0.0))
            scores = fused

        ordered = sorted(scores.items(), key=lambda kv: -kv[1])
        top = [(seg_map[sid], sc) for sid, sc in ordered
               if sid in seg_map][:top_k]
        if not top:
            return []
        max_sc = top[0][1]
        return [(seg.model_copy(), round(sc / max(max_sc, 1e-6), 4)) for seg, sc in top]

    # ---------- 内部 ----------
    def _segment_text(self, s: VideoSegment) -> str:
        """参与检索的文本：去掉音效标记与结构化残留，避免噪声词进语料。"""
        import re as _re
        t = " ".join(filter(None, [s.caption, s.vlm_scene, s.asr_transcript]))
        t = _re.sub(r"<SFX>.*?</SFX>", " ", t, flags=_re.S)
        t = _re.sub(r"[{}\[\]'\"<>/\\]", " ", t)
        t = _re.sub(r"vlm_description|bbox|region_type", " ", t)
        return _re.sub(r"\s+", " ", t).strip()

    def _build_bm25(self, segments: List[VideoSegment]) -> BM25Okapi:
        corpus = [list(jieba.cut_for_search(self._segment_text(s))) for s in segments]
        return BM25Okapi(corpus) if corpus else BM25Okapi([["空"]])

    def _bm25_search(self, book_id, query, k) -> List[str]:
        """词项召回。

        坑：绘本通常只有 3~10 段，语料极小时 BM25 的 IDF 会变成负数，
        早先按 scores > 0 过滤会把全部候选丢光（表现为"什么都检索不到"）。
        这里改成按最高分的相对比例截断，短书也能稳定召回。
        """
        if book_id not in self._bm25:
            return []
        import jieba
        tokens = [t for t in jieba.cut_for_search(query) if t.strip()]
        scores = self._bm25[book_id].get_scores(tokens)
        ids = [s.segment_id for s in self.segments[book_id]]
        ranked = sorted(range(len(scores)), key=lambda i: -scores[i])
        if not ranked:
            return []
        best = scores[ranked[0]]
        floor = max(best * 0.35, 1e-6) if best > 0 else best * 2
        return [ids[i] for i in ranked[:k] if scores[i] >= floor]

    def _build_embeddings(self, segments: List[VideoSegment]) -> List[List[float]]:
        if not config.embedding_url or config.embedding_url == "xxxx":
            return []
        import requests
        texts = [self._segment_text(s) for s in segments]
        try:
            resp = requests.post(
                config.embedding_url,
                headers={"Authorization": f"Bearer {config.embedding_api_key}"},
                json={"model": config.embedding_model, "input": texts}, timeout=60,
            ).json()
            return [d["embedding"] for d in resp["data"]]
        except Exception:
            return []

    def _query_sims(self, book_id, query) -> Dict[str, float]:
        """查询向量与所有段的余弦相似度；向量不可用时返回空 dict。"""
        emb = self._embeddings.get(book_id) or []
        if not emb:
            return {}
        # 同一句话反复问（小朋友常这样）不再重复调 embedding
        ck = (book_id, query.strip())
        if ck in self._q_vec_cache:
            q = self._q_vec_cache[ck]
        else:
            import requests
            try:
                resp = requests.post(
                    config.embedding_url,
                    headers={"Authorization": f"Bearer {config.embedding_api_key}"},
                    json={"model": config.embedding_model, "input": [query]}, timeout=30,
                ).json()
                q = resp["data"][0]["embedding"]
            except Exception:
                return {}
            if len(self._q_vec_cache) > 200:
                self._q_vec_cache.clear()
            self._q_vec_cache[ck] = q
        return {self.segments[book_id][i].segment_id: _cosine(q, e)
                for i, e in enumerate(emb)}

    def _vector_search(self, book_id, query, k) -> List[str]:
        emb = self._embeddings.get(book_id) or []
        if not emb:
            return []
        import requests
        try:
            resp = requests.post(
                config.embedding_url,
                headers={"Authorization": f"Bearer {config.embedding_api_key}"},
                json={"model": config.embedding_model, "input": [query]}, timeout=30,
            ).json()
            q = resp["data"][0]["embedding"]
        except Exception:
            return []
        sims = sorted(
            ((i, _cosine(q, e)) for i, e in enumerate(emb)),
            key=lambda kv: -kv[1])
        return [self.segments[book_id][i].segment_id for i, s in sims[:k] if s > 0.5]


def _cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


_index: Optional[VideoIndex] = None


def get_index() -> VideoIndex:
    global _index
    if _index is None:
        _index = VideoIndex()
    return _index


def _keyword_hits(index, book_id, query):
    """字面兜底召回：query 的中文词/2-gram 直接出现在段文本里即算命中。"""
    import re
    segs = index.segments.get(book_id) or []
    toks = [t for t in re.findall(r"[\u4e00-\u9fff]{2,}", query or "")]
    toks += [query[i:i + 2] for i in range(len(query) - 1)
             if re.match(r"[\u4e00-\u9fff]{2}", query[i:i + 2])]
    hits = []
    for s in segs:
        text = index._segment_text(s)
        n = sum(1 for t in set(toks) if t in text)
        if n:
            hits.append((s.segment_id, 0.4 * n))
    return sorted(hits, key=lambda kv: -kv[1])


def _wav_seconds(path) -> float:
    """读 wav 实际时长（秒）；读不到返回 0，由调用方回退到计划时长。"""
    try:
        import wave
        with wave.open(str(path)) as w:
            return w.getnframes() / float(w.getframerate() or 1)
    except Exception:
        return 0.0
