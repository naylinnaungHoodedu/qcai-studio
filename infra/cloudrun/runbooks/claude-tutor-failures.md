# Runbook: claude-tutor-failures

**Prepared only.** These counters and alert policies are not created in the cloud. Use the checks below during an incident. Applying the definitions requires a separate operational decision under D-05.

## Signal

One matching API log event meets the provisional threshold (D-06). The alert definition in `infra/monitoring/alerts/events.json` has four log matches. The four counters in `infra/monitoring/metrics/events.json` use the same filters. The counters count events, so one affected turn can contribute more than once.

When a paid answer fails, the learner can still receive an approved course quotation or an abstention. An incomplete answer record causes an abstention. A warm-up failure can delay the first call without affecting every turn. A late usage fault can affect accounting after the learner has already received a response.

| Event | How to distinguish the cause |
|---|---|
| `claude_tutor.call` | `reason=error` includes an `error` code such as `timeout`, `connection`, `status_503` or `deadline`. A separate `reason=deadline` can occur before a stream opens. Compare `before_gates_ms`, `budget_ms`, `sdk_ms` and `latency_ms` when present. |
| `claude_tutor.failed` | `error` gives an exception class. Check `reason` when present. `recover_late_usage` means settlement of a late result failed. Check the accounting hold before assuming a charge was released. |
| `claude_tutor.warmup` | Only `status=failed` matches. Read `error`, `import_ms`, `import_cpu_ms`, `client_ms` and `index_ms`. An `incomplete` preparation still blocks the staged readiness check. |
| `claude_tutor.settings_invalid` | The process logs the `error` class once and treats the mode as off. Compare the release configuration with its approved revision. |

| `error` value | Meaning and first check |
|---|---|
| `bad_request` | Request refused, possibly for insufficient credit. The owner checks the Console balance and limits. |
| `authentication`, `permission_denied` | The owner checks the workspace, key scope and bound secret by name and version. Keep its value private. |
| `not_found` | The requested model may be unavailable to this key. Compare `requested_model`. |
| `rate_limited`, other `status_4xx` | The provider refused the request. No charge is expected. Do not raise a limit. |
| `status_5xx`, `connection`, `timeout` | Check the provider and network. The reservation is normally kept. |
| `status_200` | An error event occurred inside an open stream. The request failed and the reservation is kept. |
| `deadline` | The turn ran out of time after the stream may have opened. The reservation is kept. |
| `sdk_missing`, `sdk_error`, `unexpected` | Check the image and code. Compare revisions. |

A rollback cannot repair a key, credit or provider fault affecting both revisions.

**Outside these filters.** A missing key, a passed `TUTOR_CLAUDE_EXPIRES_AT`, a kill switch (`MODEL_GATEWAY_KILL_SWITCH` or `RETRIEVAL_KILL_SWITCH`), a disabled adapter or a missing egress opt-in normally produces neither `claude_tutor.call` nor `claude_tutor.warmup`. The four filters see neither event. After expiry `/health` omits `claude_tutor`. The other gates can leave it reporting `grounded`. If a grounded revision has tutor traffic and neither event, compare its setting names and secret version with the approved release.

## Severity

SEV-2 goes to `sev2-daily-digest`. The plan creates one policy definition per log match with an 86400-second notification rate limit per policy. A healthy HTTP response can conceal fallback. A daily digest is too late for a release decision, so check these events directly during a stage.

## First 15 minutes

1. Open the matching line and note `event`, `reason`, `error`, `status` and `versions.cloud_run_revision`. During a rollout, start no further stage and keep the incumbent serving if it is healthy. With one revision serving, change nothing until the cause is known. Learners still get a contained answer. Preserve the paid-dispatch cutover and spending limits.
2. Group by `versions.cloud_run_revision` and `versions.commit`. Compare candidate and incumbent over the same UTC window. Look at `jsonPayload.event` on the API revision. Call and preparation lines can be INFO.
3. Exclude normal `model_abstained`, `refusal`, `daily_cap` and `principal_cap` outcomes. Do not increase a cap, retry a paid call or interpret a missing answer as proof of zero cost. These abstentions also raise no tutor failure alert. Check `max_tokens`, `stop_*`, `unparsable`, `unknown_decision`, `invalid_answer`, `no_citation`, `citation_not_sent` and `invalid_reading_source`. A few are normal. Compare their share of `claude_tutor.call` between revisions. The rate threshold awaits D-06. An `accounting_overrun` closes the UTC day for everyone. Follow [gateway-spend-cap](gateway-spend-cap.md) for `gateway.budget_exhausted`.

## Mitigate

If the fault is confined to the candidate, use the approved rollback procedure in the [deployment guide](../deployment.md). Roll back **by revision name** to the previous known-good compatible API revision. Verify its tagged `/health`, `/ready`, commit, submission mode and release record first. A digest alone cannot identify settings. Keep the cutover marker. Never restore unprotected paid dispatch.

For a shared failure or an unsafe rollback target, keep the rollout on hold. The release lead can contain new calls under the [paid tutor procedure](../deployment.md#paid-tutor-submissions-at-package-v11-d-30). Return to a revision by name only when the tagged `/health` of the serving and the target revision report the same `tutor_submission_keys` (normally `uuidv7`). If the modes differ or one is not reported, treat the target as unsafe, stop and follow [Rollback](../deployment.md#rollback).

Containment is a separate, approved step that stops the paid tutor for everyone. To stop new paid calls directly, make a settings-only revision with `TUTOR_CLAUDE_MODE=off` (cloud write, D-05 approval, [A settings-only revision of the API](../deployment.md#a-settings-only-revision-of-the-api)). Stored answers still replay. For containment on a revision with paid dispatch switched off and the cutover kept, such as `qcai-api-00071-tag`, require `replay-only`, preserved completed responses and contained behavior for fresh requests before it takes traffic. Never route traffic to `qcai-api-00068-qep` or an older revision.

During a canary, take the rollback decision with [canary-rollback](canary-rollback.md). For holds use [Reconciling an uncertain provider bill](../deployment.md#reconciling-an-uncertain-provider-bill).

## Verify

Confirm the serving revision and traffic assignment. Verify the expected tutor mode and a safe replay. Check for new errors over a comparable traffic window and reconcile usage holds and ledger coverage. Before resuming grounded traffic require the approved checks, including a `ready` preparation. Silence alone is insufficient when calls are disabled or the cap has been reached.

## Record

A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).

Record UTC bounds, revision names, commits, event counts, error classes, disposition of holds, action taken and recovery evidence. Leave out learner identifiers, questions, answers, passages and configuration values.
