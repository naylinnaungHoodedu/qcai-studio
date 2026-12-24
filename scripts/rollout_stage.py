"""Check supplied release evidence offline. Read the JSON evidence packet on standard input.

For --check, supply the trusted repository and records tree independently.
Exit 0 for valid evidence, 1 for a failed check and 2 for invalid arguments.
"""

import argparse
from datetime import date, datetime, timezone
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

from app.services.rollout.results import PACKET_LIMIT, decode_packet, duplicate_option
from app.services.rollout.stages import BUILD_CONDITIONS, SERVICES, candidate_build_problems
from app.services.rollout.stage_order import STAGES, OrderRefused, assess_stage_order
from app.services.rollout.rollback_freeze import ACTIONS, PROTECTED_STAGES, assess_freeze, committed_history
from app.services.rollout.cohort import cohort_observation
from app.services.rollout.schema_window import WindowRefused, check_schema_window, read_migrations
from app.services.rollout.tutor_policy import assess_tutor_policy


def _history_check(evidence, args):
    empty = {"frozen": None, "consecutive_rollbacks": None, "trigger_record": None, "problems": []}
    if args.check_freeze and args.action not in PROTECTED_STAGES:
        return [], empty
    try:
        files = evidence.get("record_files") if isinstance(evidence, dict) else None
        history = committed_history(files, args.records_tree, datetime.now(timezone.utc))
        freeze = assess_freeze(history, args.service)
    except OrderRefused as error:
        return [], {**empty, "problems": [str(error)]}
    except Exception:
        return [], {**empty, "problems": ["missing, mismatched or invalid committed deployment history"]}
    return [record for _, record in history if record.get("kind", "deployment") == "deployment"], freeze


def _check_records(args, parser):
    """PD-265: the independently supplied tree covers even non-redundant fields such as backup_id."""
    from functools import cache

    from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package
    from app.services.rollout.records import check_history

    if not args.records_tree or not args.repository:
        parser.error("--check needs --records-tree and --repository")
    result = {"conditions": ["records"], "promotion_authorized": False, "checked_stages": 0, "problems": []}
    try:
        packet = decode_packet(getattr(sys.stdin, "buffer", sys.stdin).read(PACKET_LIMIT + 1))
        if not isinstance(packet, dict) or set(packet) != {"record_files"}:
            raise OrderRefused("invalid record packet")
        history = committed_history(packet["record_files"], args.records_tree, datetime.now(timezone.utc))

        @cache
        def package_for_major(major):
            # Only the validated integer major can select a file. A new invocation rechecks the checkout.
            path = DEFAULT_PACKAGE_PATH.parent / f"v{major}.json"
            for file in (path, path.with_suffix(".json.sha256")):
                if file.is_symlink() or file.is_junction() or not file.is_file():
                    raise OrderRefused("comparison package unavailable")
            return load_config_package(path, governed=True).raw

        count = check_history(history, package_for_major=package_for_major, repository=args.repository)
        # A real freeze is a valid observation. Invalid clearance data, unlike a freeze, raises.
        for service in SERVICES:
            assess_freeze(history, service)
        result["checked_stages"] = count
    except Exception:  # no input, exception text or partially checked result reaches the report
        result["problems"] = ["refused: invalid or inconsistent committed stage history"]
    print(json.dumps(result, sort_keys=True))
    return int(bool(result["problems"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    if duplicate_option(sys.argv[1:] if argv is None else argv):
        parser.error("a rollout option was supplied more than once")
    checks = parser.add_mutually_exclusive_group(required=True)
    checks.add_argument("--check", action="store_true", help="recompute stage evidence in the trusted record tree")
    checks.add_argument("--check-build", action="store_true", help="check CI, tagged endpoints and build provenance")
    checks.add_argument("--check-tutor-policy", action="store_true", help="also check D-29 against the tagged API and UTC-day spend")
    checks.add_argument("--check-canary-schema", action="store_true", help="also check the migration window for the tagged API")
    checks.add_argument("--check-stage-order", action="store_true", help="replay stage history for one environment, service and candidate")
    checks.add_argument("--check-freeze", action="store_true", help="evaluate the service's committed rollback history")
    parser.add_argument("--action", choices=ACTIONS, help="action to assess against the two-rollback freeze")
    parser.add_argument("--records-tree", help="trusted Git tree ID of deploy/records at the operator's release reference")
    parser.add_argument("--environment", help="environment of the supplied stage records")
    parser.add_argument("--stage", choices=STAGES, help="stage requested after the supplied history")
    parser.add_argument("--cohort-setting", choices=("on", "off"), default="off", help="development fixture switch")
    parser.add_argument("--cohort-fixture", choices=("opted-in", "declined"), help="anonymous synthetic development case")
    for side in ("incumbent", "candidate"):
        parser.add_argument(f"--{side}-head", help=f"Alembic head of the trusted {side} release")
        parser.add_argument(f"--{side}-fingerprint", help=f"migration fingerprint from the trusted {side} release")
    parser.add_argument("--utc-day", type=date.fromisoformat, help="UTC accounting day of the stage or smoke being assessed")
    parser.add_argument("--service", choices=SERVICES)
    parser.add_argument("--revision")
    parser.add_argument("--commit")
    parser.add_argument("--digest")
    parser.add_argument("--repository", help="trusted GitHub repository URL required by the build checks")
    args = parser.parse_args(argv)
    if args.check:
        return _check_records(args, parser)
    if not args.service:
        parser.error("--service is required")
    if args.check_freeze and not args.action:
        parser.error("--check-freeze requires --action")
    if not args.check_freeze and not all((args.revision, args.commit, args.digest)):
        parser.error("candidate revision, commit and digest are required")
    if args.check_stage_order and not args.environment:
        parser.error("--check-stage-order requires --environment")
    if not (args.check_stage_order or args.check_freeze) and not args.repository:
        parser.error("the build checks require --repository")
    if args.check_tutor_policy and (args.service != "qcai-api" or args.utc_day is None):
        parser.error("--check-tutor-policy requires the API candidate and its --utc-day")
    conditions = list(BUILD_CONDITIONS)
    if args.check_stage_order:
        conditions = ["stage_order"]
    elif args.check_freeze:
        conditions = ["rollback_freeze"]
    if args.check_tutor_policy:
        conditions.append("grounded_tutor_policy")
    if args.check_canary_schema:
        if args.service != "qcai-api" or not all((args.incumbent_head, args.incumbent_fingerprint,
                                                  args.candidate_head, args.candidate_fingerprint)):
            parser.error("--check-canary-schema requires the API candidate and the heads and fingerprints of both releases")
        conditions.append("schema_window")
    result = {"conditions": conditions, "promotion_authorized": False}
    try:
        exempt = args.check_freeze and args.action not in PROTECTED_STAGES
        evidence = {} if exempt else decode_packet(getattr(sys.stdin, "buffer", sys.stdin).read(PACKET_LIMIT + 1))
    except (OSError, ValueError, RecursionError):
        problems = ["refused: malformed candidate evidence"]
    else:
        if args.check_freeze:
            _, freeze = _history_check(evidence, args)
            print(json.dumps({**result, **freeze}, sort_keys=True))
            return int(bool(freeze["problems"]))
        if args.check_stage_order:
            records = evidence.get("stage_records") if isinstance(evidence, dict) else None
            freeze = None
            if args.records_tree:
                records, freeze = _history_check(evidence, args)
            result = assess_stage_order(records,
                                        service=args.service, revision=args.revision, commit=args.commit, digest=args.digest,
                                        environment=args.environment, requested=args.stage)
            if not result["problems"] and result["next_stage"] == "opt-in-cohort":
                result["cohort"] = cohort_observation(args.environment, args.cohort_setting, args.cohort_fixture)
            result["conditions"] = ["stage_order"]
            if args.stage in PROTECTED_STAGES or result["next_stage"] in PROTECTED_STAGES or (freeze and freeze["frozen"] is None):
                if freeze is None:
                    _, freeze = _history_check(evidence, args)
                result["conditions"].append("rollback_freeze")
                result["freeze"] = freeze
                result["problems"].extend(freeze["problems"])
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
