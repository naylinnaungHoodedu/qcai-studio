"""Operator-only import of provider billing evidence. Reads local exports and makes no provider network request."""

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import sys

from app.core.claude_tutor_settings import get_claude_tutor_settings
from app.core.db import SessionLocal
from app.gateway.claude_tutor import default_budget
from app.services import provider_billing as billing
from app.services.provider_attempts import retire_expired_attempts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("estimate-due")
    close = commands.add_parser("close-invoice")
    close.add_argument("--month", required=True)
    close.add_argument("--invoice-issued", action="store_true", required=True)
    adjust = commands.add_parser("adjust")
    adjust.add_argument("--attempt", required=True)
    adjust.add_argument("--evidence", required=True, type=Path)
    adjust.add_argument(
        "--owner-verified-export-and-open-invoice",
        metavar="YYYY-MM",
        nargs="?",
        help="the original UTC month whose provider invoice the owner verified is still open",
    )
    args = parser.parse_args(argv)
    now = datetime.now(UTC)
    try:
        with SessionLocal.begin() as db:
            if args.command == "estimate-due":
                retire_expired_attempts(db, now)
                result = {"estimated": billing.estimate_due(db, now)}
            elif args.command == "close-invoice":
                billing.close_invoice(db, args.month, now)
                result = {"invoice_closed": args.month}
            else:
                month = billing.original_month(db, args.attempt)
                print(f"Original UTC billing month: {month}", file=sys.stderr)
                if args.owner_verified_export_and_open_invoice != month:
                    raise billing.EvidenceError("The owner must attest the attempt's original invoice month.")
                evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
                amount = billing.adjust_from_analytics(
                    db, args.attempt, evidence, now, default_budget(get_claude_tutor_settings())
                )
                result = {"original_month": month, "posted_micro_usd": amount}
    except (OSError, ValueError, TypeError, KeyError):
        parser.exit(2, "No posting committed. Check the invoice status, attempt and provider evidence.\n")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
