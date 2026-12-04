# QC+AI Studio — Phase 12 Implementation Spec

## Progressive rollout and continuous assurance (plan L1801–1857)

Repository: the project's GitHub repository. Plan: the owner's upgrade plan, Appendix A extracts L1801–1857, 2263, 2292, 2343–2344, 2371–2405 and 2430–2435. The branch was cut at `5880ed0ee9e0fe5707ce1a79859c98ceb927de08`. The current integration base is `main` at `739bf96dfac62c6f53571a4f30ad48a1e6446edd`, integrated in merge `b57099ad34ccd2a8feeb857f7c438e8f59f5bb8f`.

**Implementation state.** The branch `phase12/progressive-rollout` implements configuration admission and the protective-switch inventory described in §6. The observations in §0.2 and §17.1 identify the entry baseline. The stage controller, stage records, drills and quarterly report are design requirements for subsequent work.

## 0. Ground rules, measured facts and plan readings

### 0.1 Shared-file ownership and integration

Phase 12 owns the offline rollout mechanisms. Two services have independent release histories. The owner retains authority over promotion, rollback, infrastructure and production evidence. Repository tests use supplied observations, synthetic fixtures and in-process clients. The Phase 10 research plane and private benchmark are outside the release path.

| Row | File or boundary | Permitted change and integration rule |
|---:|---|---|
| 1 | Configuration, package history and associated generators | Choose the next free major by agreement. Preserve earlier packages and operations/boundary blocks; stage the package and then its generated records. Include only the loader, predecessor check, package tests, version history, generated monitoring outputs and declaration pins required by the bump. |
| 2 | Inherited package descriptions and guard tests | Use the version-independent checks unchanged. An additional bump-bound description requires main-track resolution. |
| 3 | Alembic, ledger schema revision, models and schema upgrades | Use the existing revision chain. A necessary new revision must be expand-only, take the current head as parent and have a data guard; retain main's declarations before any addition. |
| 4 | Existing migration-head assertions and runbook stamp | Only the head ID and downgrade order may change if this phase introduces a revision. Record every such update. |
| 5 | CI workflow | Append the predecessor check at its readable-package anchor and Phase 12 validators after the Python SBOM check. Preserve other steps, jobs and action pins. |
| 6 | Other workflow files | The deploy workflow deliverable is a planner and a runbook. A new workflow requires separate agreement. |
| 7 | Test strategy | Append one Phase 12 acceptance section and one exit paragraph after the existing sections. |
| 8 | Git attributes | Append LF attributes for the spec and generated Phase 12 records. Preserve main's entries first on integration. |
| 9 | Readiness and configuration-override reporting | Add one package-derived block after the existing build fields; preserve order and existing database-read behavior. Every override and startup field needs its registered counterpart. |
| 10 | Settings | One appended field block and delegating validator in core/config.py. Freeze resolution lives in core/phase12_settings.py; reuse existing provider switches. |
| 11 | Deployment-by-digest tool | Read-only. Plan-only code must remain independent of this process-capable module and the deployment recorder, including transitive imports. Tests may substitute cloud and provenance readers. |
| 12 | Digest rollback reader | Reuse scoped record readers and withdrawal checks. Preserve withdrawal refusals and legacy behavior. Main-track integration is required for any permitted change after slice 11-D. |
| 13 | Deployment record writer and release records | Extend the writer additively to version 4. Preserve old kinds and provenance/SBOM checks. Tests use temporary records; live release records belong to the operator. |
| 14 | Event registry and observability guide | Append one Phase 12 event block plus associated startup and override fields. Consume the existing stop-event definitions. Append a single runbook section. |
| 15 | Phase 8 declaration baseline | Use the per-declaration helper only for Phase 12 additions and affected declarations. Preserve the 42 traced changes; document the narrow baseline update in the permitted §13.3 sentence. |
| 16 | Protected Phase 3 and Phase 5 acceptance files | Retain main's versions except for the already scoped migration-head exception in row 3. |
| 17 | Generated evidence | Regenerate with each owning script on a clean source tree; retain public payload snapshots as the unchanged comparison baseline. |
| 18 | Deployment and monitoring runbooks | Append a Phase 12 deployment section. Add generated or linted alerts and their matched runbooks without replacing earlier phases' sections. |
| 19 | Authorization | Use operator tools. Any new route requires main-track agreement, one contiguous policy block and regeneration of its authorization matrix. |
| 20 | Gateway modules | Read-only, including the Claude adapter, its warm-up code and tool contracts. Use the existing eligibility result. Escalate delivered-path changes to the main track. |
| 21 | Tutor pipeline | Read-only, including contracts, package checks, renderer and initialization. The contained retrieval hook belongs in the retrieval engine. |
| 22 | Main-track stop event and counters | Consume DI-319's event and DI-318's counters when available. Keep a handover for a missing trigger. |
| 23 | Identifiers and architecture decisions | Reserve PD-250–299, DI-400–499 and ADR-014 for this track. |
| 24 | Dependency files | Main-track or owner controlled. A dependency-changing merge requires the prescribed environment refresh. |
| 25 | Image inputs and infrastructure definitions | Read for boundary checks. Changes belong to the infrastructure and Phase 11 tracks. |
| 26 | Phase 12 files | Own the specification, rollout service modules, settings module, plan-only tools, tests and synthetic evaluation records. Operational evidence uses the established review and release channels. |
| 27 | Branch agent instructions | Appendix B is the sole branch-rules change. Escalate a later concurrent edit before resolving it. |
| 28 | Phase 10 repository-wide test infrastructure | Keep the existing conftest, ignore rules, source tests and research-plane boundaries. |
| 29 | Retrieval engine | One guarded early return from RetrievalEngine.search when retrieval is set to abstain_only. Preserve the rest of the retrieval algorithm. |
| 30 | Cloud-write classification | Only the PLAN_ONLY tuple may gain the exact Phase 12 script names shown before commit. Re-pin that declaration with the established helper. |
| 31 | Grounded tutor and ebook work | Read the existing behavior and retain the owning tracks' changes. Recheck the passage path, provider gates, model list and audit exclusions after integration. |

### 0.2 Measured entry baseline

Package `11.0.0` has schema 11 and canonical digest `c1c55f55b10a6963464bd608ef14541f3e8a11e55ef37c00950f85023033252b`. The default at `apps/api/app/core/config_package.py:68` points to `v11.json`; readable packages span v1–v11. Its predecessor is 10.0.0. The §8.3 merge brought in only the frontend deployment record. Package selection and database lineage therefore agree on both bases.

The sole Alembic head, `20261204_d21_outbox_slice_a`, follows `20261128_phase11_operations` and equals `SCHEMA_REVISION` at `apps/api/app/services/ledger.py:117`. The current downgrade refuses retained rows; `retire_tutor_cutover=true` exempts the policy table alone. The older operations revision uses `allow_phase11_drop == "true"`. See the two revision files at lines 114 and 105, respectively.

| Phase 11 SLI ID | Class | Export window | Unit |
|---|---|---|---|
| `api-availability` | OT | kind=rolling, days=28, scope=per_environment | share |
| `frontend-ready-availability` | OT | kind=rolling, days=28, scope=per_environment | share |
| `latency-p95-read` | OT | kind=rolling, days=28, scope=per_environment | ms |
| `latency-p95-search` | OT | kind=rolling, days=28, scope=per_environment | ms |
| `latency-p95-answer` | OT | kind=rolling, days=28, scope=per_environment | ms |
| `v3-queue-age` | OT | kind=rolling, days=7, scope=per_environment | s |
| `answer-rate` | OT | kind=rolling, days=28, scope=per_environment | share |
| `correct-abstention` | OT | kind=rolling, days=28, scope=per_environment | share |
| `verification-completion` | EG | kind=rolling, days=7, scope=per_environment | share |
| `citation-resolution` | EG | kind=rolling, days=7, scope=per_environment | share |
| `provenance` | EG | kind=rolling, days=7, scope=per_environment | share |
| `escalation-share` | report | kind=rolling, days=7, scope=per_environment | share |
| `audit-coverage` | report | kind=rolling, days=28, scope=per_environment | share |
| `residual-error` | report | kind=utc_month, days=None, scope=per_environment | share |
| `privacy-incidents` | plan | kind=rolling, days=28, scope=per_environment | count |
| `cost-per-verified-answer` | OT | kind=rolling, days=28, scope=per_environment | cost_units |
| `panel-availability` | OT | kind=rolling, days=28, scope=per_environment | families |

IDs, windows and units must be loaded from the active package. The inventory above is a dated check against its `operations.slo.entries`. `scripts/slo_report.py:218` emits package and window metadata, per-revision commits, SLIs, sample sizes and flags. Its comparison reports whether each side is present. A successful CLI exit can include an absent incumbent.

The deployment record starts at version 3 (`scripts/deployment_record.py:67`). `scripts/rollback_by_digest.py:184` selects the preceding different serving digest; its paid-dispatch evidence check starts at line 264 and its planner at line 342. After PR 73 the committed frontend rollback target is `qcai-frontend-00081-der`; the API digest plan refuses the protected cutover. The API runbook requires a compatible revision by name and verification of its tagged replay-only capability. Commit identity alone cannot distinguish Step 1 and Step 2 of that cutover.

The build field helper and readiness response start at `apps/api/app/main.py:700` and `:1042`. Preserve the source-asset count, approved count, conditional media block and build-field order. The existing build fields end with `revision`. Event names and their allowed fields are registered at `apps/api/app/core/log_events.py:34`. Extend the registry after existing events and keep the denylist intact.

At entry, the CI workflow has seven jobs. The Python SBOM check at `.github/workflows/ci.yml:158` is the anchor for rollout checks. The v10 readability check is at line 89 and the frontend selects Node 24 at line 292. The Phase 8 declaration baseline includes 135 historical modules, 76 main modules and 72 shared paths; 42 differences in 16 modules are traced. Eleven template-reading test IDs are isolated in the verification procedure. The 11-A dry-run bump guard and its planted-error controls are at `apps/api/tests/test_phase11_acceptance.py:267,283,294`.

The branch root is the PR 72 squash; PR 44 (`47d9213`) and PR 53 (`c2643e0`) are ancestors. The entry commit contains the Phase 8 branch instructions. The first Phase 12 commit replaces them. The record-only integration introduces no shared-file exception, package bump or schema migration.

| Source at entry | Measured contract |
|---|---|
| `apps/api/app/main.py:1042` and `:1054-1066` | Both degraded responses reuse build fields. The success body includes source assets and their approved count, conditionally includes the media report, then expands the build fields. |
| `apps/api/app/core/log_events.py:26,34,284` | Events register a closed field set; the validation helper identifies unregistered fields. New event definitions append to this registry under row 14. |
| `scripts/slo_report.py:73,92,142,218,251` | Normalizes supplied JSON log lines, computes per-SLI measurements and emits per-revision report rows. Candidate and incumbent carry their observed commits and presence indicators. |
| `scripts/rollback_by_digest.py:184,210,264,342` | Record selection, service-specific commit resolution, protected-API consistency checks and final plan generation remain separate. A refusal emits no plan. |
| `scripts/deployment_record.py:67,153,239,328` | Current evidence identifies the service, serving revision, digest, backup, health/readiness, CI SBOM and provenance binding. Refused attempts and deployments have distinct meanings. |
| `scripts/deploy_by_digest.py:147,634,660` | Verify provenance before an executable deployment command. The environment update surface is restricted to a database connection repoint. Phase 12 consumes supplied provenance and cannot call the execute path. |
| `apps/api/tests/test_cloud_write_gate.py:46,559,592,704` | Four existing plan-only scripts are registered. Classification follows transitive process use. The proposed additions are `rollout_stage.py` and `rollout_guard.py`; their exact tuple change is reserved for the planner work item. |
| `scripts/refresh_test_baseline.py:78,109` | Select declarations by module and name; traced symbols are protected. The helper modifies only the main override entries. The historical baseline and its provenance retain their values. |
| `apps/api/tests/test_phase11_acceptance.py:48,267,283,294` | Rehearse a subsequent package in a temporary tree and run the planted stale-version and changed-evidence controls. The eight selected cases at entry include the declaration guard. |
| `apps/api/app/services/teaching_assistant.py:106`, `apps/api/app/services/tutor_passages.py:464`, `apps/api/app/gateway/claude_tutor.py:405-410` | The tutor has a distinct passage selector. Existing gateway settings can stop a call. The release controller cannot treat the V2 model as the generator of a Claude answer. |
| `apps/api/app/services/v3/queue.py:313-314` and `apps/api/app/services/v3/scan.py:189-193` | Claude's citations represent evidence outside the V3 reviewable-claim population. Keep those deliveries visible in counts outside the draw. |
| `infra/cloudrun/deployment.md:39` and `.github/workflows/ci.yml:170` | The repository-connected build can establish source provenance. CI checks image boundaries. The separate vulnerability-scan requirement for the candidate digest remains open under OD-3. |

The entry workflow runs these jobs in declaration order: API and evaluation, API image boundary, PostgreSQL driver matrix, aggregate PostgreSQL gate, frontend, requirements lock reproduction, release artifacts. The readable-package checks are separate from the default-package check. No existing job is a stage executor. Each dependency pin remains owned by the main track.

The labelled release associated with the record-only merge has two service identities. Its frontend serves commit `5880ed0e` and its API serves `77953a98`. A stage must preserve that distinction when deriving a rollback target or verifying health.

The older W12-05 assumption that every build used an uploaded archive predates the repository-connected trigger. The plan can accept a bound result for the candidate's commit and digest. The result's signature status is still `not_verified_od3`; the separate image-scan requirement under DI-168 remains open.

### 0.3 Interpretation of the evidence

Shadow evidence is meaningful only if the traffic plan gives shadow zero learner traffic and learner-facing payloads remain identical. Automatic rollback here means a deterministic decision and a single eligible revision-name traffic instruction. An operator-executed restoration, an independent quarterly audit, and two measured release cycles require separate evidence. The V2 switch on contained delivery and the provider switches on surfaces that never call a provider have no observable delivered-path effect. The canary CUSUM has no input without verified outcomes. These cases remain identified in PD-257 and DI-408.

## 1. Entry deviations and conflicts

P2-12-D-28 admits repository engineering before the Phase 11 exit. The D-05 freeze and H10 cohort hold remain in effect. A-21 awaits evidence that percentage splits behave as assumed for both services. D-15 leaves staging unratified. Phase 11's 14-day field measurement and Phase 12's two release cycles remain outstanding.

The historical floating-image observation at L1805–1806 predates the pinned Docker bases. L1806–1807 and L2367–2368 also predate the contained-answer path. With the tutor off, a provider failure cannot produce a newly generated answer. A grounded Claude response is a distinct owner-approved exception to invariant 6; the provider can supply cited text without a verifier's acceptance. Under P2-12-D-42 its visible label is “Grounded AI response”, including on previously stored Claude answers after switch-off. Other surfaces retain their wording rules.

The current golden set contains 40 of 50 target items. A changed model stays in shadow under DI-409. An OT miss shared by both revisions yields a hold; an EG miss or independent rollback trigger still dominates. A two-rollback freeze applies per service, with ratification outstanding. Section 15 re-commissioning covers production-group rows with repository mechanisms and 13.9(a); the research-plane work in 13.9(b) belongs to D-14. A grounded smoke requires D-29, a checked USD 7 daily cap and explicit exclusions for re-commissioning, CUSUM and X6; the 30-turn learner cap remains in force. Such a smoke supplies no Claude evidence for AC-12-4 or AC-12-5.

## 2. Architecture

The stage controller consumes a service's ordered records, package and supplied evidence. A pure evaluator returns a decision with the reasons and input identities. A CLI can serialize the record and print the permitted plan. Execution and the collection of production evidence remain owner operations. Reuse the existing Phase 11 report, Phase 9 model-change and CUSUM contracts, and Phase 6 draw rules. Route payloads remain on their established paths.

## 3. Data shapes

A stage record must identify the service, stage, candidate and incumbent revisions, image digests, commits, traffic percentages and per-side provenance, package digest, corpus version, backup ID, observation window, per-SLI measurements and decision reasons. API stages additionally need revision-bound paid-submission modes. A missing side stays missing throughout evaluation. An observed value of zero is valid data and cannot stand in for an absent value.

A drill record carries the injected fault, tutor mode, expected and observed outcomes and unverified-delivery count. Audit evidence contains quarter boundaries, draw identifiers, reviewer-role independence and separate X5 and excluded-delivery counts. A refresh record carries old and new manifests, distinct approvals, per-item rights reviews and the span-resolution comparison. Concrete field listings and AST checks accompany the implementation of each record.

## 4. Algorithms

Follow the ordered ladder shadow, internal, opt-in cohort, canary, production. Evaluate the eleven admission conditions in PD-252 before any promotion above shadow. A held cohort cannot supply evidence of passage. For a canary, compare each candidate SLI with the incumbent on the same window and objective. A reliable rollback reason takes precedence over an ordinary hold. Promotion requires both soak minima, adequate measurements and no stop. Persist decision history by service in supplied records so restarting a CLI cannot clear a freeze.

After two consecutive canary rollbacks, including inconclusive timeouts, require a dated clearing record before a new canary. A freeze allows rollback and actions that increase containment. For an API rollback, require evidence for the named incumbent and compatible paid-request behavior. If a safe target cannot be established, the operator receives a refusal with zero traffic commands. A frontend digest fallback is a separate full-redeploy procedure. A known digest can appear on more than one revision.

## 5. Configuration package

The entry package remains v11. At integration select the highest committed major on main plus one, minimum 12, after agreement with the main track. Preserve the operations and v7 boundary blocks, existing owner decision states and prior package bytes. Set `supersedes` to the previous version and canonical digest. Extend the loader's upper bound while retaining all earlier schema checks. Commit the package first, then regenerate the affected records from the clean commit, including the append-only golden history and generated monitoring configuration. Verify the default and all readable predecessors.

## 6. Settings

The settings constructor resolves omitted values by environment. Outside development, an active rollout flag requires the literal boolean `flag_policy.phase12_exit_passed` to be true in the shipped, hash-verified package. An invalid or absent exit signal stops startup. Under H10 and D-27 the cohort setting remains development-only even with a verified exit. The release flags and the protective retrieval switch have independent validators.

| Setting | Allowed values | Development default | Other environments |
|---|---|---|---|
| `ROLLOUT_CONTROLLER` | off, plan | plan | off; planning requires the verified exit |
| `ROLLOUT_COHORT` | off, on | off | off; synthetic development use only |
| `ROLLOUT_SMOKE` | off, on | off | off; activation requires the verified exit |
| `ROLLOUT_AUDIT` | off, on | off | off; activation requires the verified exit |
| `ROLLOUT_REFRESH` | off, on | off | off; activation requires the verified exit |
| `RETRIEVAL_KILL_SWITCH` | none, abstain_only | none | none; the protective setting is accepted without an exit check |

The inventory in `core/phase12_settings.py` identifies the safe values and affected surfaces for retrieval, the gateway kill switch, disabled adapters, the egress allowlist and tutor mode. Disabling the ledger relaxes an audit control and is tracked separately. Admission of a setting does not authorize an operator action.

A panel-wide stop records an abstention and makes zero verifier calls. Removing every eligible adapter or provider also prevents verifier calls, but the panel records a withheld candidate and selects the existing extractive fallback. Excluding just one member leaves two eligible verifiers active. On the four contained answer routes the provider settings leave the response body byte-identical after normalizing issued IDs. On both grounded chat routes each provider stop returns the ordinary containment response before constructing a provider client. Successful grounded dispatch has a separate positive control in the retrieval suite.

## 7. File-by-file changes

At entry the isolated branch-rules commit is `83b0b20`. W12-00 added this specification, its document guards, the test-strategy section, the LF attribute and the baseline registration under row 15. W12-01 added the settings module, its field block and its delegating validator under row 10. The production override reporter and event registry add five booleans under rows 9 and 14. W12-03 changes only the early stop in `RetrievalEngine.search` under row 29. The separate `evidence` implementation remains the subject of DI-420.

## 8. Database

No Phase 12 migration is planned. Canary admission inspects the supplied migration interval, requires a verified pre-release backup and checks compatibility with the previous release. Refuse drops, renames and narrowing or incompatible changes. A destructive contraction waits until a later release. Test the prior application's compatibility on SQLite and both supported PostgreSQL drivers.

## 9. Routes and request-path behavior

The retrieval switch acts at the start of `RetrievalEngine.search`. In `abstain_only` mode it returns no spans, keeps the current gate, thresholds and index version, and emits one retrieval decision with the existing `no_match` reason. It never runs lexical or semantic search for that request. In contained mode the GET search endpoint returns an empty result and the three answer endpoints return an abstention with no citations.

Two independent paths need explicit treatment. The grounded tutor uses its own passage selector (DI-418). Shadow retrieval calls `RetrievalEngine.evidence` directly from `apps/api/app/services/tutor_pipeline/retrieve.py`. A governed evidence request with an in-scope question still returned spans after the allowed search guard was installed. Row 29 permits an edit to `search` only. DI-420 records the outstanding scope decision. Search-route coverage does not prove either of these paths is held.

## 10. Startup, readiness, logs and SLIs

The production `config.override` event has five additional boolean fields: `rollout_controller_plan`, `rollout_cohort_on`, `rollout_smoke_on`, `rollout_audit_on` and `rollout_refresh_on`. The default configuration and a protective retrieval setting produce no Phase 12 override. The proposed readiness extension is a final package-derived block shared with startup, with no new database read. Operator switch values stay out of the public body. SLI comparisons use the package catalogue.

## 11. Frontend

No frontend change. The operator interface consists of repository tools and release records. Learner label semantics remain governed by P2-12-D-42.

## 12. Scripts, fixtures and records

`rollout_stage.py` and `rollout_guard.py` will print plans over supplied evidence. The smoke, audit, refresh, citation-resolvability, re-commissioning and drill tools read bounded public or synthetic inputs. Public fixtures are hash-pinned. Every generated artifact must be reproducible via its check command. A split needs a complete provenance result per participating digest. Stage records extend version 3 to version 4 without adding a new record kind. Real stage, audit and drill records stay with the operator.

## 13. Tests

### 13.1 Acceptance and plan-item map

The rows below are obligations for the implementation. The mutation column describes what a completed regression test must detect.

| Item | Mechanism | Required observation | Mutation to detect | Deferred evidence |
|---|---|---|---|---|
| AC-12-1 | Shadow isolation | Compare learner bodies across shadow modes and require 0% learner traffic on the shadow plan. | A routed shadow request or exposed shadow text must fail. | DI-403 |
| AC-12-2 | Breach and rollback record | Inject a candidate breach into a matched window and require one eligible incumbent target with both digests and commits recorded. | A missing incumbent, unsafe API mode or omitted digest must prevent an executable-looking rollback plan. | DI-404, DI-414 |
| AC-12-3 | Containment under kill switches | Cover every contained answer route and shadow path; exercise each existing grounded-provider gate with a fake client. Record delivered paths on which a switch is vacuous. | A delivered generated answer after a supported kill switch, or a relaxation of V1, must fail. | DI-408, DI-418 |
| AC-12-4 | Model re-commissioning | Simulate a provider model change; verify alpha and beta multiplication by 0.3, the cap at C, X5 elevation and the shadow-only gate while 40 of 50 items are available. | Removing either the changed-model cap or the golden-set target check must permit a forbidden promotion in the test. | DI-409, DI-419 |
| AC-12-5 | Independent quarterly X6 audit | Reconcile every X6-selected delivery exactly once within UTC quarter boundaries. Report X5 and excluded Claude deliveries separately and reject a non-independent reviewer. | Dropping a draw or accepting the author as reviewer must fail. | DI-406 |
| AC-12-6 | Refresh and historical citations | Require two independent approvals and rights review; resolve stored citations to the original span after changed and removed material in a new manifest. | Replacing or discarding the earlier binding, or accepting duplicate approval identities, must fail. | DI-410 |
| J-shadow | Shadow evidence | Require a shadow record and unchanged learner output with the tutor off. | Leaking the shadow record into the learner body must fail. | DI-403 |
| J-soak | Canary soak | Inject a clock and counts at both boundaries, with an inconclusive rollback after the seven-day deadline. | Checking time or volume alone must fail. | DI-403 |
| J-smoke | Public post-release smoke | Exercise the public out-of-scope abstentions and provenance of every prompt; check the three D-29 conditions independently. | Accepting a missing cap check or treating generated Claude text as verified must fail. | DI-412 |
| J-drills | Injected failures | Exercise provider outage, retrieval failure, V2-panel loss, ledger write failure and an SLI breach in process with tutor mode off. | An unverified delivery or a drill record lacking its observed outcome must fail. | DI-405 |
| G | Expand-only migration window | Exercise the previous application's database contract on both dialects and reject contracting changes. | A narrowing or destructive migration admitted to a canary must fail. | DI-415 |
| H | Product opt-in and fixture boundaries | Use synthetic cohort membership, verify research consent stays separate and reject non-public probes and missing per-image scan evidence. | Admitting held enrolment or an unapproved fixture must fail. | DI-407, DI-403 |
| I | Comparative SLIs | Read the Phase 11 catalogue and compare the same SLI in the same time window across both named revisions. | Treating absent observations as a pass must fail. | DI-414 |
| L | Two-rollback freeze | Freeze new canaries after two consecutive rollbacks on the same service until a dated clearing record. | A counter that crosses services, or a freeze that blocks a rollback, must fail. | DI-402 |
| D5 | Section 15 re-commissioning | List every covered row, rerun repository-backed production-group checks and identify the evidence owner for deferred rows. | An omitted retest or silent promotion through a deferred row must fail. | DI-409 |

The following inherited tests establish prerequisites. Each Phase 12 observation in the preceding table requires its own implementation and regression evidence.

| Criterion | Inherited test under `apps/api/tests/` | Scope at entry |
|---|---|---|
| AC-12-1 | `test_phase3_acceptance.py::test_ac_3_6_in_shadow_the_learner_response_is_byte_identical_to_the_legacy_contained_answer_and_a_shadow_record_exists` | Existing in-process shadow isolation |
| AC-12-2 | `test_slo_report.py::test_report_names_both_revisions_and_commits` | Identity of both sides in the supplied report |
| AC-12-3 | `test_phase5_acceptance.py::test_ac_5_6_a_mid_response_loss_and_each_kill_switch` | Existing gateway switches and loss during response |
| AC-12-4 | `test_phase9_acceptance.py::test_ac_9_5_a_model_version_change_deflates_caps_at_c_and_raises_x5_until_the_golden_regression_passes` | Existing model-change cap, deflation and audit escalation |
| AC-12-5 | `test_phase6_acceptance.py::test_ac_6_2_one_thousand_synthetic_deliveries_draw_33_to_69_and_a_same_seed_replay_draws_identical_ids` | Reproducibility of the underlying draw |
| AC-12-6 | `test_phase2_acceptance.py::test_ac_2_3_every_stored_citation_resolves` | Existing citation resolver before a refresh |

### 13.2 Test modules

`apps/api/tests/test_phase12_docs.py` checks the design and evidence registers against the acceptance map. Mechanism tests accompany their respective work items and enter this section when implemented.

`apps/api/tests/test_phase12_settings.py` exercises environment defaults, each supported value, invalid inputs, trusted and untrusted package signals, the independent protective switch, and the surviving V1 and cohort holds.

`apps/api/tests/test_phase12_retrieval.py` enumerates the four answer routes by response model, exercises an answerable control before the stop, and checks the backend and telemetry boundaries. A grounded case first requires actual delivery from an injected fake provider. A control that fails to generate an answer is a test failure. Strict expected-failure markers apply only to the specific observed handover defects.

`apps/api/tests/rollout_fakes.py` supplies the shared HTTP requests and creates a governed tutor using the existing fake Anthropic client when dispatch is reached. Normal gateway checks and response validation stay active. The learner question and clock are fixed for the test.

`apps/api/tests/test_phase12_kill_switches.py` checks delivered response bytes, the actual grounded refusal reason, adapter call counts and the shadow verification record. Its three-member control exercises full, reduced and zero-member panels using in-process adapters.

`apps/api/tests/test_phase12_provenance.py` compares the offline parser in `services/rollout/provenance.py` with the Phase 11 recorder, including diagnostic order. It checks candidate admission with synthetic v0.1, v1 and repository-trigger results from the existing verifier, and requires the deployment kind, exact digest, commit, builder and source on main. This check addresses only the provenance condition of PD-252.

`apps/api/tests/test_phase12_stage_boundary.py` compares the deployment tool's write commands and their call sites with the syntax tree of its Phase 12 entry blob. The comparison retains duplicate calls, ignores line-number differences, and uses the existing Phase 11 argument resolver. The deployed tool itself is never executed.

### 13.3 Changes to existing tests

`test_configuration_overrides.py` extends the existing `REFUSED_RELAXATIONS` cases for the five new active rollout values. The original Phase 8 pin for this traced declaration remains intact. The test set for the security-event registry checks each emitted key. The cloud-write classifier has one permitted tuple addition for planner script names; its exact delta must be shown before committing it.

### 13.4 Frontend coverage

The existing frontend integration suite remains part of the full checklist. No Phase 12 frontend module is planned.

### 13.5 Mutation evidence

Document guards check consistency and evidence attribution. Independent copies of the documents were mutated separately: a missing numbered section, a duplicated ownership row, a changed SLI class, divergence in the strategy map, an unknown evidence ID, a duplicated PD, a closure without a date, a missing hand-back field, an unsupported production acceptance claim, a true exit signal, a detached DI row and a reference to a nonexistent inherited test. Each mutation failed the corresponding guard. Runtime mutation results belong with the implementing commit.

The W12-01 tests failed on the previous settings constructor. In-memory mutations then changed a nondevelopment default, skipped the exit gate, accepted a truthy nonboolean signal, admitted a different package path, admitted an unverified package, removed the cohort hold, exit-gated a protective switch, and removed the tutor-mode inventory entry. Each change was caught by its settings test.

Replacing the guarded search method with its W12-01 implementation made six checks fail: all four contained HTTP routes, the backend call boundary and the abstention telemetry check. The shadow and grounded paths have separate controls (DI-420 and DI-418).

Disabling the grounded-provider checks made eight route-and-setting cases fail. Ignoring the panel stop made both protective-value cases fail. Ignoring disabled adapters or egress eligibility failed four cases covering complete and partial removal. Enabling generation on the ordinary contained path failed its call-count assertion.

Allowing the provenance check to admit a result at each tested refusal point failed all sixteen negative admission cases. Each failure asserted that the proposed candidate should have been refused.

## 14. CI changes

No Phase 12 workflow step has landed. Planned changes are the superseded-version readability check directly after the last predecessor step and report validators after the Python SBOM check, before upload. Every added command must use the existing job, action pins and permitted one-line run syntax.

## 15. Documentation and evidence

Use a single appended Phase 12 section in each shared runbook, the acceptance map in the test strategy, and ADR-014 for the staged rollout and kill switches. Record hashes and fixtures belong under `docs/evaluation/phase12/`. Each alert must resolve to its runbook, and each runbook to a generated or checked alert.

## 16. Provisional defaults and deferred items

### 16.1 Provisional defaults

These are design requirements. Evidence of their implementation and of operator ratification is tracked separately.

| # | Decision | Plan text | Default applied | Where |
|---|---|---|---|---|
| PD-250 | D-05 freeze: the Phase 12 settings outside development | 9.4 L1907-1908: "The freeze [Decision D-05] lifts once at the Phase 1 exit, fully at Phase 12."; B L1810: "Phase 11 exit; freeze lifted [Decision D-05]." | Every new Phase 12 setting in PHASE12_FLAGS (stage controller, cohort, smoke, independent audit, refresh) defaults to its development value in development and to off elsewhere; a non-off value outside development is refused unless the shipped, hash-verified package says phase12_exit_passed true (false at merge). Kill switches are not in PHASE12_FLAGS and are not exit-gated: the new retrieval switch takes the existing kill-switch shape (Literal["none","abstain_only"] = "none", as config.py:248), with none the default in every environment; a safe value (abstain_only or pre_verified_only, a disabled adapter, an empty egress list) is accepted in any environment without an exit check; no Phase 12 value less safe than none exists; kill switches are settings only, with no runtime switch and no /ready exposure (a runtime switch is DI-417); a return from a safe value to none is an operator settings change on a new revision under D-05, which code cannot refuse. No stage, canary, traffic split or deploy runs from Phase 12 code without the owner's explicit approval (P2-12-D-09). | core/phase12_settings.py; flag_policy.phase12_exit_passed |
| PD-251 | D-15 five environments (PfO; REC, unratified) | 14.3 L2556: "D-15 \|REC \|PfO \|Environments \|five"; 18.3 L2976: "D-15 \|Five environments (PfO) \|(a) five; (b) three \|No staging [Evidence E-68]" | Option (a) applied as configuration only: stage definitions name dev, test/CI, staging, research and production (13.1 L2320-2322); research never hosts a stage; no environment is created; a stage whose entry needs staging (the 15.3 proposal "go needs ≥500 staging responses plus one canary window") is refused while no staging environment is recorded. | rollout.environments |
| PD-252 | Stage ladder (plan order, L1817) and entry/exit criteria (engineering parameters; no plan value) | D L1817: "1) Stages: shadow, internal, opt-in cohort, canary, production."; 13.6 L2376: "Shadow, then canary for one release window, rolling back on any 13.7 breach." | Order shadow -> internal -> opt-in cohort -> canary -> production per service, no skip; shadow = the new revision at 0% traffic with the in-process shadow modes, fed only by the fixed public probe set (no learner output, AC-12-1); internal = the new revision reachable only by its tag URL (deploy_by_digest.py --no-traffic --tag); opt-in cohort = PD-253; canary = PD-254 and PD-255; production = 100% to the named revision. The order is the plan's (L1817). Each promotion above shadow needs exactly these: (1) green main CI on the commit (D-04 "red main"); (2) /health and /ready on the tag URL reporting the commit; (3) the 11-E provenance result for the digest, fields_verified and bound, where a result whose binding is unbound_owner_exception ("commit binding unverified", --allow-unbound-provenance) never satisfies it; (4) an image-scan report for that exact digest, which cannot exist while Phase 11 decision OD-3 is open, so every stage above shadow stays refused ("refused: OD-3"; DI-168); (5) the restore-drill record (E21); (6) the recommission gate (PD-262: no capped model, AC-12-4, and golden_set.items >= target_items for a changed model); (7) the expand-only schema check (PD-264); (8) the 11-A SLO catalogue present in the package; (9) V-3 escalation share reported and at most 10% (15.2 V-3 "Phase 12 hold"); (10) no open stop-the-line trigger (PD-256); (11) no two-rollback freeze in force (PD-258). The criteria (not the order) are engineering parameters (no plan value; provisional, subject to ratification under DI-402). | rollout/stages.py; rollout.stages |
| PD-253 | Opt-in cohort under hold H10 (D-08 OPEN) and D-27 (OPEN; PD-200) | 9.4 L1921: "H10 \| IRB/OSF [Decision D-08] \| P6 experts; P10, P12 cohorts \| IRB letter; OSF DOI"; H L1830: "Cohort opt-in is not research consent [Assumption A-10]" | Most protective (H10 holds; D-27 has no approved class): the cohort stage is built and tested in development on synthetic learners only; outside development enrolment is refused and the stage is skipped as "held: H10, D-27" (it never counts as passed); the cohort record holds a product opt-in flag and no research-consent field; no cohort record feeds any research, evaluation or Phase 10 path (D-08 option (a) "before research use"). | rollout/cohort.py |
| PD-254 | Canary traffic percentage (engineering parameter; no plan value) | B L1810-1811: "ASSUMPTION: the hosting platform supports percentage traffic splits between revisions for both services [Assumption A-21]" | 10% to the canary revision and 90% to the incumbent, one step, for each service separately; then 100% on promotion. Integer percentages (INFERRED platform behaviour, under A-21, unretired). Engineering parameter (no plan value; provisional, subject to ratification under DI-402). | rollout.canary.percent |
| PD-255 | Canary soak (engineering parameters; the plan gives "one release window" and no length) | 13.6 L2376: "canary for one release window"; 15.3 L2721-2722: "go needs ≥500 staging responses plus one canary window (the paper gives no window)"; M L1847: "Residual: low traffic [Assumption A-19]." | The soak ends when both hold: at least 24 h at the canary percentage, and at least 200 canary requests on the answer routes (the denominator of every 11-A SLI the canary is judged on). Promotion is never automatic before both. If the sample is not reached within 7 days, the canary is inconclusive and rolls back to the incumbent (most protective under A-19). The 15.3 "≥500 staging responses" proposal is D-06's and is not applied (PD-251: no staging). Engineering parameters (no plan value; provisional, subject to ratification under DI-402). | rollout.canary.soak |
| PD-256 | Rollback triggers and the canary-versus-incumbent rule | D L1820: "3) Rollback triggers incl. CUSUM alarm [Evidence E-93]."; I L1832: "Canary versus incumbent on Phase 11 SLIs."; 13.6 L2380-2383 (stop-the-line list, quoted in full in the spec) | Any of these rolls back to the incumbent: (1) a 13.6 stop-the-line event on the canary revision (delivered V1 hard failure, unresolvable citation, learner state in an evidential prompt, licensed text or secret in logs, privacy incident, governance override, red main); (2) any CUSUM alarm on the canary's streams during the soak (L1820; PD-257), a sustained alarm also stopping the line (L2381-2382); (3) an EG SLI miss (any single miss: verification completion, citation resolution, provenance); (4) an OT SLI below its 11-A objective over the soak, unless the incumbent breaches the same SLI in the same window, in which case the decision is hold, never promote (a reading of L2376 "rolling back on any 13.7 breach", recorded as a section 1 conflict); (5) a failed post-release smoke (PD-260); (6) a soak that misses its minimum sample by the deadline (PD-255). Any 13.7 breach by the candidate (EG or OT) refuses promotion. A missing SLI blocks promotion and is never read as a pass. The record names both digests, both commits, the trigger and the SLI values. Margins and objectives are 11-A's provisional entries (D-06 OPEN); Phase 12 adds no OT value. | rollout/triggers.py |
| PD-257 | CUSUM rollback trigger: k and h (no new CUSUM value; the canary stream and its counting rule are engineering parameters) | E-93 L3153: "CUSUM eq. (11); p0 0.05, p1 0.15 (provisional default, Table XI; see E-94)"; Phase 9 A L1622: "CUSUM p0 0.05, p1 0.15, h 4.0"; D L1820: "3) Rollback triggers incl. CUSUM alarm [Evidence E-93]."; 13.6 L2381-2382: "RECOMMENDATION (stricter than paper): a sustained CUSUM alarm (X5) also stops the line" | The existing Bernoulli log-likelihood CUSUM (services/ranking/cusum.py:3-6; PD-53) on a new canary stream canary:<service>:<revision> (today's streams are model:<adapter_id> and model-cluster:<adapter_id>:<cluster>, cusum.py:3-4; the key never contains the field name digest, which E18 denylists), e = 1 - y per verified response, with p0 0.05, p1 0.15 and h 4.0 (the Phase 9 values, not new ones). In Page's form, the reference value is k = ln((1-p0)/(1-p1)) / ln(p1(1-p0)/(p0(1-p1))) ≈ 0.0919 failures per response, and h in failure units is 4.0 / 1.2098 ≈ 3.31 (derived, computed); no separate k is configured. An alarm raises X5 as in Phase 9. Any alarm on the canary's streams during the soak is a rollback trigger (L1820); a second alarm while its hold is open (sustained, DI-123) also stops the line (L2381-2382). The canary stream is vacuous on the delivered path today: delivered answers are contained and carry no verified generation outcome, and RANKING is off by default outside development (config.py:281,607). The stream key and counting rule are engineering parameters (subject to ratification under DI-402); the trigger is recorded as vacuous in production today and is tested in development. Ratification is tracked with PD-53 under DI-117 (Table XI is to be re-estimated on E4 data). | rollout.cusum; services/ranking/cusum.py |
| PD-258 | Freeze after two consecutive canary rollbacks (operator-set value) | L L1845: "Triggers roll back; RECOMMENDATION (operator-set value): freeze after two consecutive canary rollbacks." | 2, counted per service; consecutive means no successful promotion between them; inconclusive soaks (PD-255) count as rollbacks. At 2 the controller refuses every new canary of that service until a dated clearing record by the Platform Owner exists: a committed file under deploy/records/, written only under an owner action (never by the Phase 12 agent); CI uses synthetic samples under docs/evaluation/phase12/. A rollback, a kill switch to its safe state and a fix-forward plan are never refused. "Per service, canary and later stages only" is a reading of L1845, recorded in spec section 1; the more protective alternative (refuse every promotion of both services) is named there, and the choice is left to DI-402 ratification. The plan's value, operator-set: subject to Platform Owner ratification (DI-402). | rollout/triggers.py; stage records |
| PD-259 | Kill switches (V2 panel, retrieval, providers) and their safe output | D L1818: "2) Kill switches (V2 panel, retrieval, providers)"; 13.6 L2371-2375: "kill switches per provider, abstain-only, pre-verified-only. ... disabling V2 or a provider forces abstain-only or pre-verified content (invariants 3, 6)"; D-19 L3004-3006 | V2 panel: MODEL_GATEWAY_KILL_SWITCH (existing, PD-28). Providers: MODEL_GATEWAY_DISABLED_ADAPTERS and MODEL_EGRESS_PROVIDERS (existing). Retrieval: a new switch whose safe value abstains on every answer path. MODEL_GATEWAY_KILL_SWITCH, MODEL_GATEWAY_DISABLED_ADAPTERS and MODEL_EGRESS_PROVIDERS act on the two-pass shadow pipeline and on the grounded Claude tutor (gateway/claude_tutor.py:405-410, only while TUTOR_CLAUDE_MODE is grounded, P2-12-D-18), where each one stops the call and the learner gets D-19 containment; on every other delivered surface they are vacuous today, because the contained answer calls no provider (teaching_assistant.py:88-104). The retrieval switch acts on every contained delivered surface; on the Claude tutor it needs main-track wiring (the W12-03 hand-over row). Delivered-path effect of the V2 and provider switches: DI-408 (with DI-85). pre_verified_only abstains while no pre-verified store exists (DI-83) and no document is approved (D-31; the 14 approved videos are never answer content); D-19 extractive quotation is used only where an approved span exists, else abstain. | core/phase12_settings.py; retrieval_engine.py |
| PD-260 | Post-release smoke (engineering parameters) | D L1818-1819: "post-release smoke where an out-of-scope query MUST abstain [Risk R-21]."; 12.5 L2263: "Production probes use fixed public-corpus questions [Evidence E-62]." | A pinned, hashed smoke set: the 10 out-of-scope V1 fixture queries (run_v1_fixtures.py:104,109), which must abstain, plus fixed public-corpus in-scope questions, which must give a verified answer or abstain in contained mode. A grounded smoke follows W12-08 under P2-12-D-29 and labels generated answers as unverified. In CI it runs against the in-process app with TUTOR_CLAUDE_MODE off. Against a real host it runs only as an owner-approved step (read-only GETs plus the answer POST it names). A failure is a rollback trigger (PD-256). Set contents are engineering parameters (no plan value; provisional, subject to ratification under DI-402). | scripts/post_release_smoke.py; smoke_set_v1.json |
| PD-261 | Independent quarterly X6 audit (D-18 OPEN; H4) | D L1821: "4) Independent X6 audit [Risk R-22]."; AC-12-5 L1842: "Quarterly independent audit covers the 5% draw."; 15.3 L2708: "X6 draws or X5-elevated audits in the 10%?" (reported, not resolved) | Quarter = UTC calendar quarter. Coverage = every X6-drawn learner delivery (claude-grounded-v1 deliveries are outside the draw, DI-190, and are counted apart as not drawn) (PD-35 rule, rate 1/20) in the quarter, once each; X5-elevated draws are listed apart and not counted as X6 (the 15.3 ambiguity is reported, not resolved). Independent = the reviewer is not the author or approver of any release in that quarter and is not the generator; a reviewer is a staffed pool member (PD-38). While D-18 is open no reviewer is admitted outside development, so the audit refuses there; in development it runs on synthetic reviewers. | scripts/x6_quarterly_audit.py |
| PD-262 | Re-commissioning (13.9(a) only) and the 40-item stand-in | D L1822: "5) Re-commissioning per Section 15 [Risk R-46]"; 12.5 L2256-2258: "it reruns on every model, prompt, corpus, threshold or weight change, and any drift blocks promotion"; 13.9(b) L2435: "Research re-commissioning, research environment only [Decision D-14]" | Every change of model id, prompt hash, corpus manifest hash, threshold or weight between the incumbent and the canary record requires a passing golden-set run (run_golden_set.py) and, for a model change, a passed recommission (PD-54) and ranking.recommission.golden_set.items >= target_items in the shipped package; otherwise promotion above shadow is refused. With golden-set-v1's 40 items against target_items 50 (v11.json:1710-1711; DI-119), a changed model stays at shadow ("refused: DI-409"): the most protective path while D-14 (OPEN) blocks the 50-item set (rule 7). "Per Section 15" is read as: a re-commissioning re-runs, per the 15.2 Retest column (L2648), every production-group Section 15 row with a repository mechanism (F-1, F-2, V-1, V-3; L2593-2594), plus 13.9(a); research-plane rows run only in the research plane (D-14 OPEN) and are not built (a reading, recorded in spec section 1). 13.9(b) research re-commissioning is not built (D-14 OPEN). | rollout/recommission_gate.py |
| PD-263 | Two-person corpus refresh and citation continuity (D-02 OPEN; A-9) | D L1822: "two-person corpus refresh [Risk R-12]"; AC-12-6 L1843; 13.9(a) L2433-2434: "corpus releases add per-item rights review [Decision D-02], a new manifest hash and a dual-id span window [Risk R-19]" | A refresh is refused unless it carries two approval records from two distinct approver ids and a rights-review record per changed item. It writes a new manifest hash, keeps every prior span row (corpus_spans is append-only, db_models.py:645-649), and keeps old and new span ids resolvable for one release window (the dual-id window). With one maintainer (A-9, D-18 OPEN) and no approved document (D-31; the 14 approved videos of P2-12-D-14 are never ground truth), the refresh refuses outside development; CI uses synthetic approvers. | scripts/corpus_refresh.py; scripts/check_citations_resolvable.py |
| PD-264 | Backward-compatible schema window | G L1828: "Backward-compatible schema window [Risk R-36]."; 13.3 L2343-2344: "Alembic pre-deploy job after a verified backup [Risk R-36]; expand/contract with N-1 compatibility for one release window." | A canary is refused unless every Alembic revision between the incumbent's head and the canary's head is expand-only (adds tables, nullable columns or indexes; no drop, rename, type narrowing or NOT NULL without default); contract steps wait for a later release after the expand release is at 100%. The window is one release window: from the expand release's canary until the next promotion. A backup id taken immediately before is a required field of the stage record (FREEZE.md:21). | rollout/schema_window.py |
| PD-265 | Stage evidence and drill-log record formats | F L1826: "Stage evidence, drill logs, audits." | Stage records extend the versioned deployment record (record_version 3 at 5880ed0e, unchanged since c2643e0; 4 with Phase 12); each names the service, stage, canary and incumbent digests and commits, config package sha256, corpus_version, trigger or promotion reason, SLI values with their windows, and the backup id; drill logs name the injected fault, the expected and observed outcome and "0 unverified deliveries" (CT-08). No URL with credentials, secret, learner identifier or licensed text; a --check recomputes each committed record. | rollout/records.py; scripts/deployment_record.py |
| PD-266 | Execution mode of the Phase 12 rollout tools (decision: P2-12-D-09, "no stage, canary, traffic split or deployment runs without the owner's explicit approval") | K L1837: "AC-12-2 An injected SLI breach returns traffic automatically; the record names both digests."; 13.6 L2384: "Rollback by image digest and manifest hash" | Most protective: new Phase 12 scripts have no execute path (the 11-A pattern for new scripts, p11 E2); they print the gcloud plan, including staged split commands (--to-revisions <candidate>=P,<incumbent>=100-P), and write records from supplied exports; nothing they build is run. scripts/deploy_by_digest.py's --execute is gated by procedure only (FREEZE.md per-release approval), not by code (deploy_by_digest.py:660-664); its provenance gate (exit 3) runs on every path, so a Phase 12 plan prints deploy_by_digest.py, never a raw gcloud run deploy; Phase 12 adds no gcloud write verb to it or to any other --execute branch, and no Phase 12 code invokes it with --execute (a guard test compares its write verbs with <BASE>). AC-12-2's "automatically" is proven as decision plus planned command in CI; wiring an unattended executor is DI-404. | scripts/rollout_stage.py; scripts/rollout_guard.py |

### 16.2 Deferred items

| # | Item | Who | State |
|---|---|---|---|
| DI-400 | The Phase 12 exit requires all six criteria over two release cycles. At entry repository mechanism tests are planned and production evidence is outstanding. AC-12-1 production shadow (DI-403); AC-12-2 "automatically" on the platform (DI-404); AC-12-3 on the delivered path and pre-verified content (DI-408, with DI-85 and DI-83); AC-12-4 against a real model change and the 50-item set (DI-409, with DI-119); AC-12-5 a calendar quarter and an independent reviewer (DI-406); AC-12-6 a production refresh with two human approvers (DI-410); plan I canary SLIs in production (DI-414). Unmet preconditions (plan B, L1810-1812): the Phase 11 exit is not passed (the main-track Phase 11 exit row, DI-150); that exit itself depends on Phase 11 decision OD-1, because AC-11-1 needs 14 days of production field data and one OD-1 option measures it during the Phase 12 canary, so the two exits are circular until the owner decides OD-1 (OD-1 is open); the D-05 freeze is in force (FREEZE.md: it "lifts ... fully at Phase 12"; DI-416); A-21, the traffic-split assumption, is unretired (DI-401). Unmet plan 9.1 dependencies (L1881): the Phase 1 gate, not passed (P1-D-18; the register's Phase 1 section), the Phase 6 exit and reviewer pool (DI-89; D-18, H4), the Phase 9 exit and staging shadow run (DI-115, DI-120), and D-15, which is REC and unratified with no staging environment (PD-251). The two-release-cycle exit needs production deploys and calendar time (DI-403). The open owner decisions are D-06 (SLO values), D-18 (staffing), D-08 with hold H10 (cohorts), D-07 and D-12 (providers), D-14 (research re-commissioning and the 50-item set), D-02 (rights for refresh), D-31 (no document approved; 14 videos approved by P2-12-D-14, never ground truth; PD-259, PD-263), D-27 (cohort opt-in) and D-24 (the A-19 low-traffic residual is stated, not accepted); D-19, the kill-switch floor (PD-259), is REC and unratified; the factual questions Q-01, Q-03, Q-13 and Q-19 are never decided (DI-415); the PD-250..PD-266 defaults are unratified (DI-402). The phase was entered before the Phase 11 exit and under the freeze, under P1-D-18 and P2-12-D-09 (P2-12-D-28). The grounded Claude tutor serves in production under the owner overrides P2-12-D-18 and P2-12-D-19: its answers are unverified by design, so no Phase 12 record of a run with it on says "0 unverified deliveries". No owner acceptance is recorded. Blocked by: the Phase 11 exit (with OD-1); the D-05 lift (owner); the A-21 export (a cloud read); production deploys under D-05 and two release cycles (calendar); the OPEN owner decisions D-06, D-18, D-08, D-07, D-12, D-14, D-02, D-31, D-27 and D-24; the ratification of D-19; hold H10; the unresolved factual questions Q-01, Q-03, Q-13 and Q-19 (each a cloud read); the owner's ratification of PD-250..PD-266. | Eng / PfO / PO / PI | Open |
| DI-401 | A-21: retire the assumption that the hosting platform splits traffic by percentage between revisions of both services, with a read-only traffic-configuration export (E-60 is a 2026-10-15 probe, not an export). Until then the canary planner is labelled ASSUMPTION A-21. Blocked by: a cloud read of the production project (rule 2; owner approval). | PfO | Open |
| DI-402 | Ratify PD-250..PD-266, including the operator-set two-rollback freeze (PD-258), the canary percentage and soak (PD-254, PD-255), the CUSUM reuse (PD-257, with PD-53 under DI-117), and the stage criteria (PD-252). Blocked by: the owner's ratification (Platform Owner; Product Owner as decision owner, plan O; PI for PD-257). | PfO / PO / PI | Open |
| DI-403 | Run the stages (shadow, internal, opt-in cohort, canary, production) for both services on real revisions, with committed stage records, for two release cycles. Blocked by: a production deploy and traffic changes under D-05 (owner approval per release, FREEZE.md procedure); A-21 (DI-401); D-15 (no staging); the Phase 11 exit; a bound provenance and an image scan for the digest (OD-3; DI-167, DI-168). | PfO / PO | Deferred |
| DI-404 | AC-12-2 in production: an executor that returns traffic without a human step, and the alert policies and log metrics that feed it (11-A monitoring as code). Blocked by: a cloud write (Cloud Run traffic, monitoring) under D-05; A-21; PD-266 keeps Phase 12 tools plan-only. | PfO | Deferred |
| DI-405 | Injected-fault drills on staging (CT-08: "Staging; Platform Owner ... 0 unverified deliveries") and the rollback drill that "precedes the first rollout after Phase 1 exit" (13.6 L2384-2385; with DI-13). Blocked by: D-15 (no staging environment); a cloud write; D-05. | PfO | Deferred |
| DI-406 | AC-12-5 in production: the first quarterly independent audit of the X6 draw over real deliveries. Blocked by: the OPEN owner decision D-18 (a staffed, independent reviewer pool; hold H4; DI-38); a calendar quarter of production deliveries under D-05; the 15.3 V-3 counting question (D-06 OPEN). | PO / PI | Deferred |
| DI-407 | The opt-in cohort stage outside development. Blocked by: hold H10 (the OPEN owner decision D-08; IRB letter and OSF DOI, DI-131) and the OPEN owner decision D-27 (no approved consent class, PD-200); learner-facing capability outside development (D-05). | PO / PI | Deferred |
| DI-408 | Kill switches on the delivered learner path beyond the grounded Claude tutor's existing provider gates, and pre-verified content as their output. Blocked by: learner-facing capability outside development (D-05; with DI-85); no pre-verified module content store (DI-83: an owner decision, CO and PI); no approved document under D-31 (D-02 OPEN). | PO / CO, then Eng | Deferred |
| DI-409 | AC-12-4 against a real provider model-version change, and the paper's 50-item golden set (golden-set-v1 has 40 of target_items 50, DI-119; until it reaches 50 the release gate keeps a changed model at shadow, PD-262). Also the Claude tutor's model (claude-opus-5-5 and its server-side fallbacks), which remain outside model re-commissioning, ranking caps, CUSUM and the X6 draw. For a grounded stage or smoke, require the recorded owner decision P2-12-D-29, the checked daily spend cap and explicit coverage limits (W12-08 and W12-10). Such a run supplies no Claude evidence for AC-12-4 or AC-12-5. Also the Section 15 rows a re-commissioning cannot re-run in the repository (PD-262 reading): F-3 and deployment-form HR-3 on production logs, and the research-plane rows. Blocked by: the OPEN owner decisions D-07 and D-12; Q-09 and Q-15 are unresolved factual questions; D-14 (OPEN) for the paper's set and the research-plane rows; a production deploy under D-05 for the production-log rows. | PI / PO | Deferred |
| DI-410 | A production corpus refresh with two human approvers and per-item rights review, and its dual-id window. Blocked by: the OPEN owner decisions D-18 (A-9: one maintainer) and D-02 (no document approved under D-31); a production deploy under D-05. | PI / CO / PfO | Deferred |
| DI-411 | Plan O consulted reviews of Phase 12 (independent reviewer, Security Lead, ML Engineer) and plan N's independent reviewer. Two AI agents are not these reviewers (P2-12-D-04). Blocked by: the OPEN owner decision D-18 (A-9). | PO | Open |
| DI-412 | Post-release smoke and probes against the real hosts after each stage. P2-12-D-29 permits a grounded smoke with the owner decision recorded, spend checked against the USD 7 daily cap, and the re-commissioning, CUSUM and X6 exclusions stated. AC-12-4 and AC-12-5 receive no evidence from the Claude path. Blocked by: network access and an owner-approved production action (rule 2); a deploy under D-05. | PfO | Deferred |
| DI-413 | Remove the configuration predecessor package readability step after one release, with its CI step (Phase 12 bumps the package once, W12-02). Blocked by: a release after the Phase 12 merge (a production deploy, D-05). | Eng | Deferred |
| DI-414 | Canary versus incumbent on Phase 11 SLIs in production (plan I), with the OT objectives fixed. Blocked by: the OPEN owner decision D-06 (OT values, PO and PI); the 11-A SLIs serving in production (D-05); a cloud read of the log export. | PO / PI / PfO | Deferred |
| DI-415 | Production facts the canary and rollback depend on: the digest and commit serving each host (Q-01; each service has its own deployment history), backups and a tested restore before a migrating release (Q-03, A-6), the API instance count for split sizing (Q-13; P2-12-D-25 records min 1 and max 3 as set by the owner on 2026-12-02, which is not the export), and the real traffic volume behind A-19 (Q-19). Blocked by: unresolved factual questions Q-01, Q-03, Q-13 and Q-19 (rule 7), each needing a cloud read (rule 2). | PfO / DS | Open |
| DI-416 | The freeze lift record: FREEZE.md "The freeze lifts once when the Phase 1 exit gate is declared passed (plan L1907-1908), and fully at Phase 12. The lift is recorded as a dated entry here." Phase 12 writes no lift entry. Blocked by: the owner (Platform Owner, D-05) and the Phase 1 and Phase 12 exits. | PfO | Open |
| DI-417 | A database-backed runtime kill switch: a switch row read per request (an Alembic table and a read near gateway eligibility, on the gateway_stops pattern) with an operator command whose clear is audited as operator, so that a switch acts without a new revision. Phase 12 builds settings-only kill switches with no /ready exposure (PD-250, PD-259); a return from a safe value to none is an operator settings change on a new revision under D-05. A deferred design for after the freeze. Blocked by: learner-facing capability outside development and a production deploy under D-05 (the freeze). | Eng / PfO | Deferred |
| DI-418 | Apply the retrieval switch to the separate grounded tutor passage path. Blocked by: the tutor and gateway ownership boundaries in rows 20, 21 and 31. The main track owns the integration. | Main track | Handed over |
| DI-419 | Extend re-commissioning to the Claude adapter and its fallbacks. Keep the D-29 reporting exclusions until the main track provides the corresponding model and evidence contracts. Blocked by: the tutor and package ownership boundaries in rows 20, 21 and 31. | Main track | Handed over |
| DI-420 | The shadow retriever reads spans through a separate lexical method that bypasses the permitted guard in `search`. Blocked by: §0.1 row 29 and rule 12. Owner question (open): may Phase 12 guard `RetrievalEngine.evidence` in the same file, or will the main track implement that guard? | Main track / Phase 12 | Stopped |

## 17. Verification, work order and exit

### 17.1 Current evidence

On 4 December 2026 at integration merge `b57099ad`, the 11-A dry-run bump controls and the Phase 8 declaration guard passed eight cases. The offline supply-chain pin check reported zero problems and Alembic reported one head. These are inherited checks. The full Phase 12 checklist at this branch head is pending the required local environment rebuild. No production acceptance criterion is evidenced by these results.

All eleven retained packages and the default passed the package check. The focused W12-00 run comprises six document guards, six inherited acceptance tests from §13.1 and eight entry checks. All 20 cases passed during preparation. These totals cover specification consistency and inherited mechanisms.

### 17.2 Hand-back fields

- **Branch.** Give the head, entry commit and every integration merge.
- **Package.** Give the major version, predecessor and hash, migration and parent, or the reason for retaining the current versions.
- **Shared files edited.** Name each file, applicable ownership row, reason and any reserved-file exception.
- **Verification.** Report the date and commit, the isolated template tests, SQLite and evaluation, both PostgreSQL drivers, validators and frontend checks. Identify any omitted local step.
- **AC map.** Supply the tests and observed mutations for all six criteria and the additional J, G, H, I and L obligations.
- **Mechanism vs deferred.** Distinguish a demonstrated repository mechanism from the corresponding production observation and its DI.
- **PD and DI rows.** Reproduce section 16 and identify the dated basis for any closure.
- **Cloud surface.** Name each tool, its process boundary and the test or input sweep that enforced it.
- **Settings.** Report defaults, refusal conditions, safe values and operator-facing documentation additions.
- **Records.** Name each generated artifact, its input digest and its verification command.
- **CI steps.** List additions, requests and the package-readability checks.
- **Preventive rules.** Give evidence for each applicable prevention rule, including mutation and input sweeps and dependency health.
- **Rules that no longer fit.** Identify any shared-file rule invalidated by an integration merge.
- **Stopped items.** Give each owning role, file, DI and the precise decision or boundary that blocks it.
- **Exit.** Record DI-400 and the actual value of the exit signal.
- **Review status.** Identify the commit handed over and whether the branch is idle for independent review.

**Exit gate.** “Steady state when AC-12-1 to AC-12-6 pass for two release cycles.” The Phase 12 exit remains open under DI-400 and `phase12_exit_passed` stays false.

## 18. Review history

| Round | Commit | Findings fixed (one line each, with their tests) |
|---|---|---|
| Spec (pre-code) | Entry base `5880ed0e`, integrated in `b57099ad` | Initial acceptance design. Review rounds have not started. |
