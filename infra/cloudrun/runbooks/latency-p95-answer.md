# Runbook: latency-p95-answer

SLO latency p95, answer routes. Alert definition: `infra/monitoring/alerts/slo.json` (`latency-p95-answer`; package operations.slo latency-p95-answer (PD-79)). Provisional until D-06 and D-18 (exit P). **Not set up yet:** the alert policy is not created (a cloud write under D-05), so run the Signal check by hand until it is.

## Signal

- The share of `http.request` lines over the answer routes (POST /tutor/turns, /qa/ask and /assistant/chat) slower than 6000 ms exceeds 1/20, the p95 objective's allowance (rolling 28 days, PD-79).

## Severity

SEV-2 for a missed objective. **No automatic alert exists for it** over the rolling 28 days. `scripts/slo_report.py`, run by hand, reports per Cloud Run revision over the lines and times given to it, not a total for the environment. A fast burn under the package's page policy (burn rate 14.4 over 1 hour, confirmed for 5 minutes) pages as SEV-1 (`sev1-page`). `--plan` prints that policy disabled until D-06 fixes a minimum number of learner requests, because one slow request can meet it when traffic is low. Until then a full failure of this row opens at most the SEV-3 ticket, unless `/ready` fails too (`service-outage`). A slow burn under the ticket policy (6 over 6 hours, confirmed for 30 minutes) is a SEV-3 ticket (`sev3-ticket`).

## First 15 minutes

1. Find the slow route templates (`http-request-latency` by `route`). Read the lines in Logs Explorer with the condition's filter after its resource clause (`infra/monitoring/alerts/`); each line carries `versions` (commit, `cloud_run_revision`, `schema_revision`, the package version and sha256, `corpus_version`).
2. Check the database and provider latency (`gateway-call-latency`, `search-latency`).

## Mitigate

- A new revision: roll the API back by revision name ([deployment.md](../deployment.md), Rollback).
- Load: scale the service (a cloud write, D-05) only with approval.
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- The burn rate falls below the ticket policy.

## Record

- The routes and the p95 per revision.
- A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
