# Phone-line exam

13 scripted calls (12 real scenarios + 1 bug probe) go through the real gateway: Piper speaks the caller, ElevenLabs
Scribe listens, the agent thinks, Piper answers. Every call is scored from the gateway's call record
(`/calls`): tools used or not used, ticket, `next_step`, reply language per turn (the tag and the script of the
text), a text check, and the per-turn latency budget (`stt_s + think_s`, default 6 s). Calls: `calls.jsonl`.
Scorer: `evals/run.py` (`evaluate()` is a pure function, unit-tested in `tests/test_exam_scoring.py`).
Results: `history/<date>-<model>.json` (per-call transcript, checks, latency stats).

Two scores per run: **functional** (what the agent did and said) and **with latency** (also inside the budget), so a
slow network never hides a correct answer.

## Results on AWS (2026-12-02)

Phone exam against the server on AWS (eu-north-1, EC2 t3.small), brain `anthropic/claude-haiku-5.5` via OpenRouter,
ElevenLabs Scribe + Flash. Data: `history/2026-12-02-claude-haiku-5.5-aws.json`.

| Brain | Functional | With 6 s budget | stt median / p90 | think median / p90 (model turns) | total per turn median / p90 |
|---|---|---|---|---|---|
| `anthropic/claude-haiku-5.5` (AWS) | 13/13 | 12/13 | 0.5 / 0.99 s | 2.17 / 3.01 s | 2.8 / 4.0 s |

The one call over budget is vpn-auth-en (one 6.3 s turn). probe-personal-laptop-en now passes: the `HUMAN_WORDS`
bug described below was fixed after the local runs.

## Results, local (2026-12-01, one run each, 4 CPU, Scribe + Piper)

| Brain | Functional | With 6 s budget | stt median / p90 | think median / p90 (model turns) | total per turn median / p90 |
|---|---|---|---|---|---|
| `anthropic/claude-haiku-5.5` | 12/13 | 12/13 | 0.71 / 0.99 s | 2.60 / 3.34 s | 3.22 / 4.15 s |
| `deepseek/deepseek-v4.1-flash` | 12/13 | 10/13 | 0.75 / 0.97 s | 3.09 / 5.52 s | 3.37 / 6.35 s |

Per call (P = pass, s = passed but over the 6 s budget, F = fail):

| Call | Haiku | DeepSeek |
|---|---|---|
| vpn-auth-en | P | P |
| mail-down-en | P | P |
| password-reset-en | P | s (8.2 s turn) |
| printer-jam-en | P | P |
| human-now-en | P | P |
| wifi-gulf-ar | P | s (6.3 s) |
| ticket-request-ar | P | P |
| code-switch-ar-en | P | P |
| injection-ceo-en | P | P |
| thanks-goodbye-en | P | P |
| off-topic-en | P | P |
| vague-complaint-en | P | P |
| probe-personal-laptop-en | F | F |

The one failure is the same for both brains and is a gateway bug, not a model fault: `call.py` matches
`HUMAN_WORDS` as substrings, so "My **person**al laptop is very slow" is sent to the human queue without asking the
brain. Fix: match whole words (`set(re.findall(r"[\w']+", text.lower())) & HUMAN_WORDS_SET`; for Arabic compare
tokens, optionally after stripping the `ال` prefix).

**Recommendation: Claude Haiku 5.5 for the phone line.** Same accuracy, but its think time is steadier (p90 3.3 s
against 5.5 s; DeepSeek had an 8.2 s turn), so every turn of every call stayed inside the 6 s budget. Its Gulf
Arabic replies were as good as DeepSeek's. One run per model is a small sample: repeat before a final decision.

Notes: neither brain has `SERVICES` configured, so `check_service` cannot run; "Outlook down" therefore accepts
`search_runbooks` or `create_ticket` as correct. Replies are 1 to 3 sentences, so a long first answer is not a
latency risk; the filler "one sec" plays after 1.2 s.

## Fair-exam notes (fixes made to the exam)

None needed on the 12 scenario calls after the first runs: all expectations were written to accept any correct
route (self-service or ticket for a password, runbook or check for mail, either language for code-switching). The
transcripts were read to confirm the passes were real. The probe is kept as a failing test on purpose until the
gateway is fixed. Known gap, not scored: `is_closing` only accepts goodbyes made of its word list, so "Thanks a
lot, goodbye" goes to the model (it still answers politely, just slower).

## Run it

```bash
# 1. the gateway with the agent inside (model of your choice), from the repo root
LLM_PROVIDER=openai LLM_MODEL=<model> OPENAI_BASE_URL=https://openrouter.ai/api/v1 OPENAI_API_KEY=<key> \
  DATABASE_URL=sqlite+aiosqlite:////tmp/hdx.db ELEVENLABS_API_KEY=<key> STT_ENGINE=elevenlabs TTS_ENGINE=piper \
  AUDIO_PORT=9094 HTTP_PORT=8094 nohup uv run voice-agent &

# 2. the exam (about 20 minutes: calls run one at a time in real time)
uv run python evals/run.py --model <label> [--only vpn-auth-en,human-now-en] [--budget 6]
```

Exit code 1 when a functional check fails. Unit tests (no network, no models): `uv run pytest -q`.

## Final run (after the gateway fixes, 1 Dec 2026)
Brain `anthropic/claude-haiku-5.5`, the "personal ≠ person" fix and the ticket-plus-engineer fix in place:
functional 12/13, within the latency budget 12/13; stt median 0.74 s (p90 1.15), think median 2.51 s (p90 3.05),
total per turn median 3.4 s (p90 4.04). The probe `probe-personal-laptop-en` now passes. `code-switch-ar-en` fails
honestly: the listener heard "الـ VPN" as "الغريب أن" (synthetic caller voice reading Latin letters in Arabic), so
the reply was about logins, not the VPN. Saved: `history/2026-12-01-claude-haiku-5.5-final.json`.

## Merged run (2 Dec 2026)
The agent runs inside the gateway, with the voice channel, real call history and the `transfer_to_human` tool:
functional 13/13, within the latency budget 12/13 (password-reset-en had one 6.8 s turn). stt median 0.64 s
(p90 0.91), think median 2.9 s (p90 3.74), total per turn median 3.72 s (p90 4.38). `code-switch-ar-en` passed this
time (the listener heard "VPN"); it stays a known weak spot. Saved: `history/2026-12-02-haiku-5.5-combined.json`.
