/* 语音控播：说「播放 / 暂停 / 继续」控制绘本动画。
 *
 * 设计要点
 * --------
 * 1. 常驻监听，不用一直按着；开关在播放器控制条上（用户手势里顺带解锁自动播放）。
 * 2. 双引擎：优先浏览器连续语音识别（延迟最低、不花云端额度），连续网络出错
 *    或浏览器不支持时自动降级到后端 /api/asr（硅基流动 SenseVoice，项目自有能力）。
 * 3. 降级引擎用 AnalyserNode 做简单音量门限，静音片段不上传，省请求也少误识别。
 * 4. 与「🎤 语音提问」共用麦克风：提问前 suspend()、问完 resume()，避免两个
 *    SpeechRecognition / MediaRecorder 互相抢占输入设备。
 * 5. parseCommand 是纯函数，可在 Node 里直接 require 做回归测试（UMD 包装）。
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.VoiceControl = api;
})(typeof window !== "undefined" ? window
   : (typeof globalThis !== "undefined" ? globalThis : this), function () {
  "use strict";

  /* ---------------- 中文指令解析 ----------------
     口语里会带语气词、也会被 ASR 写成同音字，这里都兜住。
     顺序很重要：「暂停播放」里含「播放」，必须先判暂停。 */
  var NEG_RE = /^(不要|不用|不需|禁止|取消|别(播放|暂停|继续|放动画|看动画))/;
  var PAUSE_RE = /(暂停|停下|停一下|停住|停一停|先停|停止|等等|稍等|别播|别放|等一下|歇一会|歇一下)/;
  var RESUME_RE = /(继续|接着|再放|恢复|放下去|接着放|继续放|再来|接上)/;
  var PLAY_RE = /((播|波|拨|博)(放|发)|开播|开始|放吧|放动画|看动画|放映|播吧|播放吧|^播$)/;

  function parseCommand(raw) {
    var s = String(raw == null ? "" : raw)
      .replace(/[\s，。！？、；;,.!?~…:："'“”‘’()（）]/g, "");
    if (!s || NEG_RE.test(s)) return null;
    if (PAUSE_RE.test(s)) return "pause";
    if (RESUME_RE.test(s)) return "resume";
    if (PLAY_RE.test(s)) return "play";
    return null;
  }

  var LABEL = { play: "开始播放", pause: "已暂停", resume: "继续播放" };

  function mount(opts) {
    var button = opts.button, status = opts.status, player = opts.player;
    if (!button || !player) return null;

    var enabled = false, suspended = false, engine = null, switching = false;
    var restartTimer = null, loopTimer = null, netErr = 0;
    var lastCmd = "", lastAt = 0;
    var serverStream = null, audioCtx = null, analyser = null, raf = 0, peak = 0;
    var hasAnalyser = false, serverBusy = false;

    function setStatus(t, kind) {
      if (!status) return;
      status.textContent = t;
      status.dataset.kind = kind || "";
    }
    function say(t, mood) { if (opts.say) opts.say(t, mood || "happy"); }
    function owlState(s) { if (opts.setOwlState) opts.setOwlState(s); }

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
       在「开启语音控播」这次用户手势里静默 play→pause 预热一次即可。 */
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

    function handle(text, source) {
      var cmd = parseCommand(text);
      if (!cmd) return;
      var now = Date.now();
      if (cmd === lastCmd && now - lastAt < 1200) return;   // 同一句别连着触发两次
      lastCmd = cmd; lastAt = now;
      var label = LABEL[cmd];
      try {
        if (cmd === "pause") {
          player.pause();
          if (opts.pauseExtra) opts.pauseExtra();
        } else {
          // 整片兜底模式：本页播完了要回到本页起点再放，否则会串到下一页
          var win = opts.getWindow ? opts.getWindow() : null;
          if (win && win.end && (player.currentTime < (win.start || 0) - 0.1 ||
                                 player.currentTime >= win.end - 0.1)) {
            try { player.currentTime = (win.start || 0) + 0.03; } catch (err) {}
          }
          var pr2 = player.play();
          if (pr2 && typeof pr2.catch === "function") {
            pr2.catch(function () {
              setStatus("⚠️ 浏览器拦住了自动播放，点一下画面再试", "warn");
            });
          }
          if (opts.playExtra) opts.playExtra();
        }
      } catch (err) { /* 播放器状态异常时不影响监听 */ }
      setStatus("🎧 听到「" + String(text).slice(0, 14) + "」→ " + label +
                (source === "server" ? "（云端）" : ""), "hit");
      say(cmd === "pause" ? "好，先暂停～" :
          (cmd === "resume" ? "好嘞，接着放～" : "好，开始放啦～"));
      if (opts.onCommand) opts.onCommand(cmd, text, label);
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
          // continuous=true 时 e.results 会累积整段历史，若从头拼会把几分钟前
          // 说过的「暂停」再触发一次。只取本次新增(resultIndex 起)的那一段。
          var txt = "";
          for (var i = e.resultIndex; i < e.results.length; i++) {
            txt += e.results[i][0].transcript;
          }
          if (txt) setStatus("🎧 正在听… " + txt.slice(0, 16), "listen");
          handle(txt, "browser");
        };
        rec.onerror = function (e) {
          var err = e && e.error;
          if (err === "network") {
            netErr++;
            if (netErr >= 2) switchToServer("浏览器识别连不上");
            return;
          }
          if (err === "not-allowed" || err === "service-not-allowed" || err === "audio-capture") {
            fail("麦克风权限没开：请在地址栏允许麦克风");
          }
          // no-speech / aborted 会走 onend 自动重启，不用管
        };
        rec.onend = function () {
          if (enabled && !suspended && engine && engine.name === "browser" && !switching) {
            restartTimer = setTimeout(startBrowser, 350);
          }
        };
        rec.start();
        engine = {
          name: "browser", rec: rec,
          stop: function () { try { rec.stop(); } catch (err) {} }
        };
        setStatus("🎧 正在听…（说：播放 / 暂停 / 继续）", "listen");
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
        engine = {
          name: "server", stream: stream, ctx: audioCtx,
          stop: function () {
            stream.getTracks().forEach(function (t) { t.stop(); });
          }
        };
        setStatus("🌐 云端识别中…（说：播放 / 暂停 / 继续）" +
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
        var voiced = !hasAnalyser || peak > 0.012;    // 静音段不上传，省云端额度
        if (voiced && blob.size > 800 && !serverBusy && enabled && !suspended &&
            engine && engine.name === "server") {
          serverBusy = true;      // 云端识别偶尔比一轮录音还慢，别把请求堆起来
          setStatus("🌐 识别中…", "listen");
          fetch("/api/asr?session_id=voice_control", { method: "POST", body: blob })
            .then(function (r) { return r.json(); })
            .then(function (d) {
              if (d && d.text) {
                setStatus("🎧 听到：" + d.text.slice(0, 16), "listen");
                handle(d.text, "server");
              }
            })
            .catch(function () { /* 网络抖动就等下一轮 */ })
            .then(function () { serverBusy = false; });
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
      lastCmd = ""; lastAt = 0;
      button.classList.add("on");
      button.textContent = "🎙️ 语音控播中";
      unlockPlayback();
      owlState("listen");
      say("我在听啦～说『播放』『暂停』『继续』就能控制动画");
      if (!startBrowser()) startServer("浏览器不支持连续识别");
    }
    function disable() {
      enabled = false; suspended = false;
      stopEngine();
      button.classList.remove("on");
      button.textContent = "🎙️ 语音控播";
      setStatus("语音控播已关闭", "");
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

  return { parseCommand: parseCommand, mount: mount, LABEL: LABEL };
});
