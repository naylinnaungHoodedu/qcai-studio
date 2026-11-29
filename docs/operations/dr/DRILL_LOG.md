# Restore drill log (design E21, E25)

One row per drill, newest last. A report follows `docs/operations/dr/drill_report_format.md`. Tier L runs in CI on every push and pull request (the api-postgres legs) and is recorded by its CI run, not here; a failed Tier L is a restore-gate stop (E25). A Tier C failure is recorded here and in `docs/operations/incidents/INDEX.md`.

| Date (UTC) | Tier | Backup | Tables | Result | Lifetime | Record |
|---|---|---|---|---|---|---|
| 2026-10-28 | C (Cloud SQL, Phase 0) | 1793189202039 | 16 of 16 equal, 295 rows equal | Restore into a scratch instance; counts through the IAM connector with a one-time password set on the scratch copies only; both scratch instances deleted under the approval that covered their deletion | about 10 minutes from creation to counts | The Phase 0 evidence package's backup and restore drill summary and its drill log (BEP-0) |

No Tier C drill has run in Phase 11 (DI-154): AC-11-7 is not evidenced. The Phase 0 row is a dated record of a smaller schema (16 tables then, R-37) and of a backup that is not the current one (Q-03 is partly evidenced only).
