# Runbook: privacy-incidents

SLO privacy incidents. Alert definition: `infra/monitoring/alerts/slo.json` (`privacy-incidents`; package operations.slo privacy-incidents (PD-85)). Provisional until D-06 and D-18 (exit P). **No policy sends this alert:** its only source is the incident index, and `monitoring_config.py --plan` prints no policy for it. A person must notice the incident and declare it.

## Signal

- A privacy incident is declared in `docs/operations/incidents/INDEX.md` (objective 0, the plan's own target at L2405; the rolling 28-day window is provisional, PD-85). Declaring one is the trigger: there is no runtime event.

## Severity

SEV-1. Any miss is an incident. Its route is `sev1-page`, but no policy sends that e-mail.

## First 15 minutes

1. Contain: stop the flow that exposes the data (a rollback: the API by revision name, the frontend by name or by digest; [deployment.md](../deployment.md), Rollback).
2. Tell the Security Lead and the Product Owner (roles; `docs/operations/raci.md`).

## Mitigate

- Follow the privacy decision of the Security Lead and the Product Owner (E-95); notices are theirs to send.
- During a canary, check whether the signal concerns the candidate, and follow [canary-rollback](canary-rollback.md).

## Verify

- The exposure is closed and confirmed by a log read and, where it applies, by an erasure proof.

## Record

- What data, how many learners (a count), the window and the notice; never the data itself.
- File a SEV-1 row in `docs/operations/incidents/INDEX.md` within 24 hours of the start, with the post-mortem (`docs/operations/incident-process.md`; `infra/cloudrun/FREEZE.md`, emergency changes).
- Deployment, rollback and the per-phase runbooks: [deployment.md](../deployment.md).
