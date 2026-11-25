/* 语音助手：说话控制绘本，不止「播放 / 暂停 / 继续」。
 *
 * 支持的指令
 * ----------
 *   控播    播放 / 暂停 / 继续 / 重播本页
 *   找关键字 找一找积木城堡 / 寻找关键字 城堡 / 哪里有小狗 / 关键字：吸尘器
 *   翻页    翻到第三页 / 下一页 / 上一页 / 第 12 页
 *   智能提问 讲讲这一页 / 为什么他哭了 / 哪一页有蛋糕
 *            （没命中本地规则的问句交给后端 NLU，能判 find_scene 并跳页高亮）
 *
 * 设计要点
 * --------
 * 1. 常驻监听，不用一直按着；开关在播放器控制条上（用户手势里顺带解锁自动播放）。
 * 2. 双引擎：优先浏览器连续语音识别（延迟最低、不花云端额度），连续网络出错
 *    或浏览器不支持时自动降级到后端 /api/asr（硅基流动 SenseVoice，项目自有能力）。
 * 3. 降级引擎用 AnalyserNode 做音量门限，静音片段不上传。
 * 4. 与「🎤 语音提问」共用麦克风：提问前 suspend()、问完 resume()。
 *    语音识别出的「问句」是文字提问，直接走 /api/qa/stream，不再占用麦克风。
 * 5. parseCommand 是纯函数，返回 {type, value}，可在 Node 里直接 require 回归。
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.VoiceControl = api;
})(typeof window !== "undefined" ? window
   : (typeof globalThis !== "undefined" ? globalThis : this), function () {
  "use strict";

  /* ---------------- 语音指令表 ----------------
     两本绘本的交互指令（含点击/语音子步）编译成指令表，识别结果先在这里
     做容错最近邻匹配，命中就走确定性动作/答案，不再靠自由文本猜意图。
     浏览器里由 voice_presets.js 挂 window.VOICE_PRESETS；Node 回归里直接 require。 */
  var _G = (typeof window !== "undefined") ? window
         : (typeof globalThis !== "undefined" ? globalThis : this);
  var PRESETS = null;
  try {
    PRESETS = (typeof module === "object" && module.exports)
      ? require("./voice_presets.js")
      : (_G && _G.VOICE_PRESETS) || null;
  } catch (e) { PRESETS = (_G && _G.VOICE_PRESETS) || null; }

  /* ---------------- 中文指令解析 ----------------
     口语里会带语气词、也会被 ASR 写成同音字，这里都兜住。
     顺序很重要：先判「找/翻页」（"继续找积木" 不该被当成继续播放），
     再判控播；「暂停播放」里含「播放」，控播组内部必须先判暂停。 */
  var NEG_RE = /^(不要|不用|不需|禁止|取消|别(播放|暂停|继续|放动画|看动画))/;
  var PAUSE_RE = /(暂停|停下|停一下|停住|停一停|先停|停止|等等|稍等|别播|别放|等一下|歇一会|歇一下)/;
  var RESUME_RE = /(继续|接着|再放|恢复|放下去|接着放|继续放|再来|接上)/;
  var PLAY_RE = /((播|波|拨|博)(放|发)|开播|开始|放吧|放动画|看动画|放映|播吧|播放吧|^播$)/;
  var REPLAY_RE = /(重播|重新播放|从头放|从头看|回到开头|回到本页开头|重来)/;
  var NEXT_RE = /(下一页|往后翻|翻下一页|下一张|后一页|翻到后面)/;
  var PREV_RE = /(上一页|往前翻|上一张|前一页|回到上一页|翻回上一页)/;
  var FIND_RE = /(寻找|查找|搜一搜|搜一下|搜|找一找|找找|帮我找|找|查一下|查|哪里有|哪一页有|关键字|关键词)/;
  var PAGE_RE = /(?:翻到|跳到|转到|去到|去|到第|打开|看|放到|翻)第?([零〇一二两三四五六七八九十百\d]+)页/;
  var ONLY_PAGE_RE = /^第?([零〇一二两三四五六七八九十百\d]+)页$/;
  var IN_PAGE_RE = /^(.+?)(?:在哪里|在哪一页|在哪|在什么地方)$/;
  // 只有带疑问/请求信号的完整句子才当作提问，避免把闲聊也送去问答
  // 英文一般疑问句（Is he braver now? / Is Dad awake?）norm 后没有问号也没有
  // 词边界，靠前缀补齐，否则会被当成无效指令直接丢掉。
  var ASK_RE = /(吗|呢|吧|为什么|什么|谁|哪|怎么|怎样|如何|告诉|讲讲|说说|问一下|想知道|是不是|有没有|能不能|可以吗|讲一讲|介绍一下|\?|？|what|why|who|how|where|which|tell me|explain|^(is|are|am|was|were|can|could|do|does|did|will|would|has|have))/i;

  /* 专用句式：必须在 norm() 之前用原话匹配。
     - 引号里的 "Kung Fu" 不能被 norm 挤成 "KungFu"（英文词要保留空格）
     - "…的画面" 不能被 cleanKeyword 削掉（"机器人的画面" 只能命中第 13 页） */
  // 中文口语里「查找…」「找到…」也会省略"文字"二字，
  // 靠引号识别成找文字；不带引号的「找到搭了九块积木的画面」仍走找画面。
  var FIND_TEXT_RE = /^(?:查找|搜寻|搜索|找|找到|找一找|找找)\s*文字\s*[“"「『']?(.+?)[”"」』']?\s*$/;
  var FIND_QUOTED_RE = /^(?:查找|搜寻|搜索|找|找到|找一找|找找)\s*[“"「『'](.+?)[”"」』']\s*$/;
  var HL_TEXT_RE = /^高亮\s*(?:文字|词语|单词)?\s*[“"「『']?(.+?)[”"」』']?\s*$/;
  // 「高亮这句话」：沿用上一次查找/高亮的词（脚本里紧跟「查找"我又不是故意的"」）
  var HL_LAST_RE = /^高亮\s*(?:这句话|这句|这个词|那句话|上一句|刚才那句|刚才的)\s*$/;
  var SCENE_RE = /^(?:找到|找一找|找找|帮我找|寻找|查找|搜一搜|搜一下|搜|show me|find)\s*(.+?)\s*$/i;
  var STOP_RE = /^(?:结束播放|停止播放|结束|停止|不看了|关掉|退出播放|stop|end|finish)/i;
  var EN_CTRL_RE = /^(pause|play|start|continue|resume|stop)\b/i;

  var DIGIT ={ "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
                "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9 };

  function norm(raw) {
    return String(raw == null ? "" : raw)
      .replace(/[\s，。！？、；;,.!?~…:："'“”‘’()（）]/g, "");
  }

  function toNum(s) {
    s = String(s || "").trim();
    if (/^\d+$/.test(s)) return parseInt(s, 10);
    if (!s) return null;
    if (s.indexOf("十") >= 0) {
      var parts = s.split("十");
      var a = parts[0] ? (DIGIT[parts[0]] == null ? 1 : DIGIT[parts[0]]) : 1;
      var b = parts[1] ? (DIGIT[parts[1]] || 0) : 0;
      return a * 10 + b;
    }
    if (s.indexOf("百") >= 0) {
      var p = s.split("百");
      return (DIGIT[p[0]] || 1) * 100 + (p[1] ? (toNum(p[1]) || 0) : 0);
    }
    var n = 0;
    for (var i = 0; i < s.length; i++) {
      if (DIGIT[s[i]] == null) return null;
      n = n * 10 + DIGIT[s[i]];
    }
    return n || null;
  }

  function cleanKeyword(s) {
    var k = String(s || "").trim();
    var head = /^(一下|关键字|关键词|关于|有关|那个|这个|帮我|请|给我)+/;
    var tail = /(在哪里|在哪一页|在哪|的画面|画面|这一页|那一页|帮我|请|给我|看一下|看看|一下|的|了|吧|啊|呢|吗|呀)+$/;
    for (var i = 0; i < 3; i++) {
      var prev = k;
      k = k.replace(head, "").replace(tail, "").trim();
      if (k === prev) break;
    }
    return k;
  }

  function parseCommand(raw) {
    var rawS = String(raw == null ? "" : raw).trim();
    var s = norm(raw);
    if (!s || NEG_RE.test(s)) return null;

    /* 0) 专用句式优先：结束播放 / 查找文字 / 高亮文字 / 英文控播 /
       "找到…的画面"。拿到的是原话，引号与"的画面"都完整保留。 */
    if (STOP_RE.test(rawS)) return { type: "stop" };
    var pre = rawS.match(FIND_TEXT_RE);
    if (pre && pre[1].trim()) return { type: "find_text", value: pre[1].trim() };
    // 中文口语「查找…」「找到…」省略"文字"二字，
    // 靠引号判成找文字；不带引号的「找到搭了九块积木的画面」继续走找画面。
    pre = rawS.match(FIND_QUOTED_RE);
    if (pre && pre[1].trim()) return { type: "find_text", value: pre[1].trim() };
    // 「高亮这句话」沿用上一次查找/高亮的词，必须在 HL_TEXT_RE 之前判，
    // 否则会被当成要找「这句话」四个字。
    pre = rawS.match(HL_LAST_RE);
    if (pre) return { type: "highlight_last", value: "" };
    pre = rawS.match(HL_TEXT_RE);
    if (pre && pre[1].trim()) return { type: "highlight", value: pre[1].trim() };
    pre = rawS.match(EN_CTRL_RE);
    if (pre) {
      var w = pre[1].toLowerCase();
      if (w === "pause") return { type: "pause" };
      if (w === "continue" || w === "resume" || w === "stop") {
        return { type: w === "stop" ? "stop" : "resume" };
      }
      return { type: "play" };
    }
    pre = rawS.match(SCENE_RE);
    if (pre) {
      var sceneWord = pre[1].replace(/[，。！？、,.!?~…]+$/g, "").trim();
      if (sceneWord && /画面/.test(rawS)) {
        return { type: "find", value: sceneWord };
      }
      // 中文脚本第 45 步「找到结尾的城堡」不带"的画面"后缀，仍是找画面；
      // 带引号的找文字、「寻找关键字 X」与「第 N 页」不能抢到这里。
      if (sceneWord && !/[“"「『'’]/.test(rawS) &&
          !/(文字|关键字|关键词|第[零〇一二两三四五六七八九十百\d]+页)/.test(rawS)) {
        var cleaned = cleanKeyword(sceneWord);
        if (cleaned) return { type: "find", value: cleaned };
      }
    }

    // 1) 找关键字（"继续找积木" 也必须走这里，不能被「继续」抢走）
    var m = s.match(FIND_RE);
    if (m) {
      var rest = s.slice(m.index + m[0].length)
        .replace(/^(一下|关键字|关键词|的)+/, "");
      var kw = cleanKeyword(rest);
      if (kw) {
        var onlyPage = kw.match(ONLY_PAGE_RE);
        if (onlyPage) return { type: "page", value: toNum(onlyPage[1]) };
        return { type: "find", value: kw };
      }
    }
    m = s.match(IN_PAGE_RE);
    if (m) {
      var kw2 = cleanKeyword(m[1]);
      if (kw2) return { type: "find", value: kw2 };
    }

    // 2) 翻页
    if (NEXT_RE.test(s)) return { type: "next" };
    if (PREV_RE.test(s)) return { type: "prev" };
    m = s.match(PAGE_RE);
    if (m) return { type: "page", value: toNum(m[1]) };
    m = s.match(ONLY_PAGE_RE);
    if (m) return { type: "page", value: toNum(m[1]) };

    // 3) 重播本页（"再放一遍" 仍归 resume，兼容旧口令）
    if (REPLAY_RE.test(s)) return { type: "replay" };

    // 4) 控播
    if (PAUSE_RE.test(s)) return { type: "pause" };
    if (RESUME_RE.test(s)) return { type: "resume" };
    if (PLAY_RE.test(s)) return { type: "play" };

    // 5) 其余像提问的句子 → 后端 NLU 智能判意图（find_scene / qa）
    if (s.length >= 4 && ASK_RE.test(s)) {
      return { type: "ask", value: String(raw == null ? "" : raw).trim() };
    }
    return null;
  }

  /* ---------------- 指令表容错匹配 ----------------
     ASR 同音字、漏字、多字、大小写、中英混说都会让精确匹配失效。这里把识别
     文本与每条指令的多种说法算相似度，取全书最佳命中；低于阈值才回退到
     parseCommand 的自由解析，保证「原有能力」不退化。 */
  /* 角色名有拼音与中文两种写法，识别结果也可能带音译噪声。
     匹配前统一折叠成一串，只作用于指令表匹配，
     不改变 parseCommand 的自由解析口径。 */
  var NAME_TOKENS = [
    [/小满/g, "xiaoman"], [/花花/g, "huahua"], [/黄米团/g, "huangmituan"],
    [/查理/g, "charlie"], [/小宽/g, "xiaokuan"], [/爸爸/g, "dad"],
    [/咕咕/g, "gugu"]
  ];

  function matchNorm(s) {
    var t = np(String(s == null ? "" : s)).toLowerCase();
    t = t.replace(/^[啊呃嗯额唉呣嘶喂]+/, "");
    // 中文识别引擎把英文疑问词听成音译时，折回脚本里的英文疑问词：
    // 沃特/瓦特/沃茨 -> what、胡 -> who、位置 -> which、外 -> why、
    // 威尔 -> where、一兹 -> is、低德 -> did、达兹 -> does
    t = t.replace(/^(?:沃特斯|沃特|瓦特|沃茨|瓦茨)/, "what")
         .replace(/^(?:位置|喂尺|威尺)/, "which")
         .replace(/^外/, "why")
         .replace(/^胡/, "who")
         .replace(/^威尔/, "where")
         .replace(/^(?:一兹|爱兹|依兹|伊兹)/, "is")
         .replace(/^(?:低德|迪德)/, "did")
         .replace(/^(?:达兹|打兹)/, "does");
    // "What did/is/said" 被听成 "has did/is/said"（np 后已粘连成一个串）
    t = t.replace(/hasdid/g, "whatdid")
         .replace(/hasis/g, "whatis")
         .replace(/hassaid/g, "whatsaid");
    for (var i = 0; i < NAME_TOKENS.length; i++) {
      t = t.replace(NAME_TOKENS[i][0], NAME_TOKENS[i][1]);
    }
    return t.replace(/[啊呃嗯额唉]/g, "").replace(/\s+/g, "");
  }

  function langOf(t) {
    var s = String(t == null ? "" : t);
    // 汉字只是角色名、ASR 语气词或英文疑问词的音译时，仍按英文句式判
    // （"What did 小满 say?" / "胡 is scared?" 都要用英文答案）
    var stripped = s.replace(
      /小满|花花|黄米团|查理|小宽|爸爸|咕咕|沃特斯|沃特|瓦特|沃茨|瓦茨|威尔|位置|喂尺|威尺|一兹|爱兹|依兹|伊兹|低德|迪德|达兹|打兹|外|胡|啊|呃|嗯|额|唉|呣|嘶|喂/g,
      " ");
    if (!/[\u4e00-\u9fff]/.test(stripped)) {
      return /[A-Za-z]{3,}/.test(stripped) ? "en" : "zh";
    }
    return "zh";
  }

  function np(s) {
    var t = String(s == null ? "" : s).toLowerCase();
    var han = /[\u4e00-\u9fff]/.test(t);
    t = t.replace(/[，。！？、；;,.!?~…:："'“”‘’()（）\[\]【】|/\\\-]/g,
                  han ? "" : " ");
    t = han ? t.replace(/[\s\u3000]/g, "")
            : t.replace(/\s+/g, " ").trim();
    return t.replace(/^(?:please|帮我|请|给我|麻烦|能不能|可以|那个|这个|一下|我想|我要)\s*/g, "")
            .trim();
  }

  function lev(a, b) {
    if (a === b) return 0;
    var m = a.length, n = b.length, i, j;
    if (!m) return n;
    if (!n) return m;
    var prev = [], cur = [];
    for (j = 0; j <= n; j++) prev[j] = j;
    for (i = 1; i <= m; i++) {
      cur[0] = i;
      for (j = 1; j <= n; j++) {
        cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1,
                          prev[j - 1] + (a.charAt(i - 1) === b.charAt(j - 1) ? 0 : 1));
      }
      prev = cur.slice();
    }
    return prev[n];
  }

  function dice(a, b) {
    var i, k, inter = 0, tot = 0, tb = 0;
    if (a.length < 2 || b.length < 2) {
      var sa = {}, used = {};
      for (i = 0; i < a.length; i++) sa[a.charAt(i)] = 1;
      for (i = 0; i < b.length; i++) {
        var c = b.charAt(i);
        if (sa[c] && !used[c]) { inter++; used[c] = 1; }
      }
      return (2 * inter) / ((a.length + b.length) || 1);
    }
    var A = {}, B = {};
    for (i = 0; i < a.length - 1; i++) { k = a.substr(i, 2); A[k] = (A[k] || 0) + 1; }
    for (i = 0; i < b.length - 1; i++) { k = b.substr(i, 2); B[k] = (B[k] || 0) + 1; }
    for (k in A) { tot += A[k]; if (B[k]) inter += Math.min(A[k], B[k]); }
    for (k in B) tb += B[k];
    return (2 * inter) / ((tot + tb) || 1);
  }

  // 只去冠词/介词/礼貌词，疑问词与 it/this/that 必须保留：
  // "What is it?" 与 "What is this?" 指的不是同一样东西，不能被压成同一个词。
  function stripStop(s) {
    return s.replace(/\b(?:the|a|an|of|to|on|in|at|please|me|my|your|picture|scene|page|show|find)\b/g, "")
            .replace(/\s+/g, " ").trim();
  }

  function simRaw(a, b) {
    a = np(a); b = np(b);
    if (!a || !b) return 0;
    if (a === b) return 1;
    var L = Math.max(a.length, b.length) || 1;
    var s = Math.max(1 - lev(a, b) / L, dice(a, b));
    // ASR 常在指令前后多带几个字：包含关系给高分
    if (a.indexOf(b) >= 0 || b.indexOf(a) >= 0) {
      s = Math.max(s, 0.62 + 0.38 * Math.min(a.length, b.length) / L);
    }
    return s;
  }

  function sim(a, b) {
    var s = simRaw(a, b);
    // 纯英文再按「去冠词/停用词」比一次，兜住 "Which film?" vs "what film is it"
    if (!/[\u4e00-\u9fff]/.test(String(a) + String(b))) {
      var a2 = stripStop(np(a)), b2 = stripStop(np(b));
      if (a2 && b2) s = Math.max(s, simRaw(a2, b2));
    }
    return s;
  }

  var PRESET_THRESHOLD = 0.62;

  function matchPreset(text, bookId) {
    if (!PRESETS || !PRESETS.books || !bookId) return null;
    var bk = PRESETS.books[bookId];
    if (!bk || !bk.presets || !bk.presets.length) return null;
    var raw = String(text == null ? "" : text).trim();
    if (!raw || NEG_RE.test(norm(raw))) return null;
    var best = null, bestScore = 0, exact = null, textExact = null;
    var nraw = matchNorm(raw);
    var praw = np(raw);
    for (var i = 0; i < bk.presets.length; i++) {
      var p = bk.presets[i], ps = p.phrases || [], local = 0;
      /* 同一句话会在多个步骤重复（继续 / 暂停 / Pause /
         找到机器人的画面），这些条的候选说法完全相同。识别文本与某条
         原句字面一致时优先锁定该条，状态栏才会显示该步的规范说法。 */
      if (praw && praw === np(p.text)) textExact = textExact || p;
      for (var j = 0; j < ps.length; j++) {
        var nph = matchNorm(ps[j]);
        // 模糊分值只按「原话 vs 预设说法」算：折叠串共享拼音前缀会把
        // 「小满是谁」误拉到「找到小满在草地的画面」，不能拿它算相似度。
        var sc = sim(raw, ps[j]);
        // 折叠后完全一致（脚本原句 / 中英混排 / 识别误识）直接锁定，
        // 避免 "What is this?" 与 "What is it?" 这类近形问句互相抢。
        if (nraw && nraw === nph) exact = exact || p;
        if (sc > local) local = sc;
        if (local >= 1 && exact) break;
      }
      if (local > bestScore) { bestScore = local; best = p; }
    }
    // 字面与脚本原句完全一致优先级最高；其次是折叠后完全一致（中英混排/音译）
    if (textExact) { best = textExact; bestScore = 1; }
    else if (exact) { best = exact; bestScore = 1; }
    if (!best || bestScore < PRESET_THRESHOLD) return null;
    var lang = langOf(raw);
    return {
      preset: best, score: bestScore, lang: lang,
      // 问句用哪个语种问，就用哪个语种答
      answer: (lang === "en" ? best.answer_en : best.answer_zh) || best.answer || "",
      page: best.page || null
    };
  }

  var LABEL = {
    play: "开始播放", pause: "已暂停", resume: "继续播放",
    replay: "重播本页", find: "找一找", page: "翻页",
    next: "下一页", prev: "上一页", ask: "我来想想",
    find_text: "查找文字", highlight: "高亮文字",
    highlight_last: "高亮这句", stop: "结束播放",
    click: "点开信息卡"
  };

  function mount(opts) {
    var button = opts.button, status = opts.status, player = opts.player;
    if (!button || !player) return null;

    var enabled = false, suspended = false, engine = null, switching = false;
    var restartTimer = null, loopTimer = null, netErr = 0;
    var lastKey = "", lastAt = 0;
    var serverStream = null, audioCtx = null, analyser = null, raf = 0, peak = 0;
    var hasAnalyser = false, serverBusy = false;

    function setStatus(t, kind) {
      if (!status) return;
      status.textContent = t;
      status.dataset.kind = kind || "";
    }
    function say(t, mood) { if (opts.say) opts.say(t, mood || "happy"); }
    function owlState(s) { if (opts.setOwlState) opts.setOwlState(s); }
    function getBookId() {
      try { return (opts.getBookId && opts.getBookId()) || ""; }
      catch (e) { return ""; }
    }

    function stopEngine() {
      if (restartTimer) { clearTimeout(restartTimer); restartTimer = null; }
      if (loopTimer) { clearTimeout(loopTimer); loopTimer = null; }
      if (raf) { cancelAnimationFrame(raf); raf = 0; }
      var e = engine;
      engine = null;
      if (e) {
        try {
          if (e.name === "browser" && e.rec) {
            e.rec.onend = null; e.rec.onerror = null; e.rec.onresult = null;
            e.rec.stop();
          } else if (e.name === "server") {
            e.stream.getTracks().forEach(function (t) { t.stop(); });
            try { if (e.ctx && e.ctx.close) e.ctx.close(); } catch (err) {}
          }
        } catch (err) { /* 已经停了就算了 */ }
      }
      serverStream = null; audioCtx = null; analyser = null;
      hasAnalyser = false; serverBusy = false;
    }

    /* 浏览器自动播放策略：语音命令是异步回调，首次 play() 会被拦。
       在「开启语音助手」这次用户手势里静默 play→pause 预热一次即可。 */
    function unlockPlayback() {
      try {
        var wasMuted = player.muted;
        player.muted = true;
        var pr = player.play();
        if (pr && typeof pr.then === "function") {
          pr.then(function () { player.pause(); player.muted = wasMuted; })
            .catch(function () { player.muted = wasMuted; });
        } else { player.pause(); player.muted = wasMuted; }
      } catch (err) { /* 还没加载片源，忽略 */ }
    }

    function playCurrent(skipWindow) {
      try {
        if (!skipWindow) {
          // 整片兜底模式：本页播完了要回到本页起点再放，否则会串到下一页
          var win = opts.getWindow ? opts.getWindow() : null;
          if (win && win.end && (player.currentTime < (win.start || 0) - 0.1 ||
                                 player.currentTime >= win.end - 0.1)) {
            try { player.currentTime = (win.start || 0) + 0.03; } catch (err) {}
          }
        }
        var pr2 = player.play();
        if (pr2 && typeof pr2.catch === "function") {
          pr2.catch(function () {
            setStatus("⚠️ 浏览器拦住了自动播放，点一下画面再试", "warn");
          });
        }
        if (opts.playExtra) opts.playExtra();
      } catch (err) { /* 播放器状态异常时不影响监听 */ }
    }

    function feedback(it, extra) {
      switch (it.type) {
        case "pause": return "好，先暂停～";
        case "resume": return "好嘞，接着放～";
        case "play": return "好，开始放啦～";
        case "replay": return "好，这页从头再看一遍～";
        case "find": return extra && extra.ok
          ? "找到啦，在第 " + (extra.page || "?") + " 页～"
          : "书里没找到，换个词试试？";
        case "find_text": return extra && extra.ok
          ? "这个字在第 " + (extra.page || "?") + " 页，帮你标好啦～"
          : "书里没找到这个字，换个词试试？";
        case "highlight": return extra && extra.ok
          ? "「" + (it.value || "") + "」已经标亮啦～"
          : "这一页没有这个字，我帮你到全书找找？";
        case "highlight_last": return extra && extra.ok
          ? "刚才那句话已经标亮啦～"
          : "我忘了刚才找的是哪句啦，再说一次？";
        case "page": return "翻到第 " + (it.value || "?") + " 页啦～";
        case "next": return "好，翻下一页～";
        case "prev": return "好，回到上一页～";
        case "click": return extra && extra.ok
          ? "这个呀，我把信息卡打开啦～" : "这页没有这个东西，换个试试？";
        case "ask": return it._preset
          ? (it._preset.lang === "en" ? "Here's what I found～" : "我查到啦～")
          : "让我想想…";
        case "stop": return "好，故事先讲到这儿～";
        default: return "好～";
      }
    }

    function handle(text, source) {
      /* 指令表优先：识别结果先在两本绘本的指令集里做容错
         最近邻匹配，命中就执行登记好的确定动作 / 确定性答案；只有没命中才
         回退到原来的开放解析，保证既有能力不退化。 */
      var pm = matchPreset(text, getBookId());
      var it = pm
        ? { type: pm.preset.type,
            value: (pm.preset.value != null ? pm.preset.value : text),
            _preset: pm }
        : parseCommand(text);
      if (!it) return;
      var now = Date.now();
      var key = it.type + ":" + (it.value || "");
      if (key === lastKey && now - lastAt < 1500) return;
      lastKey = key; lastAt = now;

      var extra = null, note = "";
      try {
        switch (it.type) {
          case "pause":
            player.pause();
            if (opts.pauseExtra) opts.pauseExtra();
            break;
          case "play":
          case "resume":
            playCurrent(false);
            break;
          case "replay":
            var win = opts.getWindow ? opts.getWindow() : null;
            try {
              player.currentTime = (win && win.end ? (win.start || 0) : 0) + 0.03;
            } catch (err) {}
            playCurrent(true);
            break;
          case "find":
            extra = opts.findKeyword ? opts.findKeyword(it.value) : null;
            note = extra && extra.ok ? ("→ 第 " + (extra.page || "?") + " 页")
                                     : "→ 没找到";
            break;
          case "find_text":
            extra = opts.findText ? opts.findText(it.value) : null;
            note = extra && extra.ok ? ("→ 第 " + (extra.page || "?") + " 页")
                                     : "→ 没找到";
            break;
          case "highlight":
            extra = opts.highlightText ? opts.highlightText(it.value) : null;
            note = extra && extra.ok ? ("→ 第 " + (extra.page || "?") + " 页")
                                     : "→ 没找到";
            break;
          case "highlight_last":
            // 「高亮这句话」：把上一次查找/高亮过的词再框一次
            extra = opts.highlightText ? opts.highlightText(null) : null;
            note = extra && extra.ok ? ("→ 第 " + (extra.page || "?") + " 页")
                                     : "→ 没找到";
            break;
          case "stop":
            if (opts.stop) opts.stop();
            break;
          case "page":
            if (opts.gotoPage) note = opts.gotoPage(it.value, "abs") || "";
            break;
          case "next":
          case "prev":
            if (opts.gotoPage) {
              note = opts.gotoPage(it.type === "next" ? 1 : -1, "rel") || "";
            }
            break;
          case "ask":
            // 命中预设问答：把「提问语种 + 双语答案 + 出处页」交给阅读页直接
            // 渲染并朗读，不再走 /api/qa/stream 的 NLU/RAG，语种不会漂。
            if (it._preset && opts.ask) opts.ask(it.value, it._preset);
            else if (opts.ask) opts.ask(it.value);
            break;
          case "click":
            // [点击] 子步也能用语音触发：跳到该页并弹出对应物体信息卡
            if (it._preset && opts.clickHotspot) {
              extra = opts.clickHotspot(it.value, it._preset.page) || null;
              note = extra && extra.ok ? ("→ 第 " + (extra.page || "?") + " 页")
                                       : "→ 没找到";
            }
            break;
        }
      } catch (err) { /* 页面状态异常时不影响监听 */ }

      // 命中指令时显示表里的规范说法，而不是识别结果的乱码转写。
      var heard = String(text);
      if (it._preset && it._preset.preset && it._preset.preset.text) {
        heard = it._preset.preset.text;
        // 口述用了中文角色名时按同样的写法显示，不把拼音硬塞回状态栏。
        if (/小满|花花|黄米团|查理|小宽|爸爸/.test(String(text))) {
          heard = heard.replace(/Xiaoman/gi, "小满")
                       .replace(/Huahua/gi, "花花")
                       .replace(/Huangmituan/gi, "黄米团")
                       .replace(/Charlie/gi, "查理")
                       .replace(/Xiaokuan/gi, "小宽")
                       .replace(/Dad/gi, "爸爸");
        }
      }
      setStatus("🎧 听到「" + heard.slice(0, 18) + "」→ " +
                LABEL[it.type] + (note ? " " + note : "") +
                (source === "server" ? "（云端）" : ""), "hit");
      // 命中预设问答时，确定答案与出处页已由阅读页直接呈现，
      // 不再用「我查到啦」这类泛泛反馈把结果气泡覆盖掉。
      if (!(it.type === "ask" && it._preset)) {
        say(feedback(it, extra),
            (it.type === "find" || it.type === "find_text" ||
             it.type === "highlight" || it.type === "highlight_last") && !(extra && extra.ok)
            ? "think" : "happy");
      }
      if (opts.onCommand) opts.onCommand(it, text, LABEL[it.type]);
    }

    /* ---------------- 引擎 1：浏览器连续识别 ---------------- */
    function startBrowser() {
      var SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SR) return false;
      try {
        var rec = new SR();
        rec.lang = "zh-CN";
        rec.continuous = true;
        rec.interimResults = true;
        rec.maxAlternatives = 1;
        rec.onresult = function (e) {
          // continuous=true 时 e.results 会累积整段历史，只取本次新增那段，
          // 否则几分钟前说过的「暂停」会被再触发一次。
          var txt = "", final = false;
          for (var i = e.resultIndex; i < e.results.length; i++) {
            txt += e.results[i][0].transcript;
            if (e.results[i].isFinal) final = true;
          }
          if (txt) {
            // 只要识别到字就立刻显示，别一直停在「正在听…」让人以为没识别
            setStatus((final ? "🎧 听到：" : "🎧 正在听… ") +
                      txt.slice(0, 16), "listen");
            netErr = 0;                 // 识别正常工作，清掉连续错误计数
          }
          handle(txt, "browser");
        };
        rec.onerror = function (e) {
          var err = e && e.error;
          // 连续识别（continuous=true）在静音时本来就会频繁报 no-speech /
          // aborted，靠 onend 自动重启即可。把这些也算进「出错次数」会让人还没
          // 开口就被切到录音模式，反而把正常可用的浏览器识别弄坏。
          if (!err || err === "no-speech" || err === "aborted") return;
          // 真正连不上厂商识别服务：连续两次才切「录音 + 后端 ASR」，
          // 那条链路不依赖浏览器云端服务。
          if (err === "network" || err === "service-not-allowed") {
            netErr++;
            if (netErr >= 2) switchToServer("浏览器识别连不上");
            return;
          }
          // 权限 / 设备 / 语言不支持：浏览器识别这条路走不通，直接试录音
          // （getUserMedia 是独立的），只有连麦克风都拿不到才真正停下。
          switchToServer("浏览器识别不可用");
        };
        rec.onend = function () {
          if (enabled && !suspended && engine && engine.name === "browser" && !switching) {
            restartTimer = setTimeout(startBrowser, 350);
          }
        };
        rec.start();
        engine = { name: "browser", rec: rec,
                   stop: function () { try { rec.stop(); } catch (err) {} } };
        setStatus("🎧 正在听…（播放/暂停/找一找/翻页/提问）", "listen");
        return true;
      } catch (err) { return false; }
    }

    function switchToServer(reason) {
      if (!enabled) return;
      switching = true;
      stopEngine();
      switching = false;
      startServer(reason);
    }

    function fail(msg) {
      stopEngine();
      setStatus("⚠️ " + msg, "warn");
      say("没听清，检查一下麦克风吧～", "confused");
      owlState("idle");
      if (opts.onFail) opts.onFail(msg);
    }

    /* ---------------- 引擎 2：短录音 + 后端 /api/asr ---------------- */
    function startServer(reason) {
      if (!navigator.mediaDevices || !window.MediaRecorder) {
        fail("这个浏览器不支持录音，换 Edge 或 Chrome 试试");
        return;
      }
      navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
        if (!enabled || suspended) {
          stream.getTracks().forEach(function (t) { t.stop(); });
          return;
        }
        serverStream = stream;
        try {
          var AC = window.AudioContext || window.webkitAudioContext;
          audioCtx = new AC();
          // 切到录音识别往往不是发生在用户手势里，AudioContext 可能是 suspended，
          // 此时 analyser 永远读到静音（peak=0），所有录音都会被当成静音丢掉，
          // 界面就一直停在「云端识别中…」。主动恢复一次。
          if (audioCtx.state === "suspended" && audioCtx.resume) {
            try { audioCtx.resume().catch(function () {}); } catch (err) {}
          }
          var src = audioCtx.createMediaStreamSource(stream);
          analyser = audioCtx.createAnalyser();
          analyser.fftSize = 512;
          src.connect(analyser);
          var buf = new Uint8Array(analyser.fftSize);
          var tick = function () {
            analyser.getByteTimeDomainData(buf);
            var sum = 0;
            for (var i = 0; i < buf.length; i++) {
              var v = (buf[i] - 128) / 128;
              sum += v * v;
            }
            peak = Math.max(peak, Math.sqrt(sum / buf.length));
            raf = requestAnimationFrame(tick);
          };
          tick();
          hasAnalyser = true;
        } catch (err) { hasAnalyser = false; }
        engine = { name: "server", stream: stream, ctx: audioCtx,
                   stop: function () {
                     stream.getTracks().forEach(function (t) { t.stop(); });
                   } };
        setStatus("🌐 云端识别中…（播放/暂停/找一找/翻页/提问）" +
                  (reason ? " · " + reason : ""), "listen");
        loopTimer = setTimeout(recordOnce, 150);
      }).catch(function (err) {
        fail("拿不到麦克风：" + (err && err.message ? err.message : err));
      });
    }

    function recordOnce() {
      if (!enabled || suspended || !engine || engine.name !== "server" || !serverStream) return;
      var chunks = [], mr;
      try { mr = new MediaRecorder(serverStream); }
      catch (err) { fail("录音启动失败"); return; }
      peak = 0;
      mr.ondataavailable = function (e) { if (e.data && e.data.size) chunks.push(e.data); };
      mr.onstop = function () {
        var blob = new Blob(chunks, { type: mr.mimeType || "audio/webm" });
        // AudioContext 没跑起来时 VAD 读数不可信，宁可多上传也别把语音全丢掉
        var vadOk = hasAnalyser && audioCtx && audioCtx.state === "running";
        var voiced = !vadOk || peak > 0.012;
        if (voiced && blob.size > 800 && !serverBusy && enabled && !suspended &&
            engine && engine.name === "server") {
          serverBusy = true;
          setStatus("🌐 识别中…", "listen");
          // 请求必须有超时：否则一次挂起的请求会让 serverBusy 永远为 true，
          // 后面每轮录音都不再上传，表现为「一直在听但不出字」。
          var ctrl = (typeof AbortController !== "undefined")
                     ? new AbortController() : null;
          var guard = ctrl ? setTimeout(function () {
            try { ctrl.abort(); } catch (err) {}
          }, 15000) : null;
          fetch("/api/asr?session_id=voice_control",
                { method: "POST", body: blob,
                  signal: ctrl ? ctrl.signal : undefined })
            .then(function (r) {
              if (r.status === 401) {
                setStatus("⚠️ 演示口令已失效，正在重新进入…", "warn");
                setTimeout(function () { location.href = "/"; }, 900);
                return null;
              }
              return r.json();
            })
            .then(function (d) {
              if (!d) return;
              if (d.text) {
                setStatus("🎧 听到：" + d.text.slice(0, 16), "listen");
                handle(d.text, "server");
              } else {
                setStatus("🌐 没听清，继续听…", "listen");
              }
            })
            .catch(function () { /* 网络抖动就等下一轮 */ })
            .then(function () {
              if (guard) clearTimeout(guard);
              serverBusy = false;
            });
        }
        if (enabled && !suspended && engine && engine.name === "server") {
          loopTimer = setTimeout(recordOnce, 120);
        }
      };
      try { mr.start(); } catch (err) { fail("录音启动失败"); return; }
      setTimeout(function () { if (mr.state !== "inactive") mr.stop(); }, 1900);
    }

    /* ---------------- 开关 / 让麦 ---------------- */
    function enable() {
      enabled = true; suspended = false; netErr = 0;
      lastKey = ""; lastAt = 0;
      button.classList.add("on");
      button.textContent = "🎙️ 语音助手中";
      unlockPlayback();
      owlState("listen");
      say("我在听啦～说『播放』『找一找积木』『翻到第三页』都行");
      if (!startBrowser()) startServer("浏览器不支持连续识别");
    }
    function disable() {
      enabled = false; suspended = false;
      stopEngine();
      button.classList.remove("on");
      button.textContent = "🎙️ 语音助手";
      setStatus("语音助手已关闭", "");
      owlState("idle");
      say("好，我不听啦～");
    }
    button.addEventListener("click", function () { enabled ? disable() : enable(); });

    return {
      parseCommand: parseCommand,
      get enabled() { return enabled; },
      get engine() { return engine ? engine.name : "off"; },
      /* 🎤 语音提问要用麦克风，先让路；问完自动恢复监听 */
      suspend: function () {
        if (!enabled || suspended) return;
        suspended = true;
        stopEngine();
        setStatus("⏸️ 让给提问麦克风…", "");
      },
      resume: function () {
        if (!enabled || !suspended) return;
        suspended = false;
        if (!startBrowser()) startServer();
      },
      enable: enable, disable: disable
    };
  }

  return { parseCommand: parseCommand, matchPreset: matchPreset,
           langOf: langOf, presets: PRESETS, mount: mount, LABEL: LABEL };
});
