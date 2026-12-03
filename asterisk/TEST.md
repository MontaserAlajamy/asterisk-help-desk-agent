# Test: a real SIP call into the voice gateway (2026-12-01)

Client: `tests/sipcall.py` (stdlib-only SIP softphone: REGISTER with digest auth, INVITE, PCMU RTP out/in). `pjsua`,
`baresip` and `sipp` were not installed and the apt mirror was unreliable (see README), so the client is ours.

## Repeat
```bash
# 1. gateway (with the agent) running, from the repo root. Run it WITHOUT demo mode (demo mode caps messages at
#    500 characters, which the phone rules + call history exceed). The fake LLM is fine for plumbing tests.
LLM_PROVIDER=fake DATABASE_URL=sqlite+aiosqlite:////tmp/hd-ast.db nohup uv run voice-agent &   # agent runs in-process
# 2. Asterisk
cp asterisk/.env.example asterisk/.env   # set passwords
asterisk/install.sh
# 3. call 1001 -> 100, caller speaks, waits 40 s, hangs up
asterisk/tests/run_test.sh
```

## Result
```
REGISTER -> SIP/2.0 200 OK
INVITE   -> SIP/2.0 200 OK          (caller 1001 dialled 100)
BYE      -> SIP/2.0 200 OK
heard 37.3 s of audio from the call
```
Gateway `GET /calls` (one turn transcribed, hand-off decided):
```json
{"uuid":"51a64141-3de2-487a-b6eb-0560f42c5580","language":"en","turns":[{"caller":"Hi, my laptop cannot connect to the VPN.",
 "agent":"Alright, I'm putting you through to one of our engineers now. Please stay on the line.","lang":"en","stt_s":2.24,"think_s":0.0}],
 "next_step":"queue"}
```
Recording `/var/spool/asterisk/monitor/1796138750.0.wav`: 39.98 s, mean -19.8 dB, peak 0.0 dB (not silent).
`/var/log/asterisk/queue_log`: `ENTERQUEUE ... engineers ... 1001`, then `ABANDON` after 23 s (nobody logged in as 2001, caller hung up).

## Notes
- The agent's hand-off in this run came from the fallback path: the Helpdesk in `DEMO_MODE` returns 422 to the gateway
  (it needs an `X-Demo-Session` header the gateway does not send), so the gateway says "putting you through" and
  sets `next=queue`. Run the Helpdesk without `DEMO_MODE` (or add the header) for real AI answers.
- Human answering in the queue and the browser phone were tested afterwards (below).

## Result with the real brain (2026-12-01, second run)
Helpdesk on `nvidia/nemotron-3.5-super-vl` (no demo mode), ElevenLabs voice, natural caller voice:
```json
{"caller": "Hi, my laptop can't connect to the VPN since this morning.",
 "agent": "Got it, your laptop won't connect to the VPN since this morning, right? Does your regular internet work when the VPN is off?",
 "stt_s": 2.45, "think_s": 3.39, "tools": ["search_runbooks", "final_answer"]}
```
Recording: 29.98 s, mean -22.6 dB. Not yet tested: an engineer answering in the queue (second softphone as 2001),
the WebRTC/WSS call, a real trunk.

## Engineer pick-up (2026-12-01)
`tests/run_handoff_test.sh`: `sipanswer.py` registers as 2001 and auto-answers; 1001 dials 100, says "Can I talk to a person
please?" at 7 s, then "Hi engineer, my laptop cannot connect to the VPN." at 27 s (after hand-off).
```
queue_log: 1796153961|...|engineers|NONE|ENTERQUEUE||1001|1
           1796153962|...|engineers|PJSIP/2001|CONNECT|1|...|1
           1796153992|...|engineers|PJSIP/2001|COMPLETECALLER|1|30|1
gateway /calls: turns[0].caller "Can I talk to a person please?", agent "Alright, I'm putting you through to one of our engineers now...", "next_step":"queue"
Whisper on what each side heard:
  engineer_heard.wav (29.8 s, mean -25 dB): "High engineer, my laptop cannot connect to the VPN."
  caller_heard.wav (mean -20.6 dB): "Hi, you've reached IT support..." / "I'm putting you through to one of our engineers now" / "Please hold while we try to connect you." / "Hello, this is the engineer. How can I help you?"
```
Mixed recording `/var/spool/asterisk/monitor/<id>.wav` (50 s) contains both voices. Bug found on the way: the first answerer
sent `\r\r\n` in Via (regex kept the CR), so Asterisk never saw the 180/200 and retransmitted the INVITE.

## Browser phone in Chromium (2026-12-01)
`browser_call.js` (a Playwright script, since removed with the old standalone page): Chromium 1.63 (Playwright) with a fake microphone playing a 48 kHz WAV ("Hi, my laptop cannot
connect to the VPN", 7 s of silence first), phone page served locally, WSS to Asterisk :8089 (on AWS the page uses wss://<domain>/ws through Caddy).
- Page registered (status "Ready to call"), Call clicked, status "In call with IT support", timer running, mute toggled, hang up -> "Call ended".
- Asterisk CDR: `"PJSIP/3001-00000000" ... Dial Local/u0b2a0b64-...@ai-leg` and `Queue engineers` (then `ENTERQUEUE ... 3001`, nobody answered: expected); recording 1796154205.0.wav non-silent (mean -18.5 dB, speech both ways).
- Gateway `/calls`: `{"caller":"Hi, my laptop cannot connect to the VPN.","agent":"I followed the guide and opened ticket 1; ... I'm putting you through to one of our engineers now.","stt_s":3.54,"think_s":1.09,"tools":["search_runbooks","create_ticket","final_answer"]}`, `"next_step":"queue"`.
- Transcript panel showed both turns and "Connecting you to an engineer…" (screenshot `out/phone-midcall.png`; also `phone-ready.png`, `phone-ended.png`).
- Fix needed (not DTLS/ICE): legacy `chan_sip` answered the `/ws` WebSocket and replied "Wrong password"; `etc/modules.conf` now `noload => chan_sip.so`. DTLS-SRTP, ICE and PCMU worked on localhost with the existing `webrtc-tpl` settings; Opus was dropped from `allow` (PCMU is enough, no transcoding).
- Not tested: a different machine's browser (NAT, public IP, real certificate), Opus, the Arabic transcript in the panel (RTL rendering uses `unicode-bidi:plaintext`).
