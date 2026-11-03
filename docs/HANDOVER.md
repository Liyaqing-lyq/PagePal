# PagePal 项目交接文档

> 用途：在新会话窗口里，让接手的助手读完本文档即可无缝继续工作。
> 最后更新：2026-11-03 01:35（本轮优化后，已全部推送到 GitHub）
> 项目路径：`C:\Users\85984\WorkBuddy\2026-10-30-13-31-04\pagepal`

---

## 一、比赛背景

**赛题**：「人工智能+」——纸书智伴。核心诉求：**把一本纸质绘本，自动变成可以看的动画视频读物 + 可以对话互动的伴读伙伴**。

- 交付要求：多 Agent 系统、能跑通、有可视化、突出创新点、代码像参赛者自己写的。
- 仓库：GitHub 私有仓库 `pagepal`（远程 `origin/main`），**已完成初始化推送**。
- 硬性纪律（用户反复强调，务必遵守）：
  1. 代码/文件夹里**不得出现 `workbuddy` 字样**，不得有 AI 生成痕迹（不要写"由 XX 生成"、不要大段英文模板注释）。
  2. 注释与文档一律**中文**，风格像学生工程作业。
  3. 复用官方下发的**参考代码 zip**（Flask 版），我们改成了 FastAPI，但 `tts_client.py` / `sfx_client.py` 等仍保留参考实现作为"比赛网关协议"通道。
  4. `docs/素材来源清单.md` **不能删**——赛题要求披露第三方模型/素材来源。

**十个创新点**（用户拍板"全做"）：
① 视频证据链问答（带出处）② 角色资产卡跨页一致 ③ 故事圣经（时间线/伏笔回收）④ 触控万物识别 ⑤ 低延迟工程（缓存/流式/并行）⑥ 分角色情感配音+音效 ⑦ 多 Agent 编排可观测面板 ⑧ 引导式伴读 ⑨ 安全审核+年龄标注 ⑩ 亲子声线克隆

---

## 二、代码位置速查

```
pagepal/
├─ backend/
│  ├─ app.py                    FastAPI 路由（面板/阅读页接口、静态资源）
│  ├─ config.py                 全部端点与阈值（读 .env，含 load_dotenv）
│  ├─ schemas.py                四大数据契约：PageData / CharacterCard / StoryBible / VideoSegment
│  ├─ orchestrator/
│  │  ├─ pipeline.py            ColdPipeline 冷链路总编排
│  │  └─ trace.py               SSE 轨迹总线（多 Agent 面板数据源）
│  ├─ agents/
│  │  ├─ understanding/         ocr_agent / vlm_agent / character_card / storybook / story_writer
│  │  ├─ generation/            storyboard(分镜) / imagegen(重绘) / videogen(图生视频)
│  │  │                         / voice(配音) / compose(合成)
│  │  ├─ interaction/           qa(问答) / touch(触控) / guide(伴读) / asr
│  │  └─ safety/guard.py        内容安全审核
│  ├─ services/
│  │  ├─ image_client.py        文生图/图生图（含 SiliconFlowImageGenerator）
│  │  ├─ video_client.py        图生视频（含 SiliconFlowVideoGenerator）
│  │  ├─ voice_client.py        ★新增 TTS（SiliconFlowTTS + voice_for_role）
│  │  ├─ detector.py            ★新增 本地开放词汇检测（OpenCV 提议 + VL 命名）
│  │  ├─ text_clean.py          朗读净化闸（去 JSON/占位符/尖括号）
│  │  ├─ sfx_client.py          音效（含 synthesize_ambient 本地兜底）
│  │  ├─ media.py               ffmpeg 封装（imageio-ffmpeg 静态二进制）
│  │  └─ vlm_client.py          VL 调用
│  ├─ index/video_index.py      BM25 + 向量 RRF 融合检索（★本轮大改）
│  └─ storage/store.py          书架、结构化产物、音色注册表
├─ frontend/static/             dashboard.html（面板）/ read.html（阅读工作区）
├─ eval/run_eval.py             ★新增 评测适配器（自评指标）
├─ scripts/rerender_audio.py    ★新增 只重配音+重合成（不动画面）
├─ samples/page1-3.png          测试用绘本页（月亮船/星星鱼/小熊阿吉）
├─ docs/                        技术架构.md / 创新点说明.md / 素材来源清单.md / HANDOVER.md
└─ output/<book_id>/            pages / keyframes / clips / audio / merged / final.mp4 / structured / traces
```

**入口 URL**（本地服务 8300）：
- 面板：`http://127.0.0.1:8300/`
- 阅读工作区：`http://127.0.0.1:8300/read.html?book=book_i2v_full`
- 健康检查：`/health`

---

## 三、当前进度（截至 2026-11-03 01:30）

### 已跑通并验证
| 项 | 状态 | 证据 |
|---|---|---|
| 冷链路全链路 | ✅ | 3 页绘本 → 成片 44.9s / 1280x720 / 25fps / 带音轨 |
| AI 重绘关键帧 | ✅ | Kolors 图生图，水彩风跨页一致 |
| 真图生视频 | ✅ | Wan2.2-I2V，整本并行提交，约 407s |
| 分角色配音 | ✅ | CosyVoice2，旁白/小熊/星星鱼三种音色 + 情绪语速 |
| 本地音效兜底 | ✅ | ffmpeg 合成风/水/雨/铃/鸟/脚步 |
| 证据链问答 | ✅ | **自建 50 题库：R@1=94.9%、R@3=100%、带出处率 100%、幻觉防御 100%、综合正确率 100%、P50 1483ms / P95 1678ms**；稳定性实测 20 次：成功率 100%、P50 1586ms / P95 1895ms、0 失败（`eval/stability_report.md`） |
| 触控万物识别 | ✅ | **20 点位评测准确率 100%**（中心/边缘/星空/文字负样本位），全部走本地检测主路，点击 P50 6ms（翻页预热后缓存命中）、单页首查约 2s（`eval/touch_report.md`） |
| 引导式伴读 | ✅ | 每页提问+鼓励反馈+读后小测 |
| 多 Agent 面板 | ✅ | SSE 实时轨迹 + JSONL 落盘 |
| 亲子声线克隆 | ✅ | 阅读页家长抽屉全流程：录音/上传 → 注册（自动 ASR 转写）→ 列表选用/试听/删除 → 朗读即用克隆声音；`/api/tts` 支持 `voice` 参数 |
| 安全审核 | ✅ | 讲解/问答/台词均过 ContentGuard |

### 创新点状态表
| # | 创新点 | 状态 | 剩余缺口 |
|---|---|---|---|
| ① | 证据链问答 | ✅ | 隐藏 Query 集未跑（工具已备：`eval/run_eval.py --queries`） |
| ② | 角色资产卡 | ✅ | 走图生图约束，非 IP-Adapter |
| ③ | 故事圣经 | ✅ | 视频层已做 xfade 交叉淡化衔接（2026-11-03 补齐） |
| ④ | 触控识别 | ✅ | 主路为本地 OpenCV+VL；外部 SAM 服务未部署也不影响 |
| ⑤ | 低延迟 | ✅ | 云端 ASR 已接（SenseVoice），浏览器识别兜底；<2s 已达标 |
| ⑥ | 分角色配音+SFX | ✅ | 云端音效端点仍空，走本地合成 |
| ⑦ | 编排面板 | ✅ | — |
| ⑧ | 引导伴读 | ✅ | — |
| ⑨ | 安全审核 | ✅ | 年龄适配已落到生成侧（`storyboard._age_hint`）；说明书"复核责任人"待填 |
| ⑩ | 声线克隆 | ✅ | 已接通 |

### 本轮（11-03 凌晨）新完成
1. **检索修复（最关键）**：BM25 在小语料下 IDF 为负 → 原 `scores > 0` 过滤把候选全丢光，绝大部分问题掉进"书里没讲"降级。改为相对阈值 + 语义主导融合（0.35×RRF + 0.65×余弦），加绝对门槛 `EMBEDDING_SIM_FLOOR=0.42` 防幻觉，另加字面兜底召回。
2. **embedding 模型名修正**：`text-embedding-v3`（通义）在硅基流动不存在 → 改 `BAAI/bge-m3`；`RETRIEVAL_RRF_K` 60→20。
3. **本地检测主路**：`backend/services/detector.py`，区域提议（轮廓+颜色连通域+NMS）→ 接触表 → 一次 VL 批量命名；触控链路加结果缓存。
4. **智能讲解**：点中物体后由 LLM 生成一句话幼儿向讲解（带缓存+安全审核），不再是模板句。
5. **旁白时长收敛**：分镜提示词加 40~50 字硬约束 + 后处理压缩 + 台词限 2 句；TTS 语速 1.15×。成片 84s → **44.9s**（每页 10~17s）。
6. **页间转场**：`compose._mux` 首尾 0.5s 黑场淡入淡出（音频同步淡），翻页不再硬切。
7. **评测适配器** `eval/run_eval.py` + 内置 8 题题库，输出 `eval/report.md` / `report.json`。
8. **重配音脚本** `scripts/rerender_audio.py`（复用画面，只重做配音/合成/索引）。
9. **阅读页语音提问** 🎤 按钮（浏览器原生识别，说完自动提问）。
10. 音效端点未配置时静默走本地合成（不再刷无效请求日志）。

---

## 四、环境与常用命令

**Python**（必须用这个路径，系统里可能有多个）：
```
C:\Users\85984\.workbuddy\binaries\python\versions\3.13.12\python
```

启动服务（后台）：
```bash
cd C:/Users/85984/WorkBuddy/2026-10-30-13-31-04/pagepal
"/c/Users/85984/.workbuddy/binaries/python/versions/3.13.12/python" -m uvicorn backend.app:app --host 127.0.0.1 --port 8300
```
重启前先杀端口：
```bash
PID=$(netstat -ano | grep -E ":8300\s+0.0.0.0:0\s+LISTENING" | awk '{print $5}' | head -1); [ -n "$PID" ] && taskkill //PID $PID //F
```

跑评测：
```bash
"/c/.../python" eval/run_eval.py --book book_i2v_full
"/c/.../python" eval/run_eval.py --queries eval/query_set.json   # 换隐藏题库
```

整本重跑冷链路（**会真花钱、约 7 分钟**，图生视频排队慢）：
```python
from backend.orchestrator.pipeline import ColdPipeline
ColdPipeline().run("book_xxx", [Path("samples/page1.png"), ...])
```
只重配音（推荐日常迭代）：`python scripts/rerender_audio.py <book_id>`

截图检查页面（Chrome headless）：
```bash
"/c/Program Files/Google/Chrome/Application/chrome.exe" --headless=new --disable-gpu --window-size=1440,980 --virtual-time-budget=6000 --screenshot="tmp.png" "http://127.0.0.1:8300/read.html?book=book_i2v_full"
```

**Git 推送（重要）**：本机代理会拦 GitHub（`CONNECT tunnel failed 502` / 直连 000）。助手重试多次常失败，**交给用户在 PowerShell 执行**：
```powershell
cd C:\Users\85984\WorkBuddy\2026-10-30-13-31-04\pagepal
git push origin main
```
推送前若用户在 GitHub 网页改过 README，先 `git pull --rebase origin main`（编辑器用 `-c core.editor=true`）。

---

## 五、踩过的坑（务必记住，别重复踩）

1. **图生视频"超时失败"是假警报**：硅基流动 Wan2.2-I2V 真实推理约 30 分钟（排队+推理）。轮询上限已放宽到 2400s（`VIDEO_MAX_WAIT_S`），并改成**整本并行提交**，否则串行要 90 分钟。
2. **硅基流动视频协议**：提交字段是 `image`（不是 `image_url`）+ `image_size: "1280x720"`；状态查询是 **POST** `/v1/video/status`，返回 `results: {"videos":[{"url":...}]}`（字典不是列表）。
3. **硅基流动 TTS 返回流式 WAV**：头部长度字段不准，`wave` 会读出 13 万秒 → 必须用 ffmpeg 重写成标准 16k 单声道 wav 再拼接（`voice_client._normalize_wav`）。
4. **端点 URL 归一化**：用户填的 URL 常已含 `/v1`，拼接时容易变 `/v1/v1/xxx`；`voice_client` / `image_client` / `video_client` 都做过归一化，改动时保持。
5. **VL 模型偶发把整段 JSON 当描述返回**：`{'vlm_description': ..., 'image_regions': [{'bbox'...` 会被 TTS 念出来（用户报的"读斜杠/xxx"bug 根因）。已用 `text_clean.speakable()` 做统一净化闸，新增任何进 TTS/字幕的文本都要过这道闸。
6. **BM25 负分**（本轮修复）：小语料下 `scores > 0` 会全丢，见上。
7. **embedding 模型名**：硅基流动用 `BAAI/bge-m3`；`text-embedding-v3` 会 400。
8. **端口 5000 被占用** → 固定用 8300。
9. **`.env` 必须靠 `config.py` 的 `load_dotenv` 加载**，否则健康检查全是 false；占位地址里含 `xxxx` 要当未配置处理。
10. **书本产物要自包含**：冷链路把原页图收进 `output/<book>/pages`；`storybook` 必须用模块级单例函数（`build_and_save/tick/load`），直接 new 会导致状态丢失。
11. **索引必须重建**：`segments.json` 里的 caption 变了（重配音后）必须 `index.rebuild()`，否则检索用的是旧文案。
12. **`.gitignore` 排除了 `output/`、`*.mp4`、`*.wav`** → 成片不会进仓库；交付需要成片时单独打包，不要为此改 `.gitignore`。
13. **代理**：curl 访问外网、git push 都可能被 `http://127.0.0.1:21882` 代理拦截（报 400 canceled / 502）。远程调用尽量直接用 requests（一般通），只有 git 容易被挡。
14. **ffmpeg** 用 `imageio_ffmpeg.get_ffmpeg_exe()`，不要依赖系统 PATH。
15. **情绪绝不能拼进 TTS 文本**（11-03 修复，用户报"念出'用温柔安抚的语气说'"）：硅基流动 `/v1/audio/speech` 没有 instruct 字段，早期把 `用{emotion}的语气说：{text}` 拼进 `input` 会被**原样朗读**（还二次套娃成"用温柔安抚的语气的语气说"）。现在情绪只走**参数通道**：音色 + 语速（`EMOTION_SPEED`）+ 句末韵律标点（`voice._emotion_text`）；只有 `TTS_EMOTION_INSTRUCT=1` 时才允许拼指令。`text_clean` 另加了"用X语气说："的剥离规则做双保险。回归用例见 `tests/test_tts_emotion.py`。
16. **音频产物有孤儿文件**：`audio/` 下 `seg_*`、`line_*` 不分页会被下一页覆盖，重配音时目录里会留旧片段；`voice.render` 已在开头清理，排查音频问题时以 `p*.wav` 为准。
17. **旁白与台词会互相复述**（11-03 修复，用户报"第一页说的东西不对"）：LLM 生成的台词常常把旁白换个说法再念一遍，加上"先旁白后台词"的拼接顺序，听感就是同一句说两遍、剧情顺序还反了。现在 `voice._plan_track` 先排整条音轨：台词复述了旁白某分句就**顶替那一句并留在原位**，不相关的台词追加末尾，`<SFX>` 位置保持不变。
18. **无缝拼接会吞尾音**（用户报"句尾过短、像没说完"）：三个原因一起改——片段之间补静音（`SEG_GAP=0.3 / LINE_GAP=0.45`）、每个片段尾部 120ms 线性淡出（`_tail_fade`，CosyVoice 结尾是 abrupt 收）、页间 `acrossfade` 从 0.6s 降到 0.3s（`_concat_xfade(audio_fade)`，画面仍 0.6s 但不让声音叠太久）。语速 `TTS_SPEED` 1.15 → 1.05。
19. **音色克隆两大坑**（11-04 定位）：① 硅基流动上传接口的 `customName` 只认 ASCII，传中文直接报错——内部用 `pp_<hex>` 随机 ID，显示名存本地 `voices.json`；② 克隆质量取决于参考音频：参考太短（<5s）或转写与内容不符时，合成会严重幻觉（输出与输入完全无关的乱语）。对策：注册时若无 transcript 自动跑 ASR 生成精确转写；前端引导连续录 10s。实测 28s 参考 + 精确转写后 3/3 次合成稳定。
20. **悬浮组件重叠**：咕咕的对话气泡与任务栏同屏时，栏动态让位到气泡上沿（CSS 变量 `--bubble-h` 由 JS 实测写入），气泡限高 44vh 防止顶出屏幕。
19. **本地音效别太响太长**：`synthesize_ambient` 默认 `volume=0.32`、`SFX_SECONDS=1.2`，纯噪声盖住旁白会让人误以为读错；分镜提示词也限制"一页最多 1 个音效、只放句末"。

---

## 六、端点配置现状（`.env`，已填）

| 能力 | 端点 | 模型 |
|---|---|---|
| LLM 文本 | DeepSeek | deepseek-chat |
| VL 理解 | 硅基流动 | Qwen/Qwen3-VL-8B-Instruct |
| 文生图/图生图 | 硅基流动 | Kwai-Kolors/Kolors |
| 图生视频 | 硅基流动 | Wan-AI/Wan2.2-I2V-A14B |
| Embedding | 硅基流动 | BAAI/bge-m3 |
| TTS | 硅基流动 | FunAudioLLM/CosyVoice2-0.5B |
| 音效 | **未配置** → 本地 ffmpeg 合成 | — |
| ASR | 硅基流动 | FunAudioLLM/SenseVoiceSmall |
| 检测服务 | **未配置** → 本地 detector.py | — |

Key 是同一个硅基流动 key（`sk-olhv...`），DeepSeek 是另一个 key。**余额**：硅基流动充值过，DeepSeek 充值过；跑整本书约花几元。

---

## 七、下一步建议（按性价比排序）

1. ~~跑隐藏 Query 集自评~~（已完成，见上表；隐藏测试集要等赛前培训发，届时替换 `eval/query_set.json` 重跑 `run_eval.py` 即可）
2. ~~评测数字写进 README~~（已完成）
3. **多模态对话历史**：✅ 已完成——提问语音落 `output/<book>/history/`、回答带证据画面，阅读页右上「📝 对话记录」抽屉可回听/回看；`/api/qa/history` 返回 `audio_url`/`image_url`。
4. **统一评测接口**：✅ 已完成——`POST /api/eval/query`（文本或 `audio_base64` 语音进 → answer + evidences + defense + latency 出，`with_audio:true` 可带回答语音），赛题评测流程来了直接对接。
5. **自定义音色入口**：后端 `/api/voice/register` 已通，但阅读页还没有"家长音色"入口（`voice_register.html` 孤立无链接）；建议在阅读页加弹窗：录音注册 → 选音色 → 当前页重配音。
6. **部署 SAM+GroundingDINO 服务**（可选）：本地 detector 已够用（20 点位 100%），只有需要"像素级分割掩码"时才值得做，性价比低。
7. **说明书/答辩材料**：素材来源清单、复核责任人、系统架构图更新；把 `eval/report.md`、`touch_report.md`、`stability_report.md` 三份数据搬进去。

---

## 八、当前可直接查看的成果

- 成片：`output/book_i2v_full/final.mp4`（44.9s，AI 重绘 + 真图生视频 + 分角色配音 + 页间转场）
- 阅读工作区：`http://127.0.0.1:8300/read.html?book=book_i2v_full`（含 🎤 语音提问、本页可点热区胶囊）
- 评测报告：`eval/report.md`（隐藏题库样例：`eval/query_set.json`）
- **Git 状态：`874e3a3` 已推送到 origin/main，未推送数 0**（2026-11-03 01:35）
