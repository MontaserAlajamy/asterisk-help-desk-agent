// The simple public page: chat with the agent and show the phone call's words in the same thread.
// call.js (the browser phone) reports each phone turn through window.HelpdeskPage.addPhoneTurn.
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const els = { messages: $("messages"), form: $("composer"), msg: $("msg"), send: $("send"), status: $("status") };
  let busy = false;

  // one demo session per browser: the agent keeps your tickets apart from other visitors'
  let session = null;
  try { session = localStorage.getItem("helpdesk-demo-session"); } catch (e) { /* private mode */ }
  if (!session || !/^[A-Za-z0-9_-]{8,64}$/.test(session)) {
    session = Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
    try { localStorage.setItem("helpdesk-demo-session", session); } catch (e) { /* keep it in memory */ }
  }
  const history = [];   // the conversation so far, sent with each message

  function el(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const k in attrs || {}) {
      if (k === "text") n.textContent = attrs[k];
      else if (attrs[k] != null) n.setAttribute(k, attrs[k]);
    }
    kids.filter(Boolean).forEach((c) => n.append(c));
    return n;
  }
  const scroll = () => { els.messages.scrollTop = els.messages.scrollHeight; };
  const badge = (text, cls) => el("span", { class: "badge" + (cls ? " " + cls : ""), text });
  function phoneBadge() {
    const b = el("span", { class: "badge phone" });
    b.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 4h3.5l1.8 4.6-2.2 1.4a11 11 0 0 0 5.9 5.9l1.4-2.2 4.6 1.8V19a1.5 1.5 0 0 1-1.6 1.5C10.6 20 4 13.4 3.5 5.6A1.5 1.5 0 0 1 5 4z"/></svg>';
    b.append("phone");
    return b;
  }
  function addUser(text, phone) {
    els.messages.append(el("li", { class: "msg user" + (phone ? " phone" : ""), dir: "auto" },
      el("div", { class: "bubble", text }), phone ? el("div", { class: "badges" }, phoneBadge()) : null));
    scroll();
  }
  function addAgent(text, opts) {
    const o = opts || {};
    const rtl = o.lang === "ar";
    const badges = el("div", { class: "badges" }, o.phone ? phoneBadge() : null,
      o.ticket ? badge("ticket #" + o.ticket, "ticket") : null, o.human ? badge("an engineer will follow up", "human") : null);
    const li = el("li", { class: "msg agent" + (o.phone ? " phone" : ""), dir: rtl ? "rtl" : "auto", lang: o.lang || null },
      el("div", { class: "bubble", dir: "auto", text }), badges.childNodes.length ? badges : null);
    els.messages.append(li);
    scroll();
    return li;
  }
  function friendly(status, detail) {
    if (status === 429) return detail || "You have sent a lot of messages. Please wait a little and try again.";
    if (status === 422) return "Please keep the message under 500 characters.";
    if (status >= 500) return "The agent is not available right now. Please try again in a minute.";
    return detail || "Something went wrong. Please try again.";
  }

  async function send(text) {
    text = (text || "").trim();
    if (!text || busy) return;
    busy = true;
    els.send.disabled = true;
    els.status.textContent = "";
    els.status.classList.remove("error");
    addUser(text);
    els.msg.value = "";
    const thinking = el("li", { class: "msg agent thinking" }, el("div", { class: "bubble", text: "Working on it" }));
    els.messages.append(thinking);
    scroll();
    try {
      const r = await fetch("v1/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Demo-Session": session },
        body: JSON.stringify({ message: text, history: history.slice(-6) }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(friendly(r.status, typeof j.detail === "string" ? j.detail : ""));
      const rep = j.reply || {};
      thinking.remove();
      addAgent(rep.answer || "", { lang: rep.language, ticket: rep.ticket_id, human: rep.needs_human });
      history.push({ user: text, agent: rep.answer || "" });
    } catch (e) {
      thinking.remove();
      els.status.textContent = e.message || "Something went wrong.";
      els.status.classList.add("error");
    } finally {
      busy = false;
      els.send.disabled = false;
    }
  }

  els.form.addEventListener("submit", (e) => { e.preventDefault(); send(els.msg.value); });
  els.msg.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(els.msg.value); }
  });
  document.querySelectorAll(".chip").forEach((c) => c.addEventListener("click", () => send(c.textContent)));

  // the phone call's words appear in this thread as the call goes
  window.HelpdeskPage = {
    addPhoneTurn(turn) {
      if (turn.caller) addUser(turn.caller, true);
      addAgent(turn.agent || "", { phone: true, lang: turn.lang, ticket: turn.ticket_id });
    },
    callSession() { /* nothing to refresh on this page */ },
    notice(text) { addAgent(text); },
  };

  $("theme-btn").addEventListener("click", () => {
    const root = document.documentElement;
    const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    root.dataset.theme = dark ? "light" : "dark";
    try { localStorage.setItem("asl-theme", root.dataset.theme); } catch (e) { /* not saved */ }
  });
})();
