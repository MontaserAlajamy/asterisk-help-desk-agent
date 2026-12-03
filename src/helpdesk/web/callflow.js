// Phone line: an animated map of one call through the real system (browser -> Asterisk -> voice gateway
// [listening -> speech to text -> agent -> voice reply] -> back), drawn as inline SVG, no build step.
// Each turn is replayed with its measured timings (stt_s, think_s from the gateway's calls/<uuid> record).
// Driven by call.js (call state on #call-panel) and app.js (HelpdeskPage.addPhoneTurn -> CallFlow.turn).
(function () {
  "use strict";

  const NS = "http://www.w3.org/2000/svg";
  const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
  const reduced = () => mq.matches;
  const VAD_S = 0.56;   // end-of-speech silence the gateway waits for (28 frames x 20 ms)

  // three real calls from the phone exam on the AWS server, 2 Dec 2026 (synthetic callers)
  const SAMPLES = [
    { next_step: "hangup", turns: [
      { caller: "I forgot my password and my account is locked", agent: "Sorry to hear that, you're locked out after a forgotten password. Use the \"Forgot password\" link on the login screen, and it'll send a code to your phone.", lang: "en", stt_s: 0.5, think_s: 2.36, tools: ["search_runbooks", "final_answer"] },
      { caller: "I lost my phone so the reset code can't reach me. Please open a ticket", agent: "I've opened ticket number 1 for you. Since your phone is lost, the reset code can't reach you, so an engineer will verify your identity and reset it.", lang: "en", stt_s: 0.39, think_s: 2.77, tools: ["create_ticket", "final_answer"] }] },
    { next_step: "hangup", turns: [
      { caller: "الطابعة ما تشتغل عندي من الصبح", agent: "فهمت، الطابعة ما تشتغل عندك من الصبح. جرب أولاً تطفي الطابعة وتشغلها بعد ثلاثين ثانية، وتأكد إنها مو عالقة فيها ورق.", lang: "ar", stt_s: 0.68, think_s: 2.32, tools: ["search_runbooks", "final_answer"] },
      { caller: "ممكن تفتح لي تذكرة لو سمحت؟", agent: "تمام، فتحت لك تذكرة رقم ٢. أحد من الفريق بيتواصل معك قريب.", lang: "ar", stt_s: 0.55, think_s: 2.88, tools: ["create_ticket", "final_answer"] }] },
    { next_step: "queue", turns: [
      { caller: "Can I talk to a human, please?", agent: "Alright, I'm putting you through to one of our engineers now. Please stay on the line.", lang: "en", stt_s: 0.37, think_s: 0, tools: [] }] },
  ];

  const ICONS = {
    phone: "M5 4h3.5l1.8 4.6-2.2 1.4a11 11 0 0 0 5.9 5.9l1.4-2.2 4.6 1.8V19a1.5 1.5 0 0 1-1.6 1.5C10.6 20 4 13.4 3.5 5.6A1.5 1.5 0 0 1 5 4z",
    server: "M4 4h16v6H4zM4 14h16v6H4zM7.5 7h.5M7.5 17h.5M11 7h5M11 17h5",
    wave: "M3 12h2M7 8v8M11 5v14M15 8v8M19 11v2",
    text: "M4 6h16M4 10h16M4 14h10M4 18h7",
    chip: "M7 7h10v10H7zM10 10h4v4h-4zM9.5 3v4M14.5 3v4M9.5 17v4M14.5 17v4M3 9.5h4M3 14.5h4M17 9.5h4M17 14.5h4",
    speaker: "M4 9.5h4l5-4v13l-5-4H4zM16.5 9a4 4 0 0 1 0 6M19 6.5a7.5 7.5 0 0 1 0 11",
    person: "M12 4a3.75 3.75 0 1 0 0 7.5A3.75 3.75 0 0 0 12 4zM4.5 20.5c0-3.9 3.4-6.5 7.5-6.5s7.5 2.6 7.5 6.5",
    box: "M4 8l8-4 8 4v8l-8 4-8-4zM4 8l8 4 8-4M12 12v8",
    db: "M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3",
  };
  const SPEC = {
    caller: { title: "Caller", sub: "browser mic or phone", icon: "phone", ext: true, idle: "not on a call" },
    eng: { title: "Engineers", sub: "queue, extension 200", icon: "person", ext: true, idle: "no hand-off" },
    s3: { title: "Amazon S3", sub: "call recordings", icon: "box", ext: true, idle: "kept 30 days" },
    asterisk: { title: "Asterisk 20", sub: "WebRTC, SIP, recording", icon: "server", idle: "waiting for a call" },
    vad: { title: "Listening", sub: "voice activity", icon: "wave", idle: "idle" },
    stt: { title: "Speech to text", sub: "ElevenLabs Scribe", icon: "text", idle: "idle" },
    agent: { title: "Agent", sub: "Claude Haiku 5.5", icon: "chip", idle: "idle", tools: true },
    tts: { title: "Voice reply", sub: "ElevenLabs Flash", icon: "speaker", idle: "idle" },
    db: { title: "Postgres", sub: "tickets and IT guides", icon: "db", idle: "ready" },
  };

  // ---------------------------------------------------------------- geometry
  const top = (n, d = 0) => ({ x: n.x + n.w / 2 + d, y: n.y });
  const bottom = (n, d = 0) => ({ x: n.x + n.w / 2 + d, y: n.y + n.h });
  const left = (n, d = 0) => ({ x: n.x, y: n.y + n.h / 2 + d });
  const right = (n, d = 0) => ({ x: n.x + n.w, y: n.y + n.h / 2 + d });
  const f = (v) => Math.round(v * 10) / 10;
  function curve(p, q, a = "v", b = a, k = 0.5) {
    const dx = q.x - p.x, dy = q.y - p.y;
    const c1 = a === "v" ? { x: p.x, y: p.y + dy * k } : { x: p.x + dx * k, y: p.y };
    const c2 = b === "v" ? { x: q.x, y: q.y - dy * k } : { x: q.x - dx * k, y: q.y };
    return `M${f(p.x)},${f(p.y)} C${f(c1.x)},${f(c1.y)} ${f(c2.x)},${f(c2.y)} ${f(q.x)},${f(q.y)}`;
  }

  function wide() {
    const n = {
      eng: { x: 16, y: 36, w: 150, h: 84 }, caller: { x: 16, y: 196, w: 150, h: 118 }, s3: { x: 16, y: 404, w: 150, h: 84 },
      asterisk: { x: 210, y: 168, w: 160, h: 172 },
      vad: { x: 414, y: 92, w: 158, h: 96 }, stt: { x: 592, y: 92, w: 158, h: 96 },
      agent: { x: 790, y: 92, w: 164, h: 290 }, tts: { x: 503, y: 268, w: 158, h: 96 },
      db: { x: 790, y: 416, w: 164, h: 76 },
    };
    const e = {
      "caller>asterisk": curve(right(n.caller, -26), left(n.asterisk, -26), "h"),
      "asterisk>caller": curve(left(n.asterisk, 26), right(n.caller, 26), "h"),
      "asterisk>vad": curve(right(n.asterisk, -46), left(n.vad), "h"),
      "vad>stt": curve(right(n.vad), left(n.stt), "h"),
      "stt>agent": curve(right(n.stt), left(n.agent, -97), "h"),
      "agent>tts": curve(left(n.agent, 79), right(n.tts), "h"),
      "tts>asterisk": curve(left(n.tts), right(n.asterisk, 46), "h"),
      "asterisk>eng": curve(top(n.asterisk), right(n.eng), "v", "h"),
      "asterisk>s3": curve(bottom(n.asterisk), right(n.s3), "v", "h"),
      "agent>db": curve(bottom(n.agent), top(n.db)),
    };
    return { name: "wide", vb: [1000, 508], nodes: n, edges: e,
      regions: [
        { x: 190, y: 12, w: 796, h: 492, k: "AWS EC2", t: " · Stockholm · Docker", tx: 206, ty: 34 },
        { x: 396, y: 54, w: 574, h: 346, k: "Voice gateway", t: " · Python, agent in the same process", tx: 412, ty: 76, gw: true },
      ] };
  }

  function tall() {
    const n = {
      caller: { x: 16, y: 12, w: 168, h: 84 }, eng: { x: 196, y: 12, w: 168, h: 84 },
      asterisk: { x: 24, y: 152, w: 332, h: 92 },
      vad: { x: 38, y: 304, w: 146, h: 96 }, stt: { x: 38, y: 420, w: 146, h: 96 },
      tts: { x: 198, y: 362, w: 146, h: 96 },
      agent: { x: 38, y: 536, w: 306, h: 124 },
      db: { x: 24, y: 686, w: 332, h: 80 },
      s3: { x: 16, y: 808, w: 348, h: 76 },
    };
    const e = {
      "caller>asterisk": curve(bottom(n.caller, -34), top(n.asterisk, -124)),
      "asterisk>caller": curve(top(n.asterisk, -56), bottom(n.caller, 34)),
      "asterisk>eng": curve(top(n.asterisk, 90), bottom(n.eng)),
      "asterisk>vad": curve(bottom(n.asterisk, -56), top(n.vad)),
      "vad>stt": curve(bottom(n.vad), top(n.stt)),
      "stt>agent": curve(bottom(n.stt), top(n.agent, -80)),
      "agent>tts": curve(top(n.agent, 80), bottom(n.tts)),
      "tts>asterisk": curve(top(n.tts), bottom(n.asterisk, 81)),
      "agent>db": curve(bottom(n.agent), top(n.db)),
      "asterisk>s3": "M356,198 C368,198 370,206 370,218 L370,786 C370,798 362,808 350,808",
    };
    return { name: "tall", vb: [380, 896], nodes: n, edges: e,
      regions: [
        { x: 8, y: 116, w: 364, h: 668, k: "AWS EC2", t: " · Docker", tx: 22, ty: 138 },
        { x: 24, y: 262, w: 332, h: 412, k: "Voice gateway", t: " · Python", tx: 38, ty: 284, gw: true },
      ] };
  }

  // ---------------------------------------------------------------- state
  const C = { stage: null, svg: null, L: null, el: null, memo: {}, q: [], playing: false, gen: 0, cap: null,
    lines: null, timing: null, rec: false, callState: "idle", samples: [], tab: null };
  function s(tag, attrs, parent) {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs || {}) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  const sleep = (ms) => new Promise((r) => setTimeout(r, reduced() ? Math.min(ms, 150) : ms));
  const clip = (t, n) => { t = String(t || "").replace(/\s+/g, " ").trim(); return t.length > n ? t.slice(0, n - 1) + "…" : t; };
  const isAr = (t) => /[؀-ۿ]/.test(t || "");

  // ---------------------------------------------------------------- build
  function build() {
    const L = C.L;
    C.stage.replaceChildren();
    const svg = s("svg", { viewBox: `0 0 ${L.vb[0]} ${L.vb[1]}`, class: "cf-svg cf-" + L.name, role: "img",
      "aria-label": "How a phone call travels through the system" });
    C.stage.appendChild(svg);
    C.svg = svg;
    C.el = { nodes: {}, edges: {} };
    const defs = s("defs", {}, svg);
    const pat = s("pattern", { id: "cf-dots", width: "20", height: "20", patternUnits: "userSpaceOnUse" }, defs);
    s("circle", { cx: "1", cy: "1", r: "1", class: "fl-dot" }, pat);
    s("rect", { x: 0, y: 0, width: L.vb[0], height: L.vb[1], fill: "url(#cf-dots)", opacity: 0.7 }, svg);
    L.regions.forEach((r) => {
      s("rect", { x: r.x, y: r.y, width: r.w, height: r.h, rx: 14, class: "cf-region" + (r.gw ? " gw" : "") }, svg);
      const t = s("text", { x: r.tx, y: r.ty, class: "cf-region-t" }, svg);
      const k = s("tspan", { class: "k" }, t); k.textContent = r.k;
      const rest = s("tspan", {}, t); rest.textContent = r.t;
    });
    const gE = s("g", {}, svg);
    for (const id in L.edges) {
      const g = s("g", { class: "fe", "data-edge": id }, gE);
      const base = s("path", { d: L.edges[id], class: "fe-base" }, g);
      const flow = s("path", { d: L.edges[id], class: "fe-flow" }, g);
      C.el.edges[id] = { g, base, flow };
    }
    const gN = s("g", {}, svg);
    for (const id in L.nodes) C.el.nodes[id] = buildNode(gN, id, L.nodes[id]);
    C.el.fx = s("g", {}, svg);
    for (const id in C.memo) paint(id);
  }

  function buildNode(parent, id, b) {
    const sp = SPEC[id];
    const g = s("g", { class: "fn cf-node" + (sp.ext ? " ext" : ""), "data-node": id }, parent);
    s("rect", { x: b.x, y: b.y, width: b.w, height: b.h, rx: 8, class: "fn-box" }, g);
    if (b.w >= 150) {   // narrow cards (phone layout) keep the title clear instead
      s("rect", { x: b.x + b.w - 34, y: b.y + 10, width: 24, height: 24, rx: 6, class: "fn-tile" }, g);
      s("path", { d: ICONS[sp.icon], class: "fn-icon", transform: `translate(${b.x + b.w - 31},${b.y + 13}) scale(0.75)` }, g);
    }
    const title = s("text", { x: b.x + 14, y: b.y + 27, class: "cf-title" }, g); title.textContent = sp.title;
    if (b.w < 150) title.setAttribute("font-size", 14);
    const sub = s("text", { x: b.x + 14, y: b.y + 45, class: "cf-sub" }, g); sub.textContent = sp.sub;
    const live = s("text", { x: b.x + 14, y: b.y + b.h - 14, class: "cf-live" }, g); live.textContent = sp.idle;
    const node = { g, live, b };
    if (id === "asterisk") {
      node.rec = s("g", { class: "cf-rec" }, g);   // bottom-right, opposite the live line
      s("circle", { cx: b.x + b.w - 82, cy: b.y + b.h - 18, r: 4.5 }, node.rec);
      const rt = s("text", { x: b.x + b.w - 72, y: b.y + b.h - 14, "font-size": 11.5, class: "cf-sub" }, node.rec); rt.textContent = "recording";
    }
    if (sp.tools) {
      node.tools = s("g", { class: "cf-tools" }, g);
      node.toolLines = [0, 1, 2, 3].map((i) => s("text", { x: b.x + 14, y: b.y + 72 + i * 19 }, node.tools));
      // a large clock that counts the model's real think time
      const tall = b.h > 200;
      node.clock = s("text", { x: tall ? b.x + 14 : b.x + b.w - 14, y: tall ? b.y + b.h - 44 : b.y + b.h - 14,
        "text-anchor": tall ? "start" : "end", class: "cf-clock" }, g);
    }
    return node;
  }

  // node state is remembered so a layout switch keeps it
  function setNode(id, patch) { C.memo[id] = Object.assign(C.memo[id] || {}, patch); paint(id); }
  function paint(id) {
    const n = C.el && C.el.nodes[id], st = C.memo[id] || {};
    if (!n) return;
    n.live.textContent = clip(st.live != null ? st.live : SPEC[id].idle, n.b.w < 160 ? 22 : 40);
    n.live.setAttribute("class", "cf-live" + (st.liveTone ? " " + st.liveTone : ""));
    ["is-active", "is-busy", "is-ok", "is-warn"].forEach((c) => n.g.classList.toggle(c, st.state === c));
    if (n.rec) n.rec.classList.toggle("on", !!C.rec);
    if (n.clock) n.clock.textContent = st.clock || "";
    if (n.toolLines) n.toolLines.forEach((t, i) => {
      const it = (st.tools || [])[i];
      t.textContent = it ? (it.done ? "✓ " : "› ") + it.name : "";
      t.setAttribute("class", it ? (it.done ? "done" : "on") : "");
    });
  }
  function resetAll() {
    C.memo = {}; C.rec = false;
    Object.keys(SPEC).forEach((id) => paint(id));
    if (C.el) Object.values(C.el.edges).forEach((E) => { E.g.setAttribute("class", "fe"); });
    if (C.el) C.el.fx.replaceChildren();
    transcript("", ""); timing(null);
  }

  // ---------------------------------------------------------------- a packet travelling along an edge
  function hop(id, label, tone, ms) {
    const E = C.el && C.el.edges[id];
    if (!E) return Promise.resolve();
    E.g.setAttribute("class", "fe is-hot t-" + tone);
    if (reduced()) return sleep(120).then(() => E.g.setAttribute("class", "fe is-seen t-" + tone));
    const path = E.base, len = path.getTotalLength();
    const g = s("g", { class: "t-" + tone }, C.el.fx);
    const trail = s("path", { d: path.getAttribute("d"), class: "fp-trail", "stroke-width": 3, "stroke-dasharray": `0 ${len}` }, g);
    const head = s("circle", { r: 5.5, class: "fp-head" }, g);
    let chip = null, chipW = 0;
    if (label) {
      chip = s("g", { class: "fp-chip" }, g);
      const r = s("rect", { height: 20, rx: 10 }, chip);
      const t = s("text", { "font-size": 11, y: 14 }, chip);
      t.textContent = clip(label, 26);
      if (isAr(label)) t.setAttribute("direction", "rtl");
      chipW = (t.getComputedTextLength() || label.length * 6.5) + 18;
      r.setAttribute("width", f(chipW));
      t.setAttribute("x", isAr(label) ? f(chipW - 9) : 9);
    }
    const dur = ms * (len < 120 ? 0.75 : 1);
    return new Promise((done) => {
      const t0 = performance.now();
      function step(now) {
        const t = Math.min(1, (now - t0) / dur);
        const p = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;   // gentle in-out: leaves and lands
        const d = p * len, pt = path.getPointAtLength(d);
        head.setAttribute("cx", f(pt.x)); head.setAttribute("cy", f(pt.y));
        const tl = Math.min(60, d);
        trail.setAttribute("stroke-dasharray", `${f(tl)} ${f(len)}`);
        trail.setAttribute("stroke-dashoffset", f(-(d - tl)));
        if (chip) chip.setAttribute("transform", `translate(${f(pt.x - chipW / 2)},${f(pt.y - 32)})`);
        if (t < 1) requestAnimationFrame(step);
        else { g.remove(); E.g.setAttribute("class", "fe is-seen t-" + tone); done(); }
      }
      requestAnimationFrame(step);
    });
  }

  // ---------------------------------------------------------------- caption, transcript, timing
  function caption(k, t, tone) {
    if (!C.cap) return;
    C.cap.k.textContent = k; C.cap.t.textContent = t; C.cap.root.dataset.tone = tone || "sky";
  }
  function transcript(caller, agent) {
    if (!C.lines) return;
    if (caller != null) C.lines.caller.textContent = caller || "…";
    if (agent != null) C.lines.agent.textContent = agent || "…";
  }
  function timing(t) {
    const box = C.timing;
    if (!box) return;
    if (!t) {
      box.innerHTML = '<div class="cf-timing-h"><span>Time for one turn</span><strong>median 2.8 s on AWS</strong></div>' +
        '<div class="cf-bar" aria-hidden="true"><span class="s-vad" style="flex-basis:17%">0.56</span><span class="s-stt" style="flex-basis:15%">0.50</span><span class="s-think" style="flex-basis:68%">2.17 s</span></div>' +
        '<div class="cf-legend"><span><i class="s-vad" style="background:var(--faint)"></i>end-of-speech wait</span><span><i style="background:color-mix(in srgb,var(--accent) 65%,var(--surface))"></i>speech to text</span><span><i style="background:var(--accent)"></i>agent</span></div>';
      return;
    }
    const parts = [["s-vad", VAD_S, t.vad], ["s-stt", t.stt || 0, t.stt != null], ["s-think", t.think || 0, t.think != null]];
    const total = parts.reduce((a, p) => a + (p[2] ? p[1] : 0), 0) || 1;
    const shown = (t.stt || 0) + (t.think || 0);
    box.innerHTML = `<div class="cf-timing-h"><span>This turn</span><strong>${shown ? shown.toFixed(2) + " s" : "…"}</strong></div>`;
    const bar = document.createElement("div"); bar.className = "cf-bar"; bar.setAttribute("aria-hidden", "true");
    parts.forEach(([cls, v, on]) => {
      const sp = document.createElement("span"); sp.className = cls;
      sp.style.flexBasis = on ? (100 * v / total).toFixed(1) + "%" : "0%";
      sp.textContent = on && v ? v.toFixed(2) : "";
      bar.appendChild(sp);
    });
    box.appendChild(bar);
    const lg = document.createElement("div"); lg.className = "cf-legend";
    lg.innerHTML = '<span><i style="background:var(--faint)"></i>wait 0.56</span><span><i style="background:color-mix(in srgb,var(--accent) 65%,var(--surface))"></i>speech to text</span><span><i style="background:var(--accent)"></i>agent' + (t.think === 0 ? " (shortcut, no model)" : "") + "</span>";
    box.appendChild(lg);
  }

  // ---------------------------------------------------------------- one turn of a call, with its real timings
  async function playTurn(turn, opts) {
    const gen = C.gen, alive = () => gen === C.gen;
    const stt = Number(turn.stt_s) || 0, think = Number(turn.think_s) || 0;
    const tools = (turn.tools || []).filter((x) => x !== "final_answer");
    const transfer = (turn.tools || []).includes("transfer_to_human") || (think === 0 && /engineer|human|person|مهندس|موظف|شخص/i.test(turn.agent || ""));
    const goodbye = think === 0 && !transfer;

    setNode("caller", { state: "is-active", live: "speaking", liveTone: "on" });
    transcript(turn.caller ? "…" : "", "…");
    timing({});
    caption("Listening", "The caller speaks. Asterisk streams the audio to the voice gateway.");
    await hop("caller>asterisk", "voice", "sky", 700); if (!alive()) return;
    setNode("caller", { state: "", live: "waiting", liveTone: "" });
    setNode("asterisk", { state: "is-active", live: "AudioSocket, 8 kHz", liveTone: "on" });
    await hop("asterisk>vad", "audio frames", "sky", 650); if (!alive()) return;
    setNode("asterisk", { state: "", live: "call up", liveTone: "ok" });
    setNode("vad", { state: "is-busy", live: "waiting for silence", liveTone: "on" });
    await sleep(VAD_S * 1000); if (!alive()) return;
    setNode("vad", { state: "is-ok", live: "silence 0.56 s", liveTone: "ok" });
    timing({ vad: true });
    await hop("vad>stt", "speech", "sky", 520); if (!alive()) return;
    setNode("vad", { state: "" });
    setNode("stt", { state: "is-busy", live: "transcribing", liveTone: "on" });
    caption("Speech to text", "Scribe turns the audio into text" + (turn.lang === "ar" ? " (Arabic)." : "."));
    await sleep(stt * 1000); if (!alive()) return;
    setNode("stt", { state: "is-ok", live: stt.toFixed(2) + " s", liveTone: "ok" });
    transcript(turn.caller || "", null);
    timing({ vad: true, stt });
    await hop("stt>agent", turn.caller, "sky", 620); if (!alive()) return;
    setNode("stt", { state: "" });

    if (think === 0) {
      setNode("agent", { state: "is-ok", live: transfer ? "hand-off, no model call" : "goodbye, no model call", liveTone: "ok", tools: [], clock: "0 s" });
      caption("Shortcut", transfer ? "The caller asked for a person: the gateway answers at once and hands the call over." : "The caller said goodbye: the gateway answers at once.", transfer ? "risk" : "ok");
      timing({ vad: true, stt, think: 0 });
    } else {
      const list = tools.map((name) => ({ name, done: false }));
      setNode("agent", { state: "is-busy", live: "thinking", liveTone: "on", tools: list, clock: "0.0 s" });
      caption("Agent", tools.length ? "Claude Haiku 5.5 picks tools: " + tools.join(", ") + "." : "Claude Haiku 5.5 writes the answer.");
      const t0 = performance.now(), tick = () => {
        if (!alive() || (C.memo.agent || {}).state !== "is-busy") return;
        const el = Math.min(think, (performance.now() - t0) / 1000);
        setNode("agent", { clock: el.toFixed(1) + " s" });
        requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
      const slice = (think * 1000) / Math.max(1, list.length + 1);
      for (let i = 0; i < list.length; i++) {
        await sleep(slice); if (!alive()) return;
        list[i].done = true;
        setNode("agent", { tools: list.slice() });
        if (list[i].name === "create_ticket" || list[i].name === "get_ticket") {
          hop("agent>db", "ticket", "sky", 600).then(() => alive() && setNode("db", { state: "is-ok", live: "ticket saved", liveTone: "ok" }));
        } else if (list[i].name === "search_runbooks") {
          setNode("db", { state: "is-active", live: "vector search", liveTone: "on" });
        }
      }
      await sleep(slice); if (!alive()) return;
      setNode("agent", { state: "is-ok", live: "answer ready", liveTone: "ok", clock: think.toFixed(2) + " s" });
      if ((C.memo.db || {}).state === "is-active") setNode("db", { state: "", live: "ready", liveTone: "" });
      timing({ vad: true, stt, think });
    }
    await hop("agent>tts", turn.agent, "ok", 620); if (!alive()) return;
    setNode("agent", { state: "" });
    setNode("tts", { state: "is-busy", live: "speaking, streamed", liveTone: "on" });
    transcript(null, turn.agent || "");
    caption("Voice reply", "Flash speaks the answer sentence by sentence while it is still being written.", "ok");
    await sleep(380); if (!alive()) return;
    await hop("tts>asterisk", "voice", "ok", 560); if (!alive()) return;
    setNode("tts", { state: "is-ok", live: "first audio out", liveTone: "ok" });
    await hop("asterisk>caller", "voice", "ok", 680); if (!alive()) return;
    setNode("tts", { state: "" });
    setNode("caller", { state: "is-ok", live: "hears the answer", liveTone: "ok" });
    if (transfer || (opts && opts.queue)) {
      caption("Hand-off", "Asterisk moves the call to the engineers' queue. The agent steps out.", "risk");
      await hop("asterisk>eng", "transfer", "risk", 800); if (!alive()) return;
      setNode("eng", { state: "is-warn", live: "ringing extension 2001", liveTone: "warn" });
    } else if (goodbye) {
      caption("Goodbye", "The caller is done. The call ends.", "ok");
    } else {
      caption("Turn done", "Speech to text " + stt.toFixed(2) + " s, agent " + think.toFixed(2) + " s. Waiting for the caller.", "ok");
    }
  }

  async function pump() {
    if (C.playing) return;
    C.playing = true;
    while (C.q.length) {
      const item = C.q.shift();
      if (item.gen !== C.gen) continue;
      if (item.kind === "turn") await playTurn(item.turn, item.opts);
      else if (item.kind === "end") await endCall(item.gen);
      else if (item.kind === "start") await startCall(item.gen, item.label);
    }
    C.playing = false;
  }
  async function startCall(gen, label) {
    setNode("caller", { state: "is-active", live: "dialing 100", liveTone: "on" });
    caption("Connecting", label || "The browser calls extension 100 over a secure WebSocket.");
    await hop("caller>asterisk", "SIP INVITE", "sky", 650); if (gen !== C.gen) return;
    C.rec = true;
    setNode("asterisk", { state: "is-ok", live: "answered, recording", liveTone: "ok" });
    setNode("caller", { state: "", live: "on the call", liveTone: "ok" });
  }
  async function endCall(gen) {
    if (!C.rec) return;
    caption("Call ended", "The recording leaves the server for S3, encrypted.", "ok");
    C.rec = false;
    setNode("asterisk", { state: "", live: "call ended", liveTone: "" });
    setNode("caller", { state: "", live: "hung up", liveTone: "" });
    await hop("asterisk>s3", "call.wav", "sky", 900); if (gen !== C.gen) return;
    setNode("s3", { state: "is-ok", live: "recording stored", liveTone: "ok" });
  }


  // ---------------------------------------------------------------- live: follow a real call event by event
  // The gateway records what happens as it happens (GET calls/<uuid>/events?after=N): the caller starts and stops
  // talking, Scribe transcribes, the agent thinks and calls tools, the voice speaks. Polled 4 times a second.
  const LIVE = { uuid: null, after: -1, timer: null, clocks: {}, turn: {}, last: 0 };
  function clockRun(id, from) {   // count up inside a node until stopped
    LIVE.clocks[id] = from;
    const tick = () => {
      if (LIVE.clocks[id] !== from) return;
      setNode(id, { clock: ((performance.now() - from) / 1000).toFixed(1) + " s" });
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }
  const clockStop = (id) => { delete LIVE.clocks[id]; };
  function onEvent(e) {
    const T = LIVE.turn;
    switch (e.kind) {
      case "answered":
        C.rec = true;
        setNode("asterisk", { state: "is-ok", live: "answered, recording", liveTone: "ok" });
        setNode("caller", { state: "", live: "on the call", liveTone: "ok" });
        hop("caller>asterisk", "SIP", "sky", 450);
        caption("Connected", "Asterisk answered extension 100 and started recording.", "ok");
        break;
      case "speaking":
        setNode("tts", { state: "is-busy", live: e.filler ? "filler line" : "speaking", liveTone: "on" });
        if (!e.filler) transcript(null, e.text || "");
        caption(e.filler ? "Filler" : "Voice reply", e.filler ? "The agent needs a moment, so the line says so." : "Flash speaks, streamed sentence by sentence.", "ok");
        hop("tts>asterisk", "voice", "ok", 380).then(() => hop("asterisk>caller", "voice", "ok", 420));
        setNode("caller", { state: "is-ok", live: "hearing the agent", liveTone: "ok" });
        break;
      case "spoken":
        setNode("tts", { state: "", live: "done", liveTone: "" });
        setNode("caller", { state: "", live: "your turn", liveTone: "" });
        caption("Listening", "Your turn. Speak whenever you like.");
        break;
      case "speech_start":
        setNode("caller", { state: "is-active", live: "speaking", liveTone: "on" });
        setNode("vad", { state: "is-busy", live: "hearing you", liveTone: "on" });
        setNode("asterisk", { state: "is-active", live: "audio to gateway", liveTone: "on" });
        hop("caller>asterisk", "voice", "sky", 380).then(() => hop("asterisk>vad", "8 kHz", "sky", 380));
        caption("Listening", "You are speaking. The gateway waits for 0.56 s of silence.");
        break;
      case "paused":
        setNode("tts", { state: "is-warn", live: "paused: hearing you", liveTone: "warn" });
        caption("Paused", "You made a sound, so the agent paused. Words stop it; noise lets it carry on.", "risk");
        break;
      case "resumed":
        setNode("tts", { state: "is-busy", live: "resumed (it was noise)", liveTone: "on" });
        caption("Resumed", "Only noise, no words: the agent carries on where it paused.", "ok");
        break;
      case "barge_in":
        setNode("tts", { state: "is-warn", live: "stopped: you talked", liveTone: "warn" });
        setNode("tts", { state: "is-warn", live: "stopped: you talked", liveTone: "warn" });
        caption("Barge-in", "You talked over the agent with real words, so it stopped.", "risk");
        break;
      case "speech_end":
        setNode("caller", { state: "", live: "waiting", liveTone: "" });
        setNode("asterisk", { state: "is-ok", live: "call up", liveTone: "ok" });
        setNode("vad", { state: "is-ok", live: "end of speech (" + e.seconds + " s)", liveTone: "ok" });
        hop("vad>stt", "speech", "sky", 420);
        break;
      case "transcribing":
        setNode("stt", { state: "is-busy", live: "transcribing", liveTone: "on" });
        caption("Speech to text", "Scribe is turning your words into text.");
        break;
      case "heard":
        if (e.merged) {   // the caller paused mid-sentence and went on: one sentence, asked again
          transcript(e.text, null);
          caption("Joined", "You kept talking after a pause, so both parts go to the agent as one sentence.");
          hop("stt>agent", e.text, "sky", 480);
          break;
        }
        LIVE.turn = { stt: e.stt_s };
        setNode("vad", { state: "" });
        setNode("stt", { state: "is-ok", live: (e.stt_s || 0).toFixed(2) + " s", liveTone: "ok" });
        transcript(e.text || "(nothing clear)", null);
        timing({ vad: true, stt: e.stt_s });
        if (e.text) hop("stt>agent", e.text, "sky", 480);
        break;
      case "thinking":
        setNode("stt", { state: "" });
        setNode("agent", { state: "is-busy", live: "thinking", liveTone: "on", tools: [] });
        clockRun("agent", performance.now());
        caption("Agent", "Claude Haiku 5.5 is working on it.");
        break;
      case "tool": {
        const list = ((C.memo.agent || {}).tools || []).slice();
        if (e.name !== "final_answer") list.push({ name: e.name, done: true });
        setNode("agent", { tools: list.slice(-4) });
        if (e.name === "search_runbooks") { setNode("db", { state: "is-active", live: "vector search", liveTone: "on" }); hop("agent>db", "search", "sky", 420); }
        if (e.name === "create_ticket" || e.name === "get_ticket") hop("agent>db", "ticket", "sky", 420).then(() => setNode("db", { state: "is-ok", live: "ticket saved", liveTone: "ok" }));
        if (e.name !== "final_answer") caption("Tool", e.name + (e.ok === false ? " failed" : " done") + " in " + (e.ms || 0) + " ms.");
        break;
      }
      case "reply":
        clockStop("agent");
        T.think = e.think_s;
        setNode("agent", { state: "is-ok", live: "answer ready", liveTone: "ok", clock: (e.think_s || 0).toFixed(2) + " s" });
        if ((C.memo.db || {}).state === "is-active") setNode("db", { state: "", live: "ready", liveTone: "" });
        timing({ vad: true, stt: T.stt, think: e.think_s });
        hop("agent>tts", e.text, "ok", 480);
        break;
      case "goodbye":
        caption("Goodbye", "You said goodbye, so the line answers at once without the model.", "ok");
        break;
      case "transfer":
        setNode("eng", { state: "is-warn", live: "ringing extension 2001", liveTone: "warn" });
        hop("asterisk>eng", "transfer", "risk", 700);
        caption("Hand-off", "The call goes to the engineers' queue.", "risk");
        break;
      case "ended":
        clockStop("agent");
        C.rec = false;
        setNode("asterisk", { state: "", live: "call ended", liveTone: "" });
        setNode("caller", { state: "", live: "hung up", liveTone: "" });
        hop("asterisk>s3", "call.wav", "sky", 800).then(() => setNode("s3", { state: "is-ok", live: "recording stored", liveTone: "ok" }));
        caption("Call ended", "The recording goes to S3, encrypted.", "ok");
        break;
      default:
    }
  }
  async function poll() {
    const uuid = LIVE.uuid;
    if (!uuid) return;
    let body = null;
    try {
      const r = await fetch("calls/" + encodeURIComponent(uuid) + "/events?after=" + LIVE.after, { cache: "no-store" });
      if (r.ok) body = await r.json();
    } catch (e) { /* the next poll tries again */ }
    if (LIVE.uuid !== uuid) return;
    if (body) {
      body.events.forEach((e) => { LIVE.after = Math.max(LIVE.after, e.i); onEvent(e); });
      if (body.ended) { LIVE.uuid = null; return; }
    }
    LIVE.timer = setTimeout(poll, 250);
  }
  function followLive(uuid) {
    if (!uuid || LIVE.uuid === uuid) return;
    C.gen++; C.q = [];   // stop any replay
    resetAll();
    LIVE.uuid = uuid; LIVE.after = -1; LIVE.clocks = {}; LIVE.turn = {};
    clearTimeout(LIVE.timer);
    showTab();
    poll();
  }

  // ---------------------------------------------------------------- public
  function fresh() { C.gen++; C.q = []; resetAll(); }
  function enqueue(item) { item.gen = C.gen; C.q.push(item); pump(); }
  function showTab() { const t = document.getElementById("tab-call"); if (t && t.getAttribute("aria-selected") !== "true") t.click(); }

  function sample(i) {
    const sm = SAMPLES[i];
    if (!sm) return;
    LIVE.uuid = null; clearTimeout(LIVE.timer);
    fresh(); showTab();
    enqueue({ kind: "start", label: "Replaying a real test call from the exam, at its measured speed." });
    sm.turns.forEach((t, k) => enqueue({ kind: "turn", turn: t, opts: { queue: sm.next_step === "queue" && k === sm.turns.length - 1 } }));
    if (sm.next_step !== "queue") enqueue({ kind: "end" });
  }

  function watchCallPanel() {
    const panel = document.getElementById("call-panel");
    if (!panel) return;
    let prev = panel.dataset.state;
    new MutationObserver(() => {
      const st = panel.dataset.state;
      if (st === prev) return;
      if (st === "calling" && prev !== "live") {
        fresh(); showTab(); LIVE.uuid = null;
        setNode("caller", { state: "is-active", live: "dialing 100", liveTone: "on" });
        caption("Connecting", "The browser calls extension 100 over a secure WebSocket.");
      }
      prev = st;
    }).observe(panel, { attributes: true, attributeFilter: ["data-state"] });
  }

  function chooseLayout() {
    const w = C.stage.clientWidth || 800;
    const L = w < 560 ? tall() : wide();
    if (!C.L || C.L.name !== L.name || !C.svg) { C.L = L; build(); }
  }

  function init() {
    C.stage = document.getElementById("cf-stage");
    if (!C.stage) return;
    const cap = document.getElementById("cf-caption");
    if (cap) C.cap = { root: cap, k: cap.querySelector(".cap-k"), t: cap.querySelector(".cap-t") };
    const tr = document.getElementById("cf-transcript");
    if (tr) C.lines = { caller: tr.querySelector('[data-who="caller"] .txt'), agent: tr.querySelector('[data-who="agent"] .txt') };
    C.timing = document.getElementById("cf-timing");
    document.querySelectorAll("[data-sample]").forEach((b) => b.addEventListener("click", () => sample(Number(b.dataset.sample))));
    timing(null);
    watchCallPanel();
    const ro = new ResizeObserver(() => { if (C.stage.offsetParent !== null) chooseLayout(); });
    ro.observe(C.stage);
    chooseLayout();
  }

  window.CallFlow = {
    turn() { /* live calls are drawn from their events (begin), not replayed afterwards */ },
    begin(uuid) { followLive(uuid); },
    sample,
    redraw() { if (C.stage) { C.svg = null; chooseLayout(); } },
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
