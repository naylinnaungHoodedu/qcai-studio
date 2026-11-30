# Restore drill report format (design E21; AC-11-7)

Every restore drill files one JSON report in this format and one row in `docs/operations/dr/DRILL_LOG.md`. `python scripts/restore_drill.py local` writes a Tier L report itself (`--report PATH`); a Tier C operator fills the same keys from the outputs of `restore_drill.py counts`, `compare` and `verify` and from the instance listings. `restore_drill.report_problems` checks a report against this format, and `local` refuses to report `ok` when its own report fails it. For a Tier C report, filled by hand, `report_problems` is the only check.

A report holds counts, names, times, sequence numbers and hashes only. It never holds a database URL, a host, a user name, a password or any row content.

## Keys of every report

| Key | Holds |
|---|---|
| `report` | `restore-drill` |
| `format_version` | 1 |
| `tier` | `L` (CI, a local PostgreSQL 16 round trip) or `C` (Cloud SQL, owner-approved) |
| `started_utc` | when the first database or instance of the drill was created (UTC ISO time) |
| `finished_utc` | when the last one was deleted (UTC ISO time, not before `started_utc`) |
| `lifetime_s` | seconds from `started_utc` to `finished_utc` (equal to their difference within one second): the drill's lifetime |
| `order` | `["restore", "count", "verify", "connect"]`, the required order |
| `steps` | the steps in the order they ran; `restore`, `count` and `verify` appear in that order, all before any `connect` (the order held) |
| `source` | the source's (Tier C: the frozen clone's, the instance the compare's on-demand backup was taken of) counts report: `tables`, `rows`, `alembic_revision` and `counts` (table name to row count) |
| `target` | the restored copy's counts report, taken before anything connected (Tier C: the compare instance's) |
| `compare` | `ok` and `problems`: the table sets, every count (tolerance 0) and the Alembic revision |
| `verify` | `ok` (Tier C: on the restored `qcai-db` backup), and for `ledger`, `security_log` and `ranking` each `ok`, the count or mismatch reason, the last sequence number and the head hash |
| `teardown` | `dropped` (what was deleted) and `listing` (the database or instance listing read after the deletion), and `ok` when no drill copy is left |
| `ok` | true exactly when compare, verify and teardown are ok (and `triggers`, when the report has it), the order held and, for Tier C, `within_rto` is true; false otherwise |

## Keys a Tier L report adds

| Key | Holds |
|---|---|
| `client_major` | the `pg_dump` and `pg_restore` major versions, each 16 or later and equal to `server_major` (a different pairing is refused before any database is created) |
| `server_major` | the PostgreSQL server's major version |
| `triggers` | `ok`, the trigger counts of the source and the restored database (equal and above zero) and `problems` |
| `connect` | the rows start-up's retention pass deleted when the restored copy was connected, and how the counts then differ from the source: the reason the count comes first |

## Keys a Tier C report adds

| Key | Holds |
|---|---|
| `backup_id` | the `qcai-db` backup restored and timed (its latest automated or release on-demand backup): the production backup set tested |
| `backup_target` | that restore's counts report, taken before anything connected |
| `compare_backup_id` | the on-demand backup of the frozen clone, restored into the compare instance; never equal to `backup_id` |
| `restore_started_utc` | when the restore of `backup_id` started, between `started_utc` and `verified_utc` |
| `verified_utc` | when the restored `qcai-db` backup was counted and every verifier passed on it, not after `finished_utc` |
| `restore_to_verified_s` | seconds from `restore_started_utc` to `verified_utc`: the AC-11-7 measure |
| `rto_s` | package v9's RTO in seconds (`operations.dr.rto.database_tier_hours`) |
| `within_rto` | whether `restore_to_verified_s` is at most `rto_s` |
| `repoint_s` | the repoint's duration, reported separately (null for a drill with no repoint) |

`restore_drill.report_problems` reports an `ok` that does not follow from the parts, the order and (Tier C) `within_rto` (`verdict_problems`), and times that disagree (`time_problems`). For a Tier C report it also reports `backup_id` and `compare_backup_id` that are not non-empty strings or are equal (`tier_c_backup_problems`), and `restore_drill.tier_c_rto_problems` reports a Tier C report whose AC-11-7 fields disagree: `restore_to_verified_s` that is not a non-negative number or differs from `verified_utc` minus `restore_started_utc` by more than one second, `rto_s` other than `operations.dr.rto.database_tier_hours` x 3600, `within_rto` that is not a bool or differs from `restore_to_verified_s <= rto_s`, and `repoint_s` that is neither null nor a non-negative number.

A Tier C report also names the instances it created and deleted in `teardown.dropped`, and `teardown.listing` is the instance listing read after the deletion.
