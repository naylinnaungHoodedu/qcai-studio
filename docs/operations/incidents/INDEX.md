# Incident log (plan 13.8; D-13)

This is the tracked log of incidents. Every SEV-1 and SEV-2 incident gets a row and a post-mortem (`docs/operations/incident-process.md`). A SEV-1 record is filed within 24 hours. Rows hold no learner identifier, email address, secret or licensed text.

A privacy incident is declared by adding a row with severity SEV-1 and kind `privacy`. That row is the source of the `privacy-incidents` SLO (objective 0; `docs/operations/slo.md`) and of its stop-the-line alert.

| Id | Started (UTC) | Severity | Kind | Summary | Status | Post-mortem |
|---|---|---|---|---|---|---|
| INC-2026-11-03 | 2026-11-03 (about 00:48Z) | SEV-1 | outage | Full production outage for about 14 days: project billing was disabled, so Cloud DNS stopped answering and the Cloud SQL instance was suspended. The daily domain monitor failed every day and alerted no one. | resolved 2026-11-17T06:31:47Z; corrective actions CA-1 to CA-6 open | Filed in the Phase 1 evidence package (incident record with its evidence), outside this repository |
