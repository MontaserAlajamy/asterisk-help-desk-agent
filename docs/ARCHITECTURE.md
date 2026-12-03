# Architecture

Region eu-north-1 (Stockholm). One EC2 instance runs everything that touches a live call. Small managed pieces sit around it.

```mermaid
flowchart TB
    U["Caller: browser or SIP"] -->|"443, 80"| EC2
    U -->|"RTP 10000-10100/udp"| EC2
    subgraph EC2["EC2 t3.small, Ubuntu, Docker"]
        CA["Caddy"] --> GW["Voice gateway + agent"]
        CA -->|"/ws"| AST["Asterisk 20"]
        AST -->|AudioSocket| GW
        GW --> PG[("Postgres 16 + pgvector")]
    end
    AST -.->|recordings| S3[("S3, encrypted, 30 days")]
    EC2 -.->|logs| CW["CloudWatch Logs + alarms"]
    SSM["SSM Parameter Store"] -.->|keys, passwords| EC2
    LAM["Lambda: start link"] -->|start instance| EC2
    BUD["AWS Budget alert"]
```

## Pieces

| Piece | What it does |
|---|---|
| EC2 + Elastic IP | one instance with Docker Compose: Caddy, Asterisk, gateway (agent inside), Postgres |
| Caddy | gets and renews the Let's Encrypt certificate, serves the page, proxies `/ws` to Asterisk's WebSocket |
| Asterisk 20 | PJSIP, WebRTC, recording, hand-off queue |
| Gateway | AudioSocket server, speech models, agent, HTTP API and console page |
| Postgres + pgvector | tickets, runs, runbook embeddings |
| S3 | private, encrypted, TLS-only recordings bucket with a 30-day delete rule |
| SSM Parameter Store | the two API keys and the generated SIP and database passwords (SecureString) |
| CloudWatch | container logs and alarms (status check, idle auto-stop) |
| Start Lambda | a function URL with a random token; starts the instance on demand. A wrong token returns 403 |
| AWS Budgets | monthly cost alert |
| Terraform | all of the above in `infra/terraform` |

Only ports 80, 443 and 10000-10100/udp are open. There is no SSH port: deploys and shell access go through SSM. SIP on 5060 is closed unless you list addresses.

## Why the agent is not a Lambda

The agent runs in the gateway's process.
- A call is a long-lived audio stream. The gateway must hold it for minutes, so it cannot be a Lambda.
- The agent is called once per turn. A network hop to a function adds delay to a budget of a few seconds, and a cold start can add more.
- One process means one place for call state, events and logs.
- A Lambda in a VPC needs a NAT gateway (about $30 a month) to reach the model API. Outside a VPC it cannot reach the database on the instance.

The cost is that the agent and the gateway scale together. `HELPDESK_URL` lets you point the gateway at a separate agent service if you need to split them.

## Scaling path

This design handles a demo and a small team. What would change first:

1. Move Postgres to RDS and keep call state in it.
2. Keep call records and rate limits in Redis or the database instead of memory.
3. Run several gateway tasks behind a load balancer for HTTP,, and a SIP proxy in front of several Asterisk nodes.
4. Split the agent into its own service with `HELPDESK_URL`, scaled on its own.
5. Replace the hashing embedder with a learned one.

## Cost

About $6 a month used a few hours a day, about $21 a month always on. The Elastic IP is about $3.6 even when the server is stopped. The budget alert is set in `infra/terraform/variables.tf`.
