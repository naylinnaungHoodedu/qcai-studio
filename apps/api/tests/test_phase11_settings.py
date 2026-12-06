"""Phase 11 slice 11-A: the settings it declares, their refusals and their start-up overrides (Phase 11 design E6b, E12,
E14a, E15, E22e; build plan C5).

Every new setting defaults to today's behaviour in every environment. RATE_LIMIT_STORAGE=memory is refused outside
development unless RATE_LIMIT_STORAGE_OVERRIDE is also set, and the override then logs config.override at start-up
(AC-11-8: shared limits never fall back to per-process counters silently). TRANSCRIPT_POLICY, ASSET_SOURCE and
SOURCE_MEDIA_ROOT were declared here with no reader; V-1 (owner decision P2-12-D-15, built ahead of slices 11-B and
11-D) added their readers: strict serves no curated chapter outline, and ASSET_SOURCE=mount serves the approved videos
from SOURCE_MEDIA_ROOT and needs an absolute root and a governed build (apps/api/tests/test_video_serving.py), so the
11-A refusal of every mount and the two "no reader" tests are gone.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
import sys
from typing import get_args

from pydantic import ValidationError
import pytest

from app import main as main_module
from app.core.config import Settings
from app.core.rate_limit_storage import DATABASE_STORAGE_URI


API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
PRODUCTION = {"environment": "production", "allowed_origins": ["https://qantumlearn.academy"],
              "guest_token_secret": "a-production-like-secret-of-sufficient-length"}
NOT_DEVELOPMENT = ("production", "staging")
# The environment variables of the settings this module sets; the subprocesses never inherit them.
PHASE11_ENV = ("RATE_LIMIT_STORAGE", "RATE_LIMIT_STORAGE_OVERRIDE", "VITALS_LEGACY_INGEST", "TRANSCRIPT_POLICY", "ASSET_SOURCE",
               "SOURCE_MEDIA_ROOT", "K_REVISION", "MEDIA_VERIFY")
MEMORY_REFUSAL = "RATE_LIMIT_STORAGE=memory is refused outside development"
MOUNT_NEEDS_ROOT = "ASSET_SOURCE=mount needs SOURCE_MEDIA_ROOT, an absolute path"
MOUNT_NEEDS_GOVERNANCE = "ASSET_SOURCE=mount needs a governed build"
# What each new setting is when nothing sets it, in every environment: today's behaviour (design E2). Since V-1,
# TRANSCRIPT_POLICY strict serves no curated chapter outline (test_video_serving.py).
DEFAULTS = {"vitals_legacy_ingest": "accept", "transcript_policy": "strict", "asset_source": "checkout", "source_media_root": None,
            "rate_limit_storage_override": False, "k_revision": None, "rate_limit_storage": "database", "media_verify": "size"}
CHOICES = {"vitals_legacy_ingest": ("accept", "reject"), "transcript_policy": ("strict", "legacy"), "asset_source": ("checkout", "mount"),
           "media_verify": ("size", "sha256")}


def _settings(**values) -> Settings:
    """Settings from the arguments alone: no .env file is read."""
    return Settings(_env_file=None, **values)


def _import_rate_limiter(tmp_path: Path, **env: str) -> subprocess.CompletedProcess:
    """Import the HTTP limiter in a fresh, governed process: it reads RATE_LIMIT_STORAGE at import (rate_limit.py)."""
    base = {key: value for key, value in os.environ.items() if key not in {*PHASE11_ENV, "TEST_DATABASE_URL", "ENFORCE_CORPUS_GOVERNANCE",
                                                                             "CONFIG_PACKAGE_PATH", "ENVIRONMENT"}}
    base.update({"PYTHONUNBUFFERED": "1", "DATABASE_URL": f"sqlite:///{(tmp_path / 'limits.db').as_posix()}", "ENFORCE_CORPUS_GOVERNANCE": "true",
                 "ALLOWED_ORIGINS": "https://qantumlearn.academy", **env})
    code = "from app.core.rate_limit import limiter; print('storage', limiter._storage_uri)"
    return subprocess.run([sys.executable, "-c", code], cwd=API_ROOT, env=base, capture_output=True, text=True, timeout=240)


def test_memory_rate_limit_storage_is_refused_outside_development_without_override(tmp_path):
    for environment in NOT_DEVELOPMENT:
        with pytest.raises(ValidationError, match=MEMORY_REFUSAL):
            _settings(**{**PRODUCTION, "environment": environment}, rate_limit_storage="memory")
        assert _settings(**{**PRODUCTION, "environment": environment}).rate_limit_storage == "database"
        allowed = _settings(**{**PRODUCTION, "environment": environment}, rate_limit_storage="memory", rate_limit_storage_override=True)
        assert (allowed.rate_limit_storage, allowed.rate_limit_storage_override) == ("memory", True)
    assert _settings(rate_limit_storage="memory").rate_limit_storage == "memory"   # development: the per-process rollback
    # The limiter reads the setting at import, so the refusal stops a governed process there.
    refused = _import_rate_limiter(tmp_path, ENVIRONMENT="production", RATE_LIMIT_STORAGE="memory", RATE_LIMIT_STORAGE_OVERRIDE="false")
    assert refused.returncode != 0 and MEMORY_REFUSAL in refused.stderr, refused.stderr[-800:]
    overridden = _import_rate_limiter(tmp_path, ENVIRONMENT="production", RATE_LIMIT_STORAGE="memory", RATE_LIMIT_STORAGE_OVERRIDE="1")
    assert overridden.returncode == 0 and "storage memory://" in overridden.stdout, overridden.stderr[-800:]
    shared = _import_rate_limiter(tmp_path, ENVIRONMENT="production", RATE_LIMIT_STORAGE_OVERRIDE="false")
    assert shared.returncode == 0 and f"storage {DATABASE_STORAGE_URI}" in shared.stdout, (shared.stdout, shared.stderr[-800:])


def test_memory_override_records_config_override_at_startup(monkeypatch):
    def start(settings: Settings) -> list[dict]:
        """Run the API's real lifespan with these settings; the steps around the override record are stubbed out."""
        recorded: list[dict] = []
        monkeypatch.setattr(main_module, "IS_PRODUCTION", True)
        monkeypatch.setattr(main_module, "settings", settings)
        for name in ("require_guest_token_secret", "_initialize_database", "_warn_retired_provider_settings", "get_course_store",
                     "_warn_semantic_inactive"):
            monkeypatch.setattr(main_module, name, lambda *args, **kwargs: None)
        monkeypatch.setattr(main_module, "_build_fields", lambda *args, **kwargs: {})
        monkeypatch.setattr(main_module, "record_security_event",
                            lambda *args, **kwargs: recorded.append({"event": args[:2], "actor_role": kwargs["actor_role"], **kwargs["details"]}))

        async def run() -> None:
            async with main_module.lifespan(main_module.app):
                pass

        asyncio.run(run())
        return recorded

    overridden = _settings(**PRODUCTION, rate_limit_storage="memory", rate_limit_storage_override=True)
    assert start(overridden) == [{"event": ("config.override", "warning"), "actor_role": "system", "rate_limit_storage_memory_override": True}]
    # The override alone, with the shared store, relaxes nothing and records nothing.
    assert start(_settings(**PRODUCTION, rate_limit_storage_override=True)) == []
    assert start(_settings(**PRODUCTION, transcript_policy="legacy")) == [
        {"event": ("config.override", "warning"), "actor_role": "system", "transcript_policy_legacy": True}]


def test_new_setting_defaults_keep_d366e20_behaviour(monkeypatch):
    for name in PHASE11_ENV:
        monkeypatch.delenv(name, raising=False)
    for environment in ("development", *NOT_DEVELOPMENT):
        settings = _settings(**{**PRODUCTION, "environment": environment})
        assert {name: getattr(settings, name) for name in DEFAULTS} == DEFAULTS, environment
    # Fixed defaults (the Phase 8 Literal pattern), not resolved per environment.
    assert {name: Settings.model_fields[name].default for name in DEFAULTS} == DEFAULTS
    assert {name: get_args(Settings.model_fields[name].annotation) for name in CHOICES} == CHOICES
    # E15: the Cloud Run revision comes from K_REVISION, with no prefix.
    monkeypatch.setenv("K_REVISION", "api-00042-abc")
    assert _settings().k_revision == "api-00042-abc"


def test_asset_source_mount_needs_an_absolute_root_and_a_governed_build(tmp_path):
    # V-1 (P2-12-D-15): design E14's rule replaces the 11-A refusal of every mount.
    for environment in ("development", *NOT_DEVELOPMENT):
        for governed in (None, True, False):
            for root in (None, str(tmp_path)):
                values = {**PRODUCTION, "environment": environment, "enforce_corpus_governance": governed, "source_media_root": root}
                is_governed = governed if governed is not None else environment != "development"
                if root is None:
                    with pytest.raises(ValidationError, match=MOUNT_NEEDS_ROOT):
                        _settings(**values, asset_source="mount")
                elif not is_governed:
                    with pytest.raises(ValidationError, match=MOUNT_NEEDS_GOVERNANCE):
                        _settings(**values, asset_source="mount")
                else:
                    mounted = _settings(**values, asset_source="mount")
                    assert (mounted.asset_source, mounted.media_root) == ("mount", tmp_path.resolve())
                accepted = _settings(**values)   # checkout, today's delivery: SOURCE_MEDIA_ROOT is never read
                assert (accepted.asset_source, accepted.source_media_root, accepted.media_root) == ("checkout", root, None)
