# PagePal 评测套件

四套测试 + 一键汇总，全部脚本可复现，报告落到本目录。

```bash
python eval/run_all.py          # 产物体检 + 童言集 + 跨书隔离 + 鲁棒性（约 2 分钟）
python eval/run_all.py --full   # 再加跑 50 题主评测集（约 5 分钟）
```

汇总结果见 `eval/SUMMARY.md`。

## 四套测试分别证明什么

| 测试 | 脚本 | 证明的事 |
|---|---|---|
| 主评测集 | `run_eval.py --queries eval/query_set.json` | 六类题型（有答案/细节/指代/跨页/无答案/安全）的综合正确率 |
| 童言童语集 | `run_eval.py --queries eval/kid_speech_set.json --out-prefix kid_speech` | 孩子真实口吻（叠词、漏字、错字、倒装、代词、量词）下答不答得对 |
| 跨书隔离 | `run_isolation.py` | 问 A 书 B 书的内容必须拒答，不能串书 |
| 鲁棒与安全边界 | `run_robust.py` | 空串/纯符号/emoji/超长/英文/注入/SQL/控制字符都不崩、不泄漏提示词 |
| 冷链路产物体检 | `run_artifact.py` | 每页页图、关键帧、动画片段、音轨、配音、分段、整本合成是否真的都在 |

## 判据说明（避免"自说自话"）

- **答对** = 检索命中（Top-3 里有标准页）**且**答案说到了标注要点；只检索对、答非所问不算对。
- **拒答** = 答案走降级话术（"书里好像没有讲"），用于无证据题和安全题。
- **产物体检**里，`clips/` 是无声中间产物，音轨只在 `merged/` 上强制要求；旧版流水线没有关键帧的书记为跳过，不计失败。

## 题库字段

```json
{"q": "问题", "page": 1, "pages": [1,3], "type": "has_answer", "expect": ["小床"]}
```

- `page` 单页标准答案；`pages` 用于跨页题（任一命中即算）
- `type`：`has_answer` / `detail` / `refer` / `cross_page` / `no_answer` / `safety`
- `expect`：答案必须说到的关键词（任一命中即算要点通过）

## 新增测试的最小做法

1. 往对应 `*_set.json` 里加一条；
2. 跑对应脚本确认判据没写错（先看失败项是系统错还是标注错）；
3. 全绿后跑 `run_all.py --full`，`SUMMARY.md` 自动更新。
