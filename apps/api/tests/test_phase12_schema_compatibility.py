"""Run the incumbent SQL projection on the migrated candidate schema, on each database leg."""

from hashlib import sha256
import json

from sqlalchemy import column, insert, select, table, text, update

# Extracted from 739bf96dfac62c6f53571a4f30ad48a1e6446edd:apps/api/app/db_models.py,
# Git blob 319bb692f37fb4324d1b01c748443b33e6623752. Names only, independent of candidate metadata.
INCUMBENT_COLUMNS = {
    "analytics_events": "created_at event_type id lesson_slug payload user_id",
    "arena_match_records": "correct_answers created_at difficulty_band id mode opponent_id player_id result score total_rounds xp_delta",
    "arena_profiles": "adaptive_level created_at display_name id matches_played player_id skill_rating updated_at wins xp",
    "builder_runs": "completion_percent correct_slots created_at id placements points_earned scenario_slug status total_slots user_id",
    "builder_shares": "caption completion_percent created_at id map_snapshot scenario_slug user_id",
    "corpus_spans": "char_end char_start content_hash corpus_version_first_seen first_seen_at id item_id item_kind item_version legacy_key_lexical legacy_key_semantic plane registered_by scheme section_ordinal section_title_hash source_title_hash span_id",
    "ehmf_stops": "after_ab after_claims before_ab before_claims change_seq created_at detected_seq from_config_version package_sha256 seq to_config_version window_deliveries",
    "evidential_cache_entries": "key kind used_at value",
    "gateway_budget_days": "alerted day exhausted registry spent",
    "gateway_budget_windows": "alerted exhausted registry scope spent window_key",
    "gateway_stops": "reason registry stopped_at",
    "guest_legacy_upgrades": "guest_id upgraded_at",
    "guest_revocations": "guest_id reason revoked_at",
    "learner_adaptation_stops": "control_id reason stopped_at",
    "learner_assessment_facts": "attempt_id created_at lesson_slug mastery user_id",
    "learner_claim_audits": "created_at guest_digest id subject_digest transferred",
    "learner_consent_changes": "consent_class consent_version created_at granted id source user_id",
    "learner_consents": "consent_class consent_version granted source updated_at user_id",
    "learner_erasure_audits": "created_at deleted_total id receipt_digest table_set_digest",
    "learner_guest_revocations": "credential_digest revoked_at",
    "learner_issued_replicas": "created_at last_used_at replica_id retired user_id",
    "learner_profiles": "created_at focus_area id preferred_pace self_ratings target_role updated_at user_id weekly_goal_hours",
    "learner_record_operations": "causal_vector created_at id logical_counter operation_id operation_type payload payload_hash replica_id user_id",
    "learner_records": "attempt_counters completed_items created_at cursor mastery preferences record_version updated_at user_id version_vector",
    "learner_replicas": "created_at id last_logical_counter last_seen_at replica_id user_id",
    "learner_subjects": "created_at principal_digest provider user_id",
    "learner_write_guards": "erased erasure_epoch key_digest last_used_at",
    "learning_pulses": "blocker created_at energy_level focus_level id motivation_level session_minutes today_goal user_id",
    "notes": "anchor_type anchor_value body created_at id lesson_slug user_id",
    "peer_reviews": "created_at feedback id overall_score reviewer_user_id rubric_scores submission_id",
    "project_submissions": "ai_feedback_summary ai_recommendations confidence_level created_at id implementation_notes is_deleted project_slug solution_summary status title updated_at user_id",
    "public_handles": "created_at handle user_id",
    "public_web_vitals": "build_sha connection_type created_at delta form_factor id metric_id metric_name navigation_type path rating route user_agent value",
    "qa_interactions": "answer citations created_at id lesson_slug question user_id",
    "quiz_attempts": "created_at id lesson_slug responses score user_id",
    "ranking_events": "batch_seq context_key input_key kind ledger_seq model_key note observed_at payload prev_sha256 seq sha256 v3_event_seq",
    "ranking_incumbents": "context_key model_key since_event_seq",
    "ranking_scans": "alarms batches created_at fallbacks from_seq outcomes package_sha256 package_version records seq skipped to_seq",
    "ranking_states": "payload sha256 state_key updated_event_seq",
    "rate_limit_counters": "count expires_at key",
    "response_ledger": "claim_set_hash created_at decision delivery entry entry_schema entry_sha256 prev_hash record_hash response_id seq shadowed_response_id",
    "response_ledger_head": "chain record_hash seq started_at updated_at",
    "security_events": "actor_role created_at details event_type hash outcome prev_hash seq source_digest subject_digest",
    "support_requests": "created_at email id message name organization page_url request_type requester_origin status user_agent",
    "tutor_messages": "content created_at id role thread_id",
    "tutor_provider_accounting_movements": "attempt_id evidence_sha256 kind micro_usd_delta posted_at slot_delta",
    "tutor_provider_attempts": "accounting_day billing_key_id created_at deadline_at dispatched_at generation id lease_until measured_usage reported_micro_usd reserved_micro_usd settlement_state slot_state state updated_at",
    "tutor_provider_dispatch_policy": "cutover_at id",
    "tutor_provider_invoice_months": "final_at month",
    "tutor_provider_key_tombstones": "expires_at key_sha256",
    "tutor_provider_replay_links": "attempt_id expires_at lease_until principal_provider replay_id route",
    "tutor_threads": "created_at id title updated_at user_id",
    "tutor_turn_idempotency": "claim_token created_at id key_sha256 request_sha256 response_body turn_id user_id",
    "tutor_turns": "citations claims corpus_version created_at decision decision_reason id ledger_record_expected model policy_version provider resolved_query retrieval_mode thread_id user_id",
    "user_accounts": "created_at email password_hash role updated_at user_id",
    "user_sessions": "created_at expires_at id session_token_hash user_id",
    "v3_claims": "adjudicated_at claimed_at id item_id lease_expires_at review_round user_id",
    "v3_draws": "claim_set_key considered_at delivered_at drawn ledger_seq package_sha256 rate_denominator rate_numerator rule x5_active",
    "v3_events": "created_at from_ledger_seq kind payload seq window_deliveries",
    "v3_flags": "created_at id ledger_seq user_id",
    "v3_gold_labels": "action actor_role created_at entry entry_sha256 item_id prev_hash record_hash review_round reviewer_digest seq",
    "v3_model_versions": "first_seen_seq id model_key model_version seen_at source",
    "v3_queue_items": "applied_at applied_by_digest applied_client_key claim_key closed_at double_review ehmf_types enqueued_at exposure final_gold_seq held item_id k ledger_seq package_sha256 package_version priority reasons record_kind response_digest review_round severity state subject triggers",
    "v3_scans": "created_at deliveries drawn_x5 drawn_x6 from_seq items_created items_updated model_changes package_sha256 package_version records seq to_seq unparsed",
}
PROJECTION_SHA256 = "b0fef6e5fb16e817d2b5a3ae77c1b1210700b8121d78263c498192034b746392"


def test_phase12_incumbent_table_and_column_projection_is_frozen():
    projection = {name: names.split() for name, names in INCUMBENT_COLUMNS.items()}
    encoded = json.dumps(projection, sort_keys=True, separators=(",", ":")).encode()
    assert sha256(encoded).hexdigest() == PROJECTION_SHA256
    assert len(projection) == 64 and sum(map(len, projection.values())) == 477


def test_phase12_loading_the_schema_rehearsal_does_not_bind_an_application_database(tmp_path):
    import os
    from pathlib import Path
    import subprocess
    import sys
    from scripts.phase12_harness_db import in_memory_child_environment

    path = Path(__file__).resolve()
    check = (
        "import runpy, sys\n"
        "sys.path[:0] = sys.argv[2:]\n"
        "from phase12_harness_db import prepare_or_exit\n"
        "prepare_or_exit()\n"
        "runpy.run_path(sys.argv[1])\n"
        "assert 'app.core.db' not in sys.modules, 'database bound before pytest selected its disposable database'\n"
    )
    environment = in_memory_child_environment(os.environ)
    scripts = path.parents[3] / "scripts"
    result = subprocess.run([sys.executable, "-I", "-B", "-c", check, str(path), str(path.parent), str(path.parents[1]), str(scripts)],
                            cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr[-500:]


def test_phase12_incumbent_reads_and_writes_survive_the_real_forward_migration(fresh_database_url):
    from app.core.db import Base
    from app.services.ledger import SCHEMA_REVISION
    from scripts.check_schema_window import history_fingerprint, migration_sources
    from test_response_ledger_migrations import PHASE11_REVISION, SLICE_A_TABLES, _alembic, fresh_sessions

    _, engine = fresh_sessions(fresh_database_url)
    counters = table("rate_limit_counters", *(column(k) for k in INCUMBENT_COLUMNS["rate_limit_counters"].split()))
    try:
        # As in the shipped migration runbook rehearsal, start at the preceding operations stamp.
        # The Slice A tables are absent until the real forward DDL runs.
        Base.metadata.drop_all(engine, tables=[Base.metadata.tables[k] for k in sorted(SLICE_A_TABLES)])
        with engine.begin() as conn:
            conn.execute(insert(counters).values(key="old-request", count=1, expires_at=100.0))
        for args in (("stamp", PHASE11_REVISION), ("upgrade", "head"), ("check",)):
            command = _alembic(fresh_database_url, *args)
            assert command.returncode == 0, (args, command.stderr[-1000:])
        expected = history_fingerprint(migration_sources())["head"]
        with engine.begin() as conn:
            assert conn.scalar(text("SELECT version_num FROM alembic_version")) == expected == SCHEMA_REVISION
            for name, names in INCUMBENT_COLUMNS.items():
                previous_table = table(name, *(column(k) for k in names.split()))
                conn.execute(select(previous_table).limit(0)).close()
            assert conn.scalar(select(counters.c.count).where(counters.c.key == "old-request")) == 1
            conn.execute(update(counters).where(counters.c.key == "old-request").values(count=counters.c.count + 1))
            conn.execute(insert(counters).values(key="same-writer-after-upgrade", count=3, expires_at=200.0))
            assert dict(conn.execute(select(counters.c.key, counters.c.count)).all()) == {
                "old-request": 2, "same-writer-after-upgrade": 3,
            }
    finally:
        engine.dispose()


def test_phase12_old_writer_omits_new_columns_after_a_checked_expansion(fresh_database_url):
    import inspect
    from textwrap import dedent
    from alembic import op
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    import sqlalchemy as sa
    from app.services.rollout.schema_window import check_schema_window, history_fingerprint

    def upgrade():
        op.create_table("added_table", sa.Column("id", sa.Integer, primary_key=True))
        op.add_column("legacy_counts", sa.Column("optional_note", sa.String(20), nullable=True))
        op.add_column("legacy_counts", sa.Column("new_count", sa.Integer, nullable=False, server_default="0"))
        op.create_index("ix_new_count", "legacy_counts", ["new_count"], unique=False)

    # The exact upgrade body checked statically also runs through Alembic on this leg's database.
    baseline = {"old.py": "revision='old'\ndown_revision=None\ndef upgrade(): pass\n"}
    expansion = "from alembic import op\nimport sqlalchemy as sa\nrevision='new'\ndown_revision='old'\n"
    sources = {**baseline, "new.py": expansion + dedent(inspect.getsource(upgrade))}
    pin = history_fingerprint(baseline)["sha256"]
    assert not check_schema_window(sources, incumbent="old", incumbent_fingerprint=pin, candidate="new")["problems"]
    engine = sa.create_engine(fresh_database_url)
    try:
        with engine.begin() as connection:
            old_table = sa.Table("legacy_counts", sa.MetaData(), sa.Column("id", sa.Integer, primary_key=True))
            old_table.create(connection)
            connection.execute(old_table.insert().values(id=1))
            with Operations.context(MigrationContext.configure(connection)):
                upgrade()
            connection.execute(old_table.insert().values(id=2))
            assert connection.scalars(select(old_table.c.id).order_by(old_table.c.id)).all() == [1, 2]
            assert connection.execute(text("SELECT optional_note, new_count FROM legacy_counts ORDER BY id")).all() == [
                (None, 0), (None, 0),
            ]
    finally:
        engine.dispose()
