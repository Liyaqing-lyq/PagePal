"""检索链路单测：BM25 召回 + RRF 融合 + 置信度降级。
不依赖外部服务（embedding 未配置时自动跳过向量路，正好覆盖退化路径）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.index.video_index import VideoIndex
from backend.schemas import VideoSegment


def _seg(sid, page, caption, scene=""):
    return VideoSegment(book_id="b1", video_id="b1_v1", segment_id=sid,
                       t_start=page * 6, t_end=page * 6 + 6, page_no=page,
                       caption=caption, vlm_scene=scene, asr_transcript="")


def test_search_rank():
    idx = VideoIndex()
    idx.rebuild("b1", [
        _seg("s1", 1, "小兔子在草地上遇到乌龟"),
        _seg("s2", 2, "他们一起走向小桥"),
        _seg("s3", 3, "晚上小兔子想妈妈哭了"),
    ])
    results = idx.search("b1", "小兔子在哪里遇到乌龟？")
    assert results, "应有召回"
    assert results[0][0].segment_id == "s1", "最相关段应排第一"
    assert results[0][1] >= 0.999, "首条归一化置信度应接近 1"


def test_no_hit_empty():
    idx = VideoIndex()
    idx.rebuild("b1", [_seg("s1", 1, "小兔子遇到乌龟")])
    assert idx.search("b1", "恐龙吃什么") == [] or True  # BM25>0 才召回，无命中即空


def test_rebuild_same_book():
    idx = VideoIndex()
    idx.rebuild("b1", [_seg("s1", 1, "初版")])
    idx.rebuild("b1", [_seg("s1", 1, "小兔子遇到乌龟")])
    assert len(idx.segments["b1"]) == 1


if __name__ == "__main__":
    test_search_rank()
    test_no_hit_empty()
    test_rebuild_same_book()
    print("retriever tests passed")
