"""Plan or verify API re-commissioning from offline evidence. Neither mode authorizes promotion.

This help lists the options of one mode. For the other run --plan --help or --report --help.

Exit 0 for an unblocked plan or a passing report, 1 for blocked or missing evidence,
2 for usage, 5 for unreadable or oversized standard input or closed output.
"""

from datetime import timedelta
from functools import cache
import json
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from phase12_harness_db import prepare_or_exit
    prepare_or_exit()

if __package__:
    from . import rollout_plan as ladder
else:
    import rollout_plan as ladder

from app.core.config_package import canonical_sha256
from app.services.ranking import replay
from app.services.ranking.state import canonical
from app.services.ranking.vocabulary import EVENT_KINDS
from app.services.rollout import admission, decision, recommission_gate as gate, results
from app.services.rollout.triggers import instant
from app.services.tutor_identity import MEMBERS as TUTOR_MEMBERS, TutorIdentity


_now = ladder._now
FIXTURES = "warning: re-running fixtures tests the mechanism and does not establish production performance"
PAID = "owner decision: paid provider run (D-07, D-12)"
GATES = ("p1-floor", "bm25f-v1")
ENVIRONMENTS = ("development", "preview", "staging", "production")


def section_15():
    rows = []
    for name in gate.SECTION_15:
        if name in gate.ROW_FILES:
            scripts = [path for path in gate.ROW_FILES[name] if path.startswith("scripts/")]
            checks = ([f"python {path} --check" for path in scripts] if name != "V-1"
                      else ["golden_run.citations_resolved"])
            rows.append({"row": name, "entry": "re-run", "by": [*checks, *gate.ROW_TESTS[name]]})
        else:
            contexts = ("deployment", "study") if name == "HR-3" else ("deployment" if name == "F-3" else "study",)
            for form in contexts:
                rows.append({"row": name, "form": form, "entry": "deferred", "by": ["DI-409"]})
    return rows


def _major(text):
    if not re.fullmatch("[1-9][0-9]{0,8}", text):
        raise ValueError
    return int(text)


def _arguments(argv):
    if results.duplicate_option(argv):
        raise ladder._Usage("refused: arguments: repeated option")
    parser = ladder._Parser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--plan", action="store_true")
    modes.add_argument("--report", action="store_true")
    parser.add_argument("--environment", required=True, choices=ENVIRONMENTS)
    if "--plan" in argv:
        for name in ("--from-", "--to-"):
            parser.add_argument(name + "package", type=_major, required=True)
            parser.add_argument(name + "gate", choices=GATES, required=True)
            parser.add_argument(name + "manifest", type=Path)
    else:
        parser.add_argument("--service", required=True, choices=("qcai-api",))
        for name in ("candidate-revision", "candidate-commit", "candidate-digest", "repository", "records-tree"):
            parser.add_argument("--" + name, required=True)
        parser.add_argument("--incumbent-manifest", type=Path, required=True)
        for name in ("golden-run", "ranking-log", "refresh-record"):
            parser.add_argument("--" + name, type=Path)
    args = parser.parse_args(argv)
    if args.plan and (args.from_manifest is None) != (args.to_manifest is None):
        raise ladder._Usage("refused: arguments: supply both manifests together")
    return args


def _model_plan(change):
    if change.provider not in ("none", "fake"):
        how = PAID
    elif not change.can_pass:
        how = "no attributable ranking pass possible for this identity"
    else:
        how = "python -m app.workers.ranking recommission " + change.adapter_id
    return {"adapter_id": change.adapter_id, "kind": change.kind, "from_version": change.from_version,
            "to_version": change.version, "how": how}


def _steps(required, compared):
    definitions = {
        "golden_run": ("--golden-run", "python scripts/run_golden_set.py --write <file outside the checkout>"),
        "models": ("--ranking-log", "see the per-model instructions"),
        "pin_behind_flag": ("candidate /ready", "check model_gateway is off or shadow"),
        "panel_without_generator": ("candidate package", "build the panel for each generator"),
        "corpus_release": ("--refresh-record", "supply the valid refresh record for this pair"),
        **{name: ("main_ci", "check the repository row in section_15") for name in gate.ROWS},
    }
    needed = set(required.steps)
    if required.needs_golden:
        needed.add("golden_run")
    if required.models:
        needed.add("models")
    steps = []
    for name, (source, how) in definitions.items():
        state = "needed" if name in needed else "no_change"
        if name == "corpus_release" and not compared:
            state = "not_compared"
        steps.append({"step": name, "state": state, "evidence": source, "how": how})
    return steps


def _pin(package):
    return ({"config_package_version": package.package_version, "config_package_sha256": package.sha256}
            if package else None)


def _plan(args):
    load = cache(ladder._package)
    old, new = load(args.from_package), load(args.to_package)
    blocked = []
    warnings = [FIXTURES, "warning: --plan cannot detect threshold version changes",
                "warning: enabled ranking requires --ranking-log for every pair to measure capped_models"]
    plan = {"report": "qcai-recommission-plan", "format_version": 1, "environment": args.environment,
            "from": _pin(old), "to": _pin(new), "changes": [], "models": [], "steps": [],
            "section_15": section_15(), "blocked": blocked, "warnings": warnings, "promotion_authorized": False}
    for package, side in ((old, "incumbent"), (new, "candidate")):
        if not package:
            blocked.append(f"refused: recommission: missing: {side}.config_package_sha256")
    if blocked:
        return 1, plan
    compared = changed = False
    if args.from_manifest is None:
        warnings.append("warning: manifests omitted, corpus change not compared")
    else:
        before, after = (ladder._public_manifest(path, new)[0] for path in (args.from_manifest, args.to_manifest))
        if before and after:
            compared, changed = True, before != after
        else:
            blocked.append("refused: recommission: missing: corpus_version")
    try:
        required = gate.requirements(old, new, args.environment, corpus_changed=changed,
                                     gate_changed=args.from_gate != args.to_gate)
    except gate.AmbiguousIdentity:
        blocked.append("refused: recommission: missing: models")
        return 1, plan
    plan.update(changes=list(required.changes), models=[_model_plan(m) for m in required.models],
                steps=_steps(required, compared))
    if required.shortfall:
        blocked.append(gate.SHORT_SET)
    for change in required.models:
        if not change.can_pass:
            blocked.append("refused: recommission: no_verdict: models.recommission_pass_sha256")
            break
    golden = ladder._committed_golden()
    if required.needs_golden and (not golden or golden["configuration"]["gate"] != args.to_gate):
        blocked.append("refused: recommission: no_verdict: golden_run.retrieval_gate")
    if changed and args.environment != "development":
        blocked.append("refused: recommission: no_verdict: steps.corpus_release")
    return int(bool(blocked)), plan


MISSING = {"not_measured": "missing"}
UNCHANGED = {"not_measured": "no_change"}
SIDE_FIELDS = ("revision", "commit", "digest", "config_package_sha256", "corpus_version",
               "retrieval_gate", "threshold_version")


class _PathRefused(Exception):
    """Signal a policy refusal without passing the operator path to the report."""


def _evidence(path, package, part, problems):
    try:
        return _input(path, package)
    except _PathRefused:
        problems.append(part + ": path refused")
        return None


def _input(path, package):
    if path is None or not package:
        return None
    try:
        if ladder.research_path(path):
            raise _PathRefused
        for raw in (path, path.resolve()):
            text = str(raw).replace("\\", "/").lower()
            if (".." in text.split("/") or ladder.is_secret_like_name(text, package.boundary)
                    or ladder.is_licensed_volume_path(text, ladder.ROOT, package.boundary)):
                raise _PathRefused
        if not ladder._regular(path):
            return None
        with path.open("rb") as stream:
            value = results.decode_packet(stream.read(results.PACKET_LIMIT + 1))
        return value if isinstance(value, dict) else None
    except decision.BAD_EVIDENCE:
        return None


def _golden(run, committed, package, problems):
    if not run or not committed or not package:
        return MISSING
    try:
        pins = run["pins"]
        if (run["report"] != "qcai-ehmf-golden-run" or type(run["format_version"]) is not int
                or run["format_version"] != 1 or not results.COMMIT.fullmatch(run["commit"])
                or pins["config_package"] != {"version": package.package_version, "sha256": package.sha256}
                or instant(run["created_at"]) is None or run["result"] not in ("pass", "unmet")):
            return MISSING
        if run["result"] == "pass":
            def stable(record):
                return canonical_sha256({k: v for k, v in record.items() if k not in ("created_at", "commit")})

            if stable(run) != stable(committed):
                problems.append("golden_run: drift")
                return MISSING
        outcomes = run["outcomes"]
        counts = run["citation_resolution"]
        cited, resolved = counts["delivered_citations"], counts["resolved"]
        if (not isinstance(outcomes, list) or any(type(row["met"]) is not bool for row in outcomes)
                or any(type(n) is not int or n < 0 for n in (cited, resolved))
                or not results.SHA256.fullmatch(pins["golden_set"]["sha256"])
                or run["configuration"]["gate"] not in GATES):
            return MISSING
        unmet = sum(not row["met"] for row in outcomes)
        if (run["result"] == "pass") != (not unmet and resolved == cited):
            return MISSING
        return {"commit": run["commit"], "record_sha256": canonical_sha256(run),
                "golden_set_sha256": pins["golden_set"]["sha256"], "retrieval_gate": run["configuration"]["gate"],
                "items": len(outcomes), "unmet": unmet, "citations": cited, "citations_resolved": resolved}
    except decision.BAD_EVIDENCE:
        return MISSING


def _refresh(record, environment, files):
    try:
        if (environment == "development" and record and record["report"] == "qcai-corpus-refresh"
                and type(record["format_version"]) is int and record["format_version"] == 1
                and record["environment"] == environment and record["state"] == "valid" and record["problems"] == []
                and all((record[key]["corpus_version"], record[key]["manifest_sha256"]) == proof
                        for key, proof in (("from", files.incumbent), ("to", files.candidate)))):
            return canonical_sha256(record)
    except decision.BAD_EVIDENCE:
        pass
    return MISSING


def _side(identity):
    if (identity and all(isinstance(value, str) and pattern.fullmatch(value) for value, pattern in zip(
            identity, (results.REVISION, results.COMMIT, results.DIGEST, results.SHA256,
                       re.compile("corpus-[0-9a-f]{16}"), results._VERSION_WORD, results._VERSION_WORD), strict=True))):
        return dict(zip(SIDE_FIELDS, identity, strict=True))
    return None


def _build_report(args, ctx, pair, files, golden, problems):
    scope = ctx.scope
    candidate, incumbent = _side(pair.candidate), _side(pair.incumbent)
    for name, observed in (("candidate", candidate), ("incumbent", incumbent),
                           ("claude_tutor", pair.tutor_mode in ("off", "grounded")),
                           ("ranking_mode", pair.ranking_mode in ("off", "shadow", "on"))):
        if not observed:
            problems.append("refused: recommission: missing: " + name)
    if problems:
        return None
    bound = pair.binding
    if not bound.required or bound.missing:
        problems.append("refused: recommission: missing: " + (bound.missing or "release"))
        return None
    needed = bound.required
    steps = dict.fromkeys(gate.STEPS, UNCHANGED)
    for name in needed.steps:
        steps[name] = bound.hashes.get(name, MISSING)
    if "corpus_release" in needed.steps:
        record = _evidence(args.refresh_record, ctx.package, "refresh_record", problems)
        steps["corpus_release"] = _refresh(record, scope.environment, files)
    run = UNCHANGED
    if needed.needs_golden:
        fresh = _evidence(args.golden_run, ctx.package, "golden_run", problems)
        run = _golden(fresh, golden, ctx.package, problems)
    models, capped = _ranking_evidence(args, ctx, pair, problems)
    return {"report": "qcai-recommission", "format_version": 1, "service": scope.service,
            "environment": scope.environment, "checked_utc": scope.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "candidate": candidate, "incumbent": incumbent, "golden_run": run, "models": models,
            "capped_models": capped, "claude_tutor": "not_covered" if pair.tutor_mode == "grounded" else "off",
            "steps": steps}


def _ranking_log(log, package, scope):
    """Check the private export before using even the cap count. Sequence holes can follow rolled-back writes."""
    if (not log or set(log) != {"report", "format_version", "environment", "exported_utc", "events", "stored_state"}
            or log["report"] != "qcai-ranking-log" or type(log["format_version"]) is not int
            or log["format_version"] != 1 or log["environment"] != scope.environment
            or not isinstance(log["stored_state"], str) or not package.ranking):
        return None
    stamp = results._stamp(log["exported_utc"], "exported_utc", scope.now)
    events = log["events"]
    if scope.now - stamp > timedelta(days=1) or not isinstance(events, list) or not events:
        return None
    previous, stopped, latest, versions = 0, False, {}, {}
    seen_ids = {}
    for row in events:
        if (not isinstance(row, dict) or set(row) != {"seq", "kind", "payload", "prev_sha256", "sha256"}
                or type(row["seq"]) is not int or row["seq"] <= previous or row["kind"] not in EVENT_KINDS
                or not isinstance(row["payload"], str)
                or not all(isinstance(row[k], str) and results.SHA256.fullmatch(row[k]) for k in ("prev_sha256", "sha256"))):
            return None
        previous = row["seq"]
        payload = results.decode_packet(row["payload"])
        if not isinstance(payload, dict) or canonical(payload).decode("utf-8") != row["payload"]:
            return None
        kind = row["kind"]
        if kind in ("stop", "clear_stop"):
            stopped = kind == "stop"
        elif kind == "model_seen":
            adapter = payload["model"]["adapter_id"]
            if adapter not in versions:  # Replay ignores repeated sightings.
                versions[adapter] = payload["model"]["model_version"]
                seen_ids[adapter] = payload["model"]["model_id"]
                latest[adapter] = None
        elif kind == "model_change":
            adapter = payload["adapter_id"]
            # The new version is known, but the log cannot name its new model ID.
            seen_ids.pop(adapter, None)
            versions[adapter] = payload["to_version"]
            latest[adapter] = None
        elif kind in ("recommission_pass", "recommission_fail"):
            adapter = payload["adapter_id"]
            if adapter in latest and payload["version"] == versions[adapter]:
                latest[adapter] = (row, payload)
    if stopped or not replay.compare(events, log["stored_state"]).ok:
        return None
    state = replay.replay(events).state
    if state["parameters_sha256"] != package.ranking.parameters_sha256:
        return None
    active = {}
    for model in gate.generators(package, scope.environment):
        current = state["models"].get(model.adapter_id)
        if not current or current["version"] != model.model_version:
            return None
        if model.adapter_id in seen_ids and seen_ids[model.adapter_id] != model.model_id:
            # A removed adapter may still have a pass for a different model using that version.
            latest[model.adapter_id] = None
        active[model.adapter_id] = current
    return active, latest


def _apply_pass(model, evidence, items):
    row, payload = evidence
    if (row["kind"] != "recommission_pass" or payload["version"] != model["to_version"]
            or not all(type(payload.get(field)) is int and payload[field] >= 0 for field in ("generated", "failed", "clean"))
            or not isinstance(payload.get("run_sha256"), str) or not results.SHA256.fullmatch(payload["run_sha256"])
            or payload["clean"] + payload["failed"] != payload["generated"] or payload["generated"] > items):
        return
    model.update(generated=payload["generated"], failed=payload["failed"], skipped=items-payload["generated"],
                 run_sha256=payload["run_sha256"], recommission_pass_sha256=row["sha256"])


def _ranking_evidence(args, ctx, pair, problems):
    changes = pair.binding.required.models
    models = [dict(adapter_id=m.adapter_id, from_version=m.from_version, to_version=m.version,
                   **dict.fromkeys(results._PASS_FIELDS, MISSING)) for m in changes]
    if pair.ranking_mode == "off":
        return models, {"not_measured": "ranking_off"}
    try:
        export = _evidence(args.ranking_log, ctx.package, "ranking_log", problems)
        log = _ranking_log(export, ctx.package, ctx.scope)
        if log:
            active, latest = log
            for model, change in zip(models, changes, strict=True):
                adapter = change.adapter_id
                if change.can_pass and adapter in active and not active[adapter]["capped"] and latest.get(adapter):
                    _apply_pass(model, latest[adapter], pair.binding.items)
            return models, sum(entry["capped"] for entry in active.values())
    except decision.BAD_EVIDENCE:
        # An export may contain private data. Never echo exceptions, even in failure diagnostics.
        pass
    return models, MISSING


def _gaps(report):
    """The admitting reader names one primary failure. Also list every part the operator still needs."""
    for name in ("golden_run", "capped_models"):
        if report[name] == MISSING:
            yield name
    for name, value in report["steps"].items():
        if value == MISSING:
            yield "steps." + name
    if any(m["generated"] == MISSING for m in report["models"]):
        yield "models.recommission_pass_sha256"


def _tutor_observations(incumbent, candidate):
    """An advisory comparison only. Never copy readiness bodies into the strict report."""
    old, new = TutorIdentity.from_ready(incumbent), TutorIdentity.from_ready(candidate)
    if old is None or new is None:
        for side, value in (("incumbent", old), ("candidate", new)):
            if value is None:
                yield f"warning: tutor identity: {side} not reported"
        return
    if old == new:
        yield "warning: tutor identity unchanged"
        return
    for member in TUTOR_MEMBERS:
        before, after = getattr(old, member), getattr(new, member)
        if before != after:
            if member != "configured_model":
                before, after = before[:12], after[:12]
            yield f"warning: tutor identity changed: {member}: {before} -> {after}"


def _report(args, now):
    try:
        if not re.fullmatch("[0-9a-f]{40}", args.records_tree):
            raise ValueError
        scope = decision.Scope(args.service, args.environment, "shadow",
                               (args.candidate_revision, args.candidate_commit, args.candidate_digest),
                               args.records_tree, args.repository, now)
    except ValueError:
        raise ladder._Usage("refused: arguments: release identity") from None
    load = cache(ladder._package)
    default = load(int(ladder.DEFAULT_PACKAGE_PATH.stem[1:]))
    packet = ladder._read_packet()
    golden = ladder._committed_golden()
    files, _ = ladder.recommission_files(args.incumbent_manifest, default, golden)
    ctx = decision.context(packet, scope, package_for_major=load, default_package=default)
    ci = results.read_main_ci(packet.get("main_ci", decision.MISSING), now=now, repository=args.repository,
                              commit=args.candidate_commit)
    answer = admission.Admission()
    pair, incumbent_ready = admission.measure_pair(packet, ctx, answer, files=files, package_for_major=load, ci=ci)
    observations = _tutor_observations(incumbent_ready if pair.incumbent else None,
                                       ctx.ready if pair.candidate else None)
    problems = []
    report = _build_report(args, ctx, pair, files, golden, problems)
    if report:
        pair.judge(report, scope, answer)
        for name in _gaps(report):
            reason = "refused: recommission: no_verdict: " + name
            if reason not in answer.problems:
                problems.append(reason)
    elif pair.binding.required and pair.binding.required.shortfall:
        answer.refuse(gate.SHORT_SET)
    return int(bool(answer.problems or problems)), {
        "recommission": report, "problems": answer.problems + problems, "warnings": [FIXTURES, *answer.warnings, *observations],
        "section_15": section_15(), "promotion_authorized": False}


def _failure(text):
    return {"recommission": None, "problems": [text], "warnings": [], "section_15": section_15(),
            "promotion_authorized": False}


def main(argv=None):
    try:
        args = _arguments(sys.argv[1:] if argv is None else argv)
        code, value = _plan(args) if args.plan else _report(args, _now())
        line = json.dumps(value, allow_nan=False)
    except ladder._Usage as exc:
        code, line = 2, json.dumps(_failure(str(exc)))
    except Exception:
        code, line = 5, json.dumps(_failure("refused: input unreadable or oversized"))
    if sys.stdout is None:
        return 5
    try:
        print(line, flush=True)
    except (ValueError, OSError):
        if sys.stdout is sys.__stdout__:
            sys.stdout = None
        return 5
    return code


if __name__ == "__main__":
    raise SystemExit(main())
