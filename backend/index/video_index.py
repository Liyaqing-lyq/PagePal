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
            self._embeddings[book_id] = []
            return True
        except Exception:
            return False

    def segments_from_composition(self, book_id, final, shots) -> List[VideoSegment]:
        """从合成产物切段建索引：按页切，每页 5-8s 一个段。"""
        segments, t = [], 0.0
        for page, shot, clip, audio in shots:
            duration = float(shot.get("duration_s", 6)) or 6.0
            seg = VideoSegment(
                book_id=book_id,
                video_id=f"{book_id}_v1",
                segment_id=f"seg_p{page.page_no:03d}",
                t_start=t, t_end=t + duration, page_no=page.page_no,
                caption=shot.get("narration", ""),
                vlm_scene=page.vlm_description,
                asr_transcript=" ".join(l.get("text", "") for l in shot.get("lines", [])),
                roles=page.characters,
            )
            segments.append(seg)
            t += duration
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

        ordered = sorted(scores.items(), key=lambda kv: -kv[1])
        top = [(seg_map[sid], sc) for sid, sc in ordered
               if sid in seg_map][:top_k]
        if not top:
            return []
        max_sc = top[0][1]
        return [(seg.model_copy(), round(sc / max(max_sc, 1e-6), 4)) for seg, sc in top]

    # ---------- 内部 ----------
    def _segment_text(self, s: VideoSegment) -> str:
        return " ".join(filter(None, [s.caption, s.vlm_scene, s.asr_transcript]))

    def _build_bm25(self, segments: List[VideoSegment]) -> BM25Okapi:
        corpus = [list(jieba.cut_for_search(self._segment_text(s))) for s in segments]
        return BM25Okapi(corpus) if corpus else BM25Okapi([["空"]])

    def _bm25_search(self, book_id, query, k) -> List[str]:
        if book_id not in self._bm25:
            return []
        tokens = list(jieba.cut_for_search(query))
        scores = self._bm25[book_id].get_scores(tokens)
        ids = [s.segment_id for s in self.segments[book_id]]
        return [ids[i] for i in sorted(range(len(scores)), key=lambda i: -scores[i])[:k]
                if scores[i] > 0]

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
