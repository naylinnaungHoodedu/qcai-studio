from datetime import datetime
import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.core.exception_text import SettingRefused
from app.core.log_redaction import refusal_printed


SOURCE_DOCUMENT_NAMES = [
    "Quantum Computing AI Research Synthesis 2026.docx",
    "Analyzing Quantum Computing and AI Paper 2025.docx",
    "Quantum Computing and Artificial Intelligence Industry Use Cases.docx",
    "Module2_Routing, Graph Shrinking, and Logistics under Hardware Constraints.docx",
    "Module3_Quantum Vision, GNN, and Few-Shot Hybrid Architectures.docx",
    "Module4_Expressive Bottlenecks Compression, Language, and Explanation.docx",
    "Module6_From Algorithmic Novelty to Sustainable Hybrid Systems.docx",
    "Introduction_to_Hardware-Constrained_Learning_for_Quantum_Computing_and_Artificial_Intelligence.docx",
    "Hardware-Constrained_Learning_for_Quantum_Computing_and_Artificial_Intelligence_Models.docx",
    "Intermediate_Quantum_Programming_for_Hardware-Constrained_Learning_for_Quantum_Computing_and_Artificial_Intelligence.docx",
    "Advanced_Programming_and_Software_Development_for_Hardware-Constrained_Learning_for_Quantum_Computing_and_Artificial_Intelligence.docx",
    "Quantum_Finance_Programming_and_Optimization_for_Hardware-Constrained_Learning_for_Quantum_Computing_and_Artificial_Intelligence.docx",
]

SOURCE_VIDEO_NAMES = [
    "Quantum Computing and Artificial Intelligence 2025.mp4",
    "Quantum Computing and Artificial Intelligence 2026.mp4",
    "Industry Use Cases.mp4",
    "Module2_Routing, Graph Shrinking, and Logistics under Hardware Constraints.mp4",
    "Module3_Quantum Vision, GNN, and Few-Shot Hybrid Architectures.mp4",
    "Module4_Expressive Bottlenecks Compression, Language, and Explanation.mp4",
    "Module6_From Algorithmic Novelty to Sustainable Hybrid Systems.mp4",
    "Introduction_to_Hardware-Constrained_Learning_for_Quantum_Computing_and_Artificial_Intelligence.mp4",
    "The Hardware-First Imperative in Quantum Machine LearningHardware-Constrained_Learning_for_Quantum_Computing_and_Artificial_Intelligence_Models.mp4",
    "Intermediate_Quantum_Programming_for_Hardware-Constrained_Learning_for_Quantum_Computing_and_Artificial_Intelligence.mp4",
    "Advanced_Programming_and_Software_Development_for_Hardware-Constrained_Learning_for_Quantum_Computing_and_Artificial_Intelligence.mp4",
    "Quantum_Finance_Programming_and_Optimization_for_Hardware-Constrained_Learning_for_Quantum_Computing_and_Artificial_Intelligence.mp4",
]
# Videos that exist only in the private media store (V-1, P2-12-D-15): never in the repository, the image or Git LFS. They
# are the three 15-minute documentaries V13-V15; the manifest carries them from corpus/public/media_provenance.json.
# SOURCE_VIDEO_NAMES keeps its meaning (the 12 Git LFS files of the checkout).
MEDIA_STORE_VIDEO_NAMES = [
    "QC_AI_2026_Workshop_Proceedings_15minutes.mp4",
    "QC_AI_2025_Workshop_Proceedings_15minutes.mp4",
    "Quantum_AI_Industry_Use_Cases_15minutes.mp4",
]
ALL_VIDEO_NAMES = [*SOURCE_VIDEO_NAMES, *MEDIA_STORE_VIDEO_NAMES]
SQLITE_URL_PREFIX = "sqlite:///"
# Signs guest tokens in development and tests only; every other environment must set GUEST_TOKEN_SECRET.
# The frontend's guest-session.ts falls back to the same value outside production.
DEVELOPMENT_GUEST_TOKEN_SECRET = "qcai-development-only-guest-token-secret"
API_ROOT = Path(__file__).resolve().parents[2]


def normalize_sqlite_database_url(database_url: str) -> str:
    if not database_url.startswith(SQLITE_URL_PREFIX):
        return database_url

    sqlite_path = database_url[len(SQLITE_URL_PREFIX) :]
    if sqlite_path in {"", ":memory:"}:
        return database_url
    if sqlite_path.startswith("/") or (len(sqlite_path) >= 2 and sqlite_path[1] == ":"):
        return database_url

    normalized_path = (API_ROOT / sqlite_path).resolve()
    return f"{SQLITE_URL_PREFIX}{normalized_path.as_posix()}"

class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "QC+AI Learning API"
    # The commit the running image was built from (Dockerfile ARG GIT_SHA); "unknown" outside a built image.
    git_sha: str = "unknown"
    environment: str = "development"
    site_url: str | None = None
    database_url: str = "sqlite:///./qcai_dev.db"
    enable_demo_auth: bool | None = None
    cloud_sql_connection_name: str | None = None
    cloud_sql_ip_type: str = "PUBLIC"
    # No provider setting exists. The Phase 2 semantic backend's embedding model, its pinned version, caps and cost are
    # package v4's gateway.embeddings (app.gateway.embeddings; Phase 5 spec 4.19), and its key, OPENAI_API_KEY, is no
    # setting: the gateway's secret store reads it from the process environment per call (plan 7.1: the gateway is the
    # sole holder of provider credentials). The retired chat-provider settings (app.gateway.retired.
    # RETIRED_PROVIDER_SETTINGS) are ignored and named at start-up; OPENAI_EMBEDDING_MODEL and
    # OPENAI_EMBEDDING_MODEL_VERSION are no settings either (Settings ignore unknown keys).
    auth0_domain: str | None = None
    auth0_audience: str | None = None
    pinecone_api_key: str | None = None
    pinecone_index: str | None = None
    pinecone_namespace: str = "qcai-course"
    pinecone_upsert_batch_size: int = 32
    auth_register_rate_limit: str = "5/minute"
    auth_login_rate_limit: str = "10/minute"
    qa_ask_rate_limit: str = "5/minute"
    assistant_chat_rate_limit: str = "8/minute"
    search_rate_limit: str = "10/minute"
    support_request_rate_limit: str = "5/hour"
    public_web_vitals_rate_limit: str = "120/minute"
    # The anonymous budget read (GET /analytics/public-web-vitals/budget, Phase 11 design E6d), per client address: each
    # request runs up to 1 + 6 x (1 + days) bounded reads, so it is limited like the other public routes.
    public_web_vitals_budget_rate_limit: str = "30/minute"
    # Rate-limit counters (task 1.6, Decision P1-D-06): "database" shares them across API instances; "memory"
    # keeps them per process, the rollback. Outside development "memory" is refused unless RATE_LIMIT_STORAGE_OVERRIDE
    # is also set (Phase 11 design E22e, below).
    rate_limit_storage: Literal["database", "memory"] = "database"
    # How many X-Forwarded-For entries, counted from the right, the platform's own front end appends.
    client_address_hops: int = Field(default=1, ge=1, le=5)
    # Sign-in lockout: this many failed sign-ins for one email within the window lock it for the rest of it.
    auth_lockout_failures: int = Field(default=5, ge=1)
    auth_lockout_window_seconds: int = Field(default=900, ge=60)
    api_base_url: str | None = None
    source_assets_root: str | None = None
    corpus_manifest_path: str | None = None
    enforce_corpus_governance: bool | None = None
    grounding_policy_version: str = "cs595-v1"
    arena_enabled: bool | None = None
    arena_ticket_rate_limit: str = "10/minute"
    guest_token_secret: str | None = None
    guest_token_previous_secret: str | None = None
    # Legacy guest-id migration window (plan L1108-1110): closed unless an end time is set.
    guest_legacy_upgrade_until: datetime | None = None
    guest_legacy_upgrade_rate_limit: str = "5/hour"
    # Phase 8 (learner record and privacy; docs/architecture/phase8-implementation-spec.md section 6)
    learner_sync: Literal["off", "on"] | None = None
    learner_planner: Literal["off", "shadow", "on"] | None = None
    learner_identity: Literal["off", "on"] | None = None
    learner_privacy: Literal["off", "on"] | None = None
    # Phase 11 (operations; docs/architecture/phase11-implementation-spec.md section 6). Each default is today's
    # behaviour in every environment (design E2: setting-guarded reversibility).
    # Web vitals ingest (design E6b): "accept" keeps accepting a payload with only a raw path, today's contract, for
    # one release; "reject" refuses it once a frontend that sends build_sha serves.
    vitals_legacy_ingest: Literal["accept", "reject"] = "accept"
    # Lecture transcripts (design E12): "strict" serves timestamps and excerpts only from a validated transcript;
    # "legacy" is the rollback and logs config.override outside development. Declared here; slice 11-B adds its reader.
    transcript_policy: Literal["strict", "legacy"] = "strict"
    # Media delivery (design E14a; V-1 under P2-12-D-15): "checkout" serves from SOURCE_ASSETS_ROOT, today's behaviour;
    # "mount" serves the approved videos from the read-only media mount, each at
    # SOURCE_MEDIA_ROOT/media/sha256/<lowercase sha256> (app.core.media_store), never from SOURCE_ASSETS_ROOT. "mount"
    # needs an absolute SOURCE_MEDIA_ROOT and a governed build; start-up refuses a root that is not a directory, an
    # approved document (PD-115, SC-11D-19: documents stay refused until a slice approves one) and an object whose size
    # differs from the manifest.
    asset_source: Literal["checkout", "mount"] = "checkout"
    source_media_root: str | None = None
    # Design E14c (PD-114, SC-11D-10): how a mounted object is checked before it is served. "size" (V-1's behaviour)
    # checks its size at start-up and at each request; "sha256" also hashes each present object once per instance in a
    # background thread and serves it only once its hash matches the manifest's (503 with Retry-After until then; a
    # mismatch is never served). Read only under ASSET_SOURCE=mount.
    media_verify: Literal["size", "sha256"] = "size"
    # Design E22e: lets RATE_LIMIT_STORAGE=memory start outside development (per-process limits); it logs
    # config.override at start-up.
    rate_limit_storage_override: bool = False
    # Design E15: the Cloud Run revision (env K_REVISION; INFERRED to be set by Cloud Run); None outside it.
    k_revision: str | None = None
    allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["http://localhost:3000"])
    # Phase 2 (corpus, span identity, retrieval integrity). Every learner-visible change defaults to today's
    # behaviour outside development while the D-05 freeze holds (Phase 2 spec section 7).
    # The configuration package v1 (app/config_package/v1.json) unless a test names another one.
    config_package_path: str | None = None
    # "p1-floor": the approved P1-D-04 floor over the span index (today's results); "bm25f-v1": the Phase 2 BM25F
    # gate with the provisional calibrated floor and margin. None = bm25f-v1 in development, p1-floor elsewhere;
    # switching production is a D-05 remediation release (R-15) and logs a config.override event.
    retrieval_gate: Literal["p1-floor", "bm25f-v1"] | None = None
    # Phase 2 spec conflict 29 (plan Phase 2 L stop): outside development, a build that indexes document spans under
    # the p1-floor gate loses in-domain recall@5, so start-up and validate_corpus --check-recall-stop refuse it.
    # Setting this lets it start anyway (an owner decision); it logs a config.override event.
    allow_p1_floor_with_documents: bool = False
    # Task 2.5: the semantic backend stays off, whatever keys are set, until its vector ids are span ids. It embeds only
    # through the gateway, which also needs the D-23 opt-in (openai-embeddings in MODEL_EGRESS_PROVIDERS, PD-22), closed
    # provider decisions (D-07, D-12, Q-09) and the Q-15 payload review, a pinned embedding model and a budget (Phase 5
    # spec 4.19), and it runs only in a process that has aligned the index (sync_semantic_index); /ready reports the
    # effective state.
    semantic_retrieval_enabled: bool = False
    # GET /spans/{span_id}: None = on in development, off elsewhere (it is a new public route under the freeze).
    span_resolver_route_enabled: bool | None = None
    # Plan G "provisional marker lifted for resolved citations": off until AC-2-3 is green in a cited CI run and
    # D-05 approves; enabling it outside development logs a config.override event.
    citation_provisional_lift_enabled: bool = False
    # Kill switch for the one new request-path write: cited span identity (no text) into corpus_spans.
    span_registry_write_through: bool = True
    # Start-up manifest drift check (D11): "fast" hashes documents and the authored item and checks videos by
    # size or LFS pointer; "full" also hashes video content.
    manifest_drift_check: Literal["off", "fast", "full"] = "fast"
    spans_rate_limit: str = "30/minute"
    tutor_provider_attempts_enabled: bool = False
    tutor_provider_attempts_cutover: datetime | None = None
    tutor_provider_analytics_key_id: str | None = Field(default=None, pattern=r"^apikey_[A-Za-z0-9]{1,100}$")
    # Phase 3 (provenance-first two-channel tutor; docs/architecture/phase3-implementation-spec.md section 6). Every
    # learner-visible change keeps today's behaviour outside development while the D-05 freeze holds.
    # Plan Phase 3 G: "two_pass_tutor MUST run shadow-only until the Phase 4 exit; zero outputs reach learners".
    # None = "shadow" in development, "off" elsewhere (TWO_PASS_DEFAULT_DEVELOPMENT, TWO_PASS_DEFAULT_ELSEWHERE, which
    # the configuration package's flag_policy must name: the loader refuses a package that says otherwise, spec 18.8
    # F4). "on" is refused while the package says flag_policy.phase4_exit_passed is false (AC-3-6); "shadow" outside
    # development logs a config.override event.
    two_pass_tutor: Literal["off", "shadow", "on"] | None = None
    # How long a shadow run may hold its worker after the response is sent (E1 "bounded budget"). None = the
    # configuration package's tutor_pipeline.budgets.shadow_ms (2000; PD-11); set only to override it.
    two_pass_shadow_budget_ms: int | None = Field(default=None, ge=100, le=30000)
    # (Either budget override, when set outside development, logs a config.override event and is stamped on every
    # ledger record it applies to: versions.budgets.)
    # Kill switch for the response-ledger write of every tutor delivery (not learner-visible; plan 3.8, R-22).
    # Disabling it outside development relaxes an audit control and logs a config.override event.
    tutor_ledger_enabled: bool = True
    # Total deadline of the synchronous legacy ledger append (spec conflict 29); also each PostgreSQL attempt's
    # lock_timeout and statement_timeout. The learner waits at most this plus the package's ledger_wait_grace_ms
    # (250), pool checkout included; an append still running then finishes in the background and is counted.
    # None = the configuration package's tutor_pipeline.budgets.ledger_append_ms (1500; PD-11); set only to override.
    tutor_ledger_append_budget_ms: int | None = Field(default=None, ge=100, le=5000)
    # GET /ledger/responses/{response_id}: None = on in development, off elsewhere (a new route under the freeze).
    ledger_route_enabled: bool | None = None
    # The evidence panel field on tutor and Q&A responses (task 3.8): None = on in development, off elsewhere (E9). It
    # is also the legacy guard's disclosure_shown (Phase 4 spec 4.15, AC-4-6): off, the guard withholds a contained
    # answer whose quotations V1.7 finds in conflict (today's abstention); on, the panel labels the conflict when the
    # package's conflict policy (v1.v1_7.on_conflict) is disclose, and the thread, Q&A-history and ledger reads label it
    # again on the stored answer. Under the policy withhold the guard withholds it whatever this setting says.
    evidence_panel_enabled: bool | None = None
    # Rate limit of the new Phase 3 ledger route: an engineering parameter with no plan value, provisional (PD-11; it
    # copies the existing spans_rate_limit), ratified with the rest of PD-11 (DI-37). POST /tutor/turns has no limit of
    # its own: it shares POST /assistant/chat's window and assistant_chat_rate_limit (scope "tutor-turn"), so
    # alternating the two routes never doubles a client's tutor-turn budget. Unknown environment keys are ignored
    # (extra="ignore").
    ledger_rate_limit: str = "30/minute"
    # Phase 4 (V1 deterministic validation; docs/architecture/phase4-implementation-spec.md section 6). Plan Phase 4 G:
    # "flag v1_pipeline shadows the legacy gate, logging disagreements, then enforces". It acts on the two-pass shadow
    # pipeline only, so no learner sees a change. None = "enforce" in development and "shadow" elsewhere
    # (V1_PIPELINE_DEFAULT_DEVELOPMENT, V1_PIPELINE_DEFAULT_ELSEWHERE, which package v3 flag_policy.v1_pipeline must
    # name). "off" is refused outside development (plan 13.6: no flag may disable V1); "enforce" is refused outside
    # development while the package says flag_policy.phase4_exit_passed is false. The legacy guard on every delivery
    # path has no flag: V1.1 and V1.2 always, and V1.7 whenever no evidence panel shows the conflict
    # (EVIDENCE_PANEL_ENABLED off) or the package's conflict policy (v1.v1_7.on_conflict) is withhold.
    v1_pipeline: Literal["off", "shadow", "enforce"] | None = None
    # Phase 5 (provider-neutral gateway and V2; docs/architecture/phase5-implementation-spec.md section 6). Plan Phase 5 G:
    # "One release of shadow dual-run, then flag cutover"; L: "Flag off returns to Phase 4". It acts on the two-pass
    # shadow pipeline only, so no learner sees a change. None = "shadow" in development and "off" elsewhere
    # (MODEL_GATEWAY_DEFAULT_DEVELOPMENT, MODEL_GATEWAY_DEFAULT_ELSEWHERE, which package v4 flag_policy.model_gateway
    # must name). "on" needs V1_PIPELINE=enforce, and outside development is refused while the package says
    # flag_policy.phase5_exit_passed is false. A runtime stop of the gateway turns the effective mode off for the rest
    # of the process's life: an operator clears the registry's shared stop (python -m app.workers.gateway_stop --clear)
    # and replaces the stopped instances (a new revision), whose new processes start open.
    model_gateway: Literal["off", "shadow", "on"] | None = None
    # D-23 (PD-22): the providers this environment opts in to model egress, a comma or JSON list. Empty everywhere,
    # development included: the development fakes need none, and no non-fake provider is registered anywhere.
    model_egress_providers: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Plan 13.6 "kill switches per provider": these adapter ids are never eligible (strictly more conservative).
    model_gateway_disabled_adapters: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Plan 13.6 "abstain-only, pre-verified-only": either makes every adapter ineligible, so V2 makes no call and every
    # claim is in ZERO; under MODEL_GATEWAY=on the record abstains and queues every claim V2 withheld (pre-verified-only
    # abstains too while no pre-verified source exists, DI-83). Like MODEL_GATEWAY it acts on the two-pass shadow
    # pipeline only: no delivered answer reads it (strictly more conservative; delivery is DI-85).
    model_gateway_kill_switch: Literal["none", "abstain_only", "pre_verified_only"] = "none"
    # Phase 6 (V3 audit and adjudication; docs/architecture/phase6-implementation-spec.md section 6). Plan Phase 6 L:
    # "Disabling V3 MUST NOT release withheld items." None = "shadow" in development and "off" elsewhere
    # (V3_QUEUE_DEFAULT_DEVELOPMENT, V3_QUEUE_DEFAULT_ELSEWHERE, which package v5 flag_policy.v3_queue must name). Off
    # runs no scan, no draw, no item and no flag intake: the flag route answers an authenticated caller 404, and the
    # reviewer routes answer 404 to an admitted reviewer (development) after their role and pool checks, which refuse
    # every other authenticated caller with 403 (outside development every authenticated caller while D-18 is open; a
    # caller without a credential gets 401 first where demo auth is off); the holds and the stop are
    # computed from the records and the stored queue whatever it says, so switching it off releases nothing. "on" is
    # refused outside development while the package says flag_policy.phase6_exit_passed is false, and runs as shadow:
    # nothing in Phase 6 reaches a learner (DI-97). Shadow outside development is a recorded override that changes no
    # learner path: the flag route stays 404 there and no reviewer is admitted while D-18 is open (PD-38).
    v3_queue: Literal["off", "shadow", "on"] | None = None
    # The learner flag route's rate limit (POST /v3/flags, development only): an engineering parameter like PD-11's
    # limits, provisional with PD-38 (DI-98).
    v3_flag_rate_limit: str = "10/minute"
    # Phase 7 (EHMF operationalization; docs/architecture/phase7-implementation-spec.md section 6). None = "shadow" in
    # development and "off" elsewhere (EHMF_DEFAULT_DEVELOPMENT, EHMF_DEFAULT_ELSEWHERE, which package v6
    # flag_policy.ehmf must name). Off is Phase 6 exactly: no ledger-entry-v4 record, no detector guard, no set check, no
    # stop detection, no span penalty and no stop read on /ready. Shadow records the EHMF typing, precedence, disclosure
    # and X2 list in development shadow records and changes no learner path. "on" adds the detector guard and the span
    # penalty, and is refused outside development while the package says flag_policy.phase7_exit_passed is false (PD-48).
    # EHMF is effectively off whenever the V2 mode is off. Shadow outside development is a recorded override that changes
    # no learner path (the two-pass pipeline and V2 are off there).
    ehmf: Literal["off", "shadow", "on"] | None = None
    # Phase 9 (verified-trust ranking; docs/architecture/phase9-implementation-spec.md section 6). None = "shadow" in
    # development and "off" elsewhere (RANKING_DEFAULT_DEVELOPMENT, RANKING_DEFAULT_ELSEWHERE, which package v7
    # flag_policy.ranking must name). Off runs no ranking scan, no hook and no /ready stop read, and keeps every event,
    # alarm and X5 window already written (plan L "Flag to static assignment, alarms retained"). Shadow runs the ranking
    # scan (worker) over the ledger: it records the controller's events, raises X5 audits through Phase 6 and enqueues V3
    # items, and changes no learner path (static assignment keeps generating every record). "on" (live routing) is
    # refused in every environment while D-28 is open or the package says flag_policy.phase9_exit_passed is false (plan
    # Phase 9 G, P; hold H11; PD-58). Shadow outside development is a recorded override that changes no learner path.
    ranking: Literal["off", "shadow", "on"] | None = None
    # Development only (refused elsewhere; PD-58): the shadow pipeline also generates, for the ranking hook's challenger
    # or incumbent, one more undelivered shadow record with a development fake generate member (spec 4.12). Off by default,
    # so the development request path is unchanged.
    ranking_shadow_generation: bool = False

    # Phase 12 (progressive rollout; docs/architecture/phase12-implementation-spec.md section 6).
    rollout_controller: Literal["off", "plan"] | None = None
    rollout_cohort: Literal["off", "on"] | None = None
    rollout_smoke: Literal["off", "on"] | None = None
    rollout_audit: Literal["off", "on"] | None = None
    rollout_refresh: Literal["off", "on"] | None = None
    retrieval_kill_switch: Literal["none", "abstain_only"] = "none"

    @field_validator("model_egress_providers", "model_gateway_disabled_adapters", mode="before")
    @classmethod
    def parse_name_list(cls, value: Any) -> Any:
        if isinstance(value, str):
            raw_value = value.strip()
            if not raw_value:
                return []
            if raw_value.startswith("["):
                try:
                    parsed = json.loads(raw_value)
                except ValueError as exc:
                    raise SettingRefused("the list is not valid JSON") from exc
                if not isinstance(parsed, list):
                    raise SettingRefused("the list is not a JSON list")
                return [str(item).strip() for item in parsed if str(item).strip()]
            return [item.strip() for item in raw_value.split(",") if item.strip()]
        return value

    @field_validator("model_egress_providers", "model_gateway_disabled_adapters")
    @classmethod
    def check_names(cls, value: list[str]) -> list[str]:
        import re

        for number, item in enumerate(value, 1):
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", item):
                # Not the entry itself: this text is printed, and a key may have been pasted into the wrong setting.
                raise SettingRefused(f"entry {number} of the list is not a provider or adapter name ([a-z0-9][a-z0-9-]{{0,63}})")
        return value

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def parse_allowed_origins(cls, value: Any) -> Any:
        if isinstance(value, str):
            raw_value = value.strip()
            if not raw_value:
                return ["http://localhost:3000"]
            if raw_value.startswith("["):
                try:
                    parsed = json.loads(raw_value)
                except ValueError:
                    parsed = None
                if isinstance(parsed, list):
                    return [item for item in parsed if isinstance(item, str) and item.strip()]
            return [item.strip() for item in raw_value.split(",") if item.strip()]
        return value

    @model_validator(mode="after")
    def validate_allowed_origins(self) -> "Settings":
        if self.enable_demo_auth is None:
            self.enable_demo_auth = self.environment.lower() == "development"
        if self.enforce_corpus_governance is None:
            # Development fixtures intentionally remain usable while every non-development
            # deployment fails closed until its corpus manifest has been reviewed.
            self.enforce_corpus_governance = self.environment.lower() != "development"
        if self.asset_source == "mount":
            # Design E14's rule, built ahead of slice 11-D as V-1 (P2-12-D-15): a governed build with an absolute
            # SOURCE_MEDIA_ROOT. Whether the root is a directory is checked at start-up (app.core.media_store).
            if not self.source_media_root or not Path(self.source_media_root).is_absolute():
                raise SettingRefused("ASSET_SOURCE=mount needs SOURCE_MEDIA_ROOT, an absolute path to the read-only media mount.")
            if not self.enforce_corpus_governance:
                raise SettingRefused("ASSET_SOURCE=mount needs a governed build (ENFORCE_CORPUS_GOVERNANCE true).")
        if self.environment.lower() != "development" and self.rate_limit_storage == "memory" and not self.rate_limit_storage_override:
            # Design E22e, AC-11-8: shared limits never fall back to per-process counters silently.
            raise SettingRefused("RATE_LIMIT_STORAGE=memory is refused outside development (the limits would be per process); "
                             "set RATE_LIMIT_STORAGE_OVERRIDE=1 as well to start with it, which logs config.override.")
        if self.arena_enabled is None:
            # Decision D-03 chose "disable": the Arena stays offline outside development. The socket now checks
            # the principal and the Origin (task 1.4); switching it on elsewhere needs a new D-03 decision.
            self.arena_enabled = self.environment.lower() == "development"
        if self.retrieval_gate is None:
            self.retrieval_gate = "bm25f-v1" if self.environment.lower() == "development" else "p1-floor"
        if self.span_resolver_route_enabled is None:
            self.span_resolver_route_enabled = self.environment.lower() == "development"
        development = self.environment.lower() == "development"
        if self.two_pass_tutor is None:
            self.two_pass_tutor = TWO_PASS_DEFAULT_DEVELOPMENT if development else TWO_PASS_DEFAULT_ELSEWHERE
        if self.ledger_route_enabled is None:
            self.ledger_route_enabled = development
        if self.evidence_panel_enabled is None:
            self.evidence_panel_enabled = development
        if self.two_pass_tutor == "on":
            self._refuse_two_pass_on_before_phase_4_exit(development)
        if self.v1_pipeline is None:
            self.v1_pipeline = V1_PIPELINE_DEFAULT_DEVELOPMENT if development else V1_PIPELINE_DEFAULT_ELSEWHERE
        if not development and self.v1_pipeline == "off":
            # The package is not read: off is refused whatever it says.
            raise SettingRefused("V1_PIPELINE=off is refused outside development (plan 13.6: no flag may disable V1). Use shadow.")
        if not development and self.v1_pipeline == "enforce":
            self._refuse_v1_enforce_before_phase_4_exit()
        if self.model_gateway is None:
            self.model_gateway = MODEL_GATEWAY_DEFAULT_DEVELOPMENT if development else MODEL_GATEWAY_DEFAULT_ELSEWHERE
        if self.model_gateway == "on" and self.v1_pipeline != "enforce":
            raise SettingRefused("MODEL_GATEWAY=on needs V1_PIPELINE=enforce (V2 consults only the V1 track's own V1Passed)")
        if not development and self.model_gateway == "on":
            self._refuse_model_gateway_on_before_phase_5_exit()
        if self.v3_queue is None:
            self.v3_queue = V3_QUEUE_DEFAULT_DEVELOPMENT if development else V3_QUEUE_DEFAULT_ELSEWHERE
        if not development and self.v3_queue == "on":
            self._refuse_v3_queue_on_before_phase_6_exit()
        if self.ehmf is None:
            self.ehmf = EHMF_DEFAULT_DEVELOPMENT if development else EHMF_DEFAULT_ELSEWHERE
        if not development and self.ehmf == "on":
            self._refuse_ehmf_on_before_phase_7_exit()
        if self.ranking is None:
            self.ranking = RANKING_DEFAULT_DEVELOPMENT if development else RANKING_DEFAULT_ELSEWHERE
        if self.ranking == "on":
            self._refuse_ranking_on()
        if self.ranking_shadow_generation and not development:
            raise SettingRefused("RANKING_SHADOW_GENERATION is development-only (Phase 9 spec 6; PD-58).")
        if self.arena_enabled and self.environment.lower() != "development":
            raise SettingRefused("ARENA_ENABLED is not permitted outside development (Decision D-03).")
        if self.guest_token_secret is None and self.environment.lower() == "development":
            self.guest_token_secret = DEVELOPMENT_GUEST_TOKEN_SECRET
        if self.guest_legacy_upgrade_until is not None and self.guest_legacy_upgrade_until.tzinfo is None:
            raise SettingRefused("GUEST_LEGACY_UPGRADE_UNTIL must include a timezone, for example 2026-11-30T00:00:00Z.")
        if self.environment.lower() != "development" and any(origin.strip() == "*" for origin in self.allowed_origins):
            raise SettingRefused("Wildcard ALLOWED_ORIGINS is not permitted outside development.")
        if self.tutor_provider_attempts_cutover is not None and self.tutor_provider_attempts_cutover.utcoffset() is None:
            raise SettingRefused("TUTOR_PROVIDER_ATTEMPTS_CUTOVER requires a timezone.")
        if self.tutor_provider_attempts_enabled and not development and self.tutor_provider_attempts_cutover is None:
            raise SettingRefused("Set TUTOR_PROVIDER_ATTEMPTS_CUTOVER to the UTC boundary after unfenced paid writers drained.")
        self.database_url = normalize_sqlite_database_url(self.database_url)
        return self

    def _refuse_two_pass_on_before_phase_4_exit(self, development: bool) -> None:
        # The package is read only when "on" is asked for, so no other construction of Settings depends on it.
        from app.core.config_package import ConfigPackageError, get_config_package  # lazy: avoids an import cycle

        try:
            package = get_config_package(self)
        except ConfigPackageError as exc:
            raise SettingRefused(f"TWO_PASS_TUTOR=on needs a valid configuration package: {exc}") from exc
        if not package.flag_policy.phase4_exit_passed:
            raise SettingRefused(
                "TWO_PASS_TUTOR=on is refused before the Phase 4 exit (configuration package flag_policy.phase4_exit_passed "
                "is false; plan Phase 3 G, AC-3-6). Use off or shadow."
            )
        if not development and not (package.is_default_path and package.hash_verified):
            raise SettingRefused("TWO_PASS_TUTOR=on outside development needs the shipped, hash-verified configuration package.")

    def _refuse_v1_enforce_before_phase_4_exit(self) -> None:
        # Read lazily, as for TWO_PASS_TUTOR=on: no other construction of Settings depends on the package.
        from app.core.config_package import ConfigPackageError, get_config_package  # lazy: avoids an import cycle

        try:
            package = get_config_package(self)
        except ConfigPackageError as exc:
            raise SettingRefused(f"V1_PIPELINE=enforce needs a valid configuration package: {exc}") from exc
        if not package.flag_policy.phase4_exit_passed:
            raise SettingRefused(
                "V1_PIPELINE=enforce is refused outside development before the Phase 4 exit (configuration package "
                "flag_policy.phase4_exit_passed is false; plan Phase 4 G). Use shadow."
            )
        if not (package.is_default_path and package.hash_verified):
            raise SettingRefused("V1_PIPELINE=enforce outside development needs the shipped, hash-verified configuration package.")

    def _refuse_ehmf_on_before_phase_7_exit(self) -> None:
        # Read lazily, as for TWO_PASS_TUTOR=on: no other construction of Settings depends on the package.
        from app.core.config_package import ConfigPackageError, get_config_package  # lazy: avoids an import cycle

        try:
            package = get_config_package(self)
        except ConfigPackageError as exc:
            raise SettingRefused(f"EHMF=on needs a valid configuration package: {exc}") from exc
        if not package.flag_policy.phase7_exit_passed:
            raise SettingRefused(
                "EHMF=on is refused outside development before the Phase 7 exit (configuration package "
                "flag_policy.phase7_exit_passed is false; plan Phase 7 L, P). Use off or shadow."
            )
        if not (package.is_default_path and package.hash_verified):
            raise SettingRefused("EHMF=on outside development needs the shipped, hash-verified configuration package.")

    def _refuse_ranking_on(self) -> None:
        # Live routing (plan Phase 9 G "live routing only by flag after [Decision D-28]"; hold H11): refused in every
        # environment, development included, while D-28 is open or the Phase 9 exit is not passed. Read lazily.
        from app.core.config_package import ConfigPackageError, get_config_package  # lazy: avoids an import cycle

        try:
            package = get_config_package(self)
        except ConfigPackageError as exc:
            raise SettingRefused(f"RANKING=on needs a valid configuration package: {exc}") from exc
        d28 = package.owner_decisions.get("D-28") if isinstance(package.owner_decisions, dict) else None
        d28_open = not isinstance(d28, dict) or d28.get("state") != "decided"
        if package.ranking is None or d28_open or not package.flag_policy.phase9_exit_passed:
            raise SettingRefused(
                "RANKING=on (live routing) is refused while D-28 is open, hold H11 holds and the Phase 9 exit is not passed "
                "(configuration package flag_policy.phase9_exit_passed; plan Phase 9 G, P). Use off or shadow."
            )
        if not (package.is_default_path and package.hash_verified):
            raise SettingRefused("RANKING=on needs the shipped, hash-verified configuration package.")

    def _refuse_model_gateway_on_before_phase_5_exit(self) -> None:
        # Read lazily, as for TWO_PASS_TUTOR=on: no other construction of Settings depends on the package.
        from app.core.config_package import ConfigPackageError, get_config_package  # lazy: avoids an import cycle

        try:
            package = get_config_package(self)
        except ConfigPackageError as exc:
            raise SettingRefused(f"MODEL_GATEWAY=on needs a valid configuration package: {exc}") from exc
        if not package.flag_policy.phase5_exit_passed:
            raise SettingRefused(
                "MODEL_GATEWAY=on is refused outside development before the Phase 5 exit (configuration package "
                "flag_policy.phase5_exit_passed is false; plan Phase 5 G, P). Use off or shadow."
            )
        if not (package.is_default_path and package.hash_verified):
            raise SettingRefused("MODEL_GATEWAY=on outside development needs the shipped, hash-verified configuration package.")

    def _refuse_v3_queue_on_before_phase_6_exit(self) -> None:
        # Read lazily, as for TWO_PASS_TUTOR=on: no other construction of Settings depends on the package.
        from app.core.config_package import ConfigPackageError, get_config_package  # lazy: avoids an import cycle

        try:
            package = get_config_package(self)
        except ConfigPackageError as exc:
            raise SettingRefused(f"V3_QUEUE=on needs a valid configuration package: {exc}") from exc
        if not package.flag_policy.phase6_exit_passed:
            raise SettingRefused(
                "V3_QUEUE=on is refused outside development before the Phase 6 exit (configuration package "
                "flag_policy.phase6_exit_passed is false; plan Phase 6 L, P). Use off or shadow."
            )
        if not (package.is_default_path and package.hash_verified):
            raise SettingRefused("V3_QUEUE=on outside development needs the shipped, hash-verified configuration package.")

    @property
    def tutor_turns_route_enabled(self) -> bool:
        """POST /tutor/turns: development, or two_pass_tutor on (which settings refuse before the Phase 4 exit)."""
        return self.environment.lower() == "development" or self.two_pass_tutor == "on"

    @property
    def project_root(self) -> Path:
        if self.source_assets_root:
            return Path(self.source_assets_root).resolve()

        config_path = Path(__file__).resolve()
        candidates = [parent for parent in config_path.parents]
        candidates.append(Path("/app/source-assets"))

        for candidate in candidates:
            if all((candidate / name).exists() for name in SOURCE_DOCUMENT_NAMES[:2]):
                return candidate

        for candidate in candidates:
            if all((candidate / name).exists() for name in SOURCE_VIDEO_NAMES):
                return candidate

        return config_path.parents[min(3, len(config_path.parents) - 1)]

    @property
    def media_root(self) -> Path | None:
        """The media mount's root under ASSET_SOURCE=mount (V-1), else None; never consulted under checkout."""
        if self.asset_source != "mount" or not self.source_media_root:
            return None
        return Path(self.source_media_root).resolve()

    @property
    def source_documents(self) -> list[Path]:
        return self._resolve_source_assets(SOURCE_DOCUMENT_NAMES)

    @property
    def source_videos(self) -> list[Path]:
        return self._resolve_source_assets(SOURCE_VIDEO_NAMES)

    @property
    def transcripts_dir(self) -> Path:
        return self.project_root / "transcripts"

    @property
    def source_assets_dir(self) -> Path:
        return self.project_root

    @property
    def source_asset_search_roots(self) -> list[Path]:
        root = self.project_root
        search_roots = [root]
        update_root = root / "update_data"
        if update_root.exists():
            search_roots.append(update_root)
        return search_roots

    def _resolve_source_assets(self, filenames: list[str]) -> list[Path]:
        resolved_paths: list[Path] = []
        for name in filenames:
            for root in self.source_asset_search_roots:
                candidate = root / name
                if candidate.exists():
                    resolved_paths.append(candidate)
                    break
        return resolved_paths

    @model_validator(mode="after")
    def resolve_phase8_settings(self) -> "Settings":
        from app.core.phase8_settings import resolve_phase8_settings

        resolve_phase8_settings(self)
        return self

    @model_validator(mode="after")
    def resolve_phase12_settings(self) -> "Settings":
        from app.core.phase12_settings import resolve_phase12_settings

        resolve_phase12_settings(self)
        return self


# The two_pass_tutor defaults (PD-10). Configuration package v2 records them as flag_policy.two_pass_tutor.
# default_development and default_elsewhere, and parse_config_package refuses a package whose values differ, so the
# package can never say one default while the code applies another (spec 18.8 F4).
TWO_PASS_DEFAULT_DEVELOPMENT = "shadow"
TWO_PASS_DEFAULT_ELSEWHERE = "off"
# The v1_pipeline defaults (PD-19). Configuration package v3 records them as flag_policy.v1_pipeline.
# default_development and default_elsewhere, and the loader refuses a package whose values differ.
V1_PIPELINE_DEFAULT_DEVELOPMENT = "enforce"
V1_PIPELINE_DEFAULT_ELSEWHERE = "shadow"
# The model_gateway defaults (PD-28). Configuration package v4 records them as flag_policy.model_gateway.
# default_development and default_elsewhere, and the loader refuses a package whose values differ.
MODEL_GATEWAY_DEFAULT_DEVELOPMENT = "shadow"
MODEL_GATEWAY_DEFAULT_ELSEWHERE = "off"
# The v3_queue defaults (PD-38). Configuration package v5 records them as flag_policy.v3_queue.default_development and
# default_elsewhere, and the loader refuses a package whose values differ.
V3_QUEUE_DEFAULT_DEVELOPMENT = "shadow"
V3_QUEUE_DEFAULT_ELSEWHERE = "off"
# The ehmf defaults (PD-48). Configuration package v6 records them as flag_policy.ehmf.default_development and
# default_elsewhere, and the loader refuses a package whose values differ.
EHMF_DEFAULT_DEVELOPMENT = "shadow"
EHMF_DEFAULT_ELSEWHERE = "off"
# The ranking defaults (PD-58). Configuration package v7 records them as flag_policy.ranking.default_development and
# default_elsewhere, and the loader refuses a package whose values differ.
RANKING_DEFAULT_DEVELOPMENT = "shadow"
RANKING_DEFAULT_ELSEWHERE = "off"


@lru_cache
def get_settings() -> Settings:
    with refusal_printed(ValidationError):
        return Settings()
