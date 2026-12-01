# Restore drill report format (design E21; AC-11-7)

Every restore drill files one JSON report in this format and one row in `docs/operations/dr/DRILL_LOG.md`. `python scripts/restore_drill.py local` writes a Tier L report itself (`--report PATH`); a Tier C operator fills the same keys from the outputs of `restore_drill.py counts`, `compare` and `verify` and from the instance listing (see "Filling a Tier C report"). `restore_drill.report_problems` checks a report against this format (the "Checks" table), and `local` refuses to report `ok` when its own report fails it. For a Tier C report, filled by hand, `report_problems` is the only check, so it checks every part's `ok` against the data the report carries, not only the report's own `ok`.

A report holds counts, names, times, sequence numbers and hashes only. It never holds a database URL, a host, a user name, a password or any row content.

## Keys of every report

| Key | Holds |
|---|---|
| `report` | `restore-drill` |
| `format_version` | 1 (an integer) |
| `tier` | `L` (CI, a local PostgreSQL 16 round trip) or `C` (Cloud SQL, owner-approved); any other value is refused |
| `started_utc` | when the first database or instance of the drill was created (UTC ISO time) |
| `finished_utc` | when the last one was deleted (UTC ISO time, not before `started_utc`) |
| `lifetime_s` | seconds from `started_utc` to `finished_utc` (equal to their difference within one second): the drill's lifetime |
| `order` | `["restore", "count", "verify", "connect"]`, the required order |
| `steps` | the steps in the order they ran; `restore`, `count` and `verify` appear once each, in that order, all before any `connect` (the order held); a Tier L report's steps include the `connect` its `connect` key reports; a Tier C report's steps are exactly the list "Filling a Tier C report" gives, in which `restore`, `count` and `verify` name only the compare instance's timed restore, its counts and its verify |
| `source` | the source's (Tier C: the frozen clone's, the instance the compare's on-demand backup was taken of) counts report: `counts` (table name to row count, a non-negative integer), `tables` (the number of tables in `counts`), `rows` (the sum of `counts`) and `alembic_revision` (the list of revision ids, one per `alembic_version` row) |
| `target` | the restored copy's counts report, taken before anything connected (Tier C: the compare instance's) |
| `compare` | `ok` and `problems`: `problems` is every difference between `source` and `target` (the table sets, every count at tolerance 0 and the Alembic revision) as `restore_drill.py compare` states it, and `ok` is true exactly when there is none |
| `verify` | `ok` (Tier C: on the compare instance, after the compare) and, as `restore_drill.py verify` writes them, `ledger` (`ok`, `records`, `last_seq`, `head_hash`, `problem_count`), `security_log` (`ok`, `events`, `last_seq`, `head_hash`, `problem_count`) and `ranking` (`ok`, `mismatch`, `first_mismatch_seq`); the ledger's and the security log's `last_seq` and `head_hash` are null exactly when it counted nothing; the ledger and the security log are ok exactly when `problem_count` is 0, the ranking exactly when `mismatch` is null, and `ok` is true exactly when all three are ok. It is read from the database `target` counted: `security_log.events` equals `target.counts.security_events`, and `ledger.records` equals `target.counts.response_ledger` when the ledger is ok and never exceeds it (the ledger walks the records up to the chain head; a record past it is a problem it does not count); a table `counts` lacks holds 0 rows |
| `teardown` | `created` (what the drill created: Tier L one `drill_source_` and one `drill_restore_` database; Tier C three distinct scratch instances, the clone, the compare instance and the scratch instance, never `qcai-db`), `dropped` (the names of what was deleted; a Tier C teardown never drops `qcai-db`) and `listing` (the names in the database or instance listing read after the deletion), each a list of non-empty strings, and `ok`, true exactly when everything in `created` is in `dropped` and nothing in `created` is still in `listing` |
| `ok` | true exactly when compare, verify and teardown are ok (Tier L also `triggers`, Tier C also `backup_verify`), the order held and, for Tier C, `within_rto` is true; false otherwise |

## Keys a Tier L report adds

| Key | Holds |
|---|---|
| `client_major` | the `pg_dump` and `pg_restore` major versions, each 16 or later and equal to `server_major` (a different pairing is refused before any database is created) |
| `server_major` | the PostgreSQL server's major version |
| `triggers` | `ok`, the trigger counts of the source and the restored database (`source`, `target`) and `problems`; `ok` is true exactly when `problems` is empty, and never true unless the two counts are equal and above zero |
| `connect` | `retention_deleted` (table name to the rows start-up's retention pass deleted when the restored copy was connected) and `changed_after_connect` (how the counts then differ from the source, a list; it names a difference whenever the pass deleted a row): the reason the count comes first |

## Keys a Tier C report adds

| Key | Holds |
|---|---|
| `compare_backup_id` | the on-demand backup of the frozen clone, restored into the compare instance: the AC-11-7 restore, timed, compared and verified; never equal to `backup_id` |
| `restore_started_utc` | when the restore of `compare_backup_id` started (UTC ISO time), between `started_utc` and `verified_utc` |
| `verified_utc` | when the compare instance's counts were found equal to the clone's (`compare`) and every verifier passed on it (`verify`) (UTC ISO time), not after `finished_utc` |
| `restore_to_verified_s` | seconds from `restore_started_utc` to `verified_utc`: the AC-11-7 measure |
| `rto_s` | package v9's RTO in seconds (`operations.dr.rto.database_tier_hours`) |
| `within_rto` | whether `restore_to_verified_s` is at most `rto_s` |
| `repoint_s` | the repoint's duration, reported separately (null for a drill with no repoint) |
| `backup_id` | the `qcai-db` backup restored into the scratch instance (its latest automated or release on-demand backup): the backup-set check (R-37, Q-03), not timed |
| `backup_target` | that restore's counts report, taken before anything connected, with at least one table; not compared (no same-moment source exists for it) |
| `backup_verify` | the three verifiers on that restore, in the shape of `verify` and read from the database `backup_target` counted, as `verify` is from `target`'s; a failed one fails the drill |

## Filling a Tier C report

`python scripts/restore_drill.py plan` prints the Tier C steps (`infra/cloudrun/disaster-recovery.md`), and each part of the report comes from one file a step writes: `source` from `<clone-counts.json>`, `target` from `<restored-counts.json>`, `compare` from `<compare.json>`, `verify` from `<restored-verify.json>`, `backup_target` from `<backup-counts.json>` and `backup_verify` from `<backup-verify.json>`; `teardown.listing` is the instance listing the plan's last step reads. The operator records the times, the two backup ids and the instances created and deleted.

`steps` is exactly, in this order: `clone`, `clone_count`, `backup`, `restore`, `count`, `compare`, `verify`, `backup_restore`, `backup_count`, `backup_verify`, `teardown`. Each names one step of the printed plan: the clone of `qcai-db`, the clone's counts (`<clone-counts.json>`), the clone's on-demand backup, its restore into the compare instance, the compare instance's counts (`<restored-counts.json>`), the compare, the compare instance's verify (`<restored-verify.json>`), the restore of the `qcai-db` backup into the scratch instance, its counts (`<backup-counts.json>`), its verify (`<backup-verify.json>`) and the deletion of the three instances (`restore_drill.TIER_C_STEPS`). `restore`, `count` and `verify` therefore name the timed compare restore only, and ran once each in the required order; a Tier C drill connects nothing to a restored instance, so its steps hold no `connect`. Any other list is refused and the order did not hold.

## Checks

`restore_drill.report_problems` reports each problem below; a `<name>` in a problem stands for the key, part, verifier or value it names. Each row has a case in `apps/api/tests/test_restore_drill.py` (`test_every_check_of_the_report_format_has_a_failing_case`) that makes only that defect and requires that problem.

| Key | Check | Problem reported |
|---|---|---|
| every key of its tier's tables | present | `missing <key>` |
| `report` | the string `restore-drill` | `report must be 'restore-drill'` |
| `format_version` | the integer 1 | `format_version must be 1` |
| `tier` | `L` or `C` | `tier must be one of ['L', 'C'], not <tier>` |
| `started_utc`, `finished_utc` | UTC ISO times | `started_utc and finished_utc must be UTC ISO times` |
| `finished_utc` | not before `started_utc` | `finished_utc must not be before started_utc` |
| `lifetime_s` | a non-negative number | `the report must state the drill's lifetime in seconds` |
| `lifetime_s` | `finished_utc` minus `started_utc`, within one second | `lifetime_s must equal finished_utc minus started_utc` |
| `order` | the required order | `the order must be ['restore', 'count', 'verify', 'connect']` |
| `steps` | restore, count and verify once each, in that order, before any connect (counts towards `ok`) | `steps must run restore, count and verify once each, in that order, all before any connect` |
| `steps` (Tier L) | includes connect | `a Tier L report's steps must include connect, after verify` |
| `steps` (Tier C) | exactly the list "Filling a Tier C report" gives (counts towards `ok`: the order held only then) | `a Tier C report's steps must be <steps>` |
| `source`, `target`, `backup_target` | a counts report with a `counts` map | `<side> must be a counts report: tables, rows, alembic_revision and counts` |
| `source`, `target`, `backup_target` | `counts` holds non-negative integers only | `<side>.counts holds something other than row counts` |
| `source`, `target`, `backup_target` | `tables` is the number of tables in `counts` | `<side>.tables must be the number of tables in <side>.counts` |
| `source`, `target`, `backup_target` | `rows` is the sum of `counts` | `<side>.rows must be the sum of <side>.counts` |
| `source`, `target`, `backup_target` | `alembic_revision` lists one id per `alembic_version` row | `<side>.alembic_revision must list one revision id per alembic_version row` |
| `compare` | `ok` a bool, `problems` a list | `compare must state ok true or false and its problems as a list` |
| `compare` | `problems` is the differences between `source` and `target` | `compare.problems must be the differences between source and target at tolerance <tolerance>` |
| `compare` | `ok` is true exactly when there is no difference (counts towards `ok`) | `compare.ok must be <value>: the counts of source and target <state>` |
| `verify`, `backup_verify` | a verify report | `<part> must be a verify report` |
| `verify`, `backup_verify` | each verifier states `ok` | `<part>.<verifier> must state ok true or false` |
| `verify`, `backup_verify` | each verifier states its fields | `<part>.<verifier> must state <fields>` |
| `verify`, `backup_verify` | each verifier's `ok` follows from `problem_count` or `mismatch` | `<part>.<verifier>.ok must be true exactly when <rule>` |
| `verify`, `backup_verify` | `ok` is true exactly when all three verifiers are ok (counts towards `ok`) | `<part>.ok must be true exactly when ledger, security_log, ranking are ok` |
| `verify`, `backup_verify` | the ledger's and the security log's `last_seq` and `head_hash` are null exactly when its count is 0 | `<part>.<verifier>.last_seq and head_hash must be null exactly when it counted nothing` |
| `verify`, `backup_verify` | `ledger.records` equals the `response_ledger` count of `target` (`backup_verify`: `backup_target`) when the ledger is ok, and never exceeds it | `<part>.ledger.records must equal <side>.counts.response_ledger (<rows>) when the ledger is ok, and never exceed it` |
| `verify`, `backup_verify` | `security_log.events` equals the `security_events` count of `target` (`backup_verify`: `backup_target`) | `<part>.security_log.events must equal <side>.counts.security_events (<events>)` |
| `teardown` | `dropped` and `listing` are lists of non-empty strings (otherwise no other teardown check can be weighed, and the report is refused) | `the teardown must list what was deleted and the listing read afterwards, by name` |
| `teardown` | `created` is a non-empty list of names | `teardown.created must list the databases or instances the drill created` |
| `teardown` (Tier L) | `created` is one `drill_source_` and one `drill_restore_` database | `a Tier L teardown.created names one drill_source_ and one drill_restore_ database` |
| `teardown` (Tier C) | `created` is three distinct instances, never `qcai-db` | `a Tier C teardown.created names three distinct scratch instances, never qcai-db` |
| `teardown` (Tier C) | `dropped` never holds `qcai-db` | `a Tier C teardown never drops qcai-db` |
| `teardown` | `ok` is true exactly when everything created was dropped and none of it is listed (counts towards `ok`) | `teardown.ok must be <value>` |
| `ok` | a bool | `ok must be true or false` |
| `ok` | follows from the parts, the order and (Tier C) `within_rto` | `ok must be <value>: true exactly when <parts> are ok and the order held` |
| `client_major`, `server_major` | `pg_dump` and `pg_restore`, each an integer equal to `server_major`, an integer of 16 or later | `a Tier L report's client_major names pg_dump and pg_restore at the server_major, 16 or later` |
| `triggers` | `ok` a bool, `source` and `target` non-negative integers, `problems` a list | `triggers must state ok, the source and target trigger counts and problems` |
| `triggers` | `ok` never true unless the counts are equal and above zero | `triggers.ok must be false unless the source and target trigger counts are equal and above zero` |
| `triggers` | `ok` is true exactly when `problems` is empty (counts towards `ok`) | `triggers.ok must be true exactly when triggers.problems is empty` |
| `connect` | `retention_deleted` a map of non-negative integers, `changed_after_connect` a list | `connect must state retention_deleted (rows deleted per table) and changed_after_connect (a list)` |
| `connect` | a pass that deleted a row changed a count | `connect.changed_after_connect must name a difference when the retention pass deleted a row` |
| `compare_backup_id`, `backup_id` | non-empty strings | `<key> must name a Cloud SQL backup` |
| `compare_backup_id`, `backup_id` | different backups | `backup_id (the qcai-db backup) and compare_backup_id (the clone's backup) must differ` |
| `restore_started_utc`, `verified_utc` | UTC ISO times | `restore_started_utc and verified_utc must be UTC ISO times` |
| `restore_started_utc`, `verified_utc` | in that order between `started_utc` and `finished_utc` | `restore_started_utc and verified_utc must lie, in that order, between started_utc and finished_utc` |
| `restore_to_verified_s` | a non-negative number | `restore_to_verified_s must be a non-negative number of seconds` |
| `restore_to_verified_s` | `verified_utc` minus `restore_started_utc`, within one second | `restore_to_verified_s must equal verified_utc minus restore_started_utc` |
| `rto_s` | `operations.dr.rto.database_tier_hours` x 3600 | `rto_s must be the package's RTO, <seconds> s (operations.dr.rto.database_tier_hours x 3600)` |
| `within_rto` | a bool | `within_rto must be true or false` |
| `within_rto` | `restore_to_verified_s <= rto_s` (counts towards `ok`) | `within_rto must equal restore_to_verified_s <= rto_s` |
| `repoint_s` | null or a non-negative number | `repoint_s must be null or a non-negative number of seconds` |
| `backup_target` | at least one table | `backup_target must hold at least one table` |
| any key | not a connection detail or credential (`url`, `database_url`, `password`, `host`, `user`, `username`, `dsn`) | `<path>: a report holds no connection detail or credential` |
| any string | no URL (`://`) and no `PGPASSWORD` | `<path>: a report holds no URL or credential` |

A Tier C report names the three instances it created in `teardown.created` and the ones it deleted in `teardown.dropped`, and `teardown.listing` is the instance listing read after the deletion.
