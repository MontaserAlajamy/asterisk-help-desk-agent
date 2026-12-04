# AI Support Line

An AI IT-support line that answers by phone and in a chat page, in Arabic or English. The caller dials in from a browser or a SIP phone. The agent listens, searches the support runbooks, checks services, asks one question at a time, opens tickets, asks for approval before risky actions, and hands the call to a human engineer when a person has to act.

The phone gateway (`src/voice_agent`) and the agent (`src/helpdesk`) run in one Python process. All data in the repo is synthetic.

**Live demo:** [voice.alajamy.site/try.html](https://voice.alajamy.site/try.html) (browser phone and chat) · [engineer console](https://voice.alajamy.site) (live agent and call-centre diagrams). To save cost the server may be paused between demos.

## Two pages

| Page | For | What it shows |
|---|---|---|
| `/try.html` | anyone who wants to try it | a browser phone and a chat, nothing else; the call's words appear in the chat |
| `/` | engineers and reviewers | the same chat and phone, plus two live diagrams: the agent's tool loop and the call centre (Asterisk, listening, speech to text, agent, voice reply), driven by each call's events |

## Architecture

```mermaid
flowchart LR
    B["Browser phone<br/>or SIP softphone"] -->|"HTTPS, WSS /ws"| C["Caddy<br/>HTTPS"]
    C -->|WebSocket| A["Asterisk 20<br/>PJSIP, WebRTC, recording"]
    A -->|AudioSocket| G
    subgraph G["Voice gateway (one Python process)"]
        direction TB
        V["VAD + barge-in<br/>pause / resume"] --> S["Speech to text<br/>(audio LLM or Scribe)"]
        S --> AG["Agent: tool loop, guards,<br/>approvals, runbook search, tickets"]
        AG --> F["Filler lines"]
        AG --> T["Neural voice<br/>(Edge or Flash)"]
    end
    AG --> D[("Postgres + pgvector")]
    C -->|"chat page, API, live events"| G
    A -.->|recordings| S3[("S3, 30 days")]
    G -.->|logs| CW["CloudWatch"]
    SSM["SSM keys"] -.-> G
    L["Start Lambda"] -.->|starts the server| EC2["EC2"]
```

- **Listen:** voice activity detection cuts the caller's speech into turns. An audio model (Gemini Flash-Lite through OpenRouter, the same key as the agent) writes it down and tells Arabic from English; ElevenLabs Scribe is the other option. Local faster-whisper is the fallback.
- **Think:** each turn goes to the agent with the call so far and the rule "this is a phone call: short sentences, one question at a time". The model is `anthropic/claude-haiku-5.5` through OpenRouter.
- **Speak:** neural voices (Edge: an Emirati Arabic and an English voice, no account needed; or ElevenLabs Flash), sentence by sentence, so the first sentence plays while the rest is made. Piper (local) is the fallback.
- **Barge-in:** when the caller starts talking, the agent stops speaking and resumes if it was only noise.
- **Slow turns:** if thinking takes more than 1.2 s, a short filler line plays.
- **Hand-off:** if the caller asks for a person, or a ticket needs one, the dialplan moves the call to the `engineers` queue. The call transcript is added to the ticket.

### Live console page

The gateway serves one page (`src/helpdesk/web`) with:
- a chat box,
- a browser phone (JsSIP, registers over WSS and calls extension 100),
- a live diagram of the agent (steps, tool calls),
- a live call-centre diagram driven by the per-call events from `GET /calls/{uuid}/events`.

The agent is also an MCP server and an A2A agent: see [docs/AGENTS.md](docs/AGENTS.md).

## Results

Phone exam against the server on AWS, 2 December 2026. Model `anthropic/claude-haiku-5.5` via OpenRouter, ElevenLabs Scribe and Flash.

| Measure | Result |
|---|---|
| Calls passed (functional checks) | 13 / 13 |
| Calls inside the 6 s per-turn budget | 12 / 13 |
| Listening (Scribe) | median 0.50 s, p90 0.99 s |
| Thinking (model turns) | median 2.17 s, p90 3.01 s |
| Total per turn | median 2.8 s, p90 4.0 s |

Caveat: 13 synthetic calls (scripted callers, synthetic voices), one run. It shows the system works end to end. It is not a statistical benchmark. Data: `evals/history/2026-12-02-claude-haiku-5.5-aws.json`. Earlier runs and notes: [evals/README.md](evals/README.md).

## Quickstart without API keys

This runs the agent with an offline stand-in model (`LLM_PROVIDER=fake`, a fixed plan, not a real model) and local voices. It checks that the pieces start. It does not show real answers.

```bash
uv sync
scripts/get_voices.sh        # Piper voices into models/; Whisper downloads itself on first run
LLM_PROVIDER=fake STT_ENGINE=local TTS_ENGINE=piper uv run voice-agent
# HTTP :8090 = chat page and API, AudioSocket :9092 for Asterisk
uv run python -m voice_agent.simulate --line "en:My laptop cannot connect to the VPN" --out out/call.wav
```

For real answers set `LLM_PROVIDER=openai`, `LLM_MODEL`, `OPENAI_BASE_URL` and `OPENAI_API_KEY` (any OpenAI-compatible endpoint) or `LLM_PROVIDER=anthropic` with `ANTHROPIC_API_KEY`.

## Run with Docker

```bash
cp .env.example .env     # set OPENROUTER_API_KEY, ELEVENLABS_API_KEY, passwords, WSS_HOST
docker compose up -d --build
docker compose logs -f gateway
```

`docker-compose.yml` starts Postgres with pgvector, the gateway (with the agent) and Asterisk. See [DEPLOY.md](DEPLOY.md) for softphones, a SIP trunk and NAT.

## Deploy on AWS

Terraform in `infra/terraform` builds the stack in eu-north-1. `infra/deploy/remote.sh` installs it through SSM, with no SSH port. Steps, keys and DNS: [DEPLOY.md](DEPLOY.md). Design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Environment variables

Read in `src/helpdesk/config.py`, `src/helpdesk/api.py`, `src/helpdesk/vision.py`, `src/voice_agent/*.py` and `docker-compose.yml`.

| Name | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` | `anthropic` | `anthropic`, `openai` (any OpenAI-compatible API) or `fake` (offline stand-in) |
| `LLM_MODEL` | empty | model name; compose sets it from `BRAIN_MODEL` |
| `BRAIN_MODEL` | `anthropic/claude-haiku-5.5` | compose only: model name passed as `LLM_MODEL` |
| `OPENAI_BASE_URL` | none | base URL of the OpenAI-compatible API (compose: OpenRouter) |
| `OPENAI_API_KEY` | none | key for that API (compose: `OPENROUTER_API_KEY`) |
| `OPENROUTER_API_KEY` | required in compose | key used as `OPENAI_API_KEY` by compose |
| `VISION_MODEL` | built-in default | model that reads screenshots |
| `DATABASE_URL` | `sqlite+aiosqlite:///./helpdesk.db` | database; compose uses Postgres |
| `POSTGRES_PASSWORD` | required in compose | password of the compose database |
| `MIGRATE_ON_START` | `1` | run Alembic `upgrade head` when the API starts |
| `MAX_STEPS` | `6` | tool-loop step limit per turn (1-20) |
| `SERVICES` | empty | services the `check_service` tool may probe |
| `DEMO_MODE` | off | public demo: simulated services, per-visitor isolation, rate limits |
| `DEMO_MAX_MESSAGE` | `500` | longest chat message in demo mode (AWS compose sets 4000 for the phone line) |
| `HELPDESK_URL` | unset | use a separate agent service instead of the in-process agent |
| `STT_ENGINE` | `elevenlabs` if a key is set, else `local` (compose: `llm`) | `llm` (audio model through the OpenAI-compatible API, OpenRouter by default), `elevenlabs` or `local` (faster-whisper) |
| `STT_MODEL` | `google/gemini-3.5-flash-lite,google/gemini-3-flash-preview` | `llm` engine: audio models, tried in order |
| `TTS_ENGINE` | `piper` (compose: `edge`) | `edge` (free Microsoft neural voices), `piper` or `elevenlabs` |
| `EDGE_VOICE_AR`, `EDGE_VOICE_EN` | `ar-AE-HamdanNeural`, `en-US-AndrewNeural` | `edge` engine voices |
| `ELEVENLABS_API_KEY` | none | ElevenLabs key for Scribe and Flash |
| `ELEVEN_VOICE` | `rUaPbzcZIu8df8iNL9WZ` | ElevenLabs voice id |
| `ELEVEN_MODEL` | `eleven_flash_v2_5` | ElevenLabs TTS model |
| `SCRIBE_MODEL` | `scribe_v2` | ElevenLabs STT model |
| `WHISPER_MODEL` | `small` | local faster-whisper model |
| `VOICE_MODELS` | `models/` | folder with the Piper voices |
| `AUDIO_PORT` | `9092` | AudioSocket port |
| `HTTP_PORT` | `8090` | chat page, API and call events |
| `LOG_LEVEL` | `INFO` | gateway log level |
| `SIP_PASS_1001`, `SIP_PASS_2001`, `SIP_PASS_WEBRTC` | required in compose | SIP passwords: caller, engineer, browser phone |
| `WSS_HOST` | `localhost` | host name for the WebSocket certificate |
| `TRUNK_HOST`, `TRUNK_USER`, `TRUNK_PASS` | empty | optional SIP trunk for a real number |

## Security and limitations

- **Demo SIP password in the page.** The browser phone needs SIP credentials in `phone-config.js`. Anyone who opens the page can read them. Fine for a demo. For a public service, issue short-lived per-visitor credentials.
- **Per-call ids.** Each call has a random UUID. `/calls/{uuid}/events` and `/next` work only if you know it. The ids act as capabilities. `GET /calls` lists calls, so do not expose it to untrusted users.
- **Rate limits.** In demo mode: 12 chats per IP per hour and 300 per day overall, 4000 characters per message on AWS. The limits live in memory and reset on restart.
- **Approvals.** Risky tool actions wait for a person to approve. The agent also has a step limit, a repeat detector, a no-duplicate-ticket rule and treats tool output as untrusted data.
- **Recordings.** Calls are recorded by Asterisk. On AWS they go to a private, encrypted S3 bucket and are deleted after 30 days. Tell callers a call may be recorded.
- **Synthetic data.** Runbooks, tickets and exam calls are made up.
- **Embedder.** Runbook search uses a hashing embedder (a baseline, recall@3 0.857 on the retrieval set), not a learned model.
- **Single process.** Call records, rate limits and demo sessions are in memory. One server, one gateway process. Restarting drops live calls.
- **Only TLS at the edge.** Caddy terminates HTTPS. SIP on 5060 is plain UDP and is closed to the world on AWS.

## Testing

```bash
uv run pytest -q                                   # unit and API tests, no network, no models
uv run ruff check .
uv run python -m helpdesk.evals retrieval --min-recall3 0.8   # retrieval gate (also in CI)
uv run python evals/run.py --model <label>         # phone exam: needs a running gateway
```

The phone exam sends 13 scripted calls through the gateway and scores each from its call record (tools used, ticket, reply language, latency budget). The chat exam is `evals/tasks.jsonl` (agent tasks) run through `helpdesk.evals`. See [evals/README.md](evals/README.md). CI runs ruff, pytest and the retrieval gate.

## Project layout

```
src/voice_agent/   AudioSocket server, call loop, speech (STT/TTS), simulator
src/helpdesk/      agent, tools, API, MCP, A2A, database, runbook search, web/ (console page)
alembic/           database migrations
data/              synthetic runbooks
asterisk/          Asterisk config, install script, SIP tests (see asterisk/README.md)
infra/terraform/   AWS stack; infra/deploy/ Caddy, compose for AWS, deploy scripts
evals/             phone exam, agent tasks, retrieval set, history/
docs/              ARCHITECTURE.md, AGENTS.md
scripts/           get_voices.sh, webrtc_probe.mjs
tests/             unit and API tests
```

## Costs

| Item | Cost |
|---|---|
| One 3-turn call | about $0.03: TTS $0.022, STT $0.002, model $0.002 (rest is rounding) |
| Server on demand (a few hours a day) | about $6 a month |
| Server always on | about $21 a month |

The Elastic IP costs about $3.6 a month even when the server is stopped. Prices are estimates; check the providers.

## Third-party parts

| Part | Licence | How it is used |
|---|---|---|
| JsSIP 3.11.1 | MIT | vendored in `src/helpdesk/web/vendor/` with its licence |
| Asterisk 20 | GPL | runs as its own container; not linked into this code |
| Piper voices (`en_US-lessac-medium`, `ar_JO-kareem-medium`) | check each voice card | downloaded by `scripts/get_voices.sh`, not stored in the repo |
| faster-whisper, Whisper models | MIT | local STT fallback |
| ElevenLabs | service terms | Scribe STT and Flash TTS over the API |
| OpenRouter | service terms | model gateway (agent model and the audio model that transcribes) |
| edge-tts (Microsoft Edge read-aloud voices) | LGPL library; voices under Microsoft's terms | default phone voices; for a production line use a paid TTS service |

This project is MIT licensed ([LICENSE](LICENSE)).
