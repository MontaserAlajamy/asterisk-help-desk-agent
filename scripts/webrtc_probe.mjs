// Real browser call to the AI line, with numbers: did audio arrive, was it loud, which network path was used.
//   node scripts/webrtc_probe.mjs https://voice.example.com [seconds]
// Uses a fake microphone (a tone), clicks "Call the agent", then reads the browser's WebRTC stats.
import { chromium } from "playwright";
const url = process.argv[2], secs = Number(process.argv[3] || 14);
const b = await chromium.launch({ args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"] });
const p = await b.newPage();
p.on("console", (m) => { if (/error|warn|fail/i.test(m.type() + m.text())) console.log("console:", m.text().slice(0, 200)); });
await p.addInitScript(() => {
  const Orig = window.RTCPeerConnection; window.__pcs = [];
  window.RTCPeerConnection = function (...a) { const pc = new Orig(...a); window.__pcs.push(pc); return pc; };
  window.RTCPeerConnection.prototype = Orig.prototype;
});
await p.goto(url, { waitUntil: "networkidle" });
await p.waitForTimeout(1500);
console.log("status before:", (await p.locator("#call-status").innerText()).replace(/\n/g, " | "));
await p.click("#call-btn");
await p.waitForTimeout(secs * 1000);
const out = await p.evaluate(async () => {
  const pc = window.__pcs[window.__pcs.length - 1];
  if (!pc) return { error: "no peer connection" };
  const r = { ice: pc.iceConnectionState, conn: pc.connectionState, remoteSdpCandidates: (pc.remoteDescription?.sdp.match(/a=candidate.*/g) || []), localTypes: [] };
  const stats = await pc.getStats();
  stats.forEach((s) => {
    if (s.type === "inbound-rtp" && s.kind === "audio") r.inbound = { packetsReceived: s.packetsReceived, bytes: s.bytesReceived, lost: s.packetsLost, energy: s.totalAudioEnergy, level: s.audioLevel, codec: s.codecId };
    if (s.type === "outbound-rtp" && s.kind === "audio") r.outbound = { packetsSent: s.packetsSent };
    if (s.type === "candidate-pair" && s.nominated && s.state === "succeeded") r.pair = { local: s.localCandidateId, remote: s.remoteCandidateId, rx: s.bytesReceived, tx: s.bytesSent };
    if (s.type === "local-candidate") r.localTypes.push(s.candidateType + " " + s.address + ":" + s.port + " " + s.protocol);
  });
  const a = document.getElementById("call-audio");
  r.audioEl = { hasSrc: !!a.srcObject, paused: a.paused, muted: a.muted, tracks: a.srcObject ? a.srcObject.getAudioTracks().map((t) => t.readyState + "/" + (t.muted ? "muted" : "unmuted")) : [] };
  r.status = document.getElementById("call-status").innerText.replace(/\n/g, " | ");
  r.liveDiagram = document.getElementById("cf-caption").innerText.replace(/\n/g, " ");
  r.transcript = document.getElementById("cf-transcript").innerText.replace(/\n/g, " | ").slice(0, 300);
  return r;
});
console.log(JSON.stringify(out, null, 1));
await p.click("#call-hang").catch(() => {});
await p.waitForTimeout(2500);
console.log("status after hang-up:", (await p.locator("#call-status").innerText()).replace(/\n/g, " | "));
await b.close();
