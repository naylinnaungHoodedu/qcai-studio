# EHMF change control (golden-set gate)

Plan Phase 7 F "change procedure", D task 6 ("each change passes the Stage 11 golden-set gate"), K AC-7-6, L
("Reload the prior package"), and 12.5 ("it reruns on every model, prompt, corpus, threshold or weight change, and any
drift blocks promotion"). PD-47.

## What the gate pins

`docs/evaluation/phase7/golden_run_v1.json` (written by `scripts/run_golden_set.py`) names the sha256 of:

- the configuration package in use (v8 at the Phase 8 merge, now in `apps/api/tests/data/config_package_history/v8.json`);
- the misconception library it pins (`apps/api/app/config_package/misconceptions/v1.json`);
- the routing table (`ehmf-routing-v1`, `app.services.ehmf.routing.routing_sha256()`);
- the golden set (`docs/evaluation/phase7/golden_set_v1.json`, `golden-set-v1`, 40 public-corpus or synthetic items,
  disjoint from ULQS).

Beside it, `docs/evaluation/phase7/package_versions.json` is the package version history: one `{version, sha256}` entry
per `package_version` of a package with an ehmf block, oldest first, append-only (a recorded sha256 never changes).
The first three entries record Phase 7's `6.0.0`, Phase 9's `7.0.0` and Phase 8's `8.0.0`. Each later release that changes the package appends its own entry. The v8 package retains Phase 7's EHMF values, including `ehmf.config_version.first_package`, and Phase 9's ranking block. CI enforces append-only: it fetches the pull request's base branch (else `main`) and passes `--base-ref FETCH_HEAD`, and
the history must start with the base branch's committed history, every entry unchanged and in order.

CI runs `git fetch --no-tags --depth=1 origin "$BASE_REF"` and then
`python scripts/run_golden_set.py --check docs/evaluation/phase7/golden_run_v1.json --base-ref FETCH_HEAD`:

1. any pinned sha256 differing from the record exits 6 (a change without a golden-set run);
2. the package's own `ehmf.golden_set.sha256` differing from the file exits 6;
3. the package's `package_version` absent from the version history, or recorded there with a different sha256, exits 6:
   a package edit that keeps its version fails here whatever record file is checked (deleting the committed record and
   writing a fresh one, or writing one elsewhere and copying it over, does not get past it);
4. the history not starting with the base branch's history unchanged exits 6: rewriting the edited version's entry to
   the new sha256, or removing it so that `--write` appends it again, does not get past step 3 either. The base history
   is read with `git show` (file content at the ref, so a squash merge does not matter); a base without the file (before
   the history first reaches `main`) has no entries, and an unknown ref or a malformed base history exits 2;
5. a fresh run: an unmet expectation, or a delivered citation that does not resolve (13.9(a): 100%), exits 3; outcomes or
   inputs differing from the record exit 1 (drift blocks promotion).

A missing or malformed history, and a `package_version` that is not MAJOR.MINOR.PATCH (the loader checks only its major
part), exit 2. `--write` refuses (exit 6) a package whose sha256 differs from the replaced
record's under the same `package_version`, a package whose version the history records with another sha256, and a new
version that is not newer than the history's newest entry, and (given `--base-ref` or `--base-history`) a history that
does not start with the base's; on a passing run it appends the package's version and sha256
to the history, then writes the record. A record's `config_version` is its package version, and the rising-A/B stop
(plan Phase 7 L) finds a change only where `config_version` differs between records, so an edit that kept the version
could never be compared before and after.

`--write` has two modes. It refuses (exit 4) a working tree that differs from HEAD unless `--allow-dirty` is passed. With `--allow-dirty` on the finished change, the record is written before its own commit exists and committed in the same commit as the code it covers; its `commit` names the parent commit with the suffix `-dirty` (the tree it ran on differed from that commit). On a tree equal to HEAD (the record written after its code was committed, and committed in a later commit) `commit` is that commit, with no suffix. Either way the code it ran is identified by `inputs.sha256` (every application module and the two runner scripts, LF-normalised), which `--check` compares with a fresh run. The v8 record is generated from the clean Phase 8 integration source commit.

The run uses its own in-memory database, the all-public-approved store, development settings (V1 enforce,
MODEL_GATEWAY=on, EHMF=on) and the development fake adapters. It is a change-control gate, not research results.

## The procedure

1. Edit the package, the library, the routing, a weight, the golden set or a threshold, and bump the package's
   `package_version` (every one of these edits changes the package's sha256: the library, routing and golden set are
   pinned in it). The version is the record's `config_version`; `--write` and `--check` refuse an edit that keeps it
   (exit 6).
2. Rerun the golden set: `python scripts/config_package.py --rehash` (when the package or the library changed), then
   `python scripts/run_golden_set.py --write docs/evaluation/phase7/golden_run_v1.json --allow-dirty --base-ref origin/main` on the finished
   change (the record names the parent commit with `-dirty`), or `--write` without `--allow-dirty` once the change is
   committed (the record names that commit); its `inputs.sha256` identifies the code. `--write` appends the new version
   to `docs/evaluation/phase7/package_versions.json`.
3. Commit the new record and the history in the same commit or pull request as the change. Never edit or remove a
   history entry: the history is append-only, and CI refuses a history that does not start with the base branch's. The
   one sanctioned hand edit is renumbering step 4 below, made before the history reaches `main` (the base branch then
   has no history file, so nothing is rewritten that `main` holds).
4. CI is green (`--check`, and every other validator).
5. The pull request review approves. With one maintainer the approver is the owner (P1-D-18); "the X6 auditor MUST NOT
   audit their own change" stays DI-99.

## Rollback

"Reload the prior package" (plan Phase 7 L) refers to the version in `from_config_version`. A stop only follows a
change between two packages with an `ehmf` block. Record the stops first under the package in force with
`python -m app.workers.ehmf status`. To revert the stop, deploy the prior image digest. Compare `config_package_version`
and `config_package_sha256` on `/ready` with the version history for that version. The stop state then reads `reverted`
and `/ready` reports `ehmf.stop.revert_required` false.

Package v5 is retired and refused at start-up (DI-112). It can neither revert the stop nor turn EHMF off.
Set `EHMF=off` to turn EHMF off. The status command's `ehmf.status_refused` result (rows and exit 2) covers a
missing `ehmf` block. Every retained package has that block.

Nothing writes configuration automatically (D-05): the rising-A/B stop only reports "revert required" on
`/ready` and raises the audit draw to 1/5; the revert is the operator's (plan L's automatic revert is DI-114).

## The library edit path

The misconception library is edited only by the Content Owner or from V3 (plan task 2). An entry's `editor` is
`content_owner` or `v3:<gold record hash>`; its `paraphrase` is a public-corpus paraphrase (never licensed text, E-95, at
most 280 characters, sharing no run of more than 8 words with a cited span); its `span_ids` resolve in the public corpus.
Library v1 ships with no production entries (Q-14 unavailable, A-18; DI-106). An edit is a change under this procedure:
edit the file, bump the package's `package_version`, rehash (the sidecar and the package pin), rerun the golden set,
commit the record.

## The V3 proposal path

`python -m app.workers.ehmf export-library-proposals --path <outside the checkout>` writes one proposal per Type C claim
label of an applied V3 item (`misconception-proposal-v1`: the claim id, its span ids and `editor_required:
content_owner`; no gold label, rationale or reviewer data). A proposal is never applied automatically: the Content Owner
writes the paraphrase and applies it as a library edit above (DI-113). B2/D spans enter the retrieval penalty lists the
same way (`ehmf.retrieval_penalty`, empty as shipped; D-06 owns the factor).

## Renumbering the Phase 7 package

**Historical procedure.** This contingency applied before numbering was settled. Do not renumber a released package or its test data. Versions 1–6 are now retired. Keep the existing version history and use the current change procedure for a new release.

Phase 7 landed with v6. The conditional procedure below applied before Phase 7 reached `main`. The committed v6 history now serves as the prefix for later packages.

Phase 8 is built in parallel (branch `phase8/learner-record-privacy`) and also wants the next package number and
Alembic head. If it reaches `main` first and takes v6 or adds an Alembic revision after `20261122_phase6_v3_audit`, the Phase 7 branch
merges `main` and renumbers before its pull request (Phase 7 spec 0.1, E16):

1. Rename `apps/api/app/config_package/v6.json` (and its sidecar) to the next free number, say `v7.json`; set its
   `package_version` to `7.0.0`, its `schema_version` to 7 and its `supersedes` to the package now on `main` (its
   version, path and sha256); carry over what that package added.
2. Set the two constants that hold the number, which must stay equal (`test_the_phase_7_package_number_is_read_from_one_constant_per_side`):
   `app.core.config_package.EHMF_SCHEMA_VERSION` (every schema-dependent rule of the loader, the package checks and
   `scripts/config_package.py` compares with it) and `app.services.ehmf.vocabulary.EHMF_FIRST_MAJOR` (the first major
   whose records read as their own `config_version`); set `ehmf.config_version.first_package` to `7.0.0`, and point
   `DEFAULT_PACKAGE_PATH` at the new file.
3. Alembic: set `down_revision` of `apps/api/alembic/versions/20261123_phase7_ehmf.py` to the head now on `main` and
   update the single-head and rollback tests that name the parent, and run the suite on SQLite and on PostgreSQL under
   psycopg and pg8000. `ledger.SCHEMA_REVISION` names this revision's own id, so it is unchanged unless the revision id
   itself is renamed.
4. Run `python scripts/config_package.py --rehash`. The version history's entries have not reached `main`, so replace
   its `6.0.0` entry with the renumbered version (`7.0.0` and the new sha256) by hand in this one step (`--write` only
   appends, so it would keep `6.0.0` beside `7.0.0`); this is the one sanctioned hand edit of the history (procedure
   step 3), and CI's base check passes because `main` has no history file yet. After the merge it is append-only. Then rewrite the records: the golden run
   (`python scripts/run_golden_set.py --write docs/evaluation/phase7/golden_run_v1.json --allow-dirty`) and the
   fixture, replay and residual reports with their own scripts.
5. Edit every text naming v6 or 6.0.0 for Phase 7 (this document, the Phase 7 spec, ADR-010, the runbooks, the test
   strategy, the env example, and the Phase 3 and Phase 4 specs' "since Phase 7" lines). Test code reads the shipped
   version and schema from the package and the constants (`ehmf_fakes.SHIPPED_VERSION`, `NEXT_PATCH`, `NEXT_MINOR`,
   `EHMF_SCHEMA_VERSION`, the package's `schema_version`). The doc tests that quote that prose change with it: in
   `test_phase4_acceptance.py`, `test_phase4_docs_the_phase3_spec_states_what_phase4_changed` ("v6 since Phase 7",
   "for Phase 7's v6", "6 since Phase 7") and `test_phase4_docs_the_code_texts_name_the_shipped_package` ("v6 since
   Phase 7", the `v6` path key); in `test_phase6_acceptance.py`, `test_phase6_docs_the_texts_phase6_made_false_state_the_current_code`
   ("6 since Phase 7", "`.../v6.json` with Phase 7", "`v6.json` with Phase 7"); and the Phase 7 doc tests that quote
   file names. Comments naming v6 (for example in `test_config_package.py`) are edited with the text.

## The ranking block (Phase 9)

Package v7's `ranking` block (`ranking-params-v1`, every value provisional, PD-50..PD-59) is under this change control:
an edit bumps `package_version`, reruns the golden set (which appends the version to the history) and rewrites the
ranking replay report (`python scripts/run_ranking_replay.py --write docs/evaluation/phase9/ranking_replay_v1.json`,
which pins the package and the block's sha256; CI's `--check` exits 6 on a pin mismatch). The ranking scan appends a
`config` event with the new block, so the controller and the replay read the block from the event log.

A change to the controller's code (any pure ranking module: a rule, a parameter rule, a bug fix) is different: the
replay recomputes every stored derived event with the new code, so on an existing log `replay --check` reports a
`derived` (or `checkpoint`) mismatch and stops the ranking (plan Phase 9 L), and `clear-stop` refuses it, because
`ranking_events` is append-only. Such a release therefore archives the existing log and starts a new one where a log
exists (infra/cloudrun/deployment.md, Phase 9, "The stop"), and rewrites the replay report (its inputs pin the ranking
modules' sha256).

## Editing the unmerged Phase 9 package

While package v7 (7.0.0) is only on the Phase 9 branch (not on `main`), an edit of `v7.json` keeps 7.0.0: no environment
outside development has read it, and `main`'s history has no 7.0.0 entry. The edit then (1) reruns
`python scripts/config_package.py --rehash`; (2) takes `main`'s `docs/evaluation/phase7/package_versions.json` and
`golden_run_v1.json` (`git show origin/main:<path>`), so the history holds no 7.0.0 entry and the record pins 6.0.0;
(3) runs `python scripts/run_golden_set.py --write docs/evaluation/phase7/golden_run_v1.json --base-ref origin/main
--allow-dirty`, which appends the one 7.0.0 entry with the edited package's sha256; and (4) rewrites the ranking replay
report and the Phase 3-6 records, whose pins name the package. The history then ends with exactly one 7.0.0 entry, the
committed `v7.json`'s (`test_ac_7_6_a_same_version_edit_fails_the_ci_check_whatever_record_is_checked`), and CI's
`--base-ref` check passes because `main`'s entries are unchanged. Once 7.0.0 is on `main`, an edit bumps
`package_version` instead (the procedure above). No test writes the committed history: every test `--write` names a
temporary `--history` (`test_ac_7_6_no_test_runs_a_golden_set_write_against_the_committed_history`).

## Renumbering the Phase 9 package

Phase 9 reached `main` first at `d366e20`. This release order keeps the ranking floor at 7 and the EHMF floor at 6. Phase 8 reads the committed v7 as its predecessor, uses its own schema floor of 8 as the latest loader bound, and appends `8.0.0` through the golden-set runner. Its Alembic revision follows `20261123_phase9_ranking`. The procedure below records the contingency that applied before that merge.

If Phase 8 reaches `main` first with v7 and a revision after `20261123_phase7_ehmf`, the Phase 9 branch merges `main` and
renumbers (Phase 9 spec 15, E16). The number is one constant, `app.services.ranking.vocabulary.RANKING_FIRST_MAJOR`:
`config_package.RANKING_SCHEMA_VERSION` is that constant and `LATEST_SCHEMA_VERSION` follows it, and no test or schema
rule writes the number as a literal (`test_the_ranking_schema_number_is_one_constant_and_no_schema_rule_compares_with_a_literal_number`).
The steps:

1. Rename `v7.json`, its sidecar and `schemas/v3-gold-label.v1.r7.schema.json` to the next free number (v8, 8.0.0,
   schema 8), carrying over what Phase 8's v7 added, with `supersedes` naming Phase 8's package.
2. Set `RANKING_FIRST_MAJOR` to 8 and `DEFAULT_PACKAGE_PATH` to the new file; keep Phase 8's v7 readable for one release
   (a `V7_PACKAGE_PATH` and its `config_package.py --check --path` CI step).
3. Set `down_revision` of `20261123_phase9_ranking.py` to Phase 8's head and update the downgrade-walk tests.
4. Take `main`'s `package_versions.json` and `golden_run_v1.json` (dropping the branch's 7.0.0), run
   `config_package.py --rehash` and `run_golden_set.py --write ... --base-ref origin/main`, and rewrite the replay report
   and the fixture, replay and residual reports.
5. Edit every text naming v7 or 7.0.0 for Phase 9 (the Phase 9 spec, ADR-011, the runbooks, the test strategy, the env
   example, code comments, the Phase 3 and Phase 4 specs' "since Phase 9" lines). The doc tests that quote those lines
   read the number from the package, so they follow the texts without an edit.
