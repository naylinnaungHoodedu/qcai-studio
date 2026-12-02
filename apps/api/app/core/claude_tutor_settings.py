"""Settings of the Claude-backed Teaching Assistant (decision P2-12-D-18, grounded only; BEP-2-12 design
claude_tutor_design_2026-12-01, option A).

Kept apart from app.core.config.Settings so it never collides with the Phase 12 settings block. Read from the process
environment only (prefix TUTOR_CLAUDE_; no env file), like the Cloud Run service's other variables:

  TUTOR_CLAUDE_MODE                 off (default) | grounded. Off is today's abstaining tutor exactly: no call, no counter,
                                    no row. "grounded" lets app.gateway.claude_tutor answer from the retrieved authored
                                    lessons and, when configured, eligible ebook excerpts.
  TUTOR_CLAUDE_EBOOK_DIRECTORY       Read-only folder of pinned extractions. Unset or blank selects lessons only.
  TUTOR_CLAUDE_DISABLED_EBOOKS       JSON array of book IDs excluded from the excerpt channel. Defaults to [].
  TUTOR_CLAUDE_MODEL                claude-opus-5-5 only (the D-07 pin); the price constants below are its prices.
  TUTOR_CLAUDE_EFFORT               low (default) | medium | high: output_config.effort.
  TUTOR_CLAUDE_MAX_OUTPUT_TOKENS    1500 (256-8000): max_tokens, which covers the adaptive thinking and the answer.
  TUTOR_CLAUDE_DAILY_USD_CAP        7.00 (0-50): the estimated spend a UTC day may reach, across every instance.
  TUTOR_CLAUDE_PRINCIPAL_DAILY_TURNS 30 (0-500): Claude turns one learner (account or guest) may have a UTC day.
  TUTOR_CLAUDE_EXPIRES_AT           2026-12-25T00:00:00Z: from this instant no call is made (the promotional credits
                                    expire), whatever the mode says.

Each setting only narrows: the mode is off unless set, a 0 cap refuses every call, and the gateway's kill settings
(MODEL_GATEWAY_KILL_SWITCH, MODEL_GATEWAY_DISABLED_ADAPTERS, MODEL_EGRESS_PROVIDERS) are read only in the conservative
direction by app.gateway.claude_tutor. The API key is never a setting: it is read per call from ANTHROPIC_API_KEY (a
Secret Manager secret bound by name).
"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from app.core.tutor_ebook_policy import BOOKS

CLAUDE_TUTOR_MODEL = "claude-opus-5-5"
DEFAULT_EXPIRES_AT = datetime(2026, 12, 25, tzinfo=UTC)

# US dollars per million tokens (claude-api skill pricing, cached 2026-11-03). The pinned model's prices settle a call
# it served; FALLBACK_PRICES (at or above every documented fallback target's prices, claude-opus-5 and claude-opus-4-8)
# settle a call another model served and size every reservation, so an estimate never undercounts.
PRICES = {
    CLAUDE_TUTOR_MODEL: {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20},
}
FALLBACK_PRICES = {"input": 5.00, "output": 25.00, "cache_write": 6.25, "cache_read": 0.50}


class ClaudeTutorSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TUTOR_CLAUDE_", extra="ignore", case_sensitive=False)

    mode: Literal["off", "grounded"] = "off"
    ebook_directory: str | None = None  # Read-only directory containing the three approved extraction files.
    disabled_ebooks: frozenset[str] = frozenset()
    model: Literal["claude-opus-5-5"] = CLAUDE_TUTOR_MODEL
    effort: Literal["low", "medium", "high"] = "low"
    max_output_tokens: int = Field(default=1500, ge=256, le=8000)
    daily_usd_cap: float = Field(default=7.00, ge=0, le=50)
    principal_daily_turns: int = Field(default=30, ge=0, le=500)
    expires_at: datetime = DEFAULT_EXPIRES_AT

    @field_validator("ebook_directory")
    @classmethod
    def _optional_directory(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @field_validator("disabled_ebooks")
    @classmethod
    def _known_books(cls, value: frozenset[str]) -> frozenset[str]:
        if value.difference(book.identity for book in BOOKS):
            raise ValueError("disabled_ebooks must contain only IDs from approved_tutor_ebooks.json")
        return value

    @field_validator("expires_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        # A time without a zone is read as UTC, so the expiry never moves with the host's clock zone.
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)

    @property
    def daily_micro_usd(self) -> int:
        return int(round(self.daily_usd_cap * 1_000_000))


@lru_cache
def get_claude_tutor_settings() -> ClaudeTutorSettings:
    return ClaudeTutorSettings()
