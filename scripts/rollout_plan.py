"""Decide one stage from offline evidence on standard input. A printed plan grants no permission.

Exit 0 for promote, 1 for hold, 2 for wrong arguments, 3 for rollback with a safe plan or nothing to move,
4 for rollback without a safe target and 5 for unreadable or oversized input or closed output.
"""

import argparse
from datetime import UTC, datetime
from functools import cache
import json
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from phase12_harness_db import prepare_or_exit
    prepare_or_exit()

ROOT = Path(__file__).resolve().parents[1]
API_ROOT = ROOT / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from app.core.config_package import DEFAULT_PACKAGE_PATH, canonical_sha256, load_config_package
from app.services.rollout.decision import BAD_EVIDENCE, Scope, decide
from app.services.rollout import results
from app.services.rollout.stage_order import STAGES
from app.services.rollout.stages import SERVICES
from app.services.rollout.triggers import instant

if __package__:
    from . import rollback_by_digest, rollout_guard, slo_report
else:
    import rollback_by_digest
    import rollout_guard
    import slo_report


SMOKE_SET = ROOT / "docs/evaluation/phase12/smoke_set_v1.json"
SMOKE_SHA256 = "e6af31b03ca3c89374ac5ae28cb7b8d439eb903e368b7ff451a8a777699d995a"
INCIDENTS = ROOT / "docs/operations/incidents/INDEX.md"


class _Usage(ValueError):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's normal diagnostics echo arbitrary argument values.
        raise _Usage("refused: arguments: unknown, missing or invalid option")


def _now():
    return datetime.now(UTC)


def _arguments(argv, now):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--decide", required=True, choices=STAGES)
    parser.add_argument("--service", required=True, choices=SERVICES)
    for name in ("environment", "candidate-revision", "candidate-commit", "candidate-digest", "repository", "records-tree"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--incumbent-manifest", type=Path, help="governed API incumbent manifest for rollback")
    parser.add_argument("--cohort-setting", choices=("on", "off"), help="development fixture switch")
    parser.add_argument("--cohort-fixture", choices=("opted-in", "declined"), help="anonymous synthetic development case")
    parser.add_argument("--operator-rollback", action="store_true")
    if results.duplicate_option(argv):
        raise _Usage("refused: arguments: repeated option")
    args = parser.parse_args(argv)
    if args.incumbent_manifest is not None and args.service != "qcai-api":
        raise _Usage("refused: arguments: --incumbent-manifest applies only to API")
    if args.decide != "opt-in-cohort" and (args.cohort_setting is not None or args.cohort_fixture is not None):
        raise _Usage("refused: arguments: cohort options apply only to opt-in-cohort")
    if not re.fullmatch("[0-9a-f]{40}", args.records_tree):
        raise _Usage("refused: arguments: --records-tree")
    since = until = None
    if args.decide == "canary":
        if not all(t and results.SECOND.fullmatch(t) and len(t) == 20 for t in (args.since, args.until)):
            raise _Usage("refused: arguments: --since and --until require UTC seconds")
        since, until = instant(args.since), instant(args.until)
        if not since or not until or not since < until <= now:
            raise _Usage("refused: arguments: --since and --until out of order or future")
    elif args.since is not None or args.until is not None:
        raise _Usage("refused: arguments: --since and --until only apply to canary")
    identity = (args.candidate_revision, args.candidate_commit, args.candidate_digest)
    try:
        scope = Scope(args.service, args.environment, args.decide, identity, args.records_tree, args.repository,
                      now, since, until, args.operator_rollback, args.cohort_setting or "off", args.cohort_fixture)
    except ValueError:
        raise _Usage("refused: arguments: environment, candidate or repository") from None
    return scope, args.incumbent_manifest


def _regular(path):
    return not path.is_symlink() and not path.is_junction() and path.is_file()


def _package(major):
    if type(major) is not int or major <= 0:
        return None
    try:
        path = DEFAULT_PACKAGE_PATH.parent / f"v{major}.json"
        if _regular(path) and _regular(path.with_suffix(".json.sha256")):
            return load_config_package(path, governed=True)
    except BAD_EVIDENCE:
        pass
    return None


def _index():
    try:
        if _regular(INCIDENTS):
            return INCIDENTS.read_text(encoding="utf-8")
    except BAD_EVIDENCE:
        pass
    return None


def _question_set():
    try:
        if _regular(SMOKE_SET):
            questions = results.decode_packet(SMOKE_SET.read_bytes())
            if canonical_sha256(questions) == SMOKE_SHA256:
                return questions
    except BAD_EVIDENCE:
        pass
    return None


def _manifest(path):
    """The path comes only from the operator. The shared planner reads one governed snapshot."""
    try:
        withdrawals = rollback_by_digest.DEFAULT_WITHDRAWALS
        if _regular(path) and _regular(withdrawals):
            manifest = rollback_by_digest.read_target_manifest(path)
            retired = rollback_by_digest.load_withdrawals(withdrawals)
            return manifest["corpus_version"], bool(rollback_by_digest.withdrawn_approvals(manifest, retired))
    except (rollback_by_digest.RollbackRefused, *BAD_EVIDENCE):
        pass
    return None


def _assess(scope, manifest, packet):
    by_major = cache(_package)
    default = by_major(int(DEFAULT_PACKAGE_PATH.stem[1:])) if scope.service == "qcai-frontend" else None
    answer = decide(packet, scope, reports=rollout_guard, package_for_major=by_major, default_package=default,
                    question_set=_question_set(), index=_index(),
                    manifest=_manifest(manifest) if manifest is not None else None)
    plan = []
    warnings = list(answer.warnings)
    code = 0 if answer.decision == "promote" else 1
    if answer.decision == "rollback":
        target = answer.target
        code = target.code
        if code == 3 and target.revision:
            plan.append(f"gcloud run services update-traffic {scope.service} --to-revisions '{target.revision}=100' "
                        f"--project {rollback_by_digest.DEFAULT_PROJECT} --region {rollback_by_digest.DEFAULT_REGION} "
                        f"--quiet  {rollback_by_digest.WRITE_MARK}")
            if scope.service == "qcai-api":
                warnings.append("warning: containment set only on the candidate does not hold on the incumbent")
    return code, {"decision": answer.decision, "cause": answer.causes[0], "causes": answer.causes,
                  "breached": answer.breached, "problems": answer.problems, "record": answer.record,
                  "plan": plan, "warnings": warnings, "promotion_authorized": False}


def _refusal(problem):
    return {"decision": None, "cause": None, "causes": [], "breached": {}, "problems": [problem],
            "record": None, "plan": [], "warnings": [], "promotion_authorized": False}


def main(argv=None):
    try:
        scope, manifest = _arguments(sys.argv[1:] if argv is None else argv, _now())
        packet = results.decode_packet(getattr(sys.stdin, "buffer", sys.stdin).read(results.PACKET_LIMIT + 1))
        if not isinstance(packet, dict):
            raise ValueError("packet must be an object")
        code, result = _assess(scope, manifest, packet)
        line = json.dumps(result, allow_nan=False, sort_keys=True)
    except _Usage as exc:
        code, line = 2, json.dumps(_refusal(str(exc)))
    except Exception:
        code, line = 5, json.dumps(_refusal("refused: input unreadable or oversized; for size retry with export as a gap"))
    try:
        print(line, flush=True)
    except (OSError, ValueError):
        # Do not retry the failed buffered write during interpreter shutdown.
        if sys.stdout is sys.__stdout__:
            sys.stdout = None
        return 5
    return code


if __name__ == "__main__":
    raise SystemExit(main())
