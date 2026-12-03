# Asterisk layer for the voice agent

```
softphone / browser / SIP trunk ──► Asterisk ── ext 100 ──► AudioSocket 127.0.0.1:9092 ──► voice gateway
                                       │                         (HTTP :8090 /calls/<uuid>/next)
                                       └── queue "engineers" (PJSIP/2001) ◄── "queue" answer
```

## Files
| File | What it does |
|---|---|
| `install.sh` | Idempotent: copies `etc/*.conf` into `/etc/asterisk` (placeholders filled from `.env`), makes a self-signed cert in `/etc/asterisk/keys/` for WSS, links the English prompts, restarts Asterisk, lists endpoints. Originals are kept as `*.conf.orig`. |
| `.env.example` | Placeholders: `SIP_PASS_1001`, `SIP_PASS_2001`, `SIP_PASS_WEBRTC`, `TRUNK_*`. Copy to `.env` (git-ignored). |
| `etc/pjsip.conf` | UDP 5060 + WSS transports; softphone template; `1001` (caller) and `2001` (engineer); WebRTC template + endpoint `3001`; commented SIP trunk template. |
| `etc/extensions.conf` | `100` = AI line, `200` = engineers queue, `1xxx/2xxx` = direct dial, `[from-trunk]` routes inbound numbers to 100. |
| `etc/queues.conf` | Queue `engineers`, member `PJSIP/2001`. |
| `etc/http.conf` | HTTP 8088 + TLS 8089 (WSS for browsers). |
| `etc/rtp.conf` | RTP 10000-10100, ICE on. |
| `etc/logger.conf` | Adds `/var/log/asterisk/full.log`. |
| `etc/modules.conf` | Keeps legacy `chan_sip` unloaded (it grabbed the `/ws` WebSocket and rejected browser registrations). |
| `tests/sipcall.py`, `tests/run_test.sh` | Scriptable SIP caller and the end-to-end test (see `TEST.md`). |
| `tests/sipanswer.py`, `tests/run_handoff_test.sh`, `tests/transcribe.py` | Engineer softphone (registers as 2001, auto-answers, plays a WAV, records) and the hand-off test: caller asks for a person, queue rings 2001, both talk. |

## Install
```bash
apt-get install -y asterisk          # 20.x; app_audiosocket/chan_audiosocket/res_audiosocket come in the package
cp .env.example .env                 # set real passwords
./install.sh
```
Dialplan on 100: Answer, MixMonitor to `/var/spool/asterisk/monitor/<uniqueid>.wav`, make a UUID, run AudioSocket on
a `Local` channel with `Dial(...,,g)`, then `CURL(.../calls/<uuid>/next)`: `queue` plays a hold message and enters
`Queue(engineers)`, anything else hangs up. Why the Local channel: the `AudioSocket()` app hangs the caller up when the
gateway closes the socket (Asterisk 20.6 logs "Failed to receive frame"), so the dialplan could never reach the queue;
and plain `Dial(AudioSocket/...)` did not pass the caller's audio to the gateway. `g` makes Dial return to the dialplan.

## Register a softphone (Zoiper / Linphone / MicroSIP)
Domain/server: the server's IP, port 5060, transport UDP. Username `1001` (caller) or `2001` (engineer, answers the
queue), password from `.env`, codecs G.711 (ulaw/alaw). Dial `100` for the AI line, `200` for the engineers directly.

## Browser phone (WSS)
The console page (`src/helpdesk/web`, JsSIP vendored in `src/helpdesk/web/vendor`) registers as `3001` over `wss://<host>/ws` (Caddy proxies it to Asterisk's plain WebSocket on 8088) and calls 100. For local Docker without Caddy the TLS listener is `wss://<host>:8089/ws`.
Endpoint `webrtc-tpl`: DTLS-SRTP, ICE, rtcp-mux, `ulaw,alaw` (Opus is not offered: the gateway is 8 kHz and the
open-source Opus module may not transcode). TLS on 8089 uses a self-signed cert (the browser must trust it; use a real
certificate and domain in production, set `WSS_HOST` before `install.sh`). Tested with real Chromium: see `TEST.md`.
The gateway serves the page itself on its HTTP port. Details in `../README.md`.

## Real phone number (SIP trunk)
`etc/pjsip.conf` ends with a commented trunk template (registration, auth, endpoint, aor, identify). It needs the
owner's provider account (host, user, password, and the provider routing the number to this server). Fill `TRUNK_*` in
`.env`, uncomment, run `install.sh`. Inbound calls land in `[from-trunk]` and go to extension 100.

## Ports for a real server
5060/udp (SIP, only from listed addresses), 10000-10100/udp (RTP), 443/tcp (page and WSS through Caddy). 8089 is for local Docker only. 9092 and 8090 stay on localhost. Put fail2ban or an allow-list in
front of 5060 and use strong passwords: open SIP ports are scanned within hours.

## Known limits
- apt in this container only worked after switching the mirror to https (the plain-http mirror returned 504); the change was reverted.
- Hand-off to a human is tested with a scripted softphone (`tests/run_handoff_test.sh`), not with a real person on a real phone.
- Browser phone tested only inside this container (localhost, no NAT): ICE over the internet needs the server's public IP (`external_media_address` / `external_signaling_address` in the transport, or a STUN/TURN server).
