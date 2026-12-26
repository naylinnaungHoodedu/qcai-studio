"""Decide or admit one stage from offline evidence. A printed plan grants no permission.

This help lists the options of one mode. For the other run --decide canary --help or --admit canary --help.

--admit checks entry to a requested stage. Exit 0 for admitted, 1 for refused.
Shadow takes only the service, environment, candidate commit and digest, with no standard input.
--decide checks the current stage. Argument and stream errors are the same for both modes.

Exit 0 for promote, 1 for hold, 2 for wrong arguments, 3 for rollback with a safe plan or nothing to move,
4 for rollback without a safe target and 5 for unreadable or oversized input or closed output.
"""

import argparse
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import cache
from hashlib import sha256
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
from app.core.data_planes import is_licensed_volume_path, is_private_plane_path, is_secret_like_name
from app.services.rollout import admission, recommission_gate, results
from app.services.rollout.records import STAGE_PERCENT
from app.services.rollout.schema_window import REVISION_ID, WindowRefused, read_migrations
from app.services.rollout.stage_order import STAGES
from app.services.rollout.stages import SERVICES
from app.services.rollout.triggers import instant

if __package__:
    from . import rollback_by_digest, rollout_guard, slo_report
else:
    import rollback_by_digest
    import rollout_guard
    import slo_report


CANDIDATE_MANIFEST = ROOT / "corpus/public/manifest.json"
GOLDEN = ROOT / "docs/evaluation/phase7/golden_run_v1.json"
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
                    question_set=_question_set(), question_set_sha256=SMOKE_SHA256, index=_index(),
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


# There is no accepted real image scanner while OD-3 is open. Do not populate this from the
# packet, an argument or settings. Tests supply their fake only to the in-process reader.
ACCEPTED_SCANNERS = frozenset()


def _admission_arguments(argv, now):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--admit", choices=STAGES, required=True)
    parser.add_argument("--service", choices=SERVICES, required=True)
    parser.add_argument("--environment", choices=("development", "preview", "staging", "production"), required=True)
    parser.add_argument("--candidate-commit", required=True)
    parser.add_argument("--candidate-digest", required=True)
    for name in ("candidate-revision", "repository", "records-tree", "utc-day", "since", "until",
                 "candidate-head", "candidate-fingerprint", "incumbent-head", "incumbent-fingerprint"):
        parser.add_argument("--" + name)
    parser.add_argument("--incumbent-manifest", type=Path)
    parser.add_argument("--cohort-setting", choices=("on", "off"))
    parser.add_argument("--cohort-fixture", choices=("opted-in", "declined"))
    if results.duplicate_option(argv):
        raise _Usage("refused: arguments: repeated option")
    args = parser.parse_args(argv)
    if not results.COMMIT.fullmatch(args.candidate_commit) or not results.DIGEST.fullmatch(args.candidate_digest):
        raise _Usage("refused: arguments: invalid commit or digest")
    if args.admit == "shadow":
        allowed = {"admit", "environment", "service", "candidate_commit", "candidate_digest"}
        if any(value is not None for key, value in vars(args).items() if key not in allowed):
            raise _Usage("refused: arguments: shadow takes only service, environment, candidate commit and digest")
        return args, None
    if not re.fullmatch("[0-9a-f]{40}", args.records_tree or ""):
        raise _Usage("refused: arguments: --records-tree")
    if args.admit != "opt-in-cohort" and (args.cohort_setting is not None or args.cohort_fixture is not None):
        raise _Usage("refused: arguments: cohort options apply only to opt-in-cohort")
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", args.utc_day or ""):
        raise _Usage("refused: arguments: --utc-day requires a UTC date")
    try:
        args.utc_day = date.fromisoformat(args.utc_day)
    except ValueError:
        raise _Usage("refused: arguments: --utc-day requires a UTC date") from None
    api_options = (args.candidate_head, args.candidate_fingerprint, args.incumbent_head,
                   args.incumbent_fingerprint, args.incumbent_manifest)
    if args.service == "qcai-api":
        if (not all(api_options) or not all(REVISION_ID.fullmatch(head) for head in api_options[:4:2])
                or not all(results.SHA256.fullmatch(pin) for pin in api_options[1:4:2])):
            raise _Usage("refused: arguments: API admission needs heads, fingerprints and the incumbent manifest")
    elif any(value is not None for value in api_options):
        raise _Usage("refused: arguments: schema and manifest options apply only to API")
    since = until = None
    if args.admit == "production":
        if not all(v and results.SECOND.fullmatch(v) and len(v) == 20 for v in (args.since, args.until)):
            raise _Usage("refused: arguments: --since and --until require UTC seconds")
        since, until = instant(args.since), instant(args.until)
        if not since or not until or not since < until <= now:
            raise _Usage("refused: arguments: --since and --until out of order or future")
    elif args.since is not None or args.until is not None:
        raise _Usage("refused: arguments: an admission window belongs only to production")
    try:
        scope = Scope(args.service, args.environment, args.admit,
                      (args.candidate_revision, args.candidate_commit, args.candidate_digest),
                      args.records_tree, args.repository, now, since, until, False,
                      args.cohort_setting or "off", args.cohort_fixture)
    except ValueError:
        raise _Usage("refused: arguments: environment, candidate or repository") from None
    return args, scope


def research_path(path: Path) -> bool:
    """Recommission evidence may be private outside this checkout. Check both names of a link."""
    for name in (path.absolute(), path.resolve()):
        # Compare Win32 extended-length local and UNC paths in the same namespace as the root.
        spelling = name.as_posix()
        if spelling.lower().startswith("//?/unc/"):
            name = Path("//" + spelling[8:])
        elif spelling.startswith("//?/"):
            name = Path(spelling[4:])
        if name.is_relative_to(ROOT):
            relative = name.relative_to(ROOT).as_posix().replace("\\", "/").lower()
            if (relative + "/").startswith(("evaluation/", "lqs/", "docs/evaluation/phase10/", "corpus/private/")):
                return True
    return False


def _public_path(path, package):
    """A path supplied to an admission plan must stay on the public plane, including after resolution."""
    if package is None:
        raise _Usage("refused: public manifest policy missing")
    policy = package.boundary
    try:
        for value in (str(path), str(path.resolve())):
            rendered = value.replace("\\", "/").lower()
            if (set(rendered.split("/")) & {"lqs", "evaluation", "private", ".."}
                    or is_private_plane_path(rendered, ROOT, policy)
                    or is_licensed_volume_path(rendered, ROOT, policy)
                    or is_secret_like_name(rendered, policy)):
                raise _Usage("refused: arguments: public manifest required")
    except (OSError, RuntimeError):
        raise _Usage("refused: arguments: public manifest required") from None


@dataclass(frozen=True)
class _Capture:
    """The planner asks its input for read_bytes and a diagnostic name. Never reopen the original."""
    raw: bytes
    name: str = "manifest.json"

    def read_bytes(self):
        return self.raw


def _public_manifest(path, package):
    _public_path(path, package)
    return _capture_manifest(path)


def _capture_manifest(path, *, checkout=False):
    try:
        if not _regular(path) or (checkout and not path.resolve().is_relative_to(ROOT)):
            return None, None
        capture = _Capture(path.read_bytes())
        digest = canonical_sha256(results.decode_packet(capture.raw))
        manifest = rollback_by_digest.read_target_manifest(capture)
        return (manifest["corpus_version"], digest), manifest
    except (rollback_by_digest.RollbackRefused, *BAD_EVIDENCE):
        return None, None


def _row_hashes():
    rows = {}
    for row, paths in recommission_gate.ROW_FILES.items():
        try:
            if all(_regular(ROOT / path) and (ROOT / path).resolve().is_relative_to(ROOT) for path in paths):
                rows[row] = {path: sha256((ROOT / path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
                             for path in paths}
        except BAD_EVIDENCE:
            continue
    return rows


def _committed_golden():
    try:
        if _regular(GOLDEN) and GOLDEN.resolve().is_relative_to(ROOT):
            report = results.decode_packet(GOLDEN.read_bytes())
            if (report["report"] == "qcai-ehmf-golden-run" and report["format_version"] == 1
                    and report["configuration"]["gate"] in ("bm25f-v1", "p1-floor")):
                return report
    except BAD_EVIDENCE:
        pass
    return None


def recommission_files(path, package, golden):
    old, manifest = _public_manifest(path, package)
    new, _ = _capture_manifest(CANDIDATE_MANIFEST, checkout=True)
    files = recommission_gate.Files(old, new, _row_hashes(), golden["configuration"]["gate"] if golden else None)
    return files, manifest


def _rollback_observation(manifest):
    try:
        withdrawals = rollback_by_digest.DEFAULT_WITHDRAWALS
        if manifest and _regular(withdrawals):
            retired = rollback_by_digest.load_withdrawals(withdrawals)
            return manifest["corpus_version"], bool(rollback_by_digest.withdrawn_approvals(manifest, retired))
    except (rollback_by_digest.RollbackRefused, *BAD_EVIDENCE):
        pass
    return None


def _schema_evidence(args):
    try:
        sources = read_migrations(API_ROOT / "alembic" / "versions")
    except (WindowRefused, OSError, UnicodeError):
        return None
    return sources, dict(incumbent=args.incumbent_head, incumbent_fingerprint=args.incumbent_fingerprint,
                         candidate=args.candidate_head, candidate_fingerprint=args.candidate_fingerprint)


def _admission_plan(args, answer):
    plans, warnings = [], list(answer.warnings)
    where = f"--project {rollback_by_digest.DEFAULT_PROJECT} --region {rollback_by_digest.DEFAULT_REGION}"
    if answer.decision == "admitted":
        if args.admit == "shadow":
            plans.append(f"python scripts/deploy_by_digest.py --service {args.service} --commit {args.candidate_commit} "
                         f"--digest {args.candidate_digest} --no-pin {where}")
            warnings.extend(("warning: never run the deployment tool's 100% traffic line",
                             "warning: for a settings-only revision follow the deployment runbook"))
        elif args.admit in ("canary", "production"):
            percent = STAGE_PERCENT[args.admit]
            shares = f"{args.candidate_revision}={percent}"
            if args.admit == "canary":
                shares += f",{answer.incumbent}={100-percent}"
            plans.append(f"gcloud run services update-traffic {args.service} --to-revisions '{shares}' "
                         f"{where} --quiet  {rollback_by_digest.WRITE_MARK}")
            if args.admit == "canary":
                warnings.append("ASSUMPTION A-21: confirm the observed split before recording the opening")
                plans.append(f"gcloud run services describe {args.service} {where} --format='json(metadata.name,status.traffic)'")
    return int(answer.decision != "admitted"), {
        "decision": answer.decision, "cause": answer.causes[0], "causes": answer.causes,
        "breached": answer.breached, "problems": answer.problems, "record": answer.record,
        "plan": plans, "warnings": warnings, "promotion_authorized": False}


def _read_packet():
    packet = results.decode_packet(getattr(sys.stdin, "buffer", sys.stdin).read(results.PACKET_LIMIT + 1))
    if not isinstance(packet, dict):
        raise ValueError("packet must be an object")
    return packet


def _admit(argv, now):
    args, scope = _admission_arguments(argv, now)
    by_major = cache(_package)
    default = by_major(int(DEFAULT_PACKAGE_PATH.stem[1:]))
    if args.admit == "shadow":
        return _admission_plan(args, admission.shadow(args.environment, default))
    packet = _read_packet()
    api = args.service == "qcai-api"
    files, manifest = (recommission_files(args.incumbent_manifest, default, _committed_golden())
                       if api else (None, None))
    answer = admission.admit(packet, scope, reports=rollout_guard, package_for_major=by_major,
                             default_package=default, question_set=_question_set(),
                             question_set_sha256=SMOKE_SHA256, index=_index(),
                             manifest=_rollback_observation(manifest) if api else None, files=files,
                             schema=_schema_evidence(args) if api else None, utc_day=args.utc_day,
                             scanners=ACCEPTED_SCANNERS)
    return _admission_plan(args, answer)


def _refusal(problem):
    return {"decision": None, "cause": None, "causes": [], "breached": {}, "problems": [problem],
            "record": None, "plan": [], "warnings": [], "promotion_authorized": False}


def main(argv=None):
    try:
        argv = sys.argv[1:] if argv is None else argv
        if any(part.partition("=")[0] == "--admit" for part in argv):
            code, result = _admit(argv, _now())
        else:
            scope, manifest = _arguments(argv, _now())
            code, result = _assess(scope, manifest, _read_packet())
        line = json.dumps(result, allow_nan=False, sort_keys=True)
    except _Usage as exc:
        code, line = 2, json.dumps(_refusal(str(exc)))
    except Exception:
        code, line = 5, json.dumps(_refusal("refused: input unreadable or oversized; for size retry with export as a gap"))
    # With descriptor 1 closed at interpreter startup, print silently does nothing.
    if sys.stdout is None:
        return 5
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
