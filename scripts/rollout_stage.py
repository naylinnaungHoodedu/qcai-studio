"""Check supplied release evidence offline. Read the JSON evidence packet on standard input."""

import argparse
from datetime import date
import json
from pathlib import Path
import sys

API_ROOT = Path(__file__).resolve().parents[1] / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from app.services.rollout.stages import BUILD_CONDITIONS, SERVICES, candidate_build_problems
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
    parser.add_argument("--utc-day", type=date.fromisoformat, help="UTC accounting day of the stage or smoke being assessed")
    parser.add_argument("--service", choices=SERVICES, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--repository", required=True, help="trusted GitHub repository URL from the release runbook")
    args = parser.parse_args(argv)
    if args.check_tutor_policy and (args.service != "qcai-api" or args.utc_day is None):
        parser.error("--check-tutor-policy requires the API candidate and its --utc-day")
    conditions = list(BUILD_CONDITIONS)
    if args.check_tutor_policy:
        conditions.append("grounded_tutor_policy")
    result = {"conditions": conditions, "promotion_authorized": False}
    try:
        evidence = json.load(sys.stdin, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        problems = ["refused: malformed candidate evidence"]
    else:
        problems = candidate_build_problems(evidence, service=args.service, revision=args.revision, commit=args.commit,
                                            digest=args.digest, repository=args.repository)
        if args.check_tutor_policy and not problems:
            assessment = assess_tutor_policy(evidence, revision=args.revision, utc_day=args.utc_day)
            result["tutor"] = {key: value for key, value in assessment.items() if key != "problems"}
            problems.extend(assessment["problems"])
    result["problems"] = problems
    print(json.dumps(result, sort_keys=True))
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
