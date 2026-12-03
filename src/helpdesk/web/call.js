// "Call the agent": a JsSIP browser phone (WSS -> Asterisk -> the AI line) beside the chat.
// Config comes from /phone-config.js (git-ignored, see phone-config.example.js). Without it the button says so.
// While a call is on, the gateway's GET calls/<call id> is polled and each turn is shown in the chat and in the live flow.
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const panel = $("call-panel");
  if (!panel) return;
  const el = { status: $("call-status"), call: $("call-btn"), mute: $("call-mute"), hang: $("call-hang"), timer: $("call-timer"), audio: $("call-audio") };
  const T = {   // [en, ar]
    loading: ["Checking the phone line…", "جارٍ فحص الخط الهاتفي…"],
    nocfg: ["Phone line not configured on this server. Chat works as usual.", "الخط الهاتفي غير مُعدّ على هذا الخادم. الدردشة تعمل كالمعتاد."],
    ready: ["Ready. Allow the microphone when asked.", "جاهز. اسمح بالميكروفون عند الطلب."],
    connecting: ["Connecting to the phone line…", "جارٍ الاتصال بالخط…"],
    regfail: ["Could not reach the phone line", "تعذّر الوصول إلى الخط الهاتفي"],
    calling: ["Calling…", "جارٍ الاتصال…"], ringing: ["Ringing…", "يرن…"],
    live: ["In call: speak, then listen", "المكالمة جارية: تحدّث ثم استمع"],
    ended: ["Call ended", "انتهت المكالمة"], failed: ["Call failed", "تعذّر الاتصال"],
    mic: ["Microphone blocked: allow it in the browser and try again", "الميكروفون محظور: اسمح به في المتصفح وأعد المحاولة"],
    queue: ["Connecting you to an engineer…", "جارٍ تحويلك إلى مهندس…"],
    tapplay: ["Tap anywhere to hear the agent", "اضغط في أي مكان لسماع الوكيل"],
  };
  let cfg = null, ua = null, session = null, tick = null, t0 = 0, pollOn = false, mine = null, shown = 0, queued = false, stopPoll = null;

  function say(key, state) {
    const [en, ar] = T[key];
    el.status.replaceChildren();
    const a = document.createElement("span"); a.textContent = en;
    const b = document.createElement("span"); b.textContent = ar; b.lang = "ar"; b.dir = "rtl";
    el.status.append(a, b);
    panel.dataset.state = state || "idle";
  }
  function buttons(inCall) {
    el.call.hidden = inCall; el.mute.hidden = !inCall; el.hang.hidden = !inCall; el.timer.hidden = !inCall;
    el.hang.disabled = !inCall;
  }
  const fmt = (s) => String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");

  // ---------------------------------------------------------------- config (optional file)
  const load = (src) => new Promise((ok, no) => {
    const s = document.createElement("script"); s.src = src; s.onload = ok; s.onerror = () => no(new Error(src)); document.head.append(s);
  });
  fetch("phone-config.js", { method: "HEAD", cache: "no-store" })
    .then((r) => (r.ok ? load("phone-config.js") : Promise.reject()))
    .then(() => {
      cfg = window.PHONE_CONFIG;
      if (!cfg || !cfg.wss || !cfg.user) throw new Error("incomplete");
      el.call.disabled = false;
      say("ready");
    })
    .catch(() => { say("nocfg", "off"); el.call.disabled = true; el.call.setAttribute("aria-disabled", "true"); });

  // ---------------------------------------------------------------- transcript
  // The page makes the call id and sends it to Asterisk in X-Call-Id; only this page knows it, so it reads this one
  // call (calls/<id>) and nothing else.
  const newCallId = () => (window.crypto && crypto.randomUUID ? crypto.randomUUID()
    : "10000000-1000-4000-8000-100000000000".replace(/[018]/g, (c) => (c ^ (crypto.getRandomValues(new Uint8Array(1))[0] & (15 >> (c / 4)))).toString(16)));
  async function pollOnce() {
    const id = mine, page = window.HelpdeskPage;
    if (!id || !page) return;
    let rec;
    try {
      const r = await fetch("calls/" + encodeURIComponent(id), { cache: "no-store" });
      if (!r.ok) return;
      rec = await r.json();
    } catch (e) { return; }
    if (id !== mine) return;
    (rec.turns || []).slice(shown).forEach((turn) => page.addPhoneTurn(Object.assign({ ticket_id: null }, turn, { ticket_id: rec.ticket_id && turn.tools && turn.tools.includes("create_ticket") ? rec.ticket_id : null }), id));
    shown = (rec.turns || []).length;
    if (rec.next_step === "queue" && shown && !queued) { queued = true; say("queue", "live"); }
  }
  function startPoll(id) {
    mine = id; shown = 0; queued = false; clearTimeout(stopPoll);
    if (pollOn) return;
    pollOn = true;
    (async function loop() { while (pollOn) { await pollOnce(); await new Promise((r) => setTimeout(r, 1200)); } })();
  }

  // ---------------------------------------------------------------- the phone
  function finish(key, state) {
    clearInterval(tick); session = null; buttons(false);
    el.mute.setAttribute("aria-pressed", "false");
    el.call.disabled = false; say(key, state);
    clearTimeout(stopPoll);
    stopPoll = setTimeout(() => { pollOn = false; }, 5000);   // one last transcript refresh after the call
  }
  function startCall() {
    // Play the agent's voice. JsSIP creates the peer connection inside ua.call(), so its "peerconnection" event
    // fires before session.on() could catch it: hook the connection through eventHandlers, and also read the
    // receivers once the call is up. iOS Safari can fire "track" without a stream, so build our own stream.
    const remote = new MediaStream();
    const attach = (track) => {
      if (!track || track.kind !== "audio" || remote.getTrackById(track.id)) return;
      remote.addTrack(track);
      el.audio.srcObject = remote;
      el.audio.muted = false;
      el.audio.play().catch(() => say("tapplay", "live"));
    };
    const hook = (pc) => {
      if (!pc || pc.__hooked) return;
      pc.__hooked = true;
      pc.addEventListener("track", (ev) => attach(ev.track));
      pc.getReceivers().forEach((r) => attach(r.track));
    };
    const callId = newCallId();
    session = ua.call("sip:" + cfg.extension + "@" + cfg.domain, {
      extraHeaders: ["X-Call-Id: " + callId],
      mediaConstraints: { audio: true, video: false }, pcConfig: { iceServers: [] },
      eventHandlers: { peerconnection: (e) => hook(e.peerconnection) },
    });
    hook(session.connection);
    session.on("peerconnection", (e) => hook(e.peerconnection));
    session.on("accepted", () => { hook(session && session.connection); if (session && session.connection) session.connection.getReceivers().forEach((r) => attach(r.track)); });
    buttons(true);
    session.on("progress", () => say("ringing", "calling"));
    session.on("confirmed", () => {
      say("live", "live"); t0 = Date.now(); el.timer.textContent = "00:00";
      startPoll(callId);
      if (window.HelpdeskPage) window.HelpdeskPage.callSession(callId);
      tick = setInterval(() => { el.timer.textContent = fmt(Math.floor((Date.now() - t0) / 1000)); }, 500);
    });
    session.on("ended", () => finish("ended", "idle"));
    session.on("failed", (e) => { console.warn("call failed", e && e.cause); finish("failed", "error"); });
  }
  function connect() {
    return new Promise((resolve, reject) => {
      if (ua && ua.isRegistered()) return resolve();
      if (!ua) {
        ua = new window.JsSIP.UA({ sockets: [new window.JsSIP.WebSocketInterface(cfg.wss)], uri: "sip:" + cfg.user + "@" + cfg.domain,
          password: cfg.password, register: true, session_timers: false, user_agent: "helpdesk-demo-web-phone" });
        ua.start();
      }
      const timer = setTimeout(() => reject(new Error("timeout")), 8000);
      ua.once("registered", () => { clearTimeout(timer); resolve(); });
      ua.once("registrationFailed", () => { clearTimeout(timer); reject(new Error("registration")); });
      ua.once("disconnected", () => { clearTimeout(timer); reject(new Error("disconnected")); });
    });
  }

  el.call.addEventListener("click", async () => {
    if (session || !cfg || el.call.disabled) return;
    el.call.disabled = true;
    try { (await navigator.mediaDevices.getUserMedia({ audio: true })).getTracks().forEach((t) => t.stop()); }
    catch (e) { say("mic", "error"); el.call.disabled = false; return; }
    say("connecting", "calling");
    try {
      if (!window.JsSIP) await load("vendor/jssip.min.js");
      await connect();
    } catch (e) {
      if (ua) { try { ua.stop(); } catch (x) { /* already stopped */ } ua = null; }
      say("regfail", "error"); el.call.disabled = false; return;
    }
    say("calling", "calling");
    startCall();
    if (window.matchMedia("(max-width: 900px)").matches) { const t = document.getElementById("cf-card") || document.getElementById("flow-card"); if (t) t.scrollIntoView({ behavior: "auto", block: "start" }); }
  });
  el.hang.addEventListener("click", () => {   // always ends the call on this side, even if the BYE fails
    const s0 = session;
    if (!s0) return finish("ended", "idle");
    try { s0.terminate(); } catch (e) { console.warn("terminate failed", e); }
    setTimeout(() => {
      if (session === s0) { try { ua.stop(); } catch (e) { /* already gone */ } ua = null; finish("ended", "idle"); }
    }, 1500);
  });
  // the audio could not start on its own (autoplay rules): any tap on the page starts it
  document.addEventListener("click", () => { if (session && el.audio.srcObject && el.audio.paused) el.audio.play().catch(() => {}); }, true);
  el.mute.addEventListener("click", () => {
    if (!session) return;
    const m = el.mute.getAttribute("aria-pressed") !== "true";
    if (m) session.mute({ audio: true }); else session.unmute({ audio: true });
    el.mute.setAttribute("aria-pressed", String(m));
    el.mute.firstElementChild.textContent = m ? "Unmute" : "Mute";
    el.mute.lastElementChild.textContent = m ? "إلغاء الكتم" : "كتم";
  });
  window.addEventListener("beforeunload", () => { try { if (session) session.terminate(); if (ua) ua.stop(); } catch (e) { /* leaving */ } });

  // test hook: lets a page without Asterisk follow a call made elsewhere (gateway simulator) by its id
  window.HelpdeskCall = { follow(id) { if (id) { startPoll(id); if (window.HelpdeskPage) window.HelpdeskPage.callSession(id); } } };
})();
