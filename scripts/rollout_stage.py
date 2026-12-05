"""Check supplied release evidence offline. Read the JSON evidence packet on standard input."""

import argparse
from datetime import date
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from phase12_harness_db import prepare_or_exit
    prepare_or_exit()

API_ROOT = Path(__file__).resolve().parents[1] / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from app.services.rollout.stages import BUILD_CONDITIONS, SERVICES, candidate_build_problems
from app.services.rollout.stage_order import STAGES, assess_stage_order
from app.services.rollout.cohort import cohort_observation
from app.services.rollout.schema_window import WindowRefused, check_schema_window, read_migrations
from app.services.rollout.tutor_policy import assess_tutor_policy


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate evidence field")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    checks = parser.add_mutually_exclusive_group(required=True)
    checks.add_argument("--check-build", action="store_true", help="check CI, tagged endpoints and build provenance")
    checks.add_argument("--check-tutor-policy", action="store_true", help="also check D-29 against the tagged API and UTC-day spend")
    checks.add_argument("--check-canary-schema", action="store_true", help="also check the migration window for the tagged API")
    checks.add_argument("--check-stage-order", action="store_true", help="replay stage history for one environment, service and candidate")
    parser.add_argument("--environment", help="environment of the supplied stage records")
    parser.add_argument("--stage", choices=STAGES, help="stage requested after the supplied history")
    parser.add_argument("--cohort-setting", choices=("on", "off"), default="off", help="development fixture switch")
    parser.add_argument("--cohort-fixture", choices=("opted-in", "declined"), help="anonymous synthetic development case")
    for side in ("incumbent", "candidate"):
        parser.add_argument(f"--{side}-head", help=f"Alembic head of the trusted {side} release")
        parser.add_argument(f"--{side}-fingerprint", help=f"migration fingerprint from the trusted {side} release")
    parser.add_argument("--utc-day", type=date.fromisoformat, help="UTC accounting day of the stage or smoke being assessed")
    parser.add_argument("--service", choices=SERVICES, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--repository", help="trusted GitHub repository URL required by the build checks")
    args = parser.parse_args(argv)
    if args.check_stage_order and not args.environment:
        parser.error("--check-stage-order requires --environment")
    if not args.check_stage_order and not args.repository:
        parser.error("the build checks require --repository")
    if args.check_tutor_policy and (args.service != "qcai-api" or args.utc_day is None):
        parser.error("--check-tutor-policy requires the API candidate and its --utc-day")
    conditions = ["stage_order"] if args.check_stage_order else list(BUILD_CONDITIONS)
    if args.check_tutor_policy:
        conditions.append("grounded_tutor_policy")
    if args.check_canary_schema:
        if args.service != "qcai-api" or not all((args.incumbent_head, args.incumbent_fingerprint,
                                                  args.candidate_head, args.candidate_fingerprint)):
            parser.error("--check-canary-schema requires the API candidate and the heads and fingerprints of both releases")
        conditions.append("schema_window")
    result = {"conditions": conditions, "promotion_authorized": False}
    try:
        evidence = json.load(sys.stdin, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        problems = ["refused: malformed candidate evidence"]
    else:
        if args.check_stage_order:
            result = assess_stage_order(evidence.get("stage_records") if isinstance(evidence, dict) else None,
                                        service=args.service, revision=args.revision, commit=args.commit, digest=args.digest,
                                        environment=args.environment, requested=args.stage)
            if not result["problems"] and result["next_stage"] == "opt-in-cohort":
                result["cohort"] = cohort_observation(args.environment, args.cohort_setting, args.cohort_fixture)
            result["conditions"] = ["stage_order"]
            print(json.dumps(result, sort_keys=True))
            return int(bool(result["problems"]))
        problems = candidate_build_problems(evidence, service=args.service, revision=args.revision, commit=args.commit,
                                            digest=args.digest, repository=args.repository)
        if args.check_tutor_policy and not problems:
            assessment = assess_tutor_policy(evidence, revision=args.revision, utc_day=args.utc_day)
            result["tutor"] = {key: value for key, value in assessment.items() if key != "problems"}
            problems.extend(assessment["problems"])
        if args.check_canary_schema and not problems:
            try:
                schema = check_schema_window(read_migrations(API_ROOT / "alembic" / "versions"),
                                             incumbent=args.incumbent_head, incumbent_fingerprint=args.incumbent_fingerprint,
                                             candidate=args.candidate_head, candidate_fingerprint=args.candidate_fingerprint)
                result["checked_revisions"] = schema["checked_revisions"]
                problems.extend(schema["problems"])
            except (OSError, UnicodeError, WindowRefused):
                problems.append("refused: migration history could not be read")
    result["problems"] = problems
    print(json.dumps(result, sort_keys=True))
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
