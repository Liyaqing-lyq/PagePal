/* ================= 伴读小人「咕咕」· 桌宠版 =================
   用法：
   const owl = Companion.mount({
     image: "/static/assets/owl.png",           // 单图兜底
     name: "咕咕",
     manifest: "/static/assets/mascot/manifest.json", // 9态帧动画（可选）
     actions: [{ key, label, icon?, hold? }],   // hold: 长按毫秒（家长门）
     onAction(key) {},
   });

   9 态（固定动作）：
     idle      待机（呼吸+偶尔小动作+走动）
     listen    听（录音/孩子说话时）
     think     想（检索/识别中）
     speak     说（朗读播放中）
     happy     开心（答对/找到答案，跳两下）
     confused  困惑（没听懂/出错，摇头）
     sleepy    困（长时间无人互动，打瞌睡）
     pointing  指引（点点模式的引导）
     peek      躲猫猫（抽屉/弹层打开时探头）

   素材对接：把 9 态帧图放到 /static/assets/mascot/，并写 manifest.json：
     { "fps": { "idle": 6, "speak": 10 },
       "once": ["happy"],
       "states": { "idle": ["idle_1.png","idle_2.png"], ... } }
   没有素材时自动降级：单图 owl.png + 程序化动作（呼吸/歪头/蹦跳…）。

   桌宠交互：
     拖拽移动 · 松手带惯性 · 碰壁反弹 · 双击回右下角 · 摸头有小反应
     位置记忆（localStorage）· 久坐自己打瞌睡 · 时不时溜达两步
*/
const Companion = (function () {
  const STATES = ["idle", "listen", "think", "speak", "happy",
                  "confused", "sleepy", "pointing", "peek"];
  const POS_KEY = "pagepal.owl.pos.v2";

  function mount(cfg) {
    const root = document.createElement("div");
    root.className = "companion";
    root.innerHTML = `
      <div class="owl-bubble">
        <div class="b-name"></div>
        <div class="b-text"></div>
        <div class="b-chips"></div>
      </div>
      <div class="owl-bar"></div>
      <div class="owl-wrap">
        <span class="owl-fx" aria-hidden="true"></span>
        <img alt="伴读小伙伴" draggable="false">
      </div>`;
    document.body.appendChild(root);

    const bar = root.querySelector(".owl-bar");
    const bubble = root.querySelector(".owl-bubble");
    const bName = root.querySelector(".b-name");
    const bText = root.querySelector(".b-text");
    const bChips = root.querySelector(".b-chips");
    const wrap = root.querySelector(".owl-wrap");
    const img = root.querySelector("img");
    img.src = cfg.image || "/static/assets/owl.png";
    bName.textContent = cfg.name || "咕咕";

    let hideTimer = null, bubbleTimer = null, pinned = false;
    let revertTimer = null, curState = "idle";

    /* ============ 位置与物理 ============ */
    const W = () => wrap.offsetWidth || 118;
    const H = () => wrap.offsetHeight || 112;
    let x = 0, y = 0, dragging = false, raf = 0;
    let vx = 0, vy = 0, lastT = 0;

    const clampX = (v) => Math.max(6, Math.min(v, window.innerWidth - W() - 6));
    const clampY = (v) => Math.max(6, Math.min(v, window.innerHeight - H() - 6));
    function paint() { root.style.transform = `translate3d(${Math.round(x)}px,${Math.round(y)}px,0)`; flipGuards(); }
    function bounds() {
      return { minX: 6, minY: 6, maxX: window.innerWidth - W() - 6, maxY: window.innerHeight - H() - 6 };
    }
    function save() { try { localStorage.setItem(POS_KEY, JSON.stringify({ x: Math.round(x), y: Math.round(y) })); } catch (e) {} }
    function restore() {
      try {
        const p = JSON.parse(localStorage.getItem(POS_KEY) || "null");
        if (p && Number.isFinite(p.x) && Number.isFinite(p.y)) { x = p.x; y = p.y; return; }
      } catch (e) {}
      home(false);
    }
    function home(save2 = true) {
      x = window.innerWidth - W() - 24;
      y = window.innerHeight - H() - 16;
      paint(); if (save2) save();
    }
    /* 气泡/任务栏的翻转判断：贴边时自动换方向，不出屏 */
    function flipGuards() {
      const r = wrap.getBoundingClientRect();
      root.classList.toggle("flip-x", r.left < 330);   // 贴左边缘：气泡翻到右侧
      // 任务栏挂在右侧竖排，比本体宽/高：贴边时翻面或收拢，不出屏
      const barW = bar.offsetWidth || 74;
      root.classList.toggle("flip-r", r.right + barW + 10 > window.innerWidth);
      const barH = bar.offsetHeight || 360;
      const half = Math.max(0, (barH - r.height) / 2);
      const fitTop = r.top - half < 6;
      root.classList.toggle("bar-fit-top", fitTop);
      root.classList.toggle("bar-fit-bottom",
        !fitTop && r.bottom + half > window.innerHeight - 6);
    }

    /* 惯性飞行：松手后滑行，撞墙反弹，速度衰减后停住 */
    function fly(t) {
      const dt = Math.min(48, t - lastT) / 16.7; lastT = t;
      const b = bounds();
      x += vx * dt; y += vy * dt;
      if (x < b.minX) { x = b.minX; vx = -vx * 0.55; }
      if (x > b.maxX) { x = b.maxX; vx = -vx * 0.55; }
      if (y < b.minY) { y = b.minY; vy = -vy * 0.55; }
      if (y > b.maxY) { y = b.maxY; vy = -vy * 0.55; }
      vx *= 0.93; vy *= 0.93;
      paint();
      if (Math.abs(vx) > 0.12 || Math.abs(vy) > 0.12) raf = requestAnimationFrame(fly);
      else { raf = 0; save(); settle(); }
    }
    function settle() {
      // 落定后困意判断交给 idle 脑；这里只做个小小缓冲
      root.classList.add("landing");
      setTimeout(() => root.classList.remove("landing"), 420);
    }

    /* 拖拽（Pointer Events，兼容触摸） */
    let px = 0, py = 0, ox = 0, oy = 0, moved = 0;
    const trail = [];
    wrap.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 && e.pointerType === "mouse") return;
      dragging = true; moved = 0; userAct();
      if (raf) { cancelAnimationFrame(raf); raf = 0; }
      walkStop();
      px = e.clientX; py = e.clientY; ox = x; oy = y;
      trail.length = 0;
      root.classList.add("drag");
      wrap.setPointerCapture(e.pointerId);
      e.preventDefault();
    });
    wrap.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      const dx = e.clientX - px, dy = e.clientY - py;
      moved += Math.abs(dx) + Math.abs(dy);
      x = clampX(ox + dx); y = clampY(oy + dy);
      trail.push([x, y, performance.now()]);
      if (trail.length > 5) trail.shift();
      paint();
    });
    function endDrag(e) {
      if (!dragging) return;
      dragging = false;
      root.classList.remove("drag");
      try { wrap.releasePointerCapture(e.pointerId); } catch (err) {}
      if (moved < 8) { pet(); return; }              // 只点了一下 = 摸头
      // 用最近几帧估速度，甩出去
      const now = performance.now();
      const old = trail[0] || [x, y, now - 16];
      const dt = Math.max(16, now - old[2]) / 16.7;
      vx = (x - old[0]) / dt * 0.9;
      vy = (y - old[1]) / dt * 0.9;
      if (Math.abs(vx) + Math.abs(vy) > 2) {
        root.classList.add("flying");
        lastT = performance.now();
        raf = requestAnimationFrame(fly);
      } else { save(); }
    }
    wrap.addEventListener("pointerup", endDrag);
    wrap.addEventListener("pointercancel", endDrag);
    wrap.addEventListener("dblclick", () => {         // 双击送回右下角
      walkTo(window.innerWidth - W() - 24, window.innerHeight - H() - 16, true);
    });
    window.addEventListener("resize", () => { x = clampX(x); y = clampY(y); paint(); });

    /* ============ 9 态状态机 ============ */
    /* 帧动画素材（可选）：manifest.json + 帧图 */
    let art = null;   // { states: {name: [Image,...]}, fps: {}, once: [] }
    let frameTimer = 0, frameIdx = 0;

    (async function loadArt() {
      try {
        const r = await fetch(cfg.manifest || "/static/assets/mascot/manifest.json", { cache: "no-cache" });
        if (!r.ok) return;
        const man = await r.json();
        const base = (cfg.manifest || "/static/assets/mascot/manifest.json").replace(/manifest\.json.*$/, "");
        const states = {};
        for (const [name, files] of Object.entries(man.states || {})) {
          states[name] = await Promise.all(files.map(f => new Promise((res) => {
            const im = new Image();
            im.onload = () => res(im); im.onerror = () => res(null);
            im.src = base + f;
          })));
          states[name] = states[name].filter(Boolean);
          if (!states[name].length) delete states[name];
        }
        if (Object.keys(states).length) {
          art = { states, fps: man.fps || {}, once: man.once || ["happy"] };
          root.classList.add("art");
          if (curState) playFrames(curState);
        }
      } catch (e) { /* 没素材，走单图程序化动作 */ }
    })();

    function playFrames(state) {
      clearInterval(frameTimer); frameTimer = 0;
      if (!art || !art.states[state]) return;
      const frames = art.states[state];
      const fps = art.fps[state] || 8;
      frameIdx = 0;
      img.src = frames[0].src;
      if (frames.length < 2) return;
      frameTimer = setInterval(() => {
        frameIdx = (frameIdx + 1) % frames.length;
        img.src = frames[frameIdx].src;
        if (frameIdx === 0 && art.once.includes(state)) setState("idle");
      }, 1000 / fps);
    }

    function setState(s, opt) {
      s = STATES.includes(s) ? s : "idle";
      curState = s;
      root.dataset.state = s;
      root.dataset.fx = fxFor(s);
      clearTimeout(revertTimer);
      if (art) playFrames(s);
      if (opt && opt.ms) revertTimer = setTimeout(() => setState(opt.back || "idle"), opt.ms);
    }
    function fxFor(s) {
      return ({ happy: "spark", think: "why", confused: "huh",
                sleepy: "zzz", listen: "wave", speak: "note",
                pointing: "arrow", peek: "", idle: "" })[s] || "";
    }
    /* 兼容旧接口：mood("happy") 短暂表情后回 idle；mood(null) 归位 */
    function mood(m) { m ? setState(m, { ms: 3200 }) : setState("idle"); }

    /* ============ 待机小脑：溜达 / 小跳 / 打瞌睡 ============ */
    let walkRaf = 0, lastUserAct = Date.now();
    function userAct() { lastUserAct = Date.now(); if (curState === "sleepy") setState("idle"); }
    ["pointerdown", "keydown"].forEach(ev =>
      document.addEventListener(ev, userAct, { passive: true }));

    function walkStop() { if (walkRaf) { cancelAnimationFrame(walkRaf); walkRaf = 0; root.classList.remove("walking"); } }
    function walkTo(tx, ty, save2) {
      walkStop();
      tx = clampX(tx); ty = ty == null ? y : clampY(ty);
      const sx = x, sy = y, t0 = performance.now();
      const dist = Math.hypot(tx - sx, ty - sy);
      if (dist < 4) return;
      const dur = Math.min(1400, 300 + dist * 3);
      root.classList.add("walking");
      const step = (t) => {
        const k = Math.min(1, (t - t0) / dur);
        const e = k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;  // easeInOut
        x = clampX(sx + (tx - sx) * e);
        y = clampY(sy + (ty - sy) * e);
        paint();
        if (k < 1 && !dragging) walkRaf = requestAnimationFrame(step);
        else { walkStop(); if (save2) save(); }
      };
      walkRaf = requestAnimationFrame(step);
    }

    setInterval(() => {
      if (dragging || document.hidden || root.classList.contains("open") ||
          root.classList.contains("talking")) return;
      const idleMs = Date.now() - lastUserAct;
      if (idleMs > 50000) { if (curState !== "sleepy") setState("sleepy"); return; }
      if (curState !== "idle") return;
      const dice = Math.random();
      if (dice < 0.22) {                       // 溜达两步
        const span = 40 + Math.random() * 90;
        walkTo(x + (Math.random() < 0.5 ? -span : span));
      } else if (dice < 0.34) {                // 开心小跳一下
        setState("happy", { ms: 700 });
      }
    }, 7000);

    /* 摸头反应 */
    let petCount = 0;
    function pet() {
      petCount++;
      userAct();
      setState("happy", { ms: 900 });
      const lines = ["咕咕最喜欢你啦！", "嘿嘿，毛毛被摸乱啦。", "（舒服地眯起了眼睛）", "一起读书吧！"];
      say(lines[petCount % lines.length], { mood: "happy", ttl: 2600 });
    }

    /* ============ 任务栏（蜡笔手绘风图标：歪歪扭扭的描边线） ============ */
    const ICONS = {
      read: '<svg viewBox="0 0 24 24"><path d="M4.6 5.7C6.4 4.4 8.6 4.5 10.8 6.1l.1 12.1c-2.3-1.5-4.7-1.5-6.7-.4zM19.5 5.5c-2-1.2-4.2-1.1-6.5.4l-.2 12.3c2.4-1.5 4.8-1.6 6.9-.4z"/></svg>',
      ask: '<svg viewBox="0 0 24 24"><path d="M12 4.3c4.5-.2 7.8 2.6 7.9 6.2.1 3.5-3.2 6.4-7.8 6.4-.9 0-1.7-.1-2.5-.3L5 18.9l1.1-3C4.7 14.7 4.1 13 4.1 11 4.2 7.3 7.5 4.5 12 4.3z"/><path d="M9.8 9.3c.3-1.1 1.2-1.9 2.4-1.9 1.3 0 2.4.9 2.4 2.1 0 1.5-2.3 1.7-2.3 3.1" fill="none"/><circle cx="12.2" cy="15.3" r="1.1" fill="currentColor" stroke="none"/></svg>',
      tap: '<svg viewBox="0 0 24 24"><path d="M10.2 4.6l.2 7.6-2-1.5c-.9-.6-2-.4-2.5.3-.5.7-.3 1.5.2 2.1l4.6 4.9c.6.6 1.3.9 2.2.9h3.4c1.5 0 2.6-1.2 2.6-2.7v-3.9c0-1.4-1.1-2.5-2.5-2.6l-2 .1.5-2.8c.2-1-.5-1.8-1.4-2-.9-.2-1.7.4-1.9 1.3z"/></svg>',
      quiz: '<svg viewBox="0 0 24 24"><path d="M12 3.6l2.4 4.9 5.4.8-3.9 3.8.9 5.4-4.8-2.5-4.8 2.5.9-5.4L4.2 9.3l5.4-.8z"/></svg>',
      hist: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8" fill="none"/><path d="M12.1 7.6l-.1 4.5 3.3 2.1" fill="none"/></svg>',
      parent: '<svg viewBox="0 0 24 24"><path d="M7.2 10.4V8.1c.1-2.7 2.2-4.7 4.8-4.6 2.6.1 4.6 2.2 4.6 4.8v2.1" fill="none"/><rect x="5.6" y="10.5" width="12.8" height="8.9" rx="2.6" fill="none"/></svg>',
      import: '<svg viewBox="0 0 24 24"><path d="M12 4.4l.1 10.8M12.1 15.2l-3.4-3.4M12.1 15.2l3.5-3.4" fill="none"/><path d="M5.2 15.6v2.4c0 1.1.9 1.9 2 1.9h9.6c1.1 0 2-.8 2-1.9v-2.5" fill="none"/></svg>',
    };
    (cfg.actions || []).forEach(a => {
      const b = document.createElement("button");
      b.className = "owl-btn";
      b.dataset.key = a.key;
      b.title = a.title || a.label;
      b.innerHTML = `${ICONS[a.icon || a.key] || ""}<span>${a.label}</span>`;
      if (a.hold) {
        let t = null;
        const start = (e) => {
          e.preventDefault();
          b.classList.add("holding");
          b.style.setProperty("--hold", a.hold + "ms");
          t = setTimeout(() => { b.classList.remove("holding"); cfg.onAction && cfg.onAction(a.key); }, a.hold);
        };
        const cancel = () => { b.classList.remove("holding"); if (t) { clearTimeout(t); t = null; } };
        b.addEventListener("pointerdown", start);
        ["pointerup", "pointerleave", "pointercancel"].forEach(ev => b.addEventListener(ev, cancel));
      } else {
        b.addEventListener("click", () => cfg.onAction && cfg.onAction(a.key));
      }
      bar.appendChild(b);
    });

    function openBar(on) {
      root.classList.toggle("open", !!on);
      if (!on) return;
      clearTimeout(hideTimer);
    }
    function scheduleHide() {
      if (pinned) return;
      clearTimeout(hideTimer);
      hideTimer = setTimeout(() => root.classList.remove("open"), 900);
    }
    root.addEventListener("mouseenter", () => openBar(true));
    root.addEventListener("mouseleave", scheduleHide);
    bar.addEventListener("mouseenter", userAct);

    /* ============ 气泡 ============ */
    function say(text, opt) {
      opt = opt || {};
      bText.textContent = text || "";
      bChips.innerHTML = "";
      (opt.chips || []).forEach(c => {
        const chip = document.createElement("button");
        chip.className = "chip";
        chip.textContent = c.label;
        chip.onclick = () => { if (c.action) c.action(); if (!c.keep) hideBubble(); };
        bChips.appendChild(chip);
      });
      if (opt.mood) mood(opt.mood);
      root.classList.add("talking");
      openBar(true);
      userAct();
      // 量一下气泡实际尺寸：贴右边缘翻面时，任务栏按气泡宽度让位（--bubble-w）
      requestAnimationFrame(() => {
        root.style.setProperty("--bubble-h", bubble.offsetHeight + "px");
        root.style.setProperty("--bubble-w", bubble.offsetWidth + "px");
      });
      clearTimeout(bubbleTimer);
      if (!opt.sticky) bubbleTimer = setTimeout(hideBubble, opt.ttl || 7000);
      return root;
    }
    function hideBubble() {
      if (pinned) return;
      root.classList.remove("talking");
    }
    function pin(on) {
      pinned = !!on;
      openBar(on || root.classList.contains("open"));
      if (!on && !root.classList.contains("talking")) scheduleHide();
    }
    function setBtnOn(key, on) {
      const b = bar.querySelector(`[data-key="${key}"]`);
      if (b) b.classList.toggle("on", !!on);
    }

    restore(); paint();
    return { say, mood, setState, pin, openBar, hideBubble, setBtnOn,
             walkTo, home, el: root };
  }
  return { mount };
})();
