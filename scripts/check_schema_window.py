"""Fingerprint the checkout's migration history or check a proposed N-1 compatibility window."""

import argparse
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from phase12_harness_db import prepare_or_exit
    prepare_or_exit()

ROOT = Path(__file__).resolve().parents[1]
API_ROOT = ROOT / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from app.services.rollout.schema_window import WindowRefused, check_schema_window, history_fingerprint, read_migrations


def migration_sources():
    return read_migrations(API_ROOT / "alembic" / "versions")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fingerprint", help="run on the independently trusted release checkout")
    check = commands.add_parser("check", help="check the named heads against this checkout")
    check.add_argument("--incumbent-head", required=True)
    check.add_argument("--incumbent-fingerprint", required=True)
    check.add_argument("--candidate-head", required=True)
    args = parser.parse_args(argv)
    try:
        sources = migration_sources()
        if args.command == "fingerprint":
            result = history_fingerprint(sources)
        else:
            result = check_schema_window(sources, incumbent=args.incumbent_head,
                                         incumbent_fingerprint=args.incumbent_fingerprint, candidate=args.candidate_head)
    except (OSError, UnicodeError, WindowRefused):
        result = {"problems": ["migration history could not be established"], "promotion_authorized": False}
    print(json.dumps(result, sort_keys=True))
    return int(bool(result.get("problems")))


if __name__ == "__main__":
    raise SystemExit(main())
