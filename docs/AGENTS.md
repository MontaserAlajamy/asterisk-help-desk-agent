# Agents: MCP and A2A

The support agent (`src/helpdesk/`) is reachable three more ways besides the chat page and the phone line:

| Protocol | What it is for | Entry point |
|---|---|---|
| **MCP** (Model Context Protocol) | A model client (Claude Desktop, MCP Inspector) uses the agent's *tools* directly | `helpdesk-mcp` |
| **A2A** (Agent2Agent) | Another *agent* hands an IT problem to this one and gets a reply | `GET /.well-known/agent.json`, `POST /a2a` |

Both reuse the code the agent uses: `tools.py` (validation, the no-duplicate-ticket rule) and `run_agent` (the same path as `POST /v1/chat`).

## MCP server (`src/helpdesk/mcp_server.py`, official `mcp` SDK 2.x `MCPServer`)

| Tool | Kind | Notes |
|---|---|---|
| `search_runbooks(query, k=3)` | read | any language |
| `check_service(name)` | read (live probe) | known services are listed in its description |
| `get_ticket(ticket_id)` | read | |
| `list_tickets(channel?, status?, limit=20)` | read | `channel`: `phone` or `chat` |
| `get_call(ticket_id)` | read | the call transcript(s) the phone line attached to the ticket (the gateway is another process, so this reads its ticket notes) |
| `create_ticket(title, description, priority, category)` | **WRITE** | opens a real ticket; one per category per server session (a second call returns `already_open`) |

Deliberately **not** exposed: `restart_service` (queues a live-system change) and `transfer_to_human` (phone only).

It reads the same environment as the API: `DATABASE_URL` (default `sqlite+aiosqlite:///./helpdesk.db`), `SERVICES` (`mail=tcp://host:25,vpn=http://...`).

```bash
uv run helpdesk-mcp                      # stdio
uv run helpdesk-mcp --http --port 8765   # streamable HTTP at http://127.0.0.1:8765/mcp
```

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "helpdesk": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/voice-agent", "run", "helpdesk-mcp"],
      "env": {"DATABASE_URL": "sqlite+aiosqlite:////absolute/path/to/voice-agent/helpdesk.db",
              "SERVICES": "mail=tcp://127.0.0.1:25"}
    }
  }
}
```

MCP Inspector:

```bash
npx @modelcontextprotocol/inspector uv --directory /absolute/path/to/voice-agent run helpdesk-mcp
# or against HTTP: transport "Streamable HTTP", URL http://127.0.0.1:8765/mcp
```

## A2A (`src/helpdesk/a2a.py`, protocol 0.3, JSON-RPC 2.0)

Agent card (name, description, skill `it-support` tagged `en`/`ar`, input/output `text/plain`, no streaming):

```bash
curl -s http://localhost:8000/.well-known/agent.json | jq '{name, url, skills: [.skills[].id]}'
```

Send a problem (`message/send`). The reply is a **task**; `metadata.ticket_id` is set when a ticket was opened:

```bash
curl -s http://localhost:8000/a2a -H 'content-type: application/json' -d '{
  "jsonrpc": "2.0", "id": 1, "method": "message/send",
  "params": {"message": {"role": "user", "messageId": "m1",
    "parts": [{"kind": "text", "text": "The registrar portal login fails for the whole team"}]}}}' | jq .result
```

```json
{"kind": "task", "id": "…", "contextId": "…",
 "status": {"state": "completed", "message": {"role": "agent", "parts": [{"kind": "text", "text": "…ticket 1…"}]}},
 "artifacts": [{"name": "reply", "parts": [{"kind": "text", "text": "…"}]}],
 "metadata": {"ticket_id": 1, "transfer": false, "needs_human": true, "language": "en", "run_id": "…"}}
```

| Method | Meaning |
|---|---|
| `message/send` (`SendMessage`) | run the agent; answer is the task |
| `tasks/get` (`GetTask`), params `{"id"}` | fetch a task again |
| `tasks/cancel` (`CancelTask`) | only for tasks not finished (all tasks finish inside `message/send`, so usually `-32002`) |
| `message/stream` and the rest | `-32004` unsupported (card says `streaming: false`) |

Task states: `completed`; `input-required` (the agent's reply is a question: send the next message with the same `taskId`, and it keeps the conversation); `failed` (no model configured, provider error, or the agent hit a step limit and gave its safe fallback). Errors are JSON-RPC: `-32700` parse, `-32600` invalid request, `-32601` unknown method, `-32602` bad params, `-32001` task not found.

Demo mode (`DEMO_MODE=1`) applies: `X-Demo-Session` is required, tasks and tickets belong to that visitor, and `message/send` counts against the same per-IP limits as `/v1/chat` (HTTP 429).

### Example: the verification copilot hands over an IT problem

`src/helpdesk/a2a_client.py` is a tiny client (httpx). In the sister project (eduverify-agent), when the intake agent cannot open the institution's portal it can delegate:

```python
from helpdesk.a2a_client import A2AClient, hand_over, summarize

it = A2AClient("http://helpdesk:8000")
print(it.card()["skills"][0]["id"])              # it-support
out = hand_over(it, "Case EV-2026-0101: the institution portal returns HTTP 502 for our team since 09:00")
# {'state': 'completed', 'text': 'I opened ticket 7 ...', 'ticket_id': 7, 'transfer': False, 'task_id': '…', ...}
if out["state"] == "input-required":             # the agent asked a question: answer it in the same task
    out = summarize(it.send("It is the whole team", task_id=out["task_id"], context_id=out["context_id"]))
```

The copilot records `out["ticket_id"]` on the case timeline as the hand-off; a person still owns the fix.

## Tests

`tests/test_mcp_server.py` (in-memory MCP client), `tests/test_a2a.py` (TestClient, `LLM_PROVIDER=fake`), `tests/test_a2a_client.py`. No network.
