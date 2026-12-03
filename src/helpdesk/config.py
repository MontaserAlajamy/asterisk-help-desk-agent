"""Settings read from the environment (no extra dependency, validated by Pydantic)."""

from __future__ import annotations

import os

from pydantic import BaseModel, Field


def parse_services(raw: str) -> dict[str, str]:
    """'api=http://x/healthz,db=tcp://h:5432' -> {'api': 'http://x/healthz', 'db': 'tcp://h:5432'}"""
    out: dict[str, str] = {}
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        name, _, url = part.partition("=")
        if not url:
            raise ValueError(f"SERVICES entry needs name=url, got {part!r}")
        out[name.strip()] = url.strip()
    return out


class Settings(BaseModel):
    database_url: str = "sqlite+aiosqlite:///./helpdesk.db"
    llm_provider: str = "anthropic"
    llm_model: str = ""
    openai_base_url: str | None = None
    max_steps: int = Field(default=6, ge=1, le=20)
    services: dict[str, str] = Field(default_factory=dict)
    embed_dim: int = 256
    check_timeout_s: float = 3.0
    migrate_on_start: bool = True  # run Alembic migrations when the API starts (MIGRATE_ON_START=0 to skip)
    demo_mode: bool = False  # public demo: simulated services, per-visitor isolation, abuse limits
    admin_token: str = ""  # outside demo mode: required (Bearer) to list tickets, add notes, decide actions
    llm_timeout_s: float = Field(default=30.0, gt=0)  # one model call on chat
    llm_timeout_voice_s: float = Field(default=8.0, gt=0)  # one model call on a phone turn
    run_deadline_s: float = Field(default=90.0, gt=0)  # a whole chat run
    run_deadline_voice_s: float = Field(default=20.0, gt=0)  # a whole phone turn
    runbook_min_score: float = 0.07  # below this a runbook is not a match (tuned for the hashing embedder)

    @classmethod
    def from_env(cls) -> Settings:
        env = os.environ
        return cls(
            database_url=env.get("DATABASE_URL", cls.model_fields["database_url"].default),
            llm_provider=env.get("LLM_PROVIDER", "anthropic"),
            llm_model=env.get("LLM_MODEL", ""),
            openai_base_url=env.get("OPENAI_BASE_URL") or None,
            max_steps=int(env.get("MAX_STEPS", "6")),
            services=parse_services(env.get("SERVICES", "")),
            migrate_on_start=env.get("MIGRATE_ON_START", "1").strip().lower() in {"1", "true", "yes", "on"},
            demo_mode=env.get("DEMO_MODE", "").strip().lower() in {"1", "true", "yes", "on"},
            admin_token=env.get("ADMIN_TOKEN", "").strip(),
            llm_timeout_s=float(env.get("LLM_TIMEOUT_S", "30")),
            llm_timeout_voice_s=float(env.get("LLM_TIMEOUT_VOICE_S", "8")),
            run_deadline_s=float(env.get("RUN_DEADLINE_S", "90")),
            run_deadline_voice_s=float(env.get("RUN_DEADLINE_VOICE_S", "20")),
            runbook_min_score=float(env.get("RUNBOOK_MIN_SCORE", "0.07")),
        )

    def check_startup(self) -> None:
        """Fail closed: outside the public demo the ticket and approval endpoints need an admin token."""
        if not self.demo_mode and not self.admin_token:
            raise RuntimeError("Refusing to start: set DEMO_MODE=1 for the public demo, or set ADMIN_TOKEN so that "
                               "tickets and approvals require 'Authorization: Bearer <token>'.")
