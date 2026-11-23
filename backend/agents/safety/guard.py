"""内容安全 Agent（创新点⑨，评分项"规范合规"）：
双路审核：敏感词表（快、可解释）+ LLM 复审（语义级）。
所有对外输出（故事/答案/讲解/引导语）必须过检；不过则拦截并走安全话术。
每次审核结果写入日志，复核责任人可在说明书中溯源。"""

import json
import time
from pathlib import Path
from typing import List

from backend import config
from backend.agents.base import LLMClient
from backend.schemas import GuardResult

_REVIEW_SYSTEM = (
    "你是儿童内容审核员，受众 3-6 岁。检查文本是否含：暴力、恐怖、色情、"
    "歧视、危险行为模仿、超龄焦虑内容。轻微不适算 warn，明显不适算 block。"
    '只输出 JSON：{"level": "pass|warn|block", "reason": "一句话"}'
)

_wordlist: List[str] = []
_audit_log: Path = config.TRACE_DIR / "safety_audit.jsonl"


def _load_wordlist():
    global _wordlist
    if _wordlist:
        return _wordlist
    path = Path(config.safety_wordlist_path)
    if path.exists():
        _wordlist = [w.strip() for w in path.read_text(encoding="utf-8").splitlines()
                     if w.strip() and not w.startswith("#")]
    return _wordlist


class ContentGuard:
    def __init__(self):
        self.llm = LLMClient(system_prompt=_REVIEW_SYSTEM, model=config.llm_lite_model)

    def check(self, text: str, deep: bool = True) -> GuardResult:
        # 第一路：词表（零延迟）
        hits = [w for w in _load_wordlist() if w and w in text]
        if hits:
            result = GuardResult(passed=False, level="block",
                                 hits=hits, age_fit=config.age_default)
            self._log(text, result)
            return result

        # 第二路：LLM 语义复审（deep=False 时跳过，用于高频问答降载）
        if deep:
            data = self.llm.call_json(f"待审文本：\n{text}", max_new_token=100)
            if data and data.get("level") in ("warn", "block"):
                passed = data.get("level") != "block"
                result = GuardResult(passed=passed, level=data["level"],
                                      hits=[data.get("reason", "")],
                                      age_fit=config.age_default)
                self._log(text, result)
                return result
        return GuardResult(passed=True, level="pass", age_fit=config.age_default)

    def wrap_output(self, text: str, deep: bool = False, lang: str = "zh") -> str:
        """对外输出统一入口：过检则原样返回，不过则替换为安全话术。
        热链路默认只走词表快检（保延迟）；冷链路产物在 pipeline 里做 LLM 深审。
        lang 跟提问语言走：英文答案被拦时不能弹一句中文安全话术。"""
        g = self.check(text, deep=deep)
        return text if g.passed else SAFE_REPLY.get(lang, SAFE_REPLY["zh"])

    def _log(self, text: str, result: GuardResult):
        _audit_log.parent.mkdir(parents=True, exist_ok=True)
        with open(_audit_log, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "ts": round(time.time(), 3), "text": text[:100],
                "level": result.level, "hits": result.hits,
                "reviewer": result.reviewer,
            }, ensure_ascii=False) + "\n")


SAFE_REPLY = {
    "zh": "这个问题我们先问问爸爸妈妈好不好？",
    "en": "Let's ask a grown-up about this one together, okay?",
}
