# Phase 8 provisional learner consent

PD-200 uses consent version `d27-unresolved-v1` while D-27 remains open. The three classes are adaptation, analytics, and research. Absent or stale state denies phase-controlled processing. Development may record adaptation and analytics grants for synthetic evaluation. Research grants are refused in every environment. Outside development the freeze retains the current processing policy and refuses new grants.

The consent row uses `user_id` and `consent_class` as its key and records `consent_version`, `granted`, `updated_at`, and `source`. Consent changes append an erasable history row. Guest consent does not become account consent when a record is claimed.

The retention register covers every user-keyed table. Durable records stay until erasure unless a specific expiry applies. With `LEARNER_PRIVACY=on`, the job recognizes bound guests by provider. Guest consent ages from its update time, and guest legacy-upgrade records expire after 365 days while a digest protects the one-shot rule. Sessions use explicit expiry. Bindings remain until erasure. Identifier-free linking and erasure audit rows expire after 365 days in every privacy mode. Support contacts retain their separate 540-day rule under P2-12-D-05.

The digest-keyed `learner_write_guards` table holds active guards and erasure epochs. In every privacy mode, rows in either state expire after 365 days without a guarded write or erasure, measured by `last_used_at`. Earlier request observations also expire after 365 days. The guest credential tombstone remains a separate control.

| Table | Retention class |
|---|---|
| `analytics_events` | `guest-created/durable-until-erasure` |
| `arena_match_records` | `guest-created/durable-until-erasure` |
| `arena_profiles` | `guest-created/durable-until-erasure` |
| `builder_runs` | `guest-created/durable-until-erasure` |
| `builder_shares` | `guest-created/durable-until-erasure` |
| `guest_legacy_upgrades` | `guest-upgrade-age` |
| `guest_revocations` | `credential-protection` |
| `learner_assessment_facts` | `guest-created/durable-until-erasure` |
| `learner_consent_changes` | `guest-created/durable-until-erasure` |
| `learner_consents` | `guest-updated/durable-until-erasure` |
| `learner_issued_replicas` | `guest-created/durable-until-erasure` |
| `learner_profiles` | `guest-created/durable-until-erasure` |
| `learner_record_operations` | `guest-created/durable-until-erasure` |
| `learner_records` | `guest-created/durable-until-erasure` |
| `learner_replicas` | `guest-created/durable-until-erasure` |
| `learner_subjects` | `until-erasure` |
| `learning_pulses` | `guest-created/durable-until-erasure` |
| `notes` | `guest-created/durable-until-erasure` |
| `peer_reviews` | `guest-created/durable-until-erasure` |
| `project_submissions` | `guest-created/durable-until-erasure` |
| `public_handles` | `guest-created/durable-until-erasure` |
| `qa_interactions` | `guest-created/durable-until-erasure` |
| `quiz_attempts` | `guest-created/durable-until-erasure` |
| `tutor_threads` | `guest-created/durable-until-erasure` |
| `tutor_turn_idempotency` | `linked-key-expiry/otherwise-guest-created/durable-until-erasure` |
| `tutor_turns` | `guest-created/durable-until-erasure` |
| `user_accounts` | `until-erasure` |
| `user_sessions` | `session-expiry` |
| `v3_claims` | `until-erasure` |
| `v3_flags` | `guest-created/durable-until-erasure` |
| `tutor_provider_invoice_months` | `invoice-closure-13-months` |
| `tutor_provider_attempts` | `invoice-closure-13-months` |
| `tutor_provider_accounting_movements` | `invoice-closure-13-months` |

### AI tutor submission keys

| Financial or operational table | Contents | Current retention |
|---|---|---|
| `tutor_provider_attempts` | Restricted, learner-free accounting state and measured usage | P2-12-D-41. Keep for 13 calendar months after the original UTC month's invoice closes. Purge only final accounting states. |
| `tutor_provider_accounting_movements` | Charges and releases, settlement or adjustment and its evidence digest | Delete with the eligible attempt, before deleting its parent row. |
| `tutor_provider_invoice_months` | Original month and final-invoice marker | Delete last, once its retention period has elapsed and every attempt for that month is gone. |
| `tutor_provider_dispatch_policy` | Database-wide UTC cutover | Retained across revisions, erasure and routine cleanup. Retired only when decommissioning protected dispatch. |

Under P2-12-D-30 (A-2), enabling duplicate-request protection gives each eligible submission a replay window of at most 24 hours. The personal binding and cached reply use `tutor_turn_idempotency`. Its optional `tutor_provider_replay_links` row identifies the attempt, route and expiry. Erasure removes the binding and reply. The retention job also removes expired replay copies. Ordinary conversation history follows the study-record policy above.

A separate `tutor_provider_key_tombstones` row contains only the submission-key fingerprint and key expiry. It survives erasure so that the same submission cannot be claimed again. The retention job deletes it seven days after the key expires. The restricted `tutor_provider_attempts` and `tutor_provider_accounting_movements` tables record amounts, times and accounting state for reconciliation. They contain no learner identifier, question, answer or raw submission key.

An uncertain charge remains on its original UTC day and becomes an estimate 48 hours after the request deadline. Restricted attribution fields hold the tutor's nonsecret provider key ID, model and token counts from a measured response, and a digest for an owner-imported adjustment. The application discards the recovered message content. No provider request reference is collected. The monthly invoice marker closes adjustments. Financial settlement does not extend retention of the learner's replay or the seven-day fingerprint.

Under D-30 and D-41, account export and erasure cover the personal conversation and replay binding. The independent financial rows have no learner identifier. They stay outside personal exports and survive erasure until the financial retention job removes them.
