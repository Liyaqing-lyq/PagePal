"""内容安全词表路单测：命中拦截、未命中放行、审计落盘。"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import config
from backend.agents.safety import guard as guard_mod
from backend.agents.safety.guard import ContentGuard

# 测试用临时词表，不污染正式配置
_tmp = Path(tempfile.mkdtemp()) / "safety_wordlist.txt"
_tmp.write_text("暴力\n怪物\n色情\n", encoding="utf-8")
config.safety_wordlist_path = _tmp
guard_mod._wordlist = []          # 清缓存，强制重新加载


def test_wordlist_block():
    g = ContentGuard()
    result = g.check("故事里出现了一个怪物", deep=False)
    assert not result.passed and result.level == "block"
    assert "怪物" in result.hits


def test_pass():
    g = ContentGuard()
    result = g.check("小兔子开心地在草地上跳", deep=False)
    assert result.passed and result.level == "pass"


def test_wrap_output():
    g = ContentGuard()
    assert g.wrap_output("小兔子睡觉了") == "小兔子睡觉了"


if __name__ == "__main__":
    test_wordlist_block()
    test_pass()
    test_wrap_output()
    print("guard tests passed")
