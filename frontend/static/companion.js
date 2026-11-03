/* ================= 伴读小人「咕咕」组件 =================
   用法：
   const owl = Companion.mount({
     image: "/static/assets/owl.png",
     name: "咕咕",
     actions: [{ key, label, hold? }, ...],   // hold: 长按毫秒（家长门）
     onAction(key) {},                          // 点击任务栏按钮
   });
   owl.say(text, { chips: [{label, action}], mood, sticky })
   owl.mood("happy" | "think" | "listen" | "speak" | null)
   owl.pin(true/false)   // 任务栏常驻（模式进行中用）
*/
const Companion = (function () {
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
      <div class="owl-wrap"><img alt="伴读小伙伴" draggable="false"></div>`;
    document.body.appendChild(root);

    const bar = root.querySelector(".owl-bar");
    const bubble = root.querySelector(".owl-bubble");
    const bName = root.querySelector(".b-name");
    const bText = root.querySelector(".b-text");
    const bChips = root.querySelector(".b-chips");
    const img = root.querySelector("img");
    img.src = cfg.image || "/static/assets/owl.png";
    bName.textContent = cfg.name || "咕咕";

    let hideTimer = null, bubbleTimer = null, pinned = false;

    /* ---- 任务栏 ---- */
    (cfg.actions || []).forEach(a => {
      const b = document.createElement("button");
      b.className = "owl-btn";
      b.dataset.key = a.key;
      b.textContent = a.label;
      b.title = a.title || a.label;
      if (a.hold) {
        let t = null;
        const start = (e) => {
          e.preventDefault();
          b.classList.add("holding");
          b.style.setProperty("--hold", a.hold + "ms");
          t = setTimeout(() => { b.classList.remove("holding"); cfg.onAction && cfg.onAction(a.key); }, a.hold);
        };
        const cancel = () => { b.classList.remove("holding"); if (t) { clearTimeout(t); t = null; } };
        b.addEventListener("mousedown", start);
        b.addEventListener("touchstart", start, { passive: false });
        ["mouseup", "mouseleave", "touchend", "touchcancel"].forEach(ev => b.addEventListener(ev, cancel));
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
    root.querySelector(".owl-wrap").addEventListener("click", () => {
      root.classList.contains("open") ? (root.classList.remove("open")) : openBar(true);
    });

    /* ---- 气泡 ---- */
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
      clearTimeout(bubbleTimer);
      if (!opt.sticky) bubbleTimer = setTimeout(hideBubble, opt.ttl || 7000);
      return root;
    }
    function hideBubble() {
      if (pinned) return;
      root.classList.remove("talking");
    }
    function mood(m) {
      if (m) root.dataset.mood = m;
      else delete root.dataset.mood;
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

    return { say, mood, pin, openBar, hideBubble, setBtnOn, el: root };
  }
  return { mount };
})();
