"""Count the website's requests per revision from one read of the platform's request log. Offline.

The input is the JSON array that the runbook's read-only query prints. It holds times, revision names and status codes.
Any other field is refused, so an address, a path, an agent or a query never enters a report.
"""

import argparse
from datetime import UTC, datetime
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

from app.core.config_package import canonical_sha256  # noqa: E402
from app.services.rollout.results import (  # noqa: E402
    REQUEST_CLASSES, REQUEST_READ_LIMIT, REVISION, SECOND, decode_packet, duplicate_option, request_borders)
from app.services.rollout.triggers import instant  # noqa: E402


SERVICE = "qcai-frontend"
LOG = "/logs/run.googleapis.com%2Frequests"
SECOND_NS = 10**9


class Refused(ValueError):
    """The message is one fixed code, never a value of the input."""


def _ns(value):
    """Nanoseconds since 1970. The log gives nine digits, and a datetime would cut them to six."""
    match = SECOND.fullmatch(value) if isinstance(value, str) else None
    when = instant(match[1] + "Z") if match else None
    return None if when is None else int(when.timestamp()) * SECOND_NS + int((match[2] or ".")[1:].ljust(9, "0"))


def _object(value, allowed, *, optional=False):
    if value is None and optional:
        return {}
    if not isinstance(value, dict) or set(value) - set(allowed):
        raise Refused("unexpected_field")
    return value


def _line(line, begin, end):
    """One projected line as (delivery, time, revision or None, class). A gap is counted, never guessed."""
    line = _object(line, ("logName", "insertId", "timestamp", "resource", "httpRequest"))
    labels = _object(_object(line.get("resource"), ("labels",), optional=True).get("labels"),
                     ("service_name", "revision_name"), optional=True)
    status = _object(line.get("httpRequest"), ("status",), optional=True).get("status")
    log, delivery, stamp = line.get("logName"), line.get("insertId"), line.get("timestamp")
    if not isinstance(log, str) or not log.startswith("projects/") or not log.endswith(LOG):
        raise Refused("other_log")
    if labels.get("service_name") != SERVICE:
        raise Refused("other_service")
    when = _ns(stamp)
    if when is None or not isinstance(delivery, str) or not delivery:
        raise Refused("line_without_time")
    if not begin <= when < end:
        raise Refused("line_outside_the_read")
    revision = labels.get("revision_name")
    if revision is not None and not isinstance(revision, str):
        raise Refused("unexpected_field")
    kind = f"{status // 100}xx" if type(status) is int and 100 <= status <= 599 else "unreadable"
    return (log, when, delivery), when, revision or None, kind


def read_lines(rows, begin, end):
    """Each delivery once. Two copies with different content prove nothing."""
    if not isinstance(rows, list):
        raise Refused("unexpected_field")
    seen, lines = {}, []
    for row in rows:
        identity, when, revision, kind = _line(row, begin, end)
        content = json.dumps(row, sort_keys=True)
        if identity in seen:
            if seen[identity] != content:
                raise Refused("conflicting_copies")
            continue
        seen[identity] = content
        lines.append((when, revision, kind))
    return sorted(lines, key=lambda line: line[0])


def _utc(when):
    return datetime.fromtimestamp(when // SECOND_NS, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _side(rows):
    counts = dict.fromkeys(REQUEST_CLASSES, 0)
    for _, _, kind in rows:
        counts[kind] += 1
    return {"lines": len(rows), **counts, "first": _utc(rows[0][0]) if rows else None,
            "last": _utc(rows[-1][0]) if rows else None}


def count_part(lines, begin, end, candidate, incumbent):
    """One half-open part. The silence is the longest time without any line, its two ends included, rounded up."""
    rows = [line for line in lines if begin <= line[0] < end]
    times = [begin, *(line[0] for line in rows), end]
    return {"since": _utc(begin), "until": _utc(end),
            "candidate": _side([line for line in rows if line[1] == candidate]),
            "incumbent": _side([line for line in rows if line[1] == incumbent]),
            "other_revisions": sum(line[1] not in (candidate, incumbent, None) for line in rows),
            "unattributed": sum(line[1] is None for line in rows),
            "longest_silence_s": -(-max(b - a for a, b in zip(times, times[1:])) // SECOND_NS)}


def build_report(rows, *, candidate, incumbent, split, since, until, read_until):
    borders = {name: [int(at.timestamp()) * SECOND_NS for at in pair]
               for name, pair in request_borders(split, since, until, read_until).items()}
    split, read_until = borders["split"][0], borders["after"][1]
    lines = read_lines(rows, split, read_until)
    report = {"report": "qcai-request-counts", "format_version": 1, "service": SERVICE,
            "read": {"since": _utc(split), "until": _utc(read_until)}, "candidate": candidate, "incumbent": incumbent,
            "parts": {name: count_part(lines, *pair, candidate, incumbent) for name, pair in borders.items()}}
    return report | {"sha256": canonical_sha256(report)}


def _arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("candidate-revision", "incumbent-revision"):
        parser.add_argument("--" + name, required=True, metavar="REVISION")
    for name in ("split-since", "since", "until", "read-until"):
        parser.add_argument("--" + name, required=True, metavar="UTC")

    def refuse(_message):
        # argparse would repeat the argument.
        parser.print_usage(sys.stderr)
        print("refused: invalid arguments", file=sys.stderr)
        raise SystemExit(2)

    parser.error = refuse
    args = parser.parse_args(argv)
    if duplicate_option(argv):
        parser.error("")
    names = args.candidate_revision, args.incumbent_revision
    if names[0] == names[1] or any(
            not REVISION.fullmatch(name) or not name.startswith(SERVICE + "-") or len(name) > 63 for name in names):
        parser.error("")
    times = []
    for text in (args.split_since, args.since, args.until, args.read_until):
        match = SECOND.fullmatch(text)
        when = instant(text) if match and not match[2] else None
        if when is None:
            parser.error("")
        times.append(when)
    split, since, until, read_until = times
    if not split <= since < until <= read_until <= datetime.now(UTC):
        parser.error("")
    return dict(candidate=names[0], incumbent=names[1], split=split, since=since, until=until, read_until=read_until)


def main(argv=None):
    scope = _arguments(sys.argv[1:] if argv is None else argv)
    # With descriptor 0 closed at interpreter startup there is no input at all.
    if sys.stdin is None:
        print("refused: input unreadable or too large", file=sys.stderr)
        return 5
    try:
        rows = decode_packet(getattr(sys.stdin, "buffer", sys.stdin).read(REQUEST_READ_LIMIT + 1), REQUEST_READ_LIMIT)
    except (ValueError, OSError, RecursionError):
        print("refused: input unreadable or too large", file=sys.stderr)
        return 5
    try:
        report = build_report(rows, **scope)
    except Refused as error:
        print("refused: " + str(error), file=sys.stderr)
        return 1
    # With descriptor 1 closed at interpreter startup, print silently does nothing.
    if sys.stdout is None:
        return 5
    try:
        print(json.dumps(report, indent=2), flush=True)
    except (OSError, ValueError):
        # Do not retry the failed buffered write during interpreter shutdown.
        if sys.stdout is sys.__stdout__:
            sys.stdout = None
        return 5
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
