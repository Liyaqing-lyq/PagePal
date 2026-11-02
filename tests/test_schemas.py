"""数据契约单测：四个核心 schema 的序列化/反序列化回环 + 圣经伏笔状态。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.schemas import PageData, CharacterCard, StoryBible, VideoSegment, Foreshadow


def test_page_roundtrip():
    page = PageData(book_id="b1", page_no=1, image_path="p1.jpg",
                    ocr_text="你好", vlm_description="草地上有小兔子")
    data = page.model_dump()
    assert PageData(**data) == page


def test_bible_unresolved():
    bible = StoryBible(book_id="b1")
    bible.foreshadows.append(Foreshadow(fid="f1", set_on_page=2, content="桥断了"))
    assert len(bible.unresolved()) == 1
    bible.foreshadows[0].resolved_on_page = 5
    assert len(bible.unresolved()) == 0


def test_segment_json():
    seg = VideoSegment(book_id="b1", video_id="b1_v1", segment_id="s1",
                       t_start=0.0, t_end=6.0, page_no=1, caption="第一页")
    assert VideoSegment.model_validate_json(seg.model_dump_json()).segment_id == "s1"


if __name__ == "__main__":
    test_page_roundtrip()
    test_bible_unresolved()
    test_segment_json()
    print("schema tests passed")
