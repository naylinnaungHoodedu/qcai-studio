"""The API's log events and the fields each may carry (Phase 11 design E18; plan Phase 11 H and I, 13.8).

Every application log line is one JSON object (core/structured_logging.py). Its values travel in
`extra={FIELDS: {...}}` and are told apart by one discriminator: `event` (application events), `event_type` (the
security events mirrored from the hash-chained security log, with their `details` object) or `job` (the jobs'
summary lines). This registry names, for each discriminator value, the fields a line may carry; alerts and log
metrics are built on these names (slice 11-A's monitoring as code), and nothing outside the registry is logged.

apps/api/tests/test_log_events.py reads every logging call in apps/api/app from the source and fails on a message
that is not a constant string, a field or discriminator value that is not registered here, a field in DENYLIST, or
exception text as a field value (only its class, `type(exc).__name__`). The traceback that LOGGER.exception or
exc_info=True appends to the message carries no exception text either (core/exception_text.py; DI-153). A commit that
adds or changes a logging call registers its event and fields here in the same commit.

The fields every line carries from the formatter itself (severity, message, logger, time and the versions object) are
not registered here. DENYLIST names fields that would carry a learner identifier, a digest of one, a network source
or learner text; no registered field and no field of any logging call may have such a name.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# Design E18: never logged as a field name, whatever the event.
DENYLIST = frozenset(
    {
        "user_id", "subject", "digest", "email", "thread_id", "response_id", "turn_id", "message_id", "query",
        "question", "text", "client_addr", "ip", "guest", "ref",
    }
)

# event -> the fields a line with that event may carry besides "event" itself.
EVENTS: dict[str, frozenset[str]] = {
    # HTTP: one line per response, the startup probe's 503 left out (the route template; never the raw path, query or
    # request id); the error handlers.
    "http.request": frozenset({"latency_ms", "method", "route", "status"}),
    "http.unhandled_error": frozenset({"method", "request_id", "route"}),
    # /ready: a failed database or ledger-head read (the probe still answers; the line says which read failed).
    "ready.database_unavailable": frozenset(),
    "ready.ledger_head_unavailable": frozenset(),
    # The database: pool and connect events (core/db.py; DI-21), the schema upgrades and a refused value.
    "db.connect.keepalive_unset": frozenset({"error", "option"}),
    "db.connect.timeout": frozenset({"slot_free", "timeout_s"}),
    "db.pool.dead_connection_closed": frozenset({"cause", "error"}),
    "db.pool.dead_socket": frozenset({"error"}),
    "db.schema.web_vitals_deduplicated": frozenset({"deleted"}),
    "db.session.close_failed": frozenset({"error"}),
    "db.session.dead_connection": frozenset({"cause", "error"}),
    "db.submission_busy": frozenset({"cause", "request_id", "route"}),
    "db.value_refused": frozenset({"method", "request_id", "route", "sqlstate"}),
    # Web vitals (api/routes/analytics.py; design E6b-d): a refused legacy sample, a legacy path matching no route
    # template, a duplicate metric id, and a refused or unavailable budget request. Never the path, id or build.
    "vitals.budget_build_refused": frozenset(),
    "vitals.budget_unavailable": frozenset(),
    "vitals.duplicate_metric_id": frozenset({"metric_name"}),
    "vitals.legacy_refused": frozenset({"metric_name"}),
    "vitals.unmapped_path_rejected": frozenset({"metric_name"}),
    # Start-up: what the instance started with (the environment and main._build_fields, the /ready fields).
    "startup": frozenset({"abstention_floor", "abstention_margin", "asset_source", "bm25f_v1_calibrated", "commit",
        "config_package_sha256", "config_package_version", "config_version", "corpus_version", "duplicate_span_ids",
        "ehmf", "ehmf_mode", "ehmf_setting", "environment", "evidence_panel_enabled", "gateway",
        "governance_enforced", "index_version", "learner_identity", "learner_identity_setting", "learner_planner",
        "learner_planner_setting", "learner_privacy", "learner_privacy_setting", "learner_slis", "learner_sync",
        "learner_sync_setting", "ledger_route_enabled", "manifest_drift", "model_gateway", "model_gateway_setting",
        "phase4_exit_passed", "phase5_exit_passed", "phase6_exit_passed", "phase7_exit_passed", "phase8_exit_passed",
        "phase9_exit_passed", "phase12_exit_passed", "ranking", "ranking_mode", "ranking_setting", "retrieval_gate", "revision",
        "rollout_controller", "rollout_controller_setting", "rollout_cohort", "rollout_cohort_setting",
        "rollout_smoke", "rollout_smoke_setting", "rollout_audit", "rollout_audit_setting",
        "rollout_refresh", "rollout_refresh_setting",
        "semantic_enabled", "semantic_setting", "span_scheme", "threshold_authority", "threshold_version",
        "thresholds_provisional", "tutor_ledger_enabled", "tutor_pipeline", "tutor_turns_route_enabled",
        "two_pass_tutor", "two_pass_tutor_setting", "v1", "v1_pipeline", "v1_pipeline_setting", "v3", "v3_queue",
        "v3_queue_setting"}),
    # The configuration package.
    "config_package.hash_mismatch": frozenset({"path", "sha256"}),
    # The corpus and its manifest.
    "corpus.drift": frozenset({"details", "drifted", "item_id"}),
    # Retrieval: the decision line, the recall stop and the semantic fallback.
    "retrieval.decision": frozenset({"abstained", "gate", "index_version", "latency_ms", "mode", "near_floor",
        "reason", "results", "surface", "threshold_version", "top_score"}),
    "retrieval.recall_stop_overridden": frozenset({"items"}),
    "retrieval.semantic_failed": frozenset({"error"}),
    # Semantic retrieval.
    "semantic.inactive": frozenset({"reason"}),
    "semantic.misaligned": frozenset({"expected", "found"}),
    # Citations.
    "citations.delivered": frozenset({"delivered", "dropped_unresolved", "surface", "withheld_unapproved"}),
    "citations.unresolved_on_read": frozenset(),
    # Source assets. Under ASSET_SOURCE=mount (V-1): an object whose size changed after start-up is not served.
    "assets.source_unavailable": frozenset(),
    "assets.media_size_changed": frozenset({"item_id"}),
    # The media store (ASSET_SOURCE=mount, V-1): the start-up counts and each approved object that is missing.
    "media.store_checked": frozenset({"approved", "missing", "present"}),
    "media.object_missing": frozenset({"item_id"}),
    # Lecture transcripts (Phase 11 slice 11-B, design E12): a transcript file the strict policy refused (the item and a
    # contract rule id, never file text), and a refused media-text state file (once per process; no chapter is served).
    "transcripts.rejected": frozenset({"item_id", "rule"}),
    "transcripts.state_rejected": frozenset({"rule"}),
    # Media and withdrawals (Phase 11 slice 11-D, PD-117, SC-11D-9): an approved item the withdrawals list names, logged
    # once per item by a governed start-up (the item id only, never a path or a hash); it is never served.
    "asset_store.withdrawn_approved": frozenset({"item_id"}),
    # MEDIA_VERIFY=sha256 (PD-114, SC-11D-11): an object whose hash differs from the manifest's (or that cannot be read),
    # logged once by item id and never served; the background verification's end (counts and seconds).
    "asset_store.hash_mismatch": frozenset({"item_id"}),
    "asset_store.verification_done": frozenset({"verified", "mismatched", "seconds"}),
    # Analytics.
    "analytics.consent_withheld": frozenset({"reason"}),
    # Guest sessions: the event and the reason only, never a reference to the guest (design E18).
    "guest.legacy_upgrade_refused": frozenset({"reason"}),
    "guest.legacy_upgraded": frozenset(),
    "guest.session_revoked": frozenset({"reason"}),
    # The learner record (Phase 8).
    "learner.planner.degraded": frozenset({"error"}),
    "learner.planner.shadow": frozenset({"plan_id"}),
    "learner.record.committed": frozenset({"reason"}),
    "learner.record.updated": frozenset({"interaction_started_at", "record_committed_at", "record_version"}),
    "learner.sync.conflict": frozenset({"reason"}),
    # The model gateway.
    "gateway.budget_alert": frozenset({"daily_units", "share", "spent"}),
    # Design E22a, d (AC-11-8): a budget window spent, once per registry and window across instances; the shared
    # provider call rate refused or unreadable. A registry and a provider name, never a learner field.
    "gateway.budget_exhausted": frozenset({"provider", "registry", "spent", "units", "window"}),
    "gateway.budget_unavailable": frozenset(),
    "gateway.call": frozenset({"adapter_id", "cost_units", "family", "item", "latency_ms", "outcome"}),
    "gateway.call_failed": frozenset({"adapter_id", "kind", "status"}),
    "gateway.egress_refused": frozenset({"adapter_id", "consumer", "provider"}),
    "gateway.rate_limit_unavailable": frozenset({"provider", "registry"}),
    "gateway.rate_limited": frozenset({"provider", "registry"}),
    "gateway.retired_setting": frozenset({"names"}),
    "gateway.stop_status": frozenset({"cleared", "stops"}),
    # The Claude tutor (gateway/claude_tutor.py; P2-12-D-18): one line per gated call or counter refusal, never the
    # question, a passage, the answer or the key; a fault outside the SDK call (its class only).
    # before_gates_ms, budget_ms and sdk_ms: the turn before the gates, the counters, and the SDK import before the call.
    "claude_tutor.call": frozenset({"before_gates_ms", "budget_ms", "cache_creation_input_tokens", "cache_read_input_tokens",
        "cited", "decision", "error", "estimated_micro_usd", "fallback_used", "input_tokens", "latency_ms", "mode", "model", "output_tokens", "passages",
        "reason", "refusal_category", "requested_model", "sdk_ms", "stop_reason"}),
    "claude_tutor.failed": frozenset({"reason", "error"}),
    # The start-up preparation (gateway/tutor_warmup.py): whether every step ran (ready, incomplete or failed), durations
    # and a failure's class only.
    "claude_tutor.warmup": frozenset({"client_ms", "error", "import_cpu_ms", "import_ms", "index_ms", "latency_ms",
        "status"}),
    # Invalid TUTOR_CLAUDE_* settings (once per process): the error type only, never a value; the tutor runs as off.
    "claude_tutor.settings_invalid": frozenset({"error"}),
    # DI-419: names of unregistered identity members only, never their values.
    "claude_tutor.identity_unregistered": frozenset({"members"}),
    # DI-433: first observation or a transition. Only a bounded reason, never configuration values.
    "claude_tutor.gate_closed": frozenset({"reason"}),
    "gateway.stop_unread": frozenset(),
    "gateway.stop_unshared": frozenset({"reason"}),
    "gateway.stopped": frozenset({"origin", "reason"}),
    # The tutor pipeline: two-pass, V1, V2, EHMF in the pipeline and the response ledger.
    "tutor.ehmf.correction_refused": frozenset({"cycle", "reason"}),
    "tutor.ehmf.detector_down": frozenset({"detector"}),
    "tutor.ehmf.record": frozenset({"config_version", "conflicts", "cycles", "detector_down", "disclosed", "mode",
        "per_type", "x2"}),
    "tutor.evidence.non_public_excluded": frozenset({"surface"}),
    "tutor.ledger.append_deferred": frozenset({"attempt", "budget_ms", "delivery", "surface"}),
    "tutor.ledger.append_failed": frozenset({"attempt", "delivery", "error", "stage", "surface"}),
    "tutor.ledger.appended": frozenset({"attempt", "delivery", "duplicate", "record_hash", "seq", "surface"}),
    "tutor.ledger.attempted": frozenset({"abstention_reason", "attempt", "decision", "delivery", "surface"}),
    "tutor.ledger.conflict": frozenset({"delivery"}),
    "tutor.two_pass.budget_exceeded": frozenset({"budget_ms", "elapsed_ms", "step"}),
    "tutor.two_pass.on_downgraded": frozenset(),
    "tutor.two_pass.render_failed": frozenset({"error", "render_attempt", "step"}),
    "tutor.two_pass.shadow": frozenset({"attempts", "bound", "decision", "dropped", "gate", "latency_ms", "plan_id",
        "proposed", "ratio_bound", "ratio_proposed", "reason", "seq"}),
    "tutor.two_pass.shadow_failed": frozenset({"error", "step"}),
    "tutor.two_pass.unavailable": frozenset({"reason"}),
    "tutor.v1.budget_exceeded": frozenset({"budget_ms", "elapsed_ms", "step"}),
    "tutor.v1.checker_unavailable": frozenset({"cause", "error"}),
    "tutor.v1.disagreement": frozenset({"reference", "v1_outcome", "with"}),
    "tutor.v1.legacy_guard_withheld": frozenset({"check_id", "reason_code", "surface"}),
    "tutor.v1.run": frozenset({"cycle_count", "disclosure", "final", "final_reason", "gate", "generation_attempts",
        "hard_fail", "latency_ms", "mode", "outcomes", "render_attempts", "v3_intents", "withheld_claims"}),
    "tutor.v1.unavailable": frozenset({"reason"}),
    "tutor.v2.budget_exceeded": frozenset({"budget_ms", "elapsed_ms", "step"}),
    "tutor.v2.cache_unavailable": frozenset({"operation"}),
    "tutor.v2.degraded": frozenset({"eligible", "mode"}),
    "tutor.v2.disagreement": frozenset({"v1_final", "v2_would"}),
    "tutor.v2.on_downgraded": frozenset(),
    "tutor.v2.run": frozenset({"alignment", "cache_hits", "calls", "claims", "completed", "cost_units", "cycles",
        "degraded_mode", "generator_family", "latency_ms", "members", "mode", "outcomes", "panel_mode",
        "panel_reached", "passed_v1", "x2"}),
    "tutor.v2.unavailable": frozenset({"reason"}),
    "tutor.v2.v3_stop": frozenset({"policy", "tier"}),
    # EHMF.
    "ehmf.proposals_export_refused": frozenset({"reason", "stops"}),
    "ehmf.proposals_exported": frozenset({"count"}),
    "ehmf.status": frozenset({"by_config_version", "config_version", "evidence_class", "mode", "stop", "stop_state",
        "stops", "window_records"}),
    "ehmf.status_refused": frozenset({"reason", "stops"}),
    "ehmf.stop": frozenset({"after_ab", "after_claims", "before_ab", "before_claims", "from_config_version",
        "to_config_version"}),
    "ehmf.stop_unread": frozenset(),
    "ehmf.unavailable": frozenset({"reason"}),
    # V3 review.
    "v3.adjudicated": frozenset({"agreement", "item_id", "review_round", "review_subject", "state"}),
    "v3.applied": frozenset({"final_gold_seq", "item_id"}),
    "v3.flag_recorded": frozenset({"duplicate"}),
    "v3.gold_appended": frozenset({"record_hash", "seq"}),
    "v3.gold_export_refused": frozenset(),
    "v3.gold_exported": frozenset({"applied_only", "count"}),
    "v3.gold_verified": frozenset({"count", "head_hash", "head_seq", "problem_count", "problems"}),
    "v3.scan": frozenset({"deliveries", "done", "drawn_x5", "drawn_x6", "from_seq", "items_created", "items_updated",
        "model_changes", "records", "to_seq", "unparsed"}),
    "v3.scan_finished": frozenset({"last", "scans"}),
    "v3.scan_refused": frozenset({"reason"}),
    "v3.status": frozenset({"double_review", "draws", "ehmf", "escalation_share", "gold", "mode", "queue", "residual",
        "stop", "x5"}),
    "v3.stop": frozenset({"active", "reason", "slo_s", "window_s"}),
    "v3.stop_unread": frozenset(),
    "v3.trigger_after_close": frozenset({"item_id", "triggers"}),
    "v3.unavailable": frozenset({"reason"}),
    "v3.x5_event": frozenset({"from_version", "kind", "model_key", "stream", "to_version"}),
    # The ranking.
    "ranking.alarm": frozenset({"observations", "statistic", "stream", "sustained"}),
    "ranking.batch": frozenset({"batch_seq", "context", "models", "trigger"}),
    "ranking.commissioned": frozenset({"adapter_id", "clean", "failed", "generated", "kind", "passed"}),
    "ranking.demote": frozenset({"context", "from", "to"}),
    "ranking.fallback": frozenset({"context"}),
    "ranking.model_change": frozenset({"adapter_id", "from_version", "reused_v3_event", "to_version"}),
    "ranking.promote": frozenset({"context", "from", "to"}),
    "ranking.recommissioned": frozenset({"adapter_id", "clean", "failed", "generated", "kind", "passed"}),
    "ranking.replay_checked": frozenset({"first_mismatch_seq", "mismatch", "ok", "reason", "state_sha256",
        "stored_sha256"}),
    "ranking.scan": frozenset({"alarms", "batches", "done", "fallbacks", "from_seq", "outcomes", "records", "skipped",
        "to_seq"}),
    "ranking.scan_refused": frozenset({"adapter_id", "mismatch", "problem", "reason", "refusal"}),
    "ranking.shadow_generation": frozenset({"explore", "model"}),
    "ranking.shadow_generation_failed": frozenset({"error"}),
    "ranking.status": frozenset({"cost_units_mean", "cusum", "evidence_class", "exploration_share", "fallback_rate",
        "holds_open", "latency", "micro_batch_latency_s", "mode", "rates", "ratings", "replay", "requests", "skipped",
        "switch_rate_per_1000"}),
    "ranking.stop": frozenset({"actual_sha256", "expected_sha256", "first_mismatch_seq", "mismatch", "reason"}),
    "ranking.stop_cleared": frozenset({"cause"}),
    "ranking.stop_unread": frozenset(),
    "ranking.sustained_alarm": frozenset({"observations", "statistic", "stream", "sustained"}),
    "ranking.unavailable": frozenset({"reason"}),
    # The Arena: a socket close that failed (a replaced or stale socket, closed in the background).
    "arena.close_failed": frozenset({"close_code", "error"}),
    # The long-running workers (app/workers/common.py and the workers that use it).
    "worker.analytics_counted": frozenset({"analytics_events", "qa_interactions"}),
    "worker.heartbeat": frozenset({"worker"}),
    "worker.ingestion_indexed": frozenset({"chunks", "lessons", "modules"}),
    "worker.log_versions_incomplete": frozenset({"error", "part"}),
    "worker.rag_index_refreshed": frozenset({"index"}),
    "worker.rag_lexical_only": frozenset(),
    "worker.seed_demo_completed": frozenset({"created", "unchanged", "updated"}),
    "worker.shutdown_signal": frozenset({"signal"}),
    "worker.starting": frozenset({"worker"}),
    "worker.stopping": frozenset({"worker"}),
}

# Security events (services/security_log.py): event_type -> the keys its `details` object may carry.
SECURITY_EVENT_TYPES: dict[str, frozenset[str]] = {
    "account.delete": frozenset({"duration_ms", "rows", "status"}),
    "arena.socket_rejected": frozenset({"close_code", "reason"}),
    "auth.credential_rejected": frozenset({"credential", "reason"}),
    "auth.lockout": frozenset({"failures", "retry_after"}),
    "auth.login": frozenset({"status"}),
    "auth.register": frozenset({"status"}),
    "authz.denied": frozenset({"provider", "required", "route"}),
    "config.override": frozenset({"citation_provisional_lift_enabled", "config_package_hash_unverified",
        "config_package_path_overridden", "corpus_governance_disabled", "demo_auth_enabled", "ehmf_on", "ehmf_shadow",
        "evidence_panel_enabled", "learner_identity_on", "learner_planner_on", "learner_planner_shadow",
        "learner_privacy_on", "learner_sync_on", "ledger_append_budget_overridden", "ledger_route_enabled",
        "model_egress_opt_in", "model_gateway_on", "model_gateway_shadow", "p1_floor_recall_stop_overridden",
        "ranking_on", "ranking_shadow", "ranking_shadow_generation", "rate_limit_storage_memory_override",
        "retrieval_gate_bm25", "retrieval_kill_switch_abstain_only", "semantic_retrieval_enabled", "shadow_budget_overridden",
        "span_resolver_route_enabled", "transcript_policy_legacy", "tutor_ledger_disabled", "two_pass_tutor_shadow",
        "v1_pipeline_enforce", "v3_queue_on", "v3_queue_shadow", "rollout_controller_plan", "rollout_cohort_on",
        "rollout_smoke_on", "rollout_audit_on", "rollout_refresh_on"}),
    "gateway.stop_cleared": frozenset({"reason", "registry"}),
    "gateway.stopped": frozenset({"reason"}),
    "guest.legacy_upgrade": frozenset(),
    "guest.revoked": frozenset(),
    "learner.erasure": frozenset({"duration_ms", "rows", "status"}),
    "learner.export": frozenset(),
    "ledger.reviewer_read": frozenset({"delivery", "route"}),
    "rate_limit.exceeded": frozenset({"limit", "route"}),
    "request.forbidden": frozenset({"method", "reason", "route"}),
    "subject.claim_refused": frozenset(),
    "subject.claimed": frozenset({"rows"}),
    "v3.item_adjudicated": frozenset({"duplicate", "item_id", "review_round", "route"}),
    "v3.item_applied": frozenset({"duplicate", "item_id", "route"}),
    "v3.item_claimed": frozenset({"item_id", "review_round", "route"}),
    "v3.item_read": frozenset({"item_id", "route"}),
    "v3.metrics_read": frozenset({"route"}),
    "v3.queue_read": frozenset({"count", "route"}),
    "v3.scan_run": frozenset({"deliveries", "done", "drawn_x5", "drawn_x6", "from_seq", "items_created",
        "items_updated", "model_changes", "records", "route", "to_seq", "unparsed"}),
}
# The fields of every security event line besides event_type (security_log.record_security_event's mirror).
SECURITY_LINE_FIELDS = frozenset({"outcome", "actor_role", "seq", "hash", "details", "recorded"})
# details keys any security event may carry: the cap's count of dropped events of its type.
SECURITY_DETAIL_FIELDS = frozenset({"dropped_before"})

# Job summary lines (app/workers): job -> the fields a line of that job may carry besides "job" itself.
JOBS: dict[str, frozenset[str]] = {
    "migrate_citations": frozenset({"duration_ms", "legacy_unresolved", "migrated", "mode", "status"}),
    "register_spans": frozenset({"duration_ms", "inserted", "items", "mode", "spans", "status"}),
    "response_ledger": frozenset({"appended_during_check", "coverage", "duration_ms", "error", "exported",
        "first_seq", "head_hash", "head_row", "last_seq", "problems", "provenance", "records", "restored", "status"}),
    "retention": frozenset({"deleted", "duration_ms", "status"}),
    "security_log": frozenset({"duration_ms", "events", "first_seq", "head_hash", "last_seq", "problems", "status"}),
}


def unregistered_fields(fields: Mapping[str, Any]) -> list[str]:
    """The names in one line's fields that the registry does not allow (empty when every field is registered).

    A line names exactly one registered discriminator; for a security event the `details` keys are checked too."""
    if "event" in fields:
        allowed = EVENTS.get(str(fields["event"]))
        rest = [key for key in fields if key != "event"]
    elif "event_type" in fields:
        allowed = SECURITY_LINE_FIELDS if str(fields["event_type"]) in SECURITY_EVENT_TYPES else None
        rest = [key for key in fields if key != "event_type"]
    elif "job" in fields:
        allowed = JOBS.get(str(fields["job"]))
        rest = [key for key in fields if key != "job"]
    else:
        return sorted(str(key) for key in fields) or ["<no discriminator>"]
    if allowed is None:
        return ["<unregistered discriminator>"]
    problems = [str(key) for key in rest if key not in allowed or key in DENYLIST]
    details = fields.get("details") if "event_type" in fields else None
    if isinstance(details, Mapping):
        allowed_details = SECURITY_EVENT_TYPES[str(fields["event_type"])] | SECURITY_DETAIL_FIELDS
        problems += [f"details.{key}" for key in details if key not in allowed_details or key in DENYLIST]
    return sorted(problems)
