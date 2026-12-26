# Disaster recovery: restore, count, verify, then connect (plan Phase 11 task 7, AC-11-7)

**Provisional.** The objectives and the drill rules are package v9's `operations.dr` (PD-81), provisional until D-06. Phase 11 has run no Tier C drill: AC-11-7 is not evidenced (DI-154), and the in-repository tooling and order are a mechanism proven in CI (Tier L). Every command of the gcloud CLI below is marked: `cloud write, D-05 approval` (it needs the Platform Owner and a D-05 approval) or `cloud read, owner approval` (a read of the real project, approved by its owner). Nothing here is run by CI except Tier L.

**The two marks (a deviation from build plan C12, recorded for C16's spec-conflict and deviation record).** Build plan C12 marks every `gcloud` line `cloud write, D-05 approval`. A `list` or `describe` writes nothing: it is a cloud read of the real project, so it is marked as needing the owner's approval, not a D-05 write approval. Every other `gcloud` line keeps the plan's mark. Slice 11-A makes no cloud call of either kind (build plan scope fence 3): this runbook and `python scripts/restore_drill.py plan` print the commands only.

## Scope

The database tier: the Cloud SQL instance `qcai-db` (PostgreSQL 16) with every table of the API's schema, the Alembic stamp and the database triggers. The images are not restored: they are redeployed by digest from the registry (`infra/cloudrun/deployment.md`). The table set is read from the schema by `scripts/restore_drill.py`, never written down as a number (the Phase 0 drill had 16 tables; the schema has grown since, R-37).

## Objectives (package v9 `operations.dr`, PD-81)

| Objective | Value |
|---|---|
| RPO with point-in-time recovery on | 15 minutes |
| RPO with point-in-time recovery off | 24 hours (the last daily backup) |
| Point-in-time recovery state | UNVERIFIED (Q-03): read the instance before relying on either RPO |
| RTO, database tier | 4 hours, from the restore's start to counts equal and verifiers passing on the restored instance (in a drill, one restore: the compare restore of Tier C below, `restore_started_utc` to `verified_utc`); the repoint is reported separately |
| Drill cadence | quarterly (L1763, operator-set), and also before each Phase 12 cutover (an engineering default, not a plan value) |
| Drill environment | a scratch instance in the production project with no authorized networks until an isolated project exists (D-15); each drill instance has a public IP, reachable only through the Cloud SQL Auth Proxy with IAM |
| Teardown | every scratch and clone instance is deleted after each drill |
| Backups | 7 retained; one on-demand backup per release |
| Row-count tolerance | 0 |

## Scenarios

| Scenario | Recovery |
|---|---|
| Instance loss | Restore the latest backup (or a point in time, if recovery is on) to a new instance, then the order below. |
| Bad migration | Prefer the downgrade path of `deployment.md` for the revision; restore only when a downgrade refuses or would lose rows. Never run the downgrades listed under "Downgrades". |
| Logical corruption | Restore the last backup before the corruption to a new instance; the rows written after it are retired (below). |
| Accidental delete | Restore to a new instance and compare; copying single rows back into the serving instance is an owner decision recorded first. |
| Billing or project suspension | Restore needs the project back: restore the billing account or the project first (Platform Owner), then the order below. |

## The order

Restore, count, verify, then and only then connect any API or job. The retention job is paused before all of them.

1. **Pause the retention job first.** Pause the triggers for any existing [ledger and V3 jobs](scheduled-jobs.md) here too and drain active executions. After verification and erasure clearance, repoint and verify each existing job before resuming it in step 7. The daily retention job is a separate Cloud Run job (`retention-job.md`) with its own `CLOUD_SQL_CONNECTION_NAME`. Its scheduler is paused before the restore starts, so neither it nor any API start-up deletes rows before the count (start-up runs the same retention pass):

```bash
gcloud scheduler jobs pause qcai-retention-daily --location us-central1   # cloud write, D-05 approval
```

2. **Restore to a new instance.** The default is a new scratch instance; an in-place restore happens only on an owner decision recorded before it starts.
3. **Count.** `python scripts/restore_drill.py counts` on the restored instance. Count before anything connects: a count taken after an API or job connected differs, because start-up's retention pass deletes expired rows. The compare (`python scripts/restore_drill.py compare`: the table sets and every count equal, tolerance 0) needs a source counted at the restored backup's own moment. In a drill that source is the frozen clone the restored on-demand backup was taken of (Tier C below). In a recovery it is a clone of the source made to the backup's moment (`--point-in-time`), possible only when point-in-time recovery is on, which is UNVERIFIED (Q-03). A clone taken at recovery time is not one moment with an earlier backup, so its counts are never compared with the restore. Without a same-moment source the compare is not run, and the restored counts and the verifiers (step 4) are recorded alone.
4. **Verify.** `python scripts/restore_drill.py verify --expect-ledger-head <SEQ:HASH>` runs the response ledger's chain check, the security log's chain check and the ranking replay check in one process. The `--expect-ledger-head` value is a head logged off the database before the backup: the `seq` and `record_hash` of a `tutor.ledger.appended` line, or the head line of the `response_ledger` job, in the platform logs.
5. **Erasure gate** (below). No repoint until it is cleared.
6. **Repoint** the API by digest (below).
7. **Repoint and resume the retention job**, then record.

A failed count, compare or verify stops the recovery: nothing connects to that copy, and the failure is recorded in `docs/operations/dr/DRILL_LOG.md` and the incident index (design E25).

## Retired chains

Records the ledger, the security log and the ranking wrote after the backup are not in the restored copy, and the heads the platform logs hold for them do not verify against it.

- Verify the restored chain against the last head logged before the backup moment (`--expect-ledger-head` for the ledger; the `security_log` job's head line for the security log).
- Record every head logged after the backup moment as retired in the incident record: its sequence number, hash and log time.
- The restored chain continues from its restored head. Later checks use the restored head and the retired list, never a retired head.
- The ranking's replay check runs on the restored copy as part of `verify`. A mismatch appends the ranking stop there; it is cleared only as the Phase 9 section of `deployment.md` says (`clear-stop --cause restored_backup` when only the stored state differs).

## Erasure gate (R-08, DI-309)

A restore brings back every account erased after the backup. The repoint is blocked until one of these is recorded:

- the erasures recorded after the backup are replayed on the restored copy. This needs an erasure record kept off the database, which does not exist yet (DI-309); or
- the owner records a decision declaring a SEV-1 privacy incident (`docs/operations/incident-process.md`) with its notice.

## Repoint

The API reaches the database through the Cloud SQL connector named by `CLOUD_SQL_CONNECTION_NAME`, a plain variable. The repoint redeploys the serving commit's digest with that one variable changed. `--update-env` accepts only `CLOUD_SQL_CONNECTION_NAME`, and the repointed revision gets its own tag `c-<commit[:12]>-r<6 hex>`, never the serving revision's tag (whether the CLI moves an existing tag is INFERRED).

```bash
python scripts/deploy_by_digest.py --service qcai-api --commit <serving commit> --digest <serving digest> --update-env CLOUD_SQL_CONNECTION_NAME=<project>:us-central1:<restored-instance>             # the plan only
python scripts/deploy_by_digest.py --service qcai-api --commit <serving commit> --digest <serving digest> --update-env CLOUD_SQL_CONNECTION_NAME=<project>:us-central1:<restored-instance> --execute --no-pin
```

The repoint passes the same provenance gate as every deploy. Use the plan above for a bound image without an exception. Verify the serving digest and commit before executing. The [24 December record](../../deploy/records/2026-12-24T070052Z_563573_0000.json) shows both services bound. Signature verification remains open under OD-3.

Only for an approved archive refused as `archive_source`, append `--allow-unbound-provenance --owner-exception <incident reference>` to both commands. [The verifier](../../scripts/deploy_by_digest.py) records "commit binding unverified", which is never a pass. No exception overrides a builder, repository or commit mismatch. A refusal exits 3 before any deploy command and must be recorded before any retry.

The second command is a Cloud Run write (D-05 approval). It stops before traffic moves when the tagged URL's `/health` does not report the commit; the printed `update-traffic` command then moves traffic. The retention job, paused since order step 1, follows the API:

```bash
gcloud run jobs update qcai-retention --region us-central1 --update-env-vars CLOUD_SQL_CONNECTION_NAME=<project>:us-central1:<restored-instance>   # cloud write, D-05 approval
gcloud scheduler jobs resume qcai-retention-daily --location us-central1   # cloud write, D-05 approval
```

## Drill hygiene (mandatory, every drill)

- **Credentials.** Connect through the IAM connector (the Cloud SQL Auth Proxy on the operator's workstation) with a one-time password set on the drill's clone and scratch copies only, never on `qcai-db`. `DATABASE_URL` is set in the shell's environment for the drill commands only, never on a command line and never in a file. `restore_drill.py` has no URL option and refuses any argument that holds one.
- **Teardown.** After counting and verifying, delete the scratch and clone instances and confirm with an instance listing. A drill copy left behind holds learner data that Phase 8 erasure never reaches.
- **Lifetime.** The report states the drill's lifetime, from the first instance's creation to the last deletion.

## Tier L (CI) and Tier C (Cloud SQL)

**Tier L** runs in each api-postgres CI leg, after the API suite, on the job's PostgreSQL 16 service: the job puts the `postgres:16` image's own `pg_dump` and `pg_restore` on its path, and the step checks that both are version 16 and runs `python scripts/restore_drill.py local`. It builds a synthetic source as start-up does, dumps it with `pg_dump -Fc`, restores it into a fresh database with `pg_restore`, then counts, compares, checks the triggers, verifies, and only then connects (start-up's database step), and drops both databases. A failed Tier L is a restore-gate stop that blocks the merge (design E25). Tier L proves the tooling and the order. It does not evidence AC-11-7. The clients must have the server's major version, and `restore_drill.py` refuses any other pairing before it creates a database: PostgreSQL does not promise that a newer client's dump or restore loads into an older server. A real restore into Cloud SQL (PostgreSQL 16) uses version 16 clients for the same reason.

**Tier C** is the drill on Cloud SQL, run by an approved operator (D-05, D-15). Only Tier C evidences AC-11-7, measured on one restore as design E21 defines it: the restore's start to counts equal and verifiers passing on the restored instance within the RTO, against the counts of a clone of the same moment (the frozen clone the restored backup was taken of). It has two restores, each into its own scratch instance.

- **The same-moment compare (AC-11-7).** A clone taken now and an earlier backup of `qcai-db` differ by every row written in between, so that pair is never compared at tolerance 0. Instead `qcai-db` is cloned, nothing but `restore_drill.py counts` (which only reads) ever connects to the clone, an on-demand backup is taken of that frozen clone, and the compare instance restores that same backup. The clone's counts and the compare instance's counts therefore hold the same rows. The RTO is timed on this restore: `restore_started_utc` is its start, and `verified_utc` is the end of `verify` on the compare instance, run after `compare` found the counts equal. The report names that backup as `compare_backup_id`, the clone's counts as `source`, the compare instance's as `target`, and its verification as `verify`.
- **The backup-set check (R-37, Q-03).** The drill also restores the latest backup of `qcai-db` itself (its latest automated daily backup, or the release's on-demand backup), read from `qcai-db`'s backup listing (Q-03), into the scratch instance, counts it before anything connects and verifies it with `--expect-ledger-head` set to a head logged before that backup. This tests the backup set the instance-loss recovery uses. It is not timed and its counts are not compared (no same-moment source exists for it); a failed verification there fails the drill. The report names it as `backup_id`, its counts as `backup_target` and its verification as `backup_verify`.

Each scratch instance is created with a public IP and no authorized networks (`--assign-ip`, no `--authorized-networks`): the operator reaches it only through the Cloud SQL Auth Proxy with IAM, which needs an address the proxy can reach (an instance with `--no-assign-ip` and no private network has no connectivity). This networking choice is INFERRED until the first Tier C drill. The drill's one-time password is set on the clone, the scratch instance and the compare instance, the three instances `counts` connects to, never on `qcai-db`. `python scripts/restore_drill.py plan` prints these steps:

```bash
gcloud sql instances clone qcai-db <clone-instance> --project <project>   # cloud write, D-05 approval
gcloud sql users set-password <drill-user> --instance <clone-instance> --project <project> --prompt-for-password   # cloud write, D-05 approval
python scripts/restore_drill.py counts --report <clone-counts.json>
gcloud sql backups create --instance <clone-instance> --project <project> --description restore-drill   # cloud write, D-05 approval
gcloud sql backups list --instance <clone-instance> --project <project>   # cloud read, owner approval
gcloud sql instances create <compare-instance> --project <project> --region us-central1 --database-version POSTGRES_16 --assign-ip   # cloud write, D-05 approval
gcloud sql backups restore <clone-backup-id> --restore-instance <compare-instance> --backup-instance <clone-instance> --project <project>   # cloud write, D-05 approval
gcloud sql users set-password <drill-user> --instance <compare-instance> --project <project> --prompt-for-password   # cloud write, D-05 approval
python scripts/restore_drill.py counts --report <restored-counts.json>
python scripts/restore_drill.py compare <clone-counts.json> <restored-counts.json> --report <compare.json>
python scripts/restore_drill.py verify --expect-ledger-head <SEQ:HASH logged before the clone> --report <restored-verify.json>
gcloud sql backups list --instance qcai-db --project <project>   # cloud read, owner approval
gcloud sql instances create <scratch-instance> --project <project> --region us-central1 --database-version POSTGRES_16 --assign-ip   # cloud write, D-05 approval
gcloud sql backups restore <qcai-db-backup-id> --restore-instance <scratch-instance> --backup-instance qcai-db --project <project>   # cloud write, D-05 approval
gcloud sql users set-password <drill-user> --instance <scratch-instance> --project <project> --prompt-for-password   # cloud write, D-05 approval
python scripts/restore_drill.py counts --report <backup-counts.json>
python scripts/restore_drill.py verify --expect-ledger-head <SEQ:HASH logged before the qcai-db backup> --report <backup-verify.json>
gcloud sql instances delete <compare-instance> --project <project> --quiet   # cloud write, D-05 approval
gcloud sql instances delete <scratch-instance> --project <project> --quiet   # cloud write, D-05 approval
gcloud sql instances delete <clone-instance> --project <project> --quiet   # cloud write, D-05 approval
gcloud sql instances list --project <project>   # cloud read, owner approval
```

The flag shapes of these gcloud CLI commands are INFERRED until the first Tier C drill runs them, and so is whether deleting the clone also deletes its on-demand backup: the instance listing does not show backups, so list the clone's backups before deleting it and record what remains. Restoring a `qcai-db` backup writes only the scratch instance; `qcai-db` is only read (its backup listing) and cloned. The drill's report follows `docs/operations/dr/drill_report_format.md` and is indexed in `docs/operations/dr/DRILL_LOG.md`.

## Downgrades

- The downgrades of `20261122_phase5_gateway_controls` and `20260827_cs595_increment` drop their tables without a guard: never run them in a recovery.
- The downgrade of `20261123_phase8_learner` refuses while any Phase 8 table holds a row, and it has no `allow_` flag: roll the API back by revision name and keep the Phase 8 schema.
- The downgrade of `20261128_phase11_operations` refuses while its tables hold values, unless `-x allow_phase11_drop=true` is given after they are recorded (`deployment.md`).

## Migrations in the image

The API image ships `alembic/` and `alembic.ini` (PD-83), so a pre-deploy or recovery job run from the deployed digest can run `alembic current` before any upgrade. That `alembic.ini` resolves inside the image is INFERRED until an in-image run is recorded. The baseline revision is not a dump of the production schema: a baseline taken from a read-only production schema dump is deferred (DI-155).
