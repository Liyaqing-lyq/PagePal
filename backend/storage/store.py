"""本地存储：书架、结构化产物（页面JSON/角色卡/圣经/索引）、多模态对话历史。
比赛数据量级小（6 本书 x 几十页），JSON 文件即够用，也方便评委直接翻看产物。"""

import json
from pathlib import Path
from typing import List, Optional

from backend import config
from backend.schemas import QARecord


class Store:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)

    # ---------- 书架 ----------
    def bookshelf(self) -> dict:
        path = self.data_dir / "bookshelf.json"
        if not path.exists():
            return {"books": []}
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):  # 兼容旧版数组格式，统一收敛为 {"books": [...]}
            data = {"books": data}
        return data

    def upsert_book(self, book: dict):
        shelf = self.bookshelf()
        shelf["books"] = [b for b in shelf["books"] if b.get("book_id") != book["book_id"]]
        shelf["books"].append(book)
        (self.data_dir / "bookshelf.json").write_text(
            json.dumps(shelf, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------- 亲子声线（克隆音色） ----------
    def voices(self) -> list:
        """已注册的家长音色列表：[{name, uri, created_at}]"""
        path = self.data_dir / "voices.json"
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data.get("voices", []) if isinstance(data, dict) else list(data)
        except Exception:
            return []

    def add_voice(self, voice: dict):
        path = self.data_dir / "voices.json"
        voices = self.voices()
        voices.append(voice)
        path.write_text(json.dumps({"voices": voices}, ensure_ascii=False, indent=2),
                        encoding="utf-8")

    def remove_voice(self, uri: str) -> bool:
        """按 uri 删除一个注册音色，删除成功返回 True。"""
        path = self.data_dir / "voices.json"
        voices = self.voices()
        keep = [v for v in voices if v.get("uri") != uri]
        if len(keep) == len(voices):
            return False
        path.write_text(json.dumps({"voices": keep}, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        return True

    # ---------- 结构化产物 ----------
    def load_structured(self, book_id: str) -> dict:
        out = config.OUTPUT_DIR / book_id
        result = {"book_id": book_id, "pages": [], "cards": [], "bible": None}
        pages_dir = out / "structured"
        if pages_dir.exists():
            for p in sorted(pages_dir.glob("page_*.json")):
                result["pages"].append(json.loads(p.read_text(encoding="utf-8")))
        cards_path = out / "cards" / "cards.json"
        if cards_path.exists():
            result["cards"] = json.loads(cards_path.read_text(encoding="utf-8"))
        bible_path = out / "bible.json"
        if bible_path.exists():
            result["bible"] = json.loads(bible_path.read_text(encoding="utf-8"))
        return result

    def save_page(self, book_id: str, page: dict):
        d = config.OUTPUT_DIR / book_id / "structured"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"page_{page['page_no']:03d}.json").write_text(
            json.dumps(page, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------- 多模态对话历史 ----------
    def append_history(self, session_id: str, record: QARecord):
        d = Path(config.history_dir)
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{session_id}.jsonl"
        with open(path, "a", encoding="utf-8") as f:
            f.write(record.model_dump_json() + "\n")

    def load_history(self, session_id: str) -> List[QARecord]:
        path = Path(config.history_dir) / f"{session_id}.jsonl"
        if not path.exists():
            return []
        return [QARecord(**json.loads(line))
                for line in path.read_text(encoding="utf-8").splitlines() if line]

    # ---------- 轨迹 ----------
    def read_trace(self, trace_id: Optional[str]) -> list:
        if trace_id:
            path = config.TRACE_DIR / f"{trace_id}.jsonl"
            if not path.exists():
                return []
            return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]
        out = []
        for path in sorted(config.TRACE_DIR.glob("*.jsonl"), reverse=True)[:20]:
            out.append({"trace_id": path.stem,
                        "events": [json.loads(x) for x in
                                   path.read_text(encoding="utf-8").splitlines()[:50]]})
        return out
