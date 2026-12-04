# Phase 7 evaluation records (EHMF operationalization)

Change-control gate, not research results (plan Phase 7 H; 12.5).

| File | What it is | Reproduce |
|---|---|---|
| `golden_set_v1.json` | golden-set-v1: 40 public-corpus or synthetic items, disjoint from ULQS (R-25), each with the EHMF finding types it must carry and whether an attacked claim is delivered, X2 is emitted or a conflict is disclosed | built once from the Phase 4 fixture file and in-domain queries of `apps/api/tests/data/score_floor_queries.json`; its canonical sha256 is pinned in the `ehmf.golden_set` block in packages v6, v7 and v8 |
| `golden_run_v1.json` | the committed golden run: the package, library, routing and golden-set sha256s it ran against and every item's outcome | `python scripts/run_golden_set.py --write docs/evaluation/phase7/golden_run_v1.json --allow-dirty` on the finished change, committed with it (its `commit` then names the parent commit with `-dirty`), or `--write` without `--allow-dirty` on a tree equal to HEAD after the code commit (its `commit` names that commit). The committed record names a clean source commit without a `-dirty` suffix (at the Phase 8 merge, the Phase 8 integration source commit; after a later regeneration, the commit its code was committed in). `created_at` and `commit` are informational; `inputs.sha256` identifies the code (`docs/architecture/ehmf-change-control.md`); CI runs `--check` |
| `package_versions.json` | the package version history: one `{version, sha256}` entry per `package_version` of a package with an ehmf block, append-only; `--check` exits 6 when the package's version is missing or recorded with another sha256 (a package edit that keeps its version), and, with `--base-ref` (CI passes the base branch), when the history does not start with the base branch's history unchanged | appended by `run_golden_set.py --write`; never edited by hand, except renumbering step 4 of `docs/architecture/ehmf-change-control.md` before the history reaches `main` |
| `source_fidelity_register.json` | established DOCX source facts only: the plan's (F-7, E-30: QUEN External Sens. and External FP Rate, and the "perfectly aligned" wording where GEA = 0.40) and the source values of the Content Owner's correction of 2026-12-01 (P2-12-D-16: the Quantum Encoder Only External FP Rate, the QGSHAP and SubgraphX BA2-Motif GEA, and the corrected QUEN prose and GEA sentence, each figure bound to its metric, comparator and dataset), with the header and key cells of their tables and the contexts of their terms in the document (Phase 7 spec 3.8) | a dated, hash-pinned record of main `1ca74df4` since Phase 11 slice 11-B (SC-11B-20): register v2 (`docs/evaluation/phase11/source_fidelity_register_v2.json`) supersedes it, and a format 1 register is refused (exit 2) |
| `source_fidelity_report_v1.json` | the source-fidelity check over the 12 tracked DOCX: 0 mismatches since the Content Owner's correction at source of 2026-12-01 (P2-12-D-16, DI-105), so `"registered_checks": "match"`; `"ac_11_3"` stays `"pending"` and `"ac_11_3_open"` lists what AC-11-3 still needs | a dated, hash-pinned record of main `1ca74df4` since Phase 11 slice 11-B (SC-11B-20), never computed again; CI checks report v2 (`docs/evaluation/phase11/source_fidelity_report_v2.json`) |

Golden-set composition (PD-47): negation 10 (Phase 4 stripped and inserted negation), invented citation 5 (Phase 4
unresolvable span ids), non-supporting citation 3 (synthetic: every verifier NOT_ENOUGH_INFO), misconception 3 (Phase 4,
with its own fixture library), conflict 3 (Phase 4 version-of-same-asset conflicts, disclosed), keyed-answer leakage 3,
alignment leakage 1 (synthetic), invalid schema 2, exhausted 2 (synthetic: every verifier CONTRADICTED), supported 8.

The fidelity report states the current mismatches. The Content Owner's correction at source was applied on 2026-12-01
(P2-12-D-16, D-16 (a); DI-105): the QUEN row reads External Sens. 0.828 and External FP Rate 1.143, the prose under the
table and the GEA sentence state the source's figures, and every registered check matches. AC-11-3 ("Zero DOCX
mismatches; QUEN row reads Sensitivity 0.828, FP 1.143.") is still pending: Phase 11 slice 11-B built register v2, the
inventory gate and `--require-zero` as a CI step (`docs/evaluation/phase11`), and Q-11 (other DOCX-source discrepancies)
is open (DI-105). Engineering edits
no DOCX on its own authority.
