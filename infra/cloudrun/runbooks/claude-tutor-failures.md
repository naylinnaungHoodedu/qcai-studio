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

## Severity

SEV-2 goes to `sev2-daily-digest`. The plan creates one policy definition per log match with an 86400-second notification rate limit per policy. A healthy HTTP response can conceal fallback. A daily digest is too late for a release decision, so check these events directly during a stage.

## First 15 minutes

1. Hold promotion. Keep the incumbent serving if it is healthy. Preserve the paid-dispatch cutover and spending limits.
2. Group by `versions.cloud_run_revision` and `versions.commit`. Compare candidate and incumbent over the same UTC window. Look at `jsonPayload.event` on the API revision. Call and preparation lines can be INFO.
3. Exclude normal `model_abstained`, `refusal`, `daily_cap` and `principal_cap` outcomes. Do not increase a cap, retry a paid call or interpret a missing answer as proof of zero cost.

## Mitigate

If the fault is confined to the candidate, use the approved rollback procedure in the [deployment guide](../deployment.md). Roll back **by revision name** to the previous known-good compatible API revision. Verify its tagged `/health`, `/ready`, commit, submission mode and release record first. A digest alone cannot identify settings. Keep the cutover marker. Never restore unprotected paid dispatch.

For a shared failure or an unsafe rollback target, keep the rollout on hold. The release lead can contain new calls under the [paid tutor procedure](../deployment.md#paid-tutor-submissions-at-package-v11-d-30). For a protected application rollback require `replay-only`, preserved completed responses and contained behavior for fresh requests.

## Verify

Confirm the serving revision and traffic assignment. Verify the expected tutor mode and a safe replay. Check for new errors over a comparable traffic window and reconcile usage holds and ledger coverage. Before resuming grounded traffic require the approved checks, including a `ready` preparation. Silence alone is insufficient when calls are disabled or the cap has been reached.

## Record

Record UTC bounds, revision names, commits, event counts, error classes, disposition of holds, action taken and recovery evidence. Leave out learner identifiers, questions, answers, passages and configuration values.
