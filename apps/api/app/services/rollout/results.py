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


def _finite_number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def decode_packet(data):
    """Decode one bounded UTF-8 packet, including byte-order marks from Windows producers."""
    if isinstance(data, str):  # In-process callers may supply a text stream.
        data = data.encode("utf-8")
    if not isinstance(data, bytes) or len(data) > PACKET_LIMIT:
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


@_report("smoke", "service environment stage candidate api_commit config_package_sha256 question_set_sha256 "
         "tutor_mode tutor_scope started_utc finished_utc out_of_scope in_scope")
def read_smoke(result, data, *, now, service, environment, stage, candidate, api_commit, package_sha,
               question_set, tutor_mode, opened, since, export_end):
    if question_set is None:
        result.mark("missing", "question_set")
        return
    _scope(result, data, service, environment, candidate)
    _need(data["stage"] in STAGES, "stage")
    result.match(data["stage"] == stage, "stage")
    start = _stamp(data["started_utc"], "started_utc", now)
    end = _stamp(data["finished_utc"], "finished_utc", now)
    _need(start <= end, "finished_utc")
    mode, scope = data["tutor_mode"], data["tutor_scope"]
    _need(mode in ("off", "grounded"), "tutor_mode")
    out = _smoke_counts(data, "out_of_scope", "asked abstained cited server_error no_reply")
    inside = _smoke_counts(data, "in_scope", "asked verified abstained generated server_error no_reply")
    _need(out["cited"] <= out["asked"], "out_of_scope.cited")
    _need(not inside["generated"] or mode == "grounded", "tutor_mode")
    _text(data["question_set_sha256"], SHA256, "question_set_sha256")
    result.match(data["question_set_sha256"] == canonical_sha256(question_set), "question_set_sha256")
    for group in ("out_of_scope", "in_scope"):
        _need(isinstance(question_set[group], list) and question_set[group], "question_set")
        result.match(data[group]["asked"] == len(question_set[group]), group + ".asked")
    split = data["api_commit"] == {"not_measured": "api_split"}
    if data["service"] == "qcai-api":
        _need(not split, "api_commit")
        _text(data["config_package_sha256"], SHA256, "config_package_sha256")
        result.match(data["config_package_sha256"] == package_sha, "config_package_sha256")
        result.match(mode == tutor_mode, "tutor_mode")
    else:
        _need(data["config_package_sha256"] == {"not_measured": "not_reported_by_service"}, "config_package_sha256")
    if not split:
        _text(data["api_commit"], COMMIT, "api_commit")
        result.match(data["api_commit"] == (candidate[1] if service == "qcai-api" else api_commit), "api_commit")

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
def read_supplied_slis(result, data, *, now, candidate, incumbent, package, since, until, before_canary=False):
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
        counted = not before_canary or name == "escalation-share"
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
