# Runbook: shadow-pipeline-faults

Shadow pipeline faults, V1 latency and the bound-claim ratio. Alert definition: `infra/monitoring/alerts/events.json` (`shadow-pipeline-faults`; infra/cloudrun/observability.md, Phase 3 and Phase 4 SLIs). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- `tutor.two_pass.shadow_failed`, `tutor.two_pass.render_failed`, `tutor.v1.checker_unavailable` or `tutor.ledger.append_deferred`: a shadow run or a checker failed, or a ledger append was deferred.
- The V1 p95 latency above the package's `v1.stop.v1_p95_latency_ms` (250 ms).
- The shadow bound-claim ratio below 1.0 (sum of `ratio_bound` over sum of `ratio_proposed`). `--plan` prints no policy for this ratio (`infra/monitoring/README.md`), so read it by hand.

## Severity

SEV-3, a ticket (`sev3-ticket`): the shadow tracks change no learner delivery. A deferred append that ends `append_failed` is a provenance miss (`provenance`, SEV-1).

## First 15 minutes

1. Read the `step`, `error` (class) and counts. Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).

## Mitigate

- Fix the renderer, checker or budget on a branch with a test; the shadow and budget settings are in the Phase 3 and Phase 4 runbooks of [deployment.md](../deployment.md).

## Verify

- The fault rate returns to 0 and the p95 to its budget on the new revision.

## Record

- The step and the error class; never the claim or the rendered text.
- A SEV-3 is a ticket; it needs no post-mortem. Open an incident row only if it turns out to be SEV-1 or SEV-2.
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
