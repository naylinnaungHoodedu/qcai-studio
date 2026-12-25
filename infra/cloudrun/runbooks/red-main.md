# Runbook: red-main

Stop the line: main is red. Alert definition: `infra/monitoring/alerts/events.json` (`red-main`; infra/monitoring/stop-the-line.md; infra/cloudrun/observability.md, Phase 1 (CI pass rate)). Provisional until D-06 and D-18 (exit P). **No policy sends this alert:** its only source is GitHub Actions, and `monitoring_config.py --plan` prints no policy for it. Run the Signal check by hand.

## Signal

- The latest `cs595-quality-gates` run on main did not succeed (`gh run list --workflow cs595-quality-gates --branch main --limit 1`). It has no runtime event: GitHub Actions is the source.

## Severity

SEV-1. A stop-the-line trigger (plan L2380-2381; `infra/monitoring/stop-the-line.md`): hold every release and promotion until it is cleared. A red main is a stop-the-line condition: nothing merges and nothing deploys until it is green.

## First 15 minutes

1. Open the failing job and step; decide whether the failure is the commit's or the runner's (a transient runner fault is re-run once).
2. Stop merging; announce it in the daily digest issue.

## Mitigate

- Revert the commit that turned main red, or merge a fix with the test that caught it. Never weaken a test to turn main green.
- A release waits for a green run on its exact commit ([deployment.md](../deployment.md), build one commit).
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- A green `cs595-quality-gates` run on the new head of main, every job.

## Record

- The run id that went red, the cause and the run id that turned it green.
- File a SEV-1 row in `docs/operations/incidents/INDEX.md` within 24 hours of the start, with the post-mortem (`docs/operations/incident-process.md`; `infra/cloudrun/FREEZE.md`, emergency changes).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
