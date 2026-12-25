"""Strict packet decoding for offline rollout evidence. No environment or filesystem access."""

from dataclasses import dataclass, field as data_field
from datetime import date, datetime, timedelta
from fractions import Fraction
from functools import wraps
from hashlib import sha256
import json
import math
import re

from app.core.config_package import canonical_sha256
from app.services.rollout.records import STOP_SOURCES
from app.services.rollout.rollback_freeze import unique_fields
from app.services.rollout.stage_order import STAGES
from app.services.rollout.stages import IMAGE_REGISTRY, SERVICES
from app.services.rollout.tutor_policy import EXCLUDED_FROM, NO_CLAUDE_EVIDENCE_FOR


PACKET_LIMIT = 64 * 1024 * 1024
REQUEST_READ_LIMIT = 256 * 1024 * 1024  # One read of the platform request log, from the split on.


def _finite_number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def decode_packet(data, limit=None):
    """Decode one bounded UTF-8 packet, including byte-order marks from Windows producers."""
    if isinstance(data, str):  # In-process callers may supply a text stream.
        data = data.encode("utf-8")
    if not isinstance(data, bytes) or len(data) > (PACKET_LIMIT if limit is None else limit):
        raise ValueError("invalid packet size")
    return json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_fields,
                      parse_float=_finite_number, parse_constant=_finite_number)


def duplicate_option(arguments):
    """Each long option occurs once at most, including the --name=value spelling."""
    names = [part.partition("=")[0] for part in arguments if part.startswith("--")]
    return len(set(names)) != len(names)


# The reports carry observations. A caller cannot supply the assessment or override its timestamp.
STATES = ("missing", "malformed", "other_candidate", "failed", "no_verdict", "stale", "passed")
SUPPLIED_SLIS = ("frontend-ready-availability", "correct-abstention", "escalation-share",
                 "residual-error", "panel-availability")
WEBSITE_SUPPLIED = ("frontend-ready-availability",)
REQUEST_CLASSES = ("1xx", "2xx", "3xx", "4xx", "5xx", "unreadable")
REQUEST_PARTS = ("split", "window", "window_timely", "after")
SILENCE_LIMIT_S = 3 * 60 * 60  # P2-12-D-62. A longer gap means that lines may be missing.
STATEMENT_TRIGGERS = frozenset(name for name, source in STOP_SOURCES["stop_the_line"] if source == "statement")
HOUR = timedelta(hours=1)
WEEK = timedelta(days=7)
SHA256 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
SECOND = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(\.[0-9]{1,9})?Z")
INCIDENT = re.compile(r"INC-([0-9]{4}-[0-9]{2}-[0-9]{2})(?:-[A-Za-z0-9]+)?")


@dataclass
class Observation:
    key: str
    state: str = "passed"
    field: str = ""
    values: dict = data_field(default_factory=dict, repr=False)

    @property
    def problem(self):
        if self.state == "passed":
            return None
        return f"refused: {self.key}: {self.state}: {self.field}"

    def mark(self, state, field):
        if STATES.index(state) < STATES.index(self.state):
            self.state, self.field = state, field

    def match(self, condition, field):
        if not condition:
            self.mark("other_candidate", field)


class _BadField(ValueError):
    """A field name from the schema, never an input value or exception text."""


def _need(condition, field):
    if not condition:
        raise _BadField(field)


def _keys(obj, required, field, optional=""):
    names = required.split()
    _need(isinstance(obj, dict), field)
    for name in names:
        _need(name in obj, name)
    _need(set(obj) <= set(names + optional.split()), field)


def _text(value, pattern, field):
    _need(isinstance(value, str) and pattern.fullmatch(value), field)


def _count(value, field, *, minimum=0):
    _need(type(value) is int and value >= minimum, field)
    return value


def _stamp(value, field, limit, *, fractional=False):
    match = SECOND.fullmatch(value) if isinstance(value, str) else None
    _need(match and (fractional or not match[2]), field)
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        raise _BadField(field) from None
    # Do not silently accept a later instant just because Python stores only microseconds.
    _need(when <= limit and (when != limit or not (match[2] or "")[7:].strip("0")), field)
    return when


def _report(key, fields):
    """Validate each envelope independently so an unreadable report cannot hide a different stop."""
    def decorate(parse):
        @wraps(parse)
        def read(data, **context):
            result = Observation(key)
            if data == {"not_measured": "not_supplied"}:
                return Observation(key, "missing", key)
            try:
                _keys(data, "report format_version " + fields, key)
                _need(list(data)[:2] == ["report", "format_version"]
                      and data["report"] == "qcai-" + key.replace("_", "-"), "report")
                _need(type(data["format_version"]) is int and data["format_version"] == 1, "format_version")
                parse(result, data, **context)
            except _BadField as error:
                return Observation(key, "malformed", error.args[0])
            except (TypeError, ValueError, KeyError, AttributeError, OverflowError, RecursionError):
                return Observation(key, "malformed", key)
            return result
        return read
    return decorate


def _identity(result, data, expected, field="candidate", *, digest=True):
    _keys(data, "revision commit digest" if digest else "revision commit", field)
    _text(data["commit"], COMMIT, field + ".commit")
    _text(data["revision"], REVISION, field + ".revision")
    if digest:
        _text(data["digest"], DIGEST, field + ".digest")
    if expected is None:
        result.mark("missing", field)
        return
    fields = ("revision", "commit", "digest") if digest else ("revision", "commit")
    for name, value in zip(fields, expected):
        result.match(data[name] == value, field + "." + name)


def _scope(result, data, service, environment, candidate):
    _need(data["service"] in SERVICES, "service")
    _need(data["environment"] in ("development", "preview", "staging", "production"), "environment")
    result.match(service == data["service"], "service")
    result.match(environment == data["environment"], "environment")
    _identity(result, data["candidate"], candidate)


REVISION = re.compile(r"qcai-(?:api|frontend)-[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")
TAG = re.compile(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
ORIGIN = re.compile(r"https://[a-z0-9-]+(?:\.[a-z0-9-]+)*\.run\.app")


def _traffic(export, service):
    _keys(export, "metadata status", "service_export")
    _keys(export["metadata"], "name", "service_export.metadata")
    _keys(export["status"], "traffic", "service_export.status")
    rows = export["status"]["traffic"]
    _need(isinstance(rows, list), "traffic")
    shares, tags = {}, set()
    for row in rows:
        _keys(row, "revisionName", "traffic", "percent latestRevision tag url")
        name, percent = row["revisionName"], row.get("percent", 0)
        _text(name, REVISION, "revisionName")
        _need(len(name) <= 63 and name.startswith(service + "-"), "revisionName")
        _need(_count(percent, "percent") <= 100, "percent")
        _need(row.get("latestRevision", False) is False, "latestRevision")
        if "tag" in row:
            _text(row["tag"], TAG, "tag")
            _need(row["tag"] not in tags, "tag")
            tags.add(row["tag"])
        if "url" in row:
            _text(row["url"], ORIGIN, "url")
            if "tag" in row:
                _need(row["url"].startswith("https://" + row["tag"] + "---"), "url")
        shares[name] = shares.get(name, 0) + percent
    _need(sum(shares.values()) == 100, "traffic")
    return shares


def _live_side(data, field, when, service):
    if data == {"not_measured": "absent"}:
        return None
    _keys(data, "metadata status", field)
    _keys(data["metadata"], "name creationTimestamp", field)
    _keys(data["status"], "imageDigest", field)
    revision = data["metadata"]["name"]
    _text(revision, REVISION, field)
    _need(len(revision) <= 63, field)
    created = _stamp(data["metadata"]["creationTimestamp"], field + ".creationTimestamp", when, fractional=True)
    image = data["status"]["imageDigest"]
    _need(isinstance(image, str), field + ".imageDigest")
    prefix, _, digest = image.rpartition("@")
    _text(digest, DIGEST, field + ".imageDigest")
    return {"revision": revision, "created": created, "digest": digest,
            "registry_ok": prefix == IMAGE_REGISTRY + "/" + service}


@_report("live", "observed_utc service_export candidate_export incumbent_export")
def read_live(result, data, *, now, service, candidate, incumbent, expected_share):
    observed = _stamp(data["observed_utc"], "observed_utc", now)
    export = data["service_export"]
    actual = export["metadata"]["name"]
    _need(actual in SERVICES, "service_export")
    result.match(actual == service, "service_export")
    shares = _traffic(export, actual)
    new = _live_side(data["candidate_export"], "candidate_export", observed, actual)
    old = _live_side(data["incumbent_export"], "incumbent_export", observed, actual)
    for key, seen, expected in (("candidate_export", new, candidate), ("incumbent_export", old, incumbent)):
        if seen is None:
            result.mark("failed", key)
        else:
            result.match(seen["registry_ok"], key + ".imageDigest")
            if expected is not None:
                result.match(seen["revision"] == expected[0], key + ".name")
                result.match(seen["digest"] == expected[2], key + ".imageDigest")
    if new and old:
        _need(new["revision"] != old["revision"], "incumbent_export")
    present = {name: value for name, value in shares.items() if value}
    target = incumbent[0] if incumbent else old["revision"] if old else None
    wanted = {candidate[0]: expected_share, target: 100 - expected_share}
    if present != {name: value for name, value in wanted.items() if value}:
        result.mark("failed", "traffic")
    fresh = now - observed <= HOUR
    if not fresh:
        result.mark("stale", "observed_utc")
    # Rollback has separate safety checks. An unexpected split can be the reason to move traffic.
    result.values.update(observed=observed, fresh=fresh, shares=shares, candidate=new, incumbent=old,
                         service_matches=actual == service)


CI_FAILURES = ("failure", "timed_out", "startup_failure")
CI_CONCLUSIONS = (*CI_FAILURES, "success", "cancelled", "neutral", "skipped", "action_required", "stale")


@_report("main_ci", "observed_utc candidate_run latest_run")
def read_main_ci(result, data, *, now, repository, commit):
    observed = _stamp(data["observed_utc"], "observed_utc", now)
    candidate, latest = data["candidate_run"], data["latest_run"]
    red = False
    for field, run in (("candidate_run", candidate), ("latest_run", latest)):
        _keys(run, "id run_attempt created_at repository path head_branch head_sha event status conclusion", field)
        _count(run["id"], field + ".id", minimum=1)
        _count(run["run_attempt"], field + ".run_attempt", minimum=1)
        _stamp(run["created_at"], field + ".created_at", observed)
        _keys(run["repository"], "html_url", field + ".repository")
        _text(run["head_sha"], COMMIT, field + ".head_sha")
        _need(run["status"] in ("queued", "in_progress", "completed", "requested", "waiting", "pending"), field + ".status")
        _need(run["conclusion"] in CI_CONCLUSIONS if run["status"] == "completed" else run["conclusion"] is None,
              field + ".conclusion")
        belongs = run["head_sha"] == commit
        for name, want in (("repository", {"html_url": repository}), ("path", ".github/workflows/ci.yml"),
                           ("head_branch", "main"), ("event", "push")):
            result.match(run[name] == want, field + "." + name)
            belongs = belongs and run[name] == want
        if run["conclusion"] in CI_FAILURES:
            result.mark("failed", field)
            red |= belongs
        elif run["conclusion"] != "success":
            result.mark("no_verdict", field)
    _need(candidate["created_at"] <= latest["created_at"]
          and (candidate["id"] != latest["id"] or candidate == latest), "latest_run")
    result.match(candidate["head_sha"] == commit, "candidate_run.head_sha")
    if now - observed > HOUR:
        result.mark("stale", "observed_utc")
    result.values["red_candidate"] = red


def _smoke_counts(data, name, fields):
    values = data[name]
    _keys(values, fields, name)
    for key, value in values.items():
        _count(value, name + "." + key)
    _need(sum(value for key, value in values.items() if key not in ("asked", "cited")) <= values["asked"], name)
    return values


def _smoke_scope(scope):
    _keys(scope, "excluded_from no_claude_evidence_for claude_answer_verification", "tutor_scope")
    _need(scope["claude_answer_verification"] == "unverified", "tutor_scope")
    for key, expected in (("excluded_from", EXCLUDED_FROM), ("no_claude_evidence_for", NO_CLAUDE_EVIDENCE_FOR)):
        values = scope[key]
        _need(isinstance(values, list) and len(values) == len(expected) and all(x in values for x in expected), key)


TUTOR_MODES = ("off", "grounded")
API_SPLIT = {"not_measured": "api_split"}


@_report("smoke", "service environment stage candidate api_commit config_package_sha256 question_set_sha256 "
         "tutor_mode tutor_scope started_utc finished_utc out_of_scope in_scope")
def read_smoke(result, data, *, now, service, environment, stage, candidate, api_commit, package_sha,
               question_set, tutor_mode, opened, since, export_end, api_recorded=None, question_set_sha256=None):
    """The operator's inputs always bind the candidate. What is read about it later can be unknown (None).

    An unknown value blocks a pass but does not disprove a failure. A value that is known to differ refuses both.
    For the website, an API record that differs shows a move only if it is later than the smoke. Otherwise it can
    be out of date, so the present API release is unknown.
    If the question set cannot be read, its pinned hash still binds the report. Only the counts of the questions
    stay unchecked. Without the hash too, nothing binds the report to the questions.
    """
    if question_set is not None:
        question_set_sha256 = canonical_sha256(question_set)
    elif question_set_sha256 is None:
        result.mark("missing", "question_set")
        return
    _scope(result, data, service, environment, candidate)
    _need(data["stage"] in STAGES, "stage")
    result.match(data["stage"] == stage, "stage")
    unknown = [] if question_set is not None else ["question_set"]

    def observed(field, value):
        if value is None:
            unknown.append(field)
        else:
            result.match(data[field] == value, field)

    start = _stamp(data["started_utc"], "started_utc", now)
    end = _stamp(data["finished_utc"], "finished_utc", now)
    _need(start <= end, "finished_utc")
    mode, scope = data["tutor_mode"], data["tutor_scope"]
    _need(mode in TUTOR_MODES, "tutor_mode")
    out = _smoke_counts(data, "out_of_scope", "asked abstained cited server_error no_reply")
    inside = _smoke_counts(data, "in_scope", "asked verified abstained generated server_error no_reply")
    _need(out["cited"] <= out["asked"], "out_of_scope.cited")
    _need(not inside["generated"] or mode == "grounded", "tutor_mode")
    _text(data["question_set_sha256"], SHA256, "question_set_sha256")
    result.match(data["question_set_sha256"] == question_set_sha256, "question_set_sha256")
    for group in ("out_of_scope", "in_scope") if question_set is not None else ():
        _need(isinstance(question_set[group], list) and question_set[group], "question_set")
        result.match(data[group]["asked"] == len(question_set[group]), group + ".asked")
    split = data["api_commit"] == API_SPLIT
    if data["service"] == "qcai-api":
        _need(not split, "api_commit")
        _text(data["config_package_sha256"], SHA256, "config_package_sha256")
        observed("config_package_sha256", package_sha)
        observed("tutor_mode", tutor_mode if tutor_mode in TUTOR_MODES else None)
    else:
        _need(data["config_package_sha256"] == {"not_measured": "not_reported_by_service"}, "config_package_sha256")
    if not split:
        _text(data["api_commit"], COMMIT, "api_commit")
        if service == "qcai-api":
            api_commit = candidate[1]
        elif data["api_commit"] != api_commit and (api_recorded is None or api_recorded <= end):
            api_commit = None
        observed("api_commit", api_commit)

    bad_out = out["cited"] or out["abstained"] + out["no_reply"] != out["asked"]
    bad_in = inside["verified"] + inside["abstained"] + inside["generated"] + inside["no_reply"] != inside["asked"]
    if scope == {"not_measured": "mode_off"}:
        _need(mode == "off", "tutor_scope")
    elif scope == {"not_measured": "d29_not_established"}:
        _need(bad_out or bad_in, "tutor_scope")
    else:
        _smoke_scope(scope)
        if start.date() != end.date():
            result.mark("no_verdict", "tutor_scope")
    if split:
        result.mark("no_verdict", "api_commit")
    elif bad_out or bad_in:
        result.mark("failed", "out_of_scope" if bad_out else "in_scope")
    elif out["no_reply"] or inside["no_reply"] or (mode == "grounded" and not inside["generated"]):
        result.mark("no_verdict", "out_of_scope" if out["no_reply"] else "in_scope")
    window = stage == "canary"
    bound = since if window else export_end
    if opened is None or start <= opened:
        result.mark("stale", "started_utc")
    if bound is None or not (timedelta(minutes=int(window)) <= bound - end <= WEEK):
        result.mark("stale", "finished_utc")
    if unknown and result.state not in ("other_candidate", "failed"):
        result.mark("missing", unknown[0])
    result.values.update(start=start, end=end)


INDEX_COLUMNS = ("Id", "Started (UTC)", "Severity", "Kind", "Summary", "Status", "Post-mortem")


def incident_index(text, end_date):
    """Read the tracked table without carrying its summaries or post-mortems into a decision."""
    lines = text.splitlines()
    headings = [i for i, line in enumerate(lines) if line.strip().startswith("| Id |")]
    _need(len(headings) == 1, "index")

    def cells(line):
        _need(line.strip().startswith("|") and line.strip().endswith("|"), "index")
        fields = tuple(part.strip() for part in line.strip()[1:-1].split("|"))
        _need(len(fields) == len(INDEX_COLUMNS) and all(fields), "index")
        return fields

    pos = headings[0]
    _need(pos + 1 < len(lines) and cells(lines[pos]) == INDEX_COLUMNS, "index")
    _need(all(re.fullmatch("-{3,}", part) for part in cells(lines[pos + 1])), "index")
    opened, known, privacy = 0, set(), set()
    for line in lines[pos+2:]:
        if not line.strip():
            continue
        key, started, severity, kind, _, status, _ = cells(line)
        match = INCIDENT.fullmatch(key)
        _need(match and key not in known and started.split()[0][:10] == match[1], "index")
        known.add(key)
        _need(severity in ("SEV-1", "SEV-2"), "index")
        day = date.fromisoformat(match[1])
        if severity == "SEV-1" and not status.startswith("resolved"):
            opened += 1
        if kind == "privacy" and 0 <= (end_date-day).days <= 28:
            privacy.add(key)
    return opened, privacy


def _statement_signals(entries, privacy):
    _need(isinstance(entries, list), "triggers")
    seen, candidate, confirmed = set(), set(), set()
    for row in entries:
        _keys(row, "trigger attribution incident", "triggers")
        trigger, incident = row["trigger"], row["incident"]
        _need(isinstance(trigger, str) and trigger in STATEMENT_TRIGGERS, "trigger")
        _need(row["attribution"] in ("candidate", "other", "unknown"), "attribution")
        _text(incident, INCIDENT, "incident")
        date.fromisoformat(incident[4:14])
        _need((trigger, incident) not in seen, "incident")
        seen.add((trigger, incident))
        if row["attribution"] == "candidate":
            confirmed.add(trigger)
            if trigger == "privacy_incident" and incident in privacy:
                candidate.add(incident)
    gap = {"not_measured": "incident_not_attributed"}
    unresolved = privacy - candidate
    values = {"candidate": gap if unresolved and not candidate else f"{len(candidate)}/1",
              "incumbent": gap if unresolved else "0/1"}
    return tuple(sorted(confirmed)), values, bool(unresolved)


@_report("operator_statement", "owner_role stated_utc service environment candidate covers index_sha256 "
         "unfiled_incidents triggers")
def read_operator_statement(result, data, *, now, service, environment, candidate, index, export_start, export_end):
    _scope(result, data, service, environment, candidate)
    _need(data["owner_role"] == "Platform Owner", "owner_role")
    stated = _stamp(data["stated_utc"], "stated_utc", now)
    _keys(data["covers"], "since until", "covers")
    start = _stamp(data["covers"]["since"], "covers.since", stated)
    end = _stamp(data["covers"]["until"], "covers.until", stated)
    _need(start < end, "covers")
    unfiled = _count(data["unfiled_incidents"], "unfiled_incidents")
    _text(data["index_sha256"], SHA256, "index_sha256")
    # A matching statement can report a stop without establishing incident counts.
    # Still validate every trigger so a malformed report contributes nothing.
    index_error = "missing" if index is None else None
    opened, privacy = 0, set()
    if index is not None:
        try:
            _need(isinstance(index, str), "index")
            opened, privacy = incident_index(index, (export_end or end).date())
        except (ValueError, IndexError):
            index_error = "malformed"
    confirmed, values, unresolved = _statement_signals(data["triggers"], privacy)
    if result.state == "passed":
        result.values["confirmed"] = confirmed
    if index_error:
        result.mark(index_error, "index")
        return
    result.match(sha256(index.replace("\r\n", "\n").encode()).hexdigest() == data["index_sha256"], "index_sha256")
    complete = (export_start is not None and export_end is not None and start <= export_start < export_end <= end
                and now - stated <= HOUR)
    if data["triggers"] or unresolved:
        result.mark("failed", "triggers")
    if unfiled or opened:
        result.mark("failed", "unfiled_incidents" if unfiled else "open_sev1")
    if not complete:
        result.mark("stale", "stated_utc" if now - stated > HOUR else "covers")
    if result.state != "other_candidate":
        result.values.update(open_sev1=opened, covers=complete)
        if complete and not unfiled:
            result.values["privacy"] = values


@_report("supplied_slis", "since until candidate incumbent rows")
def read_supplied_slis(result, data, *, now, candidate, incumbent, package, since, until, before_canary=False,
                       names=SUPPLIED_SLIS):
    begin = _stamp(data["since"], "since", now)
    end = _stamp(data["until"], "until", now)
    _need(begin < end, "until")
    _identity(result, data["candidate"], candidate, digest=False)
    _identity(result, data["incumbent"], incumbent, "incumbent", digest=False)
    if before_canary:
        result.match(end - begin == WEEK, "since")
        if now - end > timedelta(days=1):
            result.mark("stale", "until")
    else:
        result.match(begin == since, "since")
        result.match(end == until, "until")
    if package is None or not package.operations:
        result.mark("missing", "package")
        return
    catalogue = {sli.id: sli for sli in package.operations.slo}
    rows = data["rows"]
    _keys(rows, " ".join(SUPPLIED_SLIS), "rows")
    accepted = {}
    for name in SUPPLIED_SLIS:
        _need(name in catalogue, name)
        pair = rows[name]
        _keys(pair, "candidate incumbent", name)
        counted = name in names and (not before_canary or name == "escalation-share")
        valid = {}
        for side, entry in pair.items():
            if entry == {"not_measured": "not_supplied"}:
                if counted:
                    result.mark("no_verdict", name)
                continue
            _keys(entry, "value observations", name)
            _count(entry["observations"], name, minimum=1)
            raw = entry["value"]
            _need(isinstance(raw, str) and re.fullmatch(r"[0-9]{1,64}/[1-9][0-9]{0,63}", raw), name)
            _need(catalogue[name].objective["unit"] != "share" or Fraction(raw) <= 1, name)
            valid[side] = dict(entry)
        if counted:
            accepted[name] = valid
    if result.state in ("passed", "no_verdict"):
        result.values["rows"] = accepted


def request_borders(split, since, until, read_until):
    """The four half-open parts of one read. Exporter and reader use this same rule."""
    return {"split": (split, min(split + WEEK, read_until)), "window": (since, until),
            "window_timely": (since, min(since + WEEK, until)), "after": (until, read_until)}


def _request_side(data, field, begin, end):
    _keys(data, " ".join(("lines", *REQUEST_CLASSES, "first", "last")), field)
    classes = [_count(data[name], field) for name in REQUEST_CLASSES]
    _need(_count(data["lines"], field) == sum(classes), field)
    if data["lines"]:
        first, last = (_stamp(data[name], field, end) for name in ("first", "last"))
        _need(begin <= first <= last < end, field)
    else:
        _need(data["first"] is None and data["last"] is None, field)


def _request_part(data, field, begin, end):
    _keys(data, "since until candidate incumbent other_revisions unattributed longest_silence_s", field)
    _need(_stamp(data["since"], field, end) == begin and _stamp(data["until"], field, end) == end, field)
    for side in ("candidate", "incumbent"):
        _request_side(data[side], field + "." + side, begin, end)
    lines = (data["candidate"]["lines"] + data["incumbent"]["lines"]
             + _count(data["other_revisions"], field) + _count(data["unattributed"], field))
    seconds = int((end - begin).total_seconds())
    silence = _count(data["longest_silence_s"], field)
    # Every line takes more than one byte of the bounded read, and n lines leave at most n + 1 gaps.
    _need(lines <= REQUEST_READ_LIMIT and (seconds > 0 or not lines)
          and -(-seconds // (lines + 1)) <= silence <= seconds, field)
    seen = [_stamp(data[side][name], field, end) for side in ("candidate", "incumbent") if data[side]["lines"]
            for name in ("first", "last")]
    if seen:
        times = [begin, *sorted(seen), end]
        # The times are rounded down and the silence up, so a real gap can look one second shorter than it is.
        _need(silence <= max(b - a for a, b in zip(times, times[1:])).total_seconds() + 1, field)
        if not data["other_revisions"] and not data["unattributed"]:
            _need(max(times[1] - begin, end - times[-2]).total_seconds() <= silence, field)


def _most_lines(spans, points):
    """The most lines that one log can hold between any two points, or None if no log fits every span.

    A span is (begin, end, least, most) lines, and spans may overlap in part. The number of lines before each point is
    then a system of difference constraints, and its shortest paths are the exact upper bounds.
    """
    order = {point: i for i, point in enumerate(points)}
    most = [[0 if later <= earlier else math.inf for later in range(len(points))] for earlier in range(len(points))]
    for begin, end, least, limit in spans:
        i, j = order[begin], order[end]
        most[i][j] = min(most[i][j], limit)
        most[j][i] = min(most[j][i], -least)
    for middle in range(len(points)):
        through = most[middle]
        for i, row in enumerate(most):
            if row[middle] < math.inf:
                most[i] = [min(direct, row[middle] + rest) for direct, rest in zip(row, through)]
    return None if any(most[i][i] < 0 for i in range(len(points))) else most


def _request_overlaps(parts, borders):
    """The parts overlap, so an old part beside a new one contradicts it. No part may hide what another part shows."""
    second = timedelta(seconds=1)
    sides, unnamed = ("candidate", "incumbent"), ("other_revisions", "unattributed")
    seen = {side: {_stamp(parts[part][side][name], side, borders[part][1]) for part in REQUEST_PARTS
                   if parts[part][side]["lines"] for name in ("first", "last")} for side in sides}
    points = sorted({at for pair in borders.values() for at in pair}
                    | {edge for times in seen.values() for at in times for edge in (at, at + second)})

    def exactly(read):
        return [(*borders[part], read(parts[part]), read(parts[part])) for part in REQUEST_PARTS]

    most = {}
    for name in unnamed:
        most[name] = _most_lines(exactly(lambda part: part[name]), points)
        _need(most[name], "parts." + name)
    for side in sides:
        empty = []
        for part in REQUEST_PARTS:
            row, (begin, end) = parts[part][side], borders[part]
            if row["lines"]:
                empty += [(begin, _stamp(row["first"], side, end), 0, 0), (_stamp(row["last"], side, end) + second, end, 0, 0)]
        for name in REQUEST_CLASSES:
            _need(_most_lines(exactly(lambda part: part[side][name]) + empty, points), "parts." + side)
        present = [(at, at + second, 1, math.inf) for at in seen[side]]
        most[side] = _most_lines(exactly(lambda part: part[side]["lines"]) + empty + present, points)
        _need(most[side], "parts." + side)
    for part in REQUEST_PARTS:
        begin, end = borders[part]
        counts = {name: parts[part][name] for name in unnamed}
        # The seconds of the first and last lines each keep one line, which can break no other gap.
        counts.update({side: parts[part][side]["lines"] - sum(begin <= at < end for at in seen[side]) for side in sides})
        _request_gaps(parts[part]["longest_silence_s"], points, points.index(begin), points.index(end), most, counts)
    for inner in REQUEST_PARTS:
        for outer in REQUEST_PARTS:
            if borders[outer][0] <= borders[inner][0] and borders[inner][1] <= borders[outer][1]:
                _need(parts[inner]["longest_silence_s"] <= parts[outer]["longest_silence_s"], "parts.longest_silence_s")


def _request_gaps(silence, points, begin, end, most, counts):
    """Can the lines be where the silence needs them? k lines cut a time into k + 1 gaps, and one is at least the mean."""
    def needed(i, j):
        return -(-int((points[j] - points[i]).total_seconds()) // max(silence, 1)) - 1

    for i in range(begin, end):
        for j in range(i + 1, end + 1):
            _need(needed(i, j) <= sum(row[i][j] for row in most.values()), "parts.longest_silence_s")
    # The same line cannot serve two places. Look at the places that only some kinds of lines can reach.
    places = [(needed(i, i + 1), {name for name, row in most.items() if row[i][i + 1]}) for i in range(begin, end)]
    for kinds in range(1 << len(counts)):
        chosen = {name for i, name in enumerate(counts) if kinds >> i & 1}
        _need(sum(need for need, able in places if able <= chosen) <= sum(counts[name] for name in chosen),
              "parts.longest_silence_s")


@_report("request_counts", "service read candidate incumbent parts sha256")
def read_request_counts(result, data, *, now, candidate, incumbent, since, until, split, export_end):
    """Counts from the platform's request log. The log knows a revision name, never a commit or digest."""
    _need(data["service"] in SERVICES, "service")
    for side in ("candidate", "incumbent"):
        _text(data[side], REVISION, side)
    _keys(data["read"], "since until", "read")
    _keys(data["parts"], " ".join(REQUEST_PARTS), "parts")
    parts = data["parts"]
    _keys(parts["window"], "since until candidate incumbent other_revisions unattributed longest_silence_s", "window")
    first, last = _stamp(data["read"]["since"], "read.since", now), _stamp(data["read"]["until"], "read.until", now)
    begin, end = (_stamp(parts["window"][name], "window", now) for name in ("since", "until"))
    _need(first <= begin < end <= last, "window")
    borders = request_borders(first, begin, end, last)
    for name in REQUEST_PARTS:
        _request_part(parts[name], name, *borders[name])
    _request_overlaps(parts, borders)
    # The hash shows an edit or a damaged file. It is no signature: it cannot prove who made the report.
    _need(data["sha256"] == canonical_sha256({name: value for name, value in data.items() if name != "sha256"}), "sha256")

    result.match(data["service"] == "qcai-frontend", "service")
    for side, expected in (("candidate", candidate), ("incumbent", incumbent)):
        if expected is None:
            result.mark("missing", side)
        else:
            result.match(data[side] == expected[0], side)
    result.match(begin == since, "window.since")
    result.match(end == until, "window.until")
    result.match(first == split, "read.since")
    result.match(last == export_end, "read.until")
    window = parts["window"]
    for name in ("window", "after"):
        if parts[name]["other_revisions"]:
            result.mark("failed", name + ".other_revisions")
    if window["unattributed"]:
        result.mark("no_verdict", "window.unattributed")
    for side in ("candidate", "incumbent"):
        if window[side]["unreadable"]:
            result.mark("no_verdict", f"window.{side}.unreadable")
        if not window[side]["lines"]:
            result.mark("no_verdict", f"window.{side}.lines")
    if window["longest_silence_s"] > SILENCE_LIMIT_S:
        result.mark("no_verdict", "window.longest_silence_s")
    if now - last > HOUR:
        result.mark("stale", "read.until")
    # A confirmed miss stays readable in an incomplete report, never in one about something else.
    if result.state not in ("missing", "other_candidate"):
        result.values["parts"] = parts


# Admission inputs describe observations only. The scanner set, measured identities and clock
# come from the caller, never from a report or a process setting.
_VERSION_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_BUILD_FIELDS = ("config_package_sha256", "corpus_version", "retrieval_gate", "threshold_version")
_RECOMMISSION_STEPS = ("pin_behind_flag", "panel_without_generator", "corpus_release", "F-1", "F-2", "V-1", "V-3")
_NO_CHANGE = {"not_measured": "no_change"}


@_report("image_scan", "service digest vulnerabilities licensed_text")
def read_image_scan(result, data, *, now, environment, service, digest, scanners=frozenset()):
    """The real allow-list stays empty until OD-3. Even an injected scanner is development-only."""
    _need(data["service"] in SERVICES, "service")
    _text(data["digest"], DIGEST, "digest")
    result.match(data["service"] == service, "service")
    result.match(data["digest"] == digest, "digest")
    for half, gap, fields, hits in (
        ("vulnerabilities", "od_3_open", "critical high medium low unrated", ("critical",)),
        ("licensed_text", "no_private_fingerprints", "files_scanned files_not_read passage_hits path_hits",
         ("passage_hits", "path_hits")),
    ):
        part = data[half]
        if part == {"not_measured": gap}:
            result.mark("no_verdict", half)
            continue
        prefix = half + "."
        header = "scanner scanner_version database_utc" if half == "vulnerabilities" else "fingerprint_set_sha256"
        _keys(part, header + " scanned_utc " + fields, half)
        for field in fields.split():
            _count(part[field], prefix + field)
        for field in hits:
            if part[field]:
                result.mark("failed", prefix + field)
        scanned = _stamp(part["scanned_utc"], prefix + "scanned_utc", now)
        if now - scanned > WEEK:
            result.mark("stale", prefix + "scanned_utc")
        if half == "vulnerabilities":
            for field in ("scanner", "scanner_version"):
                _text(part[field], _VERSION_WORD, prefix + field)
            scanner = part["scanner"]
            if environment != "development" or not any(name == scanner for name, _ in scanners):
                result.mark("no_verdict", prefix + "scanner")
            elif (scanner, part["scanner_version"]) not in scanners:
                result.mark("no_verdict", prefix + "scanner_version")
            database = _stamp(part["database_utc"], prefix + "database_utc", now)
            if not timedelta() <= scanned - database <= timedelta(hours=48):
                result.mark("stale", prefix + "database_utc")
            if part["unrated"]:
                result.mark("no_verdict", prefix + "unrated")
        else:
            _text(part["fingerprint_set_sha256"], SHA256, prefix + "fingerprint_set_sha256")
            if not part["files_scanned"]:
                result.mark("no_verdict", prefix + "files_scanned")
            if part["files_not_read"]:
                result.mark("no_verdict", prefix + "files_not_read")


def _observed_release(result, name, side, expected):
    keys = ("revision", "commit", "digest", *_BUILD_FIELDS)
    _keys(side, " ".join(keys), name)
    formats = (REVISION, COMMIT, DIGEST, SHA256, re.compile(r"corpus-[0-9a-f]{16}"), _VERSION_WORD, _VERSION_WORD)
    if not expected or len(expected) != len(keys):
        result.mark("missing", name)
        expected = (None,) * len(keys)
    for field, pattern, measured in zip(keys, formats, expected, strict=True):
        _text(side[field], pattern, name + "." + field)
        if measured is None:
            result.mark("missing", name + "." + field)
        else:
            result.match(side[field] == measured, name + "." + field)


_MISSING_EVIDENCE = {"not_measured": "missing"}
_PASS_FIELDS = ("generated", "failed", "skipped", "run_sha256", "recommission_pass_sha256")


def _golden_evidence(result, golden, candidate, binding):
    needed = binding and binding.required and binding.required.needs_golden
    if golden in (_NO_CHANGE, _MISSING_EVIDENCE):
        if needed or golden == _MISSING_EVIDENCE:
            result.mark("no_verdict", "golden_run")
        return
    _keys(golden, "commit record_sha256 golden_set_sha256 retrieval_gate items unmet citations citations_resolved",
          "golden_run")
    _text(golden["commit"], COMMIT, "golden_run.commit")
    _text(golden["retrieval_gate"], _VERSION_WORD, "golden_run.retrieval_gate")
    for field in ("record_sha256", "golden_set_sha256"):
        _text(golden[field], SHA256, "golden_run." + field)
    for field in ("items", "unmet", "citations", "citations_resolved"):
        _count(golden[field], "golden_run." + field)
    if not needed:
        result.mark("failed", "golden_run")
        return
    result.match(golden["commit"] == candidate[1], "golden_run.commit")
    result.match(golden["golden_set_sha256"] == binding.golden_set_sha256, "golden_run.golden_set_sha256")
    if golden["unmet"]:
        result.mark("failed", "golden_run.unmet")
    if golden["citations_resolved"] != golden["citations"]:
        result.mark("failed", "golden_run.citations_resolved")
    if golden["items"] != binding.items:
        result.mark("failed", "golden_run.items")
    if not golden["citations"]:
        result.mark("no_verdict", "golden_run.citations")
    if not golden["retrieval_gate"] == candidate[5] == binding.golden_gate:
        result.mark("no_verdict", "golden_run.retrieval_gate")


def _model_evidence(result, models, binding, ranking_mode):
    _need(isinstance(models, list), "models")
    for model in models:
        _keys(model, "adapter_id from_version to_version generated failed skipped run_sha256 recommission_pass_sha256",
              "models")
        for field in ("adapter_id", "from_version", "to_version"):
            _text(model[field], _VERSION_WORD, "models." + field)
        if all(model[field] == _MISSING_EVIDENCE for field in _PASS_FIELDS):
            continue
        for field in ("generated", "failed", "skipped"):
            _count(model[field], "models." + field)
        for field in ("run_sha256", "recommission_pass_sha256"):
            _text(model[field], SHA256, "models." + field)
    expected = binding.required.models if binding and binding.required else ()
    if models and not expected:
        result.mark("failed", "models")
        return
    actual = [(m["adapter_id"], m["from_version"], m["to_version"]) for m in models]
    if actual != [(m.adapter_id, m.from_version, m.version) for m in expected]:
        result.mark("other_candidate", "models")
        return
    for model, change in zip(models, expected, strict=True):
        if model["generated"] == _MISSING_EVIDENCE:
            result.mark("no_verdict", "models.recommission_pass_sha256")
            continue
        if model["failed"]:
            result.mark("failed", "models.failed")
        if model["skipped"]:
            result.mark("failed", "models.skipped")
        if model["generated"] != binding.items:
            result.mark("failed", "models.generated")
        if not change.can_pass or ranking_mode not in ("shadow", "on"):
            result.mark("no_verdict", "models.recommission_pass_sha256")


def _step_evidence(result, steps, binding, environment):
    _keys(steps, " ".join(_RECOMMISSION_STEPS), "steps")
    required = binding.required.steps if binding and binding.required else ()
    for name in _RECOMMISSION_STEPS:
        step, field = steps[name], "steps." + name
        if step == _MISSING_EVIDENCE or (name in required and step == _NO_CHANGE):
            result.mark("no_verdict", field)
        elif step != _NO_CHANGE:
            _text(step, SHA256, field)
            if name not in required:
                result.mark("failed", field)
            elif name == "corpus_release":
                if environment != "development":
                    result.mark("no_verdict", field)
            elif name not in binding.hashes:
                result.mark("no_verdict", field)
            else:
                result.match(step == binding.hashes[name], field)


@_report("recommission", "service environment checked_utc candidate incumbent golden_run models capped_models "
         "claude_tutor steps")
def read_recommission(result, data, *, now, service, environment, candidate, incumbent, tutor_mode, ranking_mode, binding):
    """Judge only requirements derived from independently observed releases (PD-262)."""
    checked = _stamp(data["checked_utc"], "checked_utc", now)
    _need(data["service"] in SERVICES, "service")
    _need(data["environment"] in ("development", "preview", "staging", "production"), "environment")
    result.match(data["service"] == service, "service")
    result.match(data["environment"] == environment, "environment")
    _observed_release(result, "candidate", data["candidate"], candidate)
    _observed_release(result, "incumbent", data["incumbent"], incumbent)
    if not binding or binding.missing:
        result.mark("missing", binding.missing if binding else "release")
    _need(data["claude_tutor"] in ("off", "not_covered"), "claude_tutor")
    if tutor_mode not in ("off", "grounded"):
        result.mark("missing", "claude_tutor")
    else:
        result.match(data["claude_tutor"] == ("off" if tutor_mode == "off" else "not_covered"), "claude_tutor")
    _golden_evidence(result, data["golden_run"], candidate, binding)
    _model_evidence(result, data["models"], binding, ranking_mode)
    _step_evidence(result, data["steps"], binding, environment)
    if data["capped_models"] == _MISSING_EVIDENCE:
        result.mark("no_verdict", "capped_models")
    elif data["capped_models"] == {"not_measured": "ranking_off"}:
        if ranking_mode != "off":
            result.mark("no_verdict", "capped_models")
    else:
        _count(data["capped_models"], "capped_models")
        if data["capped_models"]:
            result.mark("failed", "capped_models")
        elif ranking_mode not in ("off", "shadow", "on"):
            result.mark("no_verdict", "capped_models")
    if now - checked > timedelta(days=1):
        result.mark("stale", "checked_utc")


@_report("mixed_ledger", "checked_utc candidate incumbent records by_package incumbent_answered_last")
def read_mixed_ledger(result, data, *, now, candidate, incumbent):
    """The chain can predate this rehearsal. It must include all new writes for each package."""
    _stamp(data["checked_utc"], "checked_utc", now)
    written = {}
    for name, expected in (("candidate", candidate), ("incumbent", incumbent)):
        side = data[name]
        _keys(side, "commit config_package_sha256 written problems", name)
        _text(side["commit"], COMMIT, name + ".commit")
        package = side["config_package_sha256"]
        _text(package, SHA256, name + ".config_package_sha256")
        if expected is None:
            result.mark("missing", name)
        else:
            result.match(side["commit"] == expected[0], name + ".commit")
            result.match(package == expected[1], name + ".config_package_sha256")
        for field in ("written", "problems"):
            _count(side[field], name + "." + field)
        if side["problems"]:
            result.mark("failed", name + ".problems")
        if not side["written"]:
            result.mark("no_verdict", name + ".written")
        written[package] = written.get(package, 0) + side["written"]
    totals = data["by_package"]
    _need(isinstance(totals, dict), "by_package")
    for key, count in totals.items():
        _text(key, SHA256, "by_package")
        _count(count, "by_package")
    _count(data["records"], "records")
    _need(sum(totals.values()) == data["records"], "records")
    _need(all(totals.get(key, 0) >= n for key, n in written.items()), "by_package")
    _need(type(data["incumbent_answered_last"]) is bool, "incumbent_answered_last")
    if not data["incumbent_answered_last"]:
        result.mark("failed", "incumbent_answered_last")


# Tier C is an existing report, not a qcai-* envelope. Keep this reader pure: the drill
# program owns database and process access. A parity test checks its independent validator.
_DRILL_STEPS = ("clone", "clone_count", "backup", "restore", "count", "compare", "verify",
                "backup_restore", "backup_count", "backup_verify", "teardown")
_DRILL_FIELDS = ("report format_version tier started_utc finished_utc lifetime_s order steps source target "
                 "compare verify teardown ok compare_backup_id restore_started_utc verified_utc restore_to_verified_s "
                 "rto_s within_rto repoint_s backup_id backup_target backup_verify")


def _drill_text(value):
    return isinstance(value, str) and bool(value.strip()) and "://" not in value and "PGPASSWORD" not in value


def _drill_counts(side, field):
    _keys(side, "tables rows alembic_revision counts", field, optional="report")
    if "report" in side:
        _need(side["report"] == "restore-drill-counts", field)
    counts = side["counts"]
    _need(isinstance(counts, dict) and counts, field)
    for name, number in counts.items():
        _need(_drill_text(name) and name.lower() not in (
            "url", "database_url", "password", "host", "user", "username", "dsn"), field)
        _count(number, field)
    for name, expected in (("tables", len(counts)), ("rows", sum(counts.values()))):
        _count(side[name], field)
        _need(side[name] == expected, field)
    heads = side["alembic_revision"]
    _need(isinstance(heads, list) and all(map(_drill_text, heads)) and len(heads) == counts.get("alembic_version", 0),
          field)
    return counts


def _drill_verify(part, counts, field):
    _keys(part, "ok ledger security_log ranking", field, optional="report")
    if "report" in part:
        _need(part["report"] == "restore-drill-verify", field)
    for key, column, table in (("ledger", "records", "response_ledger"), ("security_log", "events", "security_events")):
        row = part[key]
        _keys(row, "ok last_seq head_hash problem_count " + column, field)
        for name in (column, "problem_count"):
            _count(row[name], field)
        _need(row["ok"] is (row["problem_count"] == 0), field)
        measured = row[column]
        if measured:
            _count(row["last_seq"], field)
            _need(_drill_text(row["head_hash"]), field)
        else:
            _need(row["last_seq"] is None and row["head_hash"] is None, field)
        total = counts.get(table, 0)
        _need(measured <= total if key == "ledger" and not row["ok"] else measured == total, field)
    ranking = part["ranking"]
    _keys(ranking, "ok mismatch first_mismatch_seq", field)
    if ranking["first_mismatch_seq"] is not None:
        _count(ranking["first_mismatch_seq"], field)
    _need(ranking["mismatch"] is None or _drill_text(ranking["mismatch"]), field)
    _need(ranking["ok"] is (ranking["mismatch"] is None), field)
    _need(part["ok"] is all(part[name]["ok"] for name in ("ledger", "security_log", "ranking")), field)
    return part["ok"]


def _drill_parts(data, dr):
    source, target, backup = (_drill_counts(data[k], k) for k in ("source", "target", "backup_target"))
    same = (source.keys() == target.keys()
            and all(abs(source[k] - target[k]) <= dr.row_count_tolerance for k in source)
            and data["source"]["alembic_revision"] == data["target"]["alembic_revision"])
    comparison = data["compare"]
    _keys(comparison, "ok problems", "compare", optional="report source_tables target_tables")
    if "report" in comparison:
        _need(comparison["report"] == "restore-drill-compare", "compare")
    for name, counts in (("source_tables", source), ("target_tables", target)):
        if name in comparison:
            _need(_count(comparison[name], "compare") == len(counts), "compare")
    issues = comparison["problems"]
    _need(comparison["ok"] is same and isinstance(issues, list) and all(map(_drill_text, issues))
          and bool(issues) != same, "compare")
    clean = data["teardown"]
    _keys(clean, "ok created dropped listing", "teardown")
    for field in ("created", "dropped", "listing"):
        _need(isinstance(clean[field], list) and all(map(_drill_text, clean[field])), "teardown")
    created, dropped = set(clean["created"]), set(clean["dropped"])
    _need(len(clean["created"]) == len(created) == 3 and "qcai-db" not in created | dropped, "teardown")
    gone = created <= dropped and created.isdisjoint(clean["listing"])
    _need(clean["ok"] is gone, "teardown")
    verified = _drill_verify(data["verify"], target, "verify")
    backup_verified = _drill_verify(data["backup_verify"], backup, "backup_verify")
    return same and gone and verified and backup_verified


def _drill_time(data, now, dr):
    def utc_time(key):
        value = data[key]
        if isinstance(value, str) and value.endswith("+00:00"):
            value = value[:-6] + "Z"
        return _stamp(value, key, now, fractional=True)

    start, restore, verified, end = map(utc_time, (
        "started_utc", "restore_started_utc", "verified_utc", "finished_utc"))
    _need(start <= restore <= verified <= end, "finished_utc")
    for field in ("lifetime_s", "restore_to_verified_s", "rto_s", "repoint_s"):
        value = data[field]
        if field != "repoint_s" or value is not None:
            _need(type(value) in (float, int) and math.isfinite(value) and value >= 0, field)
    _need(abs(data["lifetime_s"] - (end-start).total_seconds()) <= 1, "lifetime_s")
    elapsed = data["restore_to_verified_s"]
    _need(abs(elapsed - (verified-restore).total_seconds()) <= 1, "restore_to_verified_s")
    _need(data["rto_s"] == dr.rto_database_hours * 3600, "rto_s")
    _need(data["within_rto"] is (elapsed <= data["rto_s"]), "within_rto")
    return end


def read_restore_drill(data, *, now, dr, incumbent_head, last_release):
    """Admit a verified Tier C restore at the incumbent schema and after its latest production pass."""
    result = Observation("restore_drill")
    if data == {"not_measured": "not_supplied"} or dr is None or incumbent_head is None:
        return Observation(result.key, "missing", result.key)
    try:
        _keys(data, _DRILL_FIELDS, result.key)
        _need(data["report"] == "restore-drill" and type(data["format_version"]) is int
              and data["format_version"] == 1, "report")
        _need(data["tier"] == "C", "tier")
        _need(data["order"] == ["restore", "count", "verify", "connect"], "order")
        _need(data["steps"] == list(_DRILL_STEPS), "steps")
        _need(all(_drill_text(data[k]) for k in ("compare_backup_id", "backup_id"))
              and data["backup_id"] != data["compare_backup_id"], "backup_id")
        end = _drill_time(data, now, dr)
        _need(data["ok"] is (_drill_parts(data, dr) and data["within_rto"]), "ok")
        result.match(data["target"]["alembic_revision"] == [incumbent_head], "alembic_revision")
        if not data["ok"]:
            result.mark("failed", "ok")
        if now - end > timedelta(days=92) or (last_release is not None and end <= last_release):
            result.mark("stale", "finished_utc")
    except _BadField as error:
        return Observation(result.key, "malformed", error.args[0])
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        return Observation(result.key, "malformed", result.key)
    return result
