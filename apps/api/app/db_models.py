from datetime import date, datetime

from sqlalchemy import BigInteger, Boolean, CHAR, CheckConstraint, Date, DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class UserAccount(Base):
    __tablename__ = "user_accounts"

    user_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(50), default="learner")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class PublicHandle(Base):
    # Random stand-in for a user, guest or Arena player id in public responses; nothing derives it from the id.
    __tablename__ = "public_handles"

    user_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    handle: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GuestRevocation(Base):
    # Every token for a revoked guest id is rejected, whenever it was issued.
    __tablename__ = "guest_revocations"

    guest_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    reason: Mapped[str] = mapped_column(String(255))
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GuestLegacyUpgrade(Base):
    # A legacy unsigned guest id is re-issued a signed token at most once.
    __tablename__ = "guest_legacy_upgrades"

    guest_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    upgraded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RateLimitCounter(Base):
    # Fixed-window counters shared by every API instance: the rate limiter and the sign-in lockout (task 1.6).
    # The key is a keyed digest, never a raw principal, email or address.
    __tablename__ = "rate_limit_counters"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    count: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[float] = mapped_column(Float, index=True)


class SecurityEvent(Base):
    # Append-only and hash-chained (plan task 1.7); see app.services.security_log. Database triggers refuse
    # UPDATE, and DELETE inside the retention period. No learner id is stored: subject and source are keyed
    # digests, so erasure has nothing to remove here.
    __tablename__ = "security_events"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    outcome: Mapped[str] = mapped_column(String(16))
    actor_role: Mapped[str] = mapped_column(String(32))
    subject_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))


class UserSession(Base):
    __tablename__ = "user_sessions"
    __table_args__ = (
        Index("ix_user_sessions_user_id_expires_at", "user_id", "expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(255), ForeignKey("user_accounts.user_id", ondelete="CASCADE"), index=True)
    session_token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Note(Base):
    __tablename__ = "notes"
    __table_args__ = (
        Index("ix_notes_user_id_lesson_slug_created_at", "user_id", "lesson_slug", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    lesson_slug: Mapped[str] = mapped_column(String(255), index=True)
    body: Mapped[str] = mapped_column(Text)
    anchor_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    anchor_value: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class QuizAttempt(Base):
    __tablename__ = "quiz_attempts"
    __table_args__ = (
        Index("ix_quiz_attempts_user_id_lesson_slug_created_at", "user_id", "lesson_slug", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    lesson_slug: Mapped[str] = mapped_column(String(255), index=True)
    score: Mapped[int] = mapped_column(Integer)
    responses: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class QAInteraction(Base):
    __tablename__ = "qa_interactions"
    __table_args__ = (
        Index("ix_qa_interactions_user_id_lesson_slug_created_at", "user_id", "lesson_slug", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    lesson_slug: Mapped[str | None] = mapped_column(String(255), nullable=True)
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    citations: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AnalyticsEvent(Base):
    __tablename__ = "analytics_events"
    __table_args__ = (
        Index("ix_analytics_events_user_id_event_type", "user_id", "event_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    event_type: Mapped[str] = mapped_column(String(100), index=True)
    lesson_slug: Mapped[str | None] = mapped_column(String(255), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PublicWebVital(Base):
    __tablename__ = "public_web_vitals"
    __table_args__ = (
        Index("ix_public_web_vitals_metric_name_created_at", "metric_name", "created_at"),
        Index("ix_public_web_vitals_path_created_at", "path", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # One row per metric id (Phase 11 design E5); the unique index keeps the name index=True gives it.
    metric_id: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    metric_name: Mapped[str] = mapped_column(String(32), index=True)
    # Nullable since Phase 11 (on PostgreSQL; core/schema_upgrades.py): a row may carry only its route template.
    path: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    value: Mapped[float] = mapped_column(Float)
    delta: Mapped[float | None] = mapped_column(Float, nullable=True)
    rating: Mapped[str] = mapped_column(String(32), index=True)
    navigation_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    connection_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    # Phase 11 (design E5, E6b): the build that sent the value, its form factor and its route template.
    build_sha: Mapped[str | None] = mapped_column(String(48), nullable=True)
    form_factor: Mapped[str | None] = mapped_column(String(8), nullable=True)
    route: Mapped[str | None] = mapped_column(String(64), nullable=True)


class SupportRequest(Base):
    __tablename__ = "support_requests"
    __table_args__ = (
        Index("ix_support_requests_request_type_created_at", "request_type", "created_at"),
        Index("ix_support_requests_email_created_at", "email", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(320), index=True)
    organization: Mapped[str | None] = mapped_column(String(255), nullable=True)
    request_type: Mapped[str] = mapped_column(String(64), index=True)
    page_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    message: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="received", index=True)
    requester_origin: Mapped[str | None] = mapped_column(String(255), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class ArenaProfile(Base):
    __tablename__ = "arena_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    player_id: Mapped[str] = mapped_column(String(255), index=True, unique=True)
    display_name: Mapped[str] = mapped_column(String(255))
    xp: Mapped[int] = mapped_column(Integer, default=0)
    matches_played: Mapped[int] = mapped_column(Integer, default=0)
    wins: Mapped[int] = mapped_column(Integer, default=0)
    skill_rating: Mapped[int] = mapped_column(Integer, default=1000)
    adaptive_level: Mapped[int] = mapped_column(Integer, default=2)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class ArenaMatchRecord(Base):
    __tablename__ = "arena_match_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    player_id: Mapped[str] = mapped_column(String(255), index=True)
    opponent_id: Mapped[str] = mapped_column(String(255), index=True)
    mode: Mapped[str] = mapped_column(String(50), index=True)
    result: Mapped[str] = mapped_column(String(50), index=True)
    score: Mapped[int] = mapped_column(Integer)
    correct_answers: Mapped[int] = mapped_column(Integer, default=0)
    total_rounds: Mapped[int] = mapped_column(Integer, default=0)
    xp_delta: Mapped[int] = mapped_column(Integer, default=0)
    difficulty_band: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BuilderRun(Base):
    __tablename__ = "builder_runs"
    __table_args__ = (
        Index("ix_builder_runs_user_id_scenario_slug", "user_id", "scenario_slug"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    scenario_slug: Mapped[str] = mapped_column(String(255), index=True)
    placements: Mapped[dict] = mapped_column(JSON)
    correct_slots: Mapped[int] = mapped_column(Integer, default=0)
    total_slots: Mapped[int] = mapped_column(Integer, default=0)
    completion_percent: Mapped[int] = mapped_column(Integer, default=0)
    points_earned: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(50), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BuilderShare(Base):
    __tablename__ = "builder_shares"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    scenario_slug: Mapped[str] = mapped_column(String(255), index=True)
    caption: Mapped[str] = mapped_column(Text)
    completion_percent: Mapped[int] = mapped_column(Integer, default=0)
    map_snapshot: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LearnerProfile(Base):
    __tablename__ = "learner_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True, unique=True)
    target_role: Mapped[str] = mapped_column(String(255), default="Quantum ML Engineer")
    weekly_goal_hours: Mapped[int] = mapped_column(Integer, default=4)
    preferred_pace: Mapped[str] = mapped_column(String(50), default="balanced")
    focus_area: Mapped[str | None] = mapped_column(String(255), nullable=True)
    self_ratings: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class LearningPulse(Base):
    __tablename__ = "learning_pulses"
    __table_args__ = (
        Index("ix_learning_pulses_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    motivation_level: Mapped[int] = mapped_column(Integer, default=3)
    focus_level: Mapped[int] = mapped_column(Integer, default=3)
    energy_level: Mapped[int] = mapped_column(Integer, default=3)
    session_minutes: Mapped[int] = mapped_column(Integer, default=25)
    today_goal: Mapped[str | None] = mapped_column(Text, nullable=True)
    blocker: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProjectSubmission(Base):
    __tablename__ = "project_submissions"
    __table_args__ = (
        Index("uq_project_submissions_user_request_key", "user_id", "request_key_sha256", unique=True),
    )

    request_key_sha256: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)
    request_body_sha256: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    project_slug: Mapped[str] = mapped_column(String(255), index=True)
    title: Mapped[str] = mapped_column(String(255))
    solution_summary: Mapped[str] = mapped_column(Text)
    implementation_notes: Mapped[str] = mapped_column(Text)
    confidence_level: Mapped[int] = mapped_column(Integer, default=3)
    status: Mapped[str] = mapped_column(String(50), index=True, default="submitted")
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    ai_feedback_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_recommendations: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class PeerReview(Base):
    __tablename__ = "peer_reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    submission_id: Mapped[int] = mapped_column(Integer, ForeignKey("project_submissions.id"), index=True)
    reviewer_user_id: Mapped[str] = mapped_column(String(255), index=True)
    rubric_scores: Mapped[dict] = mapped_column(JSON)
    overall_score: Mapped[float] = mapped_column(Float)
    feedback: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LearnerRecord(Base):
    """Authoritative materialized learner state; derived dashboard progress remains read-only."""

    __tablename__ = "learner_records"

    user_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    record_version: Mapped[int] = mapped_column(Integer, default=0)
    mastery: Mapped[dict] = mapped_column(JSON, default=dict)
    completed_items: Mapped[list] = mapped_column(JSON, default=list)
    attempt_counters: Mapped[dict] = mapped_column(JSON, default=dict)
    cursor: Mapped[dict] = mapped_column(JSON, default=dict)
    preferences: Mapped[dict] = mapped_column(JSON, default=dict)
    version_vector: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), index=True
    )


class LearnerReplica(Base):
    __tablename__ = "learner_replicas"
    __table_args__ = (UniqueConstraint("user_id", "replica_id", name="uq_learner_replica_user_replica"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    replica_id: Mapped[str] = mapped_column(String(128), index=True)
    last_logical_counter: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class LearnerRecordOperation(Base):
    __tablename__ = "learner_record_operations"
    __table_args__ = (
        UniqueConstraint("user_id", "operation_id", name="uq_learner_record_operation_user_operation"),
        Index("ix_learner_record_operations_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    operation_id: Mapped[str] = mapped_column(String(128), index=True)
    replica_id: Mapped[str] = mapped_column(String(128), index=True)
    logical_counter: Mapped[int] = mapped_column(Integer)
    causal_vector: Mapped[dict] = mapped_column(JSON, default=dict)
    operation_type: Mapped[str] = mapped_column(String(64), index=True)
    payload: Mapped[dict] = mapped_column(JSON)
    payload_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LearnerIssuedReplica(Base):
    __tablename__ = "learner_issued_replicas"

    replica_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retired: Mapped[bool] = mapped_column(Boolean, default=False)


class LearnerWriteGuard(Base):
    __tablename__ = "learner_write_guards"

    key_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    erased: Mapped[bool] = mapped_column(Boolean, default=False)
    erasure_epoch: Mapped[str | None] = mapped_column(String(32))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LearnerSubject(Base):
    __tablename__ = "learner_subjects"

    principal_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(255), unique=True)
    provider: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LearnerGuestRevocation(Base):
    __tablename__ = "learner_guest_revocations"

    credential_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LearnerClaimAudit(Base):
    __tablename__ = "learner_claim_audits"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    subject_digest: Mapped[str] = mapped_column(String(64))
    guest_digest: Mapped[str] = mapped_column(String(64))
    transferred: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LearnerConsent(Base):
    __tablename__ = "learner_consents"

    user_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    consent_class: Mapped[str] = mapped_column(String(16), primary_key=True)
    consent_version: Mapped[str] = mapped_column(String(32))
    granted: Mapped[bool] = mapped_column(Boolean)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    source: Mapped[str] = mapped_column(String(24))


class LearnerErasureAudit(Base):
    __tablename__ = "learner_erasure_audits"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    receipt_digest: Mapped[str] = mapped_column(String(64))
    table_set_digest: Mapped[str] = mapped_column(String(64))
    deleted_total: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LearnerConsentChange(Base):
    __tablename__ = "learner_consent_changes"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    consent_class: Mapped[str] = mapped_column(String(16))
    consent_version: Mapped[str] = mapped_column(String(32))
    granted: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    source: Mapped[str] = mapped_column(String(24))


class LearnerAdaptationStop(Base):
    __tablename__ = "learner_adaptation_stops"

    control_id: Mapped[str] = mapped_column(String(24), primary_key=True)
    reason: Mapped[str] = mapped_column(String(48))
    stopped_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LearnerAssessmentFact(Base):
    __tablename__ = "learner_assessment_facts"

    attempt_id: Mapped[int] = mapped_column(
        ForeignKey("quiz_attempts.id", ondelete="CASCADE"), primary_key=True, autoincrement=False,
    )
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    lesson_slug: Mapped[str] = mapped_column(String(255))
    mastery: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TutorThread(Base):
    __tablename__ = "tutor_threads"
    __table_args__ = (Index("ix_tutor_threads_user_id_updated_at", "user_id", "updated_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    title: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TutorMessage(Base):
    __tablename__ = "tutor_messages"
    __table_args__ = (Index("ix_tutor_messages_thread_id_created_at", "thread_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    thread_id: Mapped[str] = mapped_column(String(64), ForeignKey("tutor_threads.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16), index=True)
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TutorTurn(Base):
    __tablename__ = "tutor_turns"
    __table_args__ = (Index("ix_tutor_turns_thread_id_created_at", "thread_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    thread_id: Mapped[str] = mapped_column(String(64), ForeignKey("tutor_threads.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    resolved_query: Mapped[str] = mapped_column(Text)
    retrieval_mode: Mapped[str] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(128))
    model: Mapped[str] = mapped_column(String(255))
    decision: Mapped[str] = mapped_column(String(32), index=True)
    decision_reason: Mapped[str] = mapped_column(String(255))
    citations: Mapped[list] = mapped_column(JSON, default=list)
    claims: Mapped[list] = mapped_column(JSON, default=list)
    corpus_version: Mapped[str] = mapped_column(String(255))
    policy_version: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Phase 3 (spec 18.8 F12): true when the image that created the turn ledgers its delivery (TUTOR_LEDGER_ENABLED
    # on), false under the kill switch, null when an image that keeps no ledger created it (before Phase 3, or during
    # a rollback window). A turn without a ledger record is a lost record only when this is true.
    ledger_record_expected: Mapped[bool | None] = mapped_column(Boolean, nullable=True)


class TutorTurnIdempotency(Base):
    # POST /tutor/turns Idempotency-Key records (plan 7.3 "mutations carry client keys"; DI-40; Phase 3 spec 7.13). A
    # retried POST with the same key from the same caller returns response_body, the first turn's response, instead of
    # creating a second turn. The key itself is never stored: key_sha256 is its sha256, unique per caller. Past the
    # package's idempotency ttl_hours the key starts a new turn (the expired row is replaced). User-keyed, so erasure
    # deletes these rows and guest retention deletes a guest's with the rest of its data; otherwise a row lives as
    # long as the turn it answers for. The row is claimed (committed, turn_id null) before the turn runs, filled in the
    # turn's own transaction, and released if the turn fails, so two concurrent requests with one key never create
    # two turns. Every fill and release is conditional on the claim's random claim_token (and the fill on the row
    # still having no response), so a request that outlived its lease cannot fill or release another request's claim,
    # even where SQLite reuses a deleted row's id (spec 18.8 F13); AUTOINCREMENT stops that reuse as well.
    __tablename__ = "tutor_turn_idempotency"
    __table_args__ = (
        UniqueConstraint("user_id", "key_sha256", name="uq_tutor_turn_idempotency_user_key"),
        Index("ix_tutor_turn_idempotency_created_at", "created_at"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(255))
    key_sha256: Mapped[str] = mapped_column(String(64))
    request_sha256: Mapped[str] = mapped_column(String(64))
    # Null while the first request with this key is still running (a concurrent retry then gets 409).
    turn_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    response_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Random per claim (uuid4 hex). Null only on rows an unreleased Phase 3 build made before it existed.
    claim_token: Mapped[str | None] = mapped_column(String(32), nullable=True)


class TutorProviderKeyTombstone(Base):
    """Global claim on a client key. Erasing the replay binding leaves only these two fields."""

    __tablename__ = "tutor_provider_key_tombstones"

    key_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class TutorProviderAttempt(Base):
    """Restricted financial journal. The learner and response belong to the replay record."""

    __tablename__ = "tutor_provider_attempts"
    __table_args__ = (
        CheckConstraint("generation >= 1 AND reserved_micro_usd >= 0 AND reported_micro_usd >= 0", name="ck_tutor_attempt_amounts"),
        CheckConstraint("state IN ('reserved','dispatch_possible','unsent','unbilled','settled','uncertain','completed','publication_blocked')", name="ck_tutor_attempt_state"),
        CheckConstraint("slot_state IN ('held','counted','released')", name="ck_tutor_attempt_slot"),
        CheckConstraint("settlement_state IN ('held','released','actual','estimated','adjusted')", name="ck_tutor_attempt_settlement"),
        Index("ix_tutor_attempt_recovery", "state", "lease_until"),
        Index("ix_tutor_attempt_settlement", "settlement_state", "accounting_day"),
        Index("ix_tutor_attempt_deadline", "settlement_state", "deadline_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    state: Mapped[str] = mapped_column(String(24))
    generation: Mapped[int] = mapped_column(Integer)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accounting_day: Mapped[date] = mapped_column(Date)
    reserved_micro_usd: Mapped[int] = mapped_column(BigInteger)
    reported_micro_usd: Mapped[int | None] = mapped_column(BigInteger)
    slot_state: Mapped[str] = mapped_column(String(12))
    settlement_state: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    billing_key_id: Mapped[str | None] = mapped_column(String(110))
    measured_usage: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))


class TutorProviderInvoiceMonth(Base):
    """Owner's final-invoice marker, serialized with financial adjustments for the original month."""

    __tablename__ = "tutor_provider_invoice_months"
    month: Mapped[str] = mapped_column(String(7), primary_key=True)
    final_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TutorProviderDispatchPolicy(Base):
    """A single immutable cutover observed by every attempt-aware API revision."""

    __tablename__ = "tutor_provider_dispatch_policy"
    __table_args__ = (CheckConstraint("id = 1", name="ck_tutor_dispatch_policy_singleton"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    cutover_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TutorProviderReplayLink(Base):
    """Optional extension of the existing idempotency row, whose nullable body is filled at publication."""

    __tablename__ = "tutor_provider_replay_links"
    __table_args__ = (UniqueConstraint("attempt_id", name="uq_tutor_provider_replay_attempt"),)

    replay_id: Mapped[int] = mapped_column(ForeignKey("tutor_turn_idempotency.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    attempt_id: Mapped[str | None] = mapped_column(ForeignKey("tutor_provider_attempts.id"))
    principal_provider: Mapped[str] = mapped_column(String(16))
    route: Mapped[str] = mapped_column(String(32))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class TutorProviderAccountingMovement(Base):
    """The attempt and movement kind identify a single posting, including after a lost acknowledgement."""

    __tablename__ = "tutor_provider_accounting_movements"
    __table_args__ = (
        CheckConstraint("kind IN ('reserve','release','settle','estimate','adjust')", name="ck_tutor_movement_kind"),
        CheckConstraint("slot_delta IN (-1,0,1)", name="ck_tutor_movement_slot_delta"),
    )

    attempt_id: Mapped[str] = mapped_column(ForeignKey("tutor_provider_attempts.id"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(12), primary_key=True)
    micro_usd_delta: Mapped[int] = mapped_column(BigInteger)
    slot_delta: Mapped[int] = mapped_column(Integer)
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    evidence_sha256: Mapped[str | None] = mapped_column(String(64))


class CorpusSpan(Base):
    # Span identity (plan Phase 2 task 2.2): append-only and text-free, so a stored citation keeps resolving after
    # its span leaves the current corpus (AC-2-3, and AC-12-6 later). Database triggers refuse UPDATE, DELETE and
    # TRUNCATE (schema_upgrades); rows are inserted if missing on (span_id, item_version). No learner data: no
    # column names a person, so erasure and retention never touch it. Only public-plane spans can be stored.
    __tablename__ = "corpus_spans"
    __table_args__ = (
        UniqueConstraint("span_id", "item_version", name="uq_corpus_spans_span_id_item_version"),
        CheckConstraint("plane = 'public'", name="ck_corpus_spans_public_plane"),
        Index("ix_corpus_spans_legacy_key_lexical", "legacy_key_lexical"),
        Index("ix_corpus_spans_legacy_key_semantic", "legacy_key_semantic"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    span_id: Mapped[str] = mapped_column(String(80), index=True)
    scheme: Mapped[str] = mapped_column(String(16))
    item_id: Mapped[str] = mapped_column(String(255), index=True)
    item_version: Mapped[str] = mapped_column(String(64))
    item_kind: Mapped[str] = mapped_column(String(16))
    plane: Mapped[str] = mapped_column(String(16), default="public")
    section_ordinal: Mapped[int] = mapped_column(Integer)
    char_start: Mapped[int] = mapped_column(Integer)
    char_end: Mapped[int] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(String(64))
    source_title_hash: Mapped[str] = mapped_column(String(64))
    section_title_hash: Mapped[str] = mapped_column(String(64))
    legacy_key_lexical: Mapped[str] = mapped_column(String(64))
    legacy_key_semantic: Mapped[str] = mapped_column(String(64))
    corpus_version_first_seen: Mapped[str] = mapped_column(String(64))
    registered_by: Mapped[str] = mapped_column(String(32))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResponseLedgerRecord(Base):
    # Append-only, hash-chained provenance record of every tutor response (plan task 3.8, 7.5; R-22). No user id and
    # no learner text: the learner link is tutor_turns (user-keyed, erasable), so after erasure a row stays but is
    # unlinkable. No foreign key to any tutor table, so erasure never reaches it. Triggers refuse UPDATE, DELETE and
    # TRUNCATE (schema_upgrades); an insert must extend the chain. See app.services.ledger.
    __tablename__ = "response_ledger"
    __table_args__ = (
        UniqueConstraint("response_id", name="uq_response_ledger_response_id"),
        CheckConstraint("delivery IN ('shadow', 'delivered', 'legacy')", name="ck_response_ledger_delivery"),
        CheckConstraint("decision IN ('answer', 'abstain')", name="ck_response_ledger_decision"),
        Index("ix_response_ledger_shadowed_response_id", "shadowed_response_id"),
        Index("ix_response_ledger_created_at", "created_at"),
    )

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    response_id: Mapped[str] = mapped_column(String(64))
    delivery: Mapped[str] = mapped_column(String(16))
    decision: Mapped[str] = mapped_column(String(16))
    shadowed_response_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_set_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    entry_schema: Mapped[str] = mapped_column(String(32))
    # The canonical JSON of the LedgerEntry: exactly the bytes entry_sha256 hashes (TEXT, so no driver re-encodes it).
    entry: Mapped[str] = mapped_column(Text)
    entry_sha256: Mapped[str] = mapped_column(String(64))
    prev_hash: Mapped[str] = mapped_column(String(64))
    record_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResponseLedgerHead(Base):
    # The chain head, locked with SELECT ... FOR UPDATE by every append so the chain stays linear, and compared with
    # the last record so a truncated tail is detected. A trigger lets it move forward only, one record at a time.
    __tablename__ = "response_ledger_head"

    chain: Mapped[str] = mapped_column(String(32), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer)
    record_hash: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # When the chain began (informational): written by the first append, never changed by the trigger's rules. It
    # decides nothing about coverage: start-up writes no head, and whether a turn without a record is a lost record is
    # the turn's own ledger_record_expected (ledger.ledger_started_at). Null only on a head written before the column
    # existed (a development database).
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GatewayBudgetDay(Base):
    # The model gateway's spend per registry and UTC day, shared by every API instance and worker (plan Phase 5 task
    # 5.10 "daily budget hard stop"; app.gateway.controls.DatabaseBudget). No learner data: a registry name, a date and
    # counts.
    __tablename__ = "gateway_budget_days"

    registry: Mapped[str] = mapped_column(String(32), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    spent: Mapped[int] = mapped_column(Integer)
    alerted: Mapped[bool] = mapped_column(Boolean)
    # Phase 11 (design E5, E22): whether the day's cap was reached. Nullable: rows an earlier image wrote read NULL,
    # which the code reads as false.
    exhausted: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)


class GatewayBudgetWindow(Base):
    # The model gateway's spend per registry, scope and window (Phase 11 design E5, E22: the provider-day and month
    # caps), shared by every API instance and worker like gateway_budget_days. No learner data: a registry name, a
    # scope (a provider, or the registry itself), a window key and counts.
    __tablename__ = "gateway_budget_windows"

    registry: Mapped[str] = mapped_column(String(32), primary_key=True)
    scope: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_key: Mapped[str] = mapped_column(String(16), primary_key=True)
    spent: Mapped[int] = mapped_column(Integer)
    alerted: Mapped[bool] = mapped_column(Boolean)
    exhausted: Mapped[bool] = mapped_column(Boolean, default=False)


class GatewayStop(Base):
    # The model gateway's durable stop per registry, shared by every instance (plan Phase 5 L "Stop on a payload
    # violation, secret in logs or budget breach."; app.gateway.controls.DatabaseStopStore): the first stop guard to
    # fire writes its reason, and only an operator clears it (python -m app.workers.gateway_stop --clear).
    __tablename__ = "gateway_stops"

    registry: Mapped[str] = mapped_column(String(32), primary_key=True)
    reason: Mapped[str] = mapped_column(String(32))
    stopped_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EvidentialCacheEntry(Base):
    # The evidential cache shared by every API instance (plan 5.7 "Shared cache holds evidential outputs only", 7.5;
    # app.services.v2_panel.cache.DatabaseEvidentialCache): claim plans and verdicts only. The key is a keyed digest of
    # the cache key (itself a hash of hashes), the value the canonical JSON of a ClaimPlan or an AdapterVerdict. No
    # learner identifier, thread, turn or response id, rendered text or learner text; used_at orders the eviction.
    __tablename__ = "evidential_cache_entries"

    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    used_at: Mapped[float] = mapped_column(Float, index=True)


# ------------------------------------------------------------------------------- V3 audit and adjudication (Phase 6)
# docs/architecture/phase6-implementation-spec.md section 8; app.services.v3. No table here holds a learner identifier,
# learner text or a private-plane span, except the two user-keyed tables (v3_claims, v3_flags), whose user_id the
# metadata-driven erasure removes (app.services.erasure). Response and reviewer ids appear only as keyed digests.


class V3QueueItem(Base):
    # One V3 queue item per (ledger record, claim) or per record (claim_key ""): its triggers and reasons, its priority
    # (severity x exposure x (1 - K)), whether it holds its claim (X1) and its workflow state. Items are never deleted
    # (triggers refuse DELETE and TRUNCATE) and move forward only (an UPDATE that rewrites an identity column or the
    # double-review selection, resets a closing column, lowers the exposure or round, clears held, drops a trigger,
    # reason or EHMF type, or moves state backwards is refused): an item's holds and F_i outlive any switch (plan Phase 6
    # L). Ids, digests, enumerations and numbers only.
    __tablename__ = "v3_queue_items"
    __table_args__ = (
        UniqueConstraint("ledger_seq", "claim_key", name="uq_v3_queue_items_subject"),
        CheckConstraint("subject IN ('claim', 'response')", name="ck_v3_queue_items_subject"),
        CheckConstraint("state IN ('queued', 'adjudicated', 'applied')", name="ck_v3_queue_items_state"),
        Index("ix_v3_queue_items_state_priority", "state", "priority"),
        Index("ix_v3_queue_items_enqueued_at", "enqueued_at"),
        Index("ix_v3_queue_items_closed_at", "closed_at"),
    )

    item_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    ledger_seq: Mapped[int] = mapped_column(Integer)
    claim_key: Mapped[str] = mapped_column(String(48))
    subject: Mapped[str] = mapped_column(String(16))
    record_kind: Mapped[str] = mapped_column(String(16))
    response_digest: Mapped[str] = mapped_column(String(32))
    triggers: Mapped[str] = mapped_column(String(32))
    reasons: Mapped[str] = mapped_column(String(128))
    ehmf_types: Mapped[str] = mapped_column(String(16))
    held: Mapped[bool] = mapped_column(Boolean)
    severity: Mapped[float] = mapped_column(Float)
    exposure: Mapped[int] = mapped_column(Integer)
    k: Mapped[float] = mapped_column(Float)
    priority: Mapped[float] = mapped_column(Float)
    state: Mapped[str] = mapped_column(String(16))
    review_round: Mapped[int] = mapped_column(Integer)
    double_review: Mapped[bool] = mapped_column(Boolean)
    enqueued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    final_gold_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_by_digest: Mapped[str | None] = mapped_column(String(32), nullable=True)
    applied_client_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    package_version: Mapped[str] = mapped_column(String(32))
    package_sha256: Mapped[str] = mapped_column(String(64))


class V3Claim(Base):
    # A reviewer's lease on one review round of an item, kept as that round's record once adjudicated. User-keyed:
    # erasure deletes a reviewer's leases (the item reads queued again) and round records. No foreign key (the erasure
    # tests seed every user-keyed table on its own).
    __tablename__ = "v3_claims"
    __table_args__ = (
        UniqueConstraint("item_id", "review_round", name="uq_v3_claims_item_round"),
        Index("ix_v3_claims_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_id: Mapped[str] = mapped_column(String(32))
    review_round: Mapped[int] = mapped_column(Integer)
    user_id: Mapped[str] = mapped_column(String(255))
    claimed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    adjudicated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class V3Draw(Base):
    # The audit draw's record of every learner delivery the scan considered, once (primary key: its ledger seq): the
    # rate used, whether an X5 window was open, and the record's claim-set key (exposure). Append-only.
    __tablename__ = "v3_draws"
    __table_args__ = (
        Index("ix_v3_draws_delivered_at", "delivered_at"),
        Index("ix_v3_draws_claim_set_key", "claim_set_key"),
    )

    ledger_seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    delivered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claim_set_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rate_numerator: Mapped[int] = mapped_column(Integer)
    rate_denominator: Mapped[int] = mapped_column(Integer)
    x5_active: Mapped[bool] = mapped_column(Boolean)
    drawn: Mapped[str | None] = mapped_column(String(2), nullable=True)
    rule: Mapped[str] = mapped_column(String(48))
    package_sha256: Mapped[str] = mapped_column(String(64))
    considered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class V3GoldLabelRecord(Base):
    # The gold store: one row per adjudication round, append-only and hash-chained like the response ledger (plan 7.4
    # AuditEvent {prev_hash, hash, actor_role, action, payload_digest}; R-22). entry is the canonical JSON of a GoldLabel
    # (claim and span ids, text hashes, enumerations, keyed digests), entry_sha256 its payload digest. Triggers refuse
    # UPDATE, DELETE and TRUNCATE and an insert that does not extend the chain. reviewer_digest is a keyed digest, never a
    # user id: the store must outlive an erasure (DI-99).
    __tablename__ = "v3_gold_labels"
    __table_args__ = (
        UniqueConstraint("item_id", "review_round", name="uq_v3_gold_labels_item_round"),
        Index("ix_v3_gold_labels_item_id", "item_id"),
        Index("ix_v3_gold_labels_reviewer_digest", "reviewer_digest"),
    )

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    item_id: Mapped[str] = mapped_column(String(32))
    review_round: Mapped[int] = mapped_column(Integer)
    actor_role: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(16))
    reviewer_digest: Mapped[str] = mapped_column(String(32))
    entry: Mapped[str] = mapped_column(Text)
    entry_sha256: Mapped[str] = mapped_column(String(64))
    prev_hash: Mapped[str] = mapped_column(String(64))
    record_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class V3Event(Base):
    # X5 events: a model-version change or a CUSUM alarm (app.services.v3.events), each opening a window of raised audit
    # rate over the next window_deliveries learner deliveries after from_ledger_seq. Append-only.
    __tablename__ = "v3_events"
    __table_args__ = (CheckConstraint("kind IN ('model_change', 'cusum_alarm')", name="ck_v3_events_kind"),)

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16))
    payload: Mapped[str] = mapped_column(Text)
    from_ledger_seq: Mapped[int] = mapped_column(Integer)
    window_deliveries: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EhmfStop(Base):
    # Phase 7 (spec 4.10, 8): one row per EHMF rising-A/B stop, the change of configuration version it follows and the
    # counts that fired it. scan.open_windows reads it as an X5-like window of raised audit rate from detected_seq, and
    # /ready reports "revert required" from the latest row. Append-only; no learner identifier.
    __tablename__ = "ehmf_stops"
    __table_args__ = (
        UniqueConstraint("from_config_version", "to_config_version", "change_seq", name="uq_ehmf_stops_change"),
        Index("ix_ehmf_stops_to_config_version", "to_config_version"),
    )

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    from_config_version: Mapped[str] = mapped_column(String(32))
    to_config_version: Mapped[str] = mapped_column(String(32))
    change_seq: Mapped[int] = mapped_column(Integer)
    detected_seq: Mapped[int] = mapped_column(Integer)
    before_claims: Mapped[int] = mapped_column(Integer)
    before_ab: Mapped[int] = mapped_column(Integer)
    after_claims: Mapped[int] = mapped_column(Integer)
    after_ab: Mapped[int] = mapped_column(Integer)
    window_deliveries: Mapped[int] = mapped_column(Integer)
    package_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class V3ModelVersion(Base):
    # Every model version the scan has seen per model key (registry and records), so a version change is an X5 event.
    # Append-only; model ids and versions only.
    __tablename__ = "v3_model_versions"
    __table_args__ = (Index("ix_v3_model_versions_model_key", "model_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    model_key: Mapped[str] = mapped_column(String(255))
    model_version: Mapped[str] = mapped_column(String(255))
    first_seen_seq: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(16))
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class V3Flag(Base):
    # A learner's "looks wrong" flag on their own tutor turn's ledger record (X3; development only until DI-97).
    # User-keyed: erasure and guest retention delete it; F_i lives on the X3 item, which holds no learner id.
    __tablename__ = "v3_flags"
    __table_args__ = (
        UniqueConstraint("user_id", "ledger_seq", name="uq_v3_flags_user_record"),
        Index("ix_v3_flags_user_id", "user_id"),
        Index("ix_v3_flags_ledger_seq", "ledger_seq"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(255))
    ledger_seq: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class V3Scan(Base):
    # One row per V3 scan: the ledger range it read (the next scan starts after the largest to_seq) and its counts.
    # Append-only.
    __tablename__ = "v3_scans"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    from_seq: Mapped[int] = mapped_column(Integer)
    to_seq: Mapped[int] = mapped_column(Integer)
    records: Mapped[int] = mapped_column(Integer)
    deliveries: Mapped[int] = mapped_column(Integer)
    drawn_x6: Mapped[int] = mapped_column(Integer)
    drawn_x5: Mapped[int] = mapped_column(Integer)
    items_created: Mapped[int] = mapped_column(Integer)
    items_updated: Mapped[int] = mapped_column(Integer)
    model_changes: Mapped[int] = mapped_column(Integer)
    unparsed: Mapped[int] = mapped_column(Integer)
    package_version: Mapped[str] = mapped_column(String(32))
    package_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# Phase 9 (verified-trust ranking; docs/architecture/phase9-implementation-spec.md 8). No table holds a learner identifier,
# learner text or a foreign key to a user-keyed table, so erasure (plan 10.3) never reaches them.
RANKING_EVENT_KINDS_SQL = ", ".join(
    f"'{kind}'" for kind in ("config", "availability", "model_seen", "model_change", "commission", "recommission_pass", "recommission_fail",
                             "outcome", "skipped", "feedback", "hold_release", "tick", "select", "batch", "promote", "demote", "alarm",
                             "hold", "checkpoint", "stop", "clear_stop"))


class RankingEvent(Base):
    # The append-only, hash-chained ranking event log (app.services.ranking.scan): the controller's inputs, the events
    # they derived, and the checkpoint, stop and clear_stop control rows. sha256 = sha256(prev_sha256|kind|payload)
    # (ranking-chain-v1); observed_at is outside the hash. Triggers refuse UPDATE and DELETE (and TRUNCATE on PostgreSQL).
    __tablename__ = "ranking_events"
    __table_args__ = (
        CheckConstraint(f"kind IN ({RANKING_EVENT_KINDS_SQL})", name="ck_ranking_events_kind"),
        UniqueConstraint("input_key", name="uq_ranking_events_input"),
        UniqueConstraint("context_key", "batch_seq", name="uq_ranking_events_batch"),
        Index("ix_ranking_events_kind", "kind"),
        Index("ix_ranking_events_ledger_seq", "ledger_seq"),
    )

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(24))
    context_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    model_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    ledger_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    batch_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    input_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload: Mapped[str] = mapped_column(Text)
    prev_sha256: Mapped[str] = mapped_column(String(64))
    sha256: Mapped[str] = mapped_column(String(64))
    v3_event_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str | None] = mapped_column(String(32), nullable=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RankingScan(Base):
    # One row per ranking scan: the ledger range it read (the next scan starts after the largest to_seq) and its counts.
    # Append-only.
    __tablename__ = "ranking_scans"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    from_seq: Mapped[int] = mapped_column(Integer)
    to_seq: Mapped[int] = mapped_column(Integer)
    records: Mapped[int] = mapped_column(Integer)
    outcomes: Mapped[int] = mapped_column(Integer)
    skipped: Mapped[int] = mapped_column(Integer)
    batches: Mapped[int] = mapped_column(Integer)
    alarms: Mapped[int] = mapped_column(Integer)
    fallbacks: Mapped[int] = mapped_column(Integer)
    package_version: Mapped[str] = mapped_column(String(32))
    package_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RankingState(Base):
    # The derived state cache: "_state" holds the canonical controller state (the replay must reproduce it byte for byte);
    # "<model>|<context>" rows are a queryable copy of each model's state in each context. Rewritten by every scan.
    __tablename__ = "ranking_states"

    state_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    updated_event_seq: Mapped[int] = mapped_column(Integer)


class RankingIncumbent(Base):
    # The derived incumbent per context (a copy of the state's), rewritten by every scan.
    __tablename__ = "ranking_incumbents"

    context_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    model_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    since_event_seq: Mapped[int] = mapped_column(Integer)
