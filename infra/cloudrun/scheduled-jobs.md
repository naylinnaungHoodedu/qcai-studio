# Proposed scheduled jobs

Neither scheduled job exists. Creating either job is an owner decision under D-05.

**Stop before scheduling.** Keep `V3_QUEUE` off. Never set shadow before a reviewer pool exists and the owner has approved both the mode and staffing. An item nobody can close crosses the 72-hour limit. If the oldest open item stays over that limit at every hourly sample for 48 hours, the one-way stop withholds tier 1. A single over-age observation can hold a canary before that stop. No operation below clears a stop. Zero deliveries also hold a canary.

## Preconditions and proposed UTC windows

- Use a reviewed API image pinned by digest and its matching schema and package. Check the services and their jobs together at release and rollback. Never give these jobs a provider credential. Supply only the approved database binding by secret reference and numeric version. If the database requires private routing, first obtain the approved network configuration. No account, grant, network change or deployment is authorized by this file. Use the correct project and region and verify the image digest, network path, package and database grants before any execution.
- Retention starts at 03:15 UTC. Keep 23:30–00:30 UTC clear for the billing-day change. Proposed ledger time is 02:05 UTC daily. The V3 cycle starts at minute 42 of each hour from 00:42 through 22:42 UTC, with a deliberate two-hour overnight interval. The existing [deployment guide](deployment.md) and [retention job](retention-job.md) govern those operations. Skip or postpone a launch if its predecessor, another manual scan or an overlapping maintenance operation is still running.
- Use distinct runtime and scheduler identities. The creator needs `roles/run.developer`, `roles/cloudscheduler.admin`, `roles/iam.serviceAccountUser` on the selected identities and `roles/artifactregistry.reader` on the image repository. A scheduler caller needs only `roles/run.invoker` on its corresponding job. The scheduler service agent uses `roles/cloudscheduler.serviceAgent`. Each runtime needs `roles/cloudsql.client` and `roles/secretmanager.secretAccessor` scoped to its own database secret. The observer needs `roles/run.viewer`, `roles/cloudscheduler.viewer` and `roles/logging.viewer`. Restrict database privileges separately as described below.
- The examples use shell variables for the approved project, immutable API image reference, service identities, SQL instance connection name and secret references. `LEDGER_DB_REF` and `V3_DB_REF` are name-and-version references only. `APPROVED_V3_QUEUE` must match the authorized, already active non-off mode. A missing or off value means stop. Do not create the V3 schedule while the queue is off.
- These are **proposals only**. Every cloud command below is a cloud write under D-05. Creating a schedule can start executions automatically. A scheduled HTTP success only acknowledges the launch. Evaluate the Cloud Run execution separately. Check the execution and its final log lines.

## Daily ledger digest

Verify the append-only response ledger and compare provenance. The job reads the chain, the current head and the shipped package inventory. It writes only structured log output. Give its database identity read access only. Preserve `last_seq` and `head_hash` outside the database, in the approved logging retention boundary. A later verification can anchor the earlier head with `--expect-head`. A daily digest alone does not prove continuity against a lost earlier head.

**Cost class.** Daily full-chain database reads, API image compute and logging. Runtime grows with the chain. A missed execution leaves a gap in independent head observations. A later run cannot recreate the missed observation.

**Dry run.** In a disposable, fully migrated local database containing synthetic records only, run the same read-only verifier. Require exit 0, `status=ok`, a head matching the fixture and no provenance gaps. There is no cloud dry-run flag.

```bash
python -m app.workers.response_ledger --check-provenance
```

**Create after approval.** Use the latest reviewed image capable of verifying every package that wrote records, including a newer canary. Keep that capability across rollbacks. First run once and inspect the result. Schedule only after the owner accepts this evidence.

```bash
gcloud run jobs create qcai-ledger-digest --project "$PROJECT" --region us-central1 --image "$LEDGER_IMAGE" --command python --args=-m,app.workers.response_ledger,--check-provenance --set-env-vars "ENVIRONMENT=production,CLOUD_SQL_CONNECTION_NAME=$SQL_INSTANCE" --set-secrets "DATABASE_URL=$LEDGER_DB_REF" --service-account "$LEDGER_RUNTIME" --tasks 1 --parallelism 1 --max-retries 0 --task-timeout 900s
gcloud run jobs execute qcai-ledger-digest --project "$PROJECT" --region us-central1 --wait
gcloud scheduler jobs create http qcai-ledger-digest-daily --project "$PROJECT" --location us-central1 --schedule "5 2 * * *" --time-zone Etc/UTC --uri "https://run.googleapis.com/v2/projects/$PROJECT/locations/us-central1/jobs/qcai-ledger-digest:run" --http-method POST --oauth-service-account-email "$LEDGER_INVOKER"
```

**Pause and return.** Pause the trigger, wait for active executions to finish and preserve the last verified head. Revert to a compatible approved verifier digest only if it has the full package inventory. Repeat the single execution check above before resuming. On an integrity fault keep the schedule paused and follow [chain integrity](runbooks/chain-integrity.md).

```bash
gcloud scheduler jobs pause qcai-ledger-digest-daily --project "$PROJECT" --location us-central1
gcloud run jobs update qcai-ledger-digest --project "$PROJECT" --region us-central1 --image "$PREVIOUS_LEDGER_IMAGE"
gcloud scheduler jobs resume qcai-ledger-digest-daily --project "$PROJECT" --location us-central1
```

**Remove instead of resuming.** After a pause and drain, delete the trigger before the job. Retain all prior observations. To return after removal, repeat creation, verification and scheduling under a new approval.

```bash
gcloud scheduler jobs delete qcai-ledger-digest-daily --project "$PROJECT" --location us-central1
gcloud run jobs delete qcai-ledger-digest --project "$PROJECT" --region us-central1
```

## V3 scan and status cycle

The job checks the V3 package as the API does at startup. It reads ledger rows beyond the committed cursor, model history, queue and adjudication state. Its database identity needs the same scan and status permissions as the manual worker. The scan writes the existing model and trigger events, draws, queue updates, scan cursor and any applicable EHMF stop observations. It never edits ledger records, issues reviews, clears stops or changes settings. Status uses a fresh read transaction.

**Cost class.** Recurring database reads and transactional writes, image compute and logs. A missed run delays audit draws and queue visibility. It never proves a healthy queue. Do not interpret a missing observation as zero.

**Dry run.** The cycle is a writer. Use an isolated migrated test database only, with synthetic records and a reviewer pool for the exercise. Read the status first. Then run the cycle and verify its cursor and two observations. A disabled-mode exercise must refuse with exit 2 and still report status. Never use a live queue for this rehearsal.

```bash
python -m app.workers.v3_queue status
python -m app.workers.v3_queue cycle
```

**Evidence.** Each cycle reads up to 20 pages of 500 records. A full page requires another read, even at the exact end. The 600-second budget reserves the final 60 seconds for status. When exactly 20 full pages have committed, the cycle conservatively reports a page-limit hold even if no rows remain. Only the next short or empty page establishes completion. The outer task timeout is a backstop for process or connection failure. Only a complete cycle publishes coverage counts, summed once across committed pages in a single `v3.scan` line. A subsequent `v3.status` line reports the observed queue. Neither line represents a serving revision.

| Exit | Interpretation and action |
|---|---|
| 0 | Complete scan and readable status. Check age and coverage separately. An empty queue with deliveries gives age zero. Zero deliveries supply no coverage. |
| 1 | Operational failure or incomplete run. `v3_cycle_page_limit` and `v3_cycle_time_limit` mean `done=false` without coverage counters. After confirming the job has stopped, start the job once more with the approved execute command. The next run resumes at the last commit. Preserve the partial observation. A later complete scan cannot turn that same canary window into a pass. Investigate repeated limits before scheduling more work. |
| 2 | Invalid command, package refusal or disabled V3. The scheduler may show an accepted launch while the job fails. Leave scheduling off, verify the package and the owner’s decision and do not enable shadow as a workaround. |

A failed scan gives an unreadable scan observation. A missing scan gives no coverage. A missing or unavailable status supplies no age. Either gap holds promotion when a required observation is missing or unusable in the window. The reader cannot detect a silently missed invocation within a window that contains other complete observations. An over-age observation is a shared operational miss. Escalate any active stop through the existing review procedure.

**Create after approval.** Verify staffing and non-off authorization again before creating the job, before its first execution and before scheduling.

```bash
gcloud run jobs create qcai-v3-cycle --project "$PROJECT" --region us-central1 --image "$V3_IMAGE" --command python --args=-m,app.workers.v3_queue,cycle --set-env-vars "ENVIRONMENT=production,CLOUD_SQL_CONNECTION_NAME=$SQL_INSTANCE,V3_QUEUE=$APPROVED_V3_QUEUE" --set-secrets "DATABASE_URL=$V3_DB_REF" --service-account "$V3_RUNTIME" --tasks 1 --parallelism 1 --max-retries 0 --task-timeout 720s
gcloud run jobs execute qcai-v3-cycle --project "$PROJECT" --region us-central1 --wait
gcloud scheduler jobs create http qcai-v3-cycle-hourly --project "$PROJECT" --location us-central1 --schedule "42 0-22 * * *" --time-zone Etc/UTC --uri "https://run.googleapis.com/v2/projects/$PROJECT/locations/us-central1/jobs/qcai-v3-cycle:run" --http-method POST --oauth-service-account-email "$V3_INVOKER"
```

**Pause and return.** Pause first, drain, retain the committed cursor, and use only a reviewed image compatible with the current queue schema, package and stop state. Check status and run one authorized cycle before resuming. Keep the schedule paused if staffing, mode or evidence is unresolved.

```bash
gcloud scheduler jobs pause qcai-v3-cycle-hourly --project "$PROJECT" --location us-central1
gcloud run jobs update qcai-v3-cycle --project "$PROJECT" --region us-central1 --image "$PREVIOUS_V3_IMAGE"
gcloud scheduler jobs resume qcai-v3-cycle-hourly --project "$PROJECT" --location us-central1
```

**Remove instead of resuming.** Pause and drain first. Retain the queue, draws, stops and ledger. Recreate only through the approval and verification sequence above.

```bash
gcloud scheduler jobs delete qcai-v3-cycle-hourly --project "$PROJECT" --location us-central1
gcloud run jobs delete qcai-v3-cycle --project "$PROJECT" --region us-central1
```

## Manual absence check

No definition currently detects a missing execution. Until D-06 decides the alert policy, compare each job’s last successful completion and matching log timestamps with its planned UTC starts. If the last success is older than one planned interval, hold dependent promotion, inspect the trigger and job execution separately, and check for an active run. Record the gap and follow the incident process. After resolving the cause, run once under approval and verify before resuming. Never backdate evidence.

EHMF status remains unscheduled under DI-110.
Ranking stays unscheduled under DI-125.
