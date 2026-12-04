"""Check supplied release evidence offline. Read the JSON evidence packet on standard input."""

import argparse
import json
from pathlib import Path
import sys

API_ROOT = Path(__file__).resolve().parents[1] / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from app.services.rollout.stages import BUILD_CONDITIONS, SERVICES, candidate_build_problems


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate evidence field")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-build", action="store_true", required=True, help="check CI, tagged endpoints and build provenance")
    parser.add_argument("--service", choices=SERVICES, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--repository", required=True, help="trusted GitHub repository URL from the release runbook")
    args = parser.parse_args(argv)
    try:
        evidence = json.load(sys.stdin, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        problems = ["refused: malformed candidate evidence"]
    else:
        problems = candidate_build_problems(evidence, service=args.service, revision=args.revision, commit=args.commit,
                                            digest=args.digest, repository=args.repository)
    print(json.dumps({"conditions": BUILD_CONDITIONS, "problems": problems, "promotion_authorized": False}, sort_keys=True))
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
