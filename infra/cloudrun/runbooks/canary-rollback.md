# Runbook: canary-rollback

This is an operator check. The operator who runs the tool sees the exit code. Both conditions are external, so these definitions produce no platform policy or automatic page.

## Signal

- A [stage decision](../deployment.md#decide-the-current-stage-offline) from `rollout_plan.py --decide` returns exit 3 or 4.
- A [public smoke of a candidate](../deployment.md#public-smoke-of-a-candidate-w12-08) from `post_release_smoke.py --judge` returns exit 3.

A hold or an unusable smoke (exit 1) does not trigger this check. Expect an opening canary record held with `evidence_missing`.

## Severity

SEV-2 sets the recording and digest route. **Act at once.** If any cause is `stop_the_line`, also follow the trigger's SEV-1 runbook. On exit 4 with candidate traffic or unknown traffic, act as for SEV-1 until a fresh observation shows the candidate at zero.

## First 15 minutes

1. Keep the report outside the repository. Start no other stage.
2. If a smoke failed, first run `--decide` for the same stage with that smoke report. The smoke alone names no rollback target.
3. Read `cause`, then every entry in `causes`, `breached`, `problems` and `warnings`. Apply each relevant row.

| Cause | Action |
|---|---|
| `stop_the_line` | Open the SEV-1 runbook for the trigger in [the stop table](../../monitoring/stop-the-line.md). |
| `cusum_alarm` | Check the offline canary chart computed from the export for this service and revision. The sustained ranking alert watches model streams and cannot detect the canary chart. |
| `smoke_failed` | Check the result against [Public smoke of a candidate](../deployment.md#public-smoke-of-a-candidate-w12-08). |
| `eg_sli_miss` | Read `breached` and open the runbook named for each engineering gate that missed its objective. |
| `ot_sli_miss` | Read `breached` and open the runbook named for each missed objective. For `website-request-success`, which has no separate runbook, use [Measure a website canary](../deployment.md#measure-a-website-canary-pd-268). |
| `sample_deadline` | Too few requests were measured by the deadline. This alone shows no fault. A qualifying recorded rollback counts toward the freeze. |
| `operator_decision` | The operator requested the return. Check the recorded reason. |

`shared_ot_miss`, `hold_sli_miss` and `evidence_missing` call for a hold and do not by themselves trigger rollback.

## Mitigate

- Exit 3 with a plan. Verify the approval and move traffic to the named incumbent under that approval. Containment set only on the candidate does not protect the incumbent.
- Exit 3 with an empty plan. The candidate has zero traffic. Check which revision actually serves before recording the incumbent's share.
- Exit 4. There is no safe command. Read the refusal and follow the [by-name rollback procedure](../deployment.md#rollback). Resolve the reason for refusal before acting.
- A freeze never blocks a rollback. A return within an approved canary release is an ordinary step. For action outside that release or without the required approval, [emergency rule 4](../FREEZE.md) requires a dated entry and a SEV-1 incident record within 24 hours.

## Verify

The decision cannot prove that traffic moved. Take a fresh traffic export. Confirm the candidate has 0% and the named incumbent has 100% before recording those shares. Check the incumbent's tagged `/health` and `/ready` against its release identity.

## Record

- Start from the proposed `record`, with both digests and `stop_basis`. Its reason can differ from `cause`. A `rolled_back` record requires an observed 0% on the candidate.
- On exit 4 the record is null. A valid plan can also have a null record. Follow [Interpret the decision and preserve evidence](../deployment.md#interpret-the-decision-and-preserve-evidence). Never invent a record.
- Use the [deployment guide](../deployment.md) to check the record branch with `rollout_stage.py --check` before merge. Then check the service's freeze count.
- If `sample_deadline` or `operator_decision` is the only reason and no fault occurred, file only the stage record. Emergency and stop-the-line requirements still apply.
- For a SEV-2 fault, follow the incident procedure. A SEV-2 incident gets a row and a post-mortem in `docs/operations/incidents/INDEX.md` (`docs/operations/incident-process.md`).
