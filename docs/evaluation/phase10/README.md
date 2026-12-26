# Phase 10 records: evaluation and research harness

Evidence class: engineering records over synthetic inputs. Nothing here is an E1-E4 result; no experiment has been
executed and no Table XVII row or HR-1..MR-3 outcome is asserted (plan Phase 10 P; invariant 9).

| Record | Written by | Checked in CI by |
|---|---|---|
| `synthetic_run_spec_v1.json` | hand (the synthetic stub run's spec) | `run_evaluation.py --check` |
| `synthetic_run_record_v1.json` | `run_evaluation.py --write ... --spec synthetic_run_spec_v1.json` | `run_evaluation.py --check` (byte for byte, AC-10-3) |
| `pinned_configuration_v1.json` (the package and the harness data files, `harness_parameters_v1.json` among them) | `check_research_harness.py --write` | `check_research_harness.py --check` |
| `seeded_faults_report_v1.json` | `check_research_harness.py --write` | `check_research_harness.py --check` |
| `preregistration-draft.md` | `check_research_harness.py --write` | `check_research_harness.py --check` |
| `ulqs-v1.0-dataset-card.md`, `contamination-report-template.md`, `access-log-format.md`, `research-plane-runbook.md` | hand | the AC module's docs tests |

## Exit codes

- `run_evaluation.py`: 0 ok; 1 drift; 2 usage, a malformed spec, a path, an experiment or a checkpoint refused
  (another run's, this run's own with a corrupt line or a partial line without `--resume`, or a complete one without
  `--resume`: `checkpoint_mismatch`, `checkpoint_invalid`, `partial_checkpoint`, `output_exists`), a run output that
  cannot be written (`output_unwritable`), a `--write` or `--record-stub` target or the access log that cannot be
  written (refused without a reason code), a non-synthetic run without the access log or a passing pre-run scan
  (`access_log_required`,
  `pre_run_scan_*`), an analysis plans file its validator refuses (`analysis_plan_invalid:<problem>`, the validator's message, such as `families: not an object`) or an E1-E4 family the design does not compute (`analysis_plan_invalid:<experiment>`) or an E2-E4
  design that cannot run (`design`, `design.<field>`, `design_departs_from_registration:<field>` in a live run or over
  research data, `e2_panel_invalid`, `verification_set_empty`, `e3_no_s7_items`, `e4_models_invalid`,
  `e4_shift_invalid`, `e4_later_price_in_force`, `e4_stream_items_below_floor` in a live run or over research data,
  `experiment_requires_arms`), an E1-E4 run whose replicates or retries depart from the registered execution protocol in a live run or over research data (`design_departs_from_registration:<field>`, the field one of `replicates.default`, `replicates.subsample.stratum`, `replicates.subsample.size`, `replicates.subsample.replicates` and `retries`; the family's `protocol.execution` in `evaluation/config/analysis_plans_v1.json`), or a confirmatory run refused with no
  IRB, OSF, items or freeze-record reason; 3 invalid items, unresolved pointers, a recording entry the run cannot
  read (`recording_invalid`), a design input (`<input>`:
  `verification_set`, `e4_responses`, `ratings`) unreadable (`<input>_unreadable`) or invalid (`<input>_invalid`,
  `<input>_items`, `<input>_generator_unknown`, `ratings_invalid`) or a payload-log violation, or a confirmatory run
  refused with an items (`items_not_frozen`,
  `items_split_missing`) or freeze-record (`freeze_record_*`) reason and no IRB or OSF reason; 5 interrupted (resume
  with `--resume`, on a later day too); 6 a pin mismatch (a design input's `<input>_sha256` among them), or a pinned file that cannot be read, is not strict JSON or is not shaped as the harness reads it (`harness_parameters_invalid`, `package_unreadable`, `package_invalid:<field>`, `arms_unreadable`, `analysis_plan_unreadable`, `recording_unreadable`); 7 arm parity;
  8 a confirmatory run refused with an IRB or OSF
  reason; 9 a live run or hold H12 refused; 10 an unexpected internal error (`internal_error`: the last-resort handler of `main`, which names the exception's class, never its message, after the run's refused outcome is logged). A refused confirmatory run lists every reason and exits with the first
  class present (`governance.confirmatory_exit_code`). Its dates are judged in the run window (spec 3.13; the
  script's docstring names each date reason).
- `validate_ulqs.py`: 0; 2 usage (`--freeze` without `--previous` or `--corpus-text`; `--access-log` without
  `--actor-role`), path refused, an output or the access log that cannot be written, or an input unreadable or invalid (the items, the previous set, validated as the items are (`previous items invalid`), the ratings, a main-round rating of a unit its item does not own or under another rubric included, the rubric,
  the freeze rules, or an agent-check record that does not parse or is not shaped as `ulqs-agent-check-v1`); 3 schema
  problems; 4 freeze failed (an agent-check record that does not match the items is a freeze code); 5 evidence catalog
  invalid (a `document_id` that is not a file name included: `pointers.document_id_problem`) or unresolved pointers (a
  `--corpus-text` document that cannot be read, whose path open() refuses or that is not UTF-8 is unavailable, so its
  pointers are not text-verified: exit 5, or with `--freeze` a failed freeze, exit 4); 10 an unexpected internal error (`internal_error`: the last-resort handler of `main`, which names the exception's class, never its message).
- `migrate_ulqs_rc1.py`: 0; 2 refused path or usage, a mapping that cannot be read, is not strict JSON or is not shaped as `ulqs-rc1-to-v1.0` format 1 (`mapping unreadable`, `mapping invalid (<field>)`, before the input is read), or an output or the access log that cannot be written; 3 the input unreadable, an input item fails rc1 validation, or a migrated
  record fails v1.0 validation; 10 an unexpected internal error (`internal_error`: the last-resort handler of `main`, which names the exception's class, never its message).
- `build_licensed_fingerprints.py`: 0; 2 refused (a path, no `--access-log` or `--actor-role`, an unreadable input, a
  licensed text that is not text or .docx or holds fewer than 12 words, so that it gives no fingerprint, or an output or the access log that cannot be written); 3 bad salt (a salt file that cannot be read or is not UTF-8 included); 4 ULQS items that are not JSON lines, fail validation, name more than one corpus version or give an empty ULQS set; nothing is written on a refusal, and every set written reads back as the scanner reads it; the licensed set records the items' corpus version and content sha256, which the pre-run scan gate compares with the run's (`pre_run_scan_invalid:licensed_corpus`); 10 an unexpected internal error (`internal_error`: the last-resort handler of `main`, which names the exception's class, never its message).
- `scan_research_logs.py`: 0 zero matches (with full coverage only under `--require-zero`: without it an incomplete
  scan also exits 0, its report's `result` says `incomplete` and stderr names the targets), or the self-test found its
  sentinel; 1 matches, or incomplete coverage under `--require-zero` (or the self-test missed); 2 usage (including a
  fingerprint file or synthetic fixture that cannot be read, is not strict JSON or is not shaped as its format, an
  empty set among them: `fingerprints unreadable`, `contamination.set_from_payload`;
  research fingerprints without `--access-log` and `--actor-role`, `--ulqs-fingerprints` with `--synthetic-fixture`,
  an access log on a public path, research fingerprints or their report on a public path, or a report or access log
  that cannot be written); 10 an unexpected internal error (`internal_error`: the last-resort handler of `main`, which names the exception's class, never its message).
- `check_research_harness.py`: 0; 1 drift (a record that differs, or is missing or unreadable); 2 usage (an
  unknown option, `--check` with `--write`, or a path argument holding a NUL) or a `--dir` the records cannot be
  written to (`--write`); 3 a known answer
  not met or an invalid analysis plan; 6 a pin; 7 parity; 10 an unexpected internal error (`internal_error`: the last-resort handler of `main`, which names the exception's class, never its message).

## Holds and SLIs

- H8 (pinned models, D-07): the run record's `models` pin is null and live runs are refused.
- H10 (IRB and OSF, D-08): confirmatory runs are refused without valid records; the pre-registration is a draft.
- H12 (the research data plane, D-14): every run over non-synthetic items or catalog is refused (`hold_h12_data_plane`)
  while the package the spec pins is not a committed package that decides D-14. Owner decisions are read only from a
  committed package (an entry of `docs/evaluation/phase7/package_versions.json` that is a `vN.json` of
  `apps/api/app/config_package`); any other package, such as a hand-made copy with a matching sidecar kept outside the
  package directory, reads every decision `uncommitted` and releases no hold, and the run record pins `committed`. The
  history and the package directory are read from the working tree, never from git, so a copy written into the package
  directory with an entry appended to the history counts as committed: the rule is a consistency check of the
  checkout, not proof that a package was committed or reviewed (DI-147), as the run window is for run starts (DI-143).
- Harness SLIs (plan I): completion rate, provider failures by reason, retries and cost units per arm, in provider usage
  units, not USD. There is no production SLO.

## Re-pinning the pinned package

**DI-146.** The harness now pins v12 (12.0.0), the current package on main at the time of this change.
The December deployment records for the serving API and rollback revision show v11. The research pin does not select a production package.

| File | Scope of this update |
|---|---|
| `synthetic_run_spec_v1.json` | Configuration pin change, no research result. Only the package path, version and digest change. |
| `synthetic_run_record_v1.json` | Configuration pin change, no research result. The numbers change, because the stub draws new answers (see below). Inputs, item list and seeds stay. |
| `pinned_configuration_v1.json` | Configuration pin change, no research result. The five decision states are unchanged. |
| `evaluation/fixtures/recorded_responses_synthetic_v1.jsonl` | The stub's synthetic recording, no research result. Its header pins the package, and its request keys and answers are drawn anew. |

The request key includes the package digest. The stub has no model: it draws each answer from the hash of the request key
(`providers.stub_response`). A new digest therefore gives other synthetic answers, and so other metrics, p-values and
intervals. They say nothing about any system. The seed excludes the package digest.

**Proof for this re-pin (2026-12-26).** The run was repeated with v12, but with v7's digest in the 168 request keys. Of 640
values, 636 were equal to the old record. The other four are the package's path, version and digest and the code hash
of `planes.py`. So only the draw changed, not a calculation. With v7's digest in the keys and in the header, the
recording was the old file byte for byte. A later change of the pinned file's JSON content changes its digest and
requires the same re-pin steps.
Adding a new package version alone does not.

The harness pins `apps/api/app/config_package/v12.json` by path and sha256 and names it in one place:
`planes.PINNED_PACKAGE` and `planes.PINNED_PACKAGE_VERSION` (`evaluation/qcai_eval/planes.py`). The synthetic spec
generator (`synthetic.PACKAGE_PATH`), the pinned configuration record (`check_research_harness.PACKAGE`) and the
research-plane path rule's default boundary (`planes.boundary_policy`) read them; no other harness module or script names
a package file. Hold H12, the confirmatory gate's D-14 and the live checks read the package a spec pins (when committed),
and a non-synthetic run's output is checked against that package's boundary. The shipped package is the newest file in
`apps/api/app/config_package/`, listed in `docs/evaluation/phase7/package_versions.json` (v8, Phase 8, at Phase 10's
merge). The archived v7 is the historical reference and every later package keeps v7's boundary block.
The pin and later packages must keep it (`test_plan_e_every_later_package_keeps_the_pinned_package_s_boundary_and_open_decisions`).
The DI-146 procedure for retiring v7 was defined as follows. For a future re-pin, substitute the outgoing pin for v7.
The change that retires it:

1. sets `planes.PINNED_PACKAGE` and `planes.PINNED_PACKAGE_VERSION` to the current package;
2. re-pins the `package` block of `synthetic_run_spec_v1.json` (path, sha256 and package_version of that package);
3. proves that nothing but the draw changes: keep the old record and recording, and run `--write` and `--record-stub`
   to files outside the checkout with the outgoing digest in the keys. For this, wrap `runner.request_key` (its argument
   `package_sha256`) and, for the recording, `runner.recording_pins` in a scratch script that is not committed. Compare
   every value. Only the package's path, version and digest and the code hash of `planes.py` may differ. Stop at any
   other difference;
4. rewrites, in this order, the synthetic run record (`run_evaluation.py --write`), the synthetic recording
   (`run_evaluation.py --record-stub`, with the same spec) and the pinned configuration record
   (`check_research_harness.py --write`), which holds the recording's hash;
5. rewrites the sentences that name the outgoing pin: the spec's section 0.1 and section 6 package lines, M7, M17 and
   conflicts 17 and 18, ADR-012 decision 6 and this section.

The tests read the two constants (the synthetic spec's package, section 6's pinned package, the pinned package's
boundary), so they follow steps 1-4; the section 6 test fails until step 5 names the new pin. The boundary check compares
the pinned package with every retained package, the older ones too.

Implemented designs: all four, each run under its own analysis-plan family and computing its registered family in the
record's `registered_tests` (spec 4.12, 4.14): E1, every live item through the seven arms (H1a and H1b exact McNemar
paired by item on answerable items, H1c); E2, the three-family verifier panel without the generator, formed by rule
(H2a, H2b, H2c from pinned novice ratings); E3, two-pass generation (the evidential pass's locked claims sent to each
level's presentation pass) and single-pass generation of every S7 item at three levels (H3a, H3b); E4, four models in
GATE and VLOOP, costed at their input and output list prices (the local model's cost reported separately), and their
seeded replay streams over eight routing policies (H4a, H4b). A live run or a run over research data runs the registered
protocol of its family in the analysis plans, which the pre-registration draft states: its design's values and the
paper's execution values (three replicates on a 40-item S1 subsample, every
other item once, three retries; `design_departs_from_registration:<field>` otherwise); a synthetic run may depart and
its record names each departure and files its family as `departs_from_registration`. E3's exact claim-set comparison stands in for the paper's entailment comparison, and E4's measured local cost
and latency wait on a pinned local model and the live adapters (spec conflict 40; DI-148).
E2-E4 take their models from the spec's `design` block (PD-75): none is pinned (D-07), so they run on stub or recorded
responses only.

Not executed: E1, E2, E3 and E4 (DI-138).
