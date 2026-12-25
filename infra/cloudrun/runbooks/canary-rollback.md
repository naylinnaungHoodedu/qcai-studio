# Runbook: canary-rollback

This is an operator check. The operator who runs the tool sees the exit code. Both conditions are external, so these definitions produce no platform policy or automatic page.

## Signal

- A [stage decision](../deployment.md#decide-the-current-stage-offline) from `rollout_plan.py --decide` returns exit 3 or 4.
- A [public smoke of a candidate](../deployment.md#public-smoke-of-a-candidate-w12-08) from `post_release_smoke.py --judge` returns exit 3.

A hold without a failed smoke does not trigger this check. Neither does an unusable smoke alone (exit 1). A smoke that failed with exit 3 remains a rollback trigger even if a later decision holds or rejects the report. Expect an opening canary record held with `evidence_missing`.

## Severity

SEV-2 determines how to record the incident. **Act at once.** The digest route does not file an entry automatically. If any cause is `stop_the_line`, also follow the trigger's SEV-1 runbook. On exit 4 with candidate traffic or unknown traffic, act as for SEV-1 until a fresh observation shows the candidate at zero.

## First 15 minutes

1. Start no other stage. If another runbook sent you here, compare `versions.cloud_run_revision` on the relevant lines with the candidate revision and run `--decide` for the current stage. Keep reports outside the repository.
2. For a failed smoke, run `--decide` for that same stage with the failed report. The smoke alone names no rollback target.
3. Read `cause` and every entry in `causes`, `breached`, `problems` and `warnings`. If the candidate is at fault and the result holds, repeat `--decide` with `--operator-rollback`.
4. A lost health or readiness response, or a committed question set that cannot be read, does not remove a failed smoke: the result is still rollback. The report is refused when a value is known to differ or the report cannot be read. Examples of a known difference are another tutor mode and, for the website, another or a split API release recorded after the smoke. If the report is refused, inspect `problems` and correct the evidence immediately if possible. If that cannot be done at once, repeat `--decide` with `--operator-rollback`. Preserve the failed report.

| Cause | Action |
|---|---|
| `stop_the_line` | Read `record.stop_basis`. If the record is null, inspect the stop events in the export, `operator_statement` and `main_ci`. For `sustained_cusum_alarm`, check the offline canary chart first. Open the SEV-1 runbook for the trigger in [the stop table](../../monitoring/stop-the-line.md). |
| `cusum_alarm` | Check the offline canary chart computed from the export for this service and revision. The sustained ranking alert watches model streams and cannot detect the canary chart. |
| `smoke_failed` | Check the result against [Public smoke of a candidate](../deployment.md#public-smoke-of-a-candidate-w12-08). |
| `eg_sli_miss` | Read `breached` and open the runbook named for each engineering gate that missed its objective. |
| `ot_sli_miss` | Read `breached` and open the runbook named for each missed objective. For `website-request-success`, which has no separate runbook, use [Measure a website canary](../deployment.md#measure-a-website-canary-pd-268). |
| `sample_deadline` | Too few requests were measured by the deadline. This alone shows no fault. A qualifying recorded rollback counts toward the freeze. |
| `operator_decision` | The operator requested the return. Check the recorded reason. |

`shared_ot_miss`, `hold_sli_miss` and `evidence_missing` call for a hold and do not by themselves trigger rollback.

## Mitigate

- Exit 3 with a plan. Confirm approval and containment on the named incumbent. Containment set only on the candidate does not protect the incumbent. Check its tagged `/health` immediately before moving traffic to it.
- Exit 3 with an empty plan. The candidate has zero traffic. Check which revision actually serves before recording the incumbent's share.
- Exit 4 with an unsafe target. There is no command. If live traffic is unknown, take a fresh live traffic export and repeat `--decide` first. If either paid-request mode is unrecorded, treat the target as unsafe until the tagged `/health` responses of both revisions confirm the same mode. If paid-request modes differ, a withdrawn item is approved, a third revision serves or the incumbent is absent, do not use that target. Identify another safe revision by name under the [rollback limits](../deployment.md#rollback), with approval for that revision, and with the same manual checks as below.
- Exit 4 with incomplete evidence. Missing or invalid history, stage records or a manifest file must not delay an approved [return by name](../deployment.md#rollback). Verify the intended target, compatibility, withdrawals, containment and tagged `/health` by hand first. Return only to a verified safe target and then repair the evidence.
- A freeze never blocks a rollback. A return within an approved canary release is an ordinary step. Only the project owner may act outside that release or without the required approval. In that case [emergency rule 4](../FREEZE.md) requires a dated entry and a SEV-1 incident record within 24 hours.

## Verify

The decision cannot prove that traffic moved. Take a fresh traffic export. Confirm the candidate has 0% and the named incumbent has 100% before recording those shares. If a different safe revision was required, verify and record that revision and its actual share instead. Check the serving revision's tagged `/health` again after the move, and confirm `/ready` against its release identity.

## Record

- Start from the proposed `record`, with both digests and `stop_basis`. Its reason can differ from `cause`. A `rolled_back` record requires an observed 0% on the candidate.
- On exit 4 the record is null. A valid plan can also have a null record. Follow [Interpret the decision and preserve evidence](../deployment.md#interpret-the-decision-and-preserve-evidence). Never invent a record.
- Use the [deployment guide](../deployment.md) to check the record branch with `rollout_stage.py --check` before merge. Then check the service's freeze count.
- If `sample_deadline` or `operator_decision` is the only reason and no fault occurred, file only the stage record. Emergency and stop-the-line requirements still apply.
- For a SEV-2 fault, follow the incident procedure. A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
