"""Offline decisions for one named rollout. No command construction or process, network or database access."""

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import re
from types import SimpleNamespace

from app.services.rollout import records, results, stages
from app.services.rollout.rollback_freeze import committed_history
from app.services.rollout.stage_order import OrderRefused, assess_stage_order, observed_shares
from app.services.rollout.canary_cusum import apply_exported_alarms, assess_cusum
from app.services.rollout.cohort import cohort_observation
from app.services.rollout.stop_events import assess_stop_events
from app.services.rollout.triggers import assess_soak, compare_slos, instant, split_fault, undated_observations


CAUSES = ("stop_the_line", "cusum_alarm", "eg_sli_miss", "ot_sli_miss", "smoke_failed", "sample_deadline",
          "operator_decision", "shared_ot_miss", "hold_sli_miss", "evidence_missing", "checks_passed")
PACKET_KEYS = ("record_files", "live", "export", "traffic_intervals", "health", "ready", "ranking_rows",
               "x5_closures", "smoke", "main_ci", "operator_statement", "supplied_slis")
WINDOW_PROBLEMS = {
    "interval": "refused: canary window: traffic_intervals leave a gap or do not match --since and --until",
    "split": "refused: canary window: traffic_intervals do not show 10/90 on both releases",
    "count": "refused: canary window: candidate requests cannot be counted",
    "volume": "refused: canary window: minimum candidate requests not reached",
    "time": "refused: canary window: minimum time not reached",
}
UNAVAILABLE = {"not_measured": "not_established"}
UNREACHABLE = {"not_measured": "unreachable"}
UNREPORTED = {"not_measured": "not_reported_by_service"}
MISSING = {"not_measured": "not_supplied"}
NOT_APPLICABLE = {"not_measured": "not_applicable"}
MODES = ("uuidv7", "replay-only")
INVALID_HISTORY = "refused: deployment history not established; use the by-name rollback of the runbook"
INVALID_STAGE = "refused: stage record of the candidate invalid"
NO_STAGE = "refused: stage record of the candidate missing"
NO_TRAFFIC = "refused: live traffic not established"
NO_MANIFEST = "refused: the incumbent's manifest not established"
BAD_EVIDENCE = (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError, ArithmeticError, RuntimeError)


def packet_keys(service):
    """Only the website is judged from the platform's request log. For the API that part is an unexpected field."""
    return PACKET_KEYS + (("request_counts",) if service == records.WEBSITE else ())


@dataclass(frozen=True)
class Scope:
    """Independent operator inputs. Neither the packet nor a service response can pick the candidate."""
    service: str
    environment: str
    stage: str
    candidate: tuple[str, str, str]
    records_tree: str
    repository: str
    now: datetime
    since: datetime | None = None
    until: datetime | None = None
    operator_rollback: bool = False
    cohort_setting: str = "off"
    cohort_fixture: str | None = None

    def __post_init__(self):
        if (not isinstance(self.candidate, tuple) or len(self.candidate) != 3
                or not stages.valid_release_identity(self.service, *self.candidate)
                or self.environment not in results.ENVIRONMENTS
                or self.stage not in records.STAGE_PERCENT
                or not isinstance(self.repository, str)
                or not re.fullmatch(r"https://github\.com/[A-Za-z0-9-]{1,39}/qcai-studio", self.repository)
                or instant(self.now) is None or type(self.operator_rollback) is not bool):
            raise ValueError("invalid release scope")


@dataclass
class Context:
    """Trusted history and current observations are separate. An order fault cannot prevent a safe rollback."""
    scope: Scope
    history: list | None = field(default=None, repr=False)
    history_ok: bool = False
    latest_valid: bool = False
    attempt: list = field(default_factory=list, repr=False)
    incumbent: tuple | None = None
    package: object | None = field(default=None, repr=False)
    package_hash: str | None = None
    live: results.Observation | None = None
    health: dict | None = field(default=None, repr=False)
    ready: dict | None = field(default=None, repr=False)
    opening: datetime | None = None
    split_at: datetime | None = None
    full_at: datetime | None = None
    canary_pass: dict | None = field(default=None, repr=False)
    problems: list[str] = field(default_factory=list)

    @property
    def latest(self):
        return self.attempt[-1][1] if self.attempt else None

    @property
    def stage(self):
        return self.latest["services"][0]["stage"] if self.latest else None

    @property
    def current_share(self):
        if self.live and self.live.values.get("service_matches") and self.live.values.get("fresh"):
            return self.live.values["shares"].get(self.scope.candidate[0], 0)
        return None

    @property
    def recorded_share(self):
        return self.stage["candidate"].get("percent") if self.stage else 0


def _identity(side):
    return tuple(side.get(name) for name in ("revision", "commit", "digest")) if isinstance(side, dict) else ()


def _scoped_stages(record, scope):
    entries = record.get("services")
    if record.get("kind") != "deployment" or not isinstance(entries, list):
        return
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("service") != scope.service:
            continue
        stage = entry.get("stage")
        if isinstance(stage, dict) and stage.get("environment") == scope.environment:
            yield stage


def _own_stage(record, scope):
    return next((stage for stage in _scoped_stages(record, scope)
                 if _identity(stage.get("candidate")) == scope.candidate), None)


def _measured_opening(side, service):
    if not isinstance(side, dict):
        return False
    health, ready = side.get("health"), side.get("ready")
    if (not isinstance(health, dict) or not isinstance(ready, dict)
            or health.get("status") != "ok" or ready.get("status") != "ready"
            or health.get("commit") != side.get("commit") or ready.get("commit") != side.get("commit")):
        return False
    if service == "qcai-frontend":
        # This service does not report the API package or corpus.
        return ready.get("api_status") == "ready"
    return (health.get("tutor_submission_keys") in MODES and ready.get("governance_enforced") is True
            and ready.get("source_assets") == ready.get("source_assets_approved")
            and not any(value == UNREPORTED for value in ready.values()))


def _read_attempt(ctx):
    for name, row in ctx.history:
        stage = _own_stage(row, ctx.scope)
        if stage is None:
            continue
        if stage.get("name") == "shadow" and stage.get("outcome") == "passed":
            ctx.attempt.clear()
            ctx.opening = ctx.split_at = ctx.full_at = ctx.canary_pass = None
        ctx.attempt.append((name, row))
        when = instant(row["recorded_utc"])
        if stage["candidate"].get("percent") == records.STAGE_PERCENT["canary"] and ctx.split_at is None:
            ctx.split_at = when
            if (stage.get("name") == "canary" and stage.get("outcome") == "held"
                    and stage.get("reason") == "evidence_missing" and all(
                        stage.get(k) == UNAVAILABLE for k in ("window", "answer_requests", "timely_answer_requests", "slis"))
                    and all(_measured_opening(stage.get(k), ctx.scope.service) for k in records.SIDES)):
                ctx.opening = when
        if stage.get("name") == "canary" and stage.get("outcome") == "passed":
            ctx.canary_pass = stage
        if stage["candidate"].get("percent") == 100 and ctx.full_at is None:
            ctx.full_at = when
    if ctx.latest:
        stage = _own_stage(ctx.latest, ctx.scope)
        # A stage record has exactly one service. Never trust the first row of a multi-service forgery.
        if len(ctx.latest["services"]) != 1:
            ctx.attempt.clear()
            return
        old = _identity(stage.get("incumbent"))
        if len(old) == 3 and stages.valid_release_identity(ctx.scope.service, *old):
            ctx.incumbent = old


def _raw_package(load, major):
    package = load(major)
    if package is None:
        raise ValueError("comparison package unavailable")
    return package.raw


def _read_history(ctx, files, load):
    scope = ctx.scope
    try:
        ctx.history = committed_history(files, scope.records_tree, scope.now)
    except BAD_EVIDENCE:
        ctx.problems.append(INVALID_HISTORY)
        return
    _read_attempt(ctx)
    try:
        records.check_history(ctx.history, package_for_major=lambda n: _raw_package(load, n), repository=scope.repository)
        ctx.history_ok = True
    except BAD_EVIDENCE:
        ctx.problems.append("refused: deployment history inconsistent")
    if ctx.latest is None:
        # A known revision with a different identity cannot use the first-shadow exception.
        if scope.stage == "shadow" and ctx.history_ok:
            revision, commit, digest = scope.candidate
            order = assess_stage_order([row for _, row in ctx.history], service=scope.service,
                                       environment=scope.environment, revision=revision, commit=commit, digest=digest)
            # Stage order checks past candidates. The same revision may have served only as incumbent.
            incumbents = (_identity(stage.get("incumbent")) for _, row in ctx.history
                          for stage in _scoped_stages(row, scope))
            if ("candidate revision has conflicting identity" in order["problems"]
                    or any(old and old[0] == revision and old != scope.candidate for old in incumbents)):
                ctx.problems.append("refused: candidate revision has conflicting identity")
                return
        ctx.problems.append(NO_STAGE)
        return
    try:
        major = records._comparison_major(ctx.stage)
        ctx.package_hash = ctx.stage["comparison_package"]["sha256"]
        package = load(major)
        if (package is not None and package.sha256 == ctx.package_hash
                and package.package_version == ctx.stage["comparison_package"]["version"]):
            ctx.package = package
            records.check_stage_record(ctx.latest, package=package.raw, repository=scope.repository)
            ctx.latest_valid = True
    except BAD_EVIDENCE:
        pass
    if not ctx.latest_valid:
        ctx.problems.append(INVALID_STAGE)


def _read_endpoints(ctx, packet, load, default_package):
    scope = ctx.scope
    snapshot = packet.get("live")
    if not isinstance(snapshot, dict):
        snapshot = {}
    ctx.live = results.read_live(packet.get("live", MISSING), now=scope.now, service=scope.service,
                                  candidate=scope.candidate, incumbent=ctx.incumbent, expected_share=ctx.recorded_share)
    if ctx.live.problem:
        ctx.problems.append(ctx.live.problem)
    revision, commit, digest = scope.candidate
    evidence = {"service_export": snapshot.get("service_export"), "revision_export": snapshot.get("candidate_export"),
                "health": packet.get("health"), "ready": packet.get("ready")}
    origin = stages._candidate_origin(evidence, scope.service, revision, commit)
    if not origin or not stages._revision_matches(evidence["revision_export"], scope.service, revision, digest):
        ctx.problems.append("refused: candidate tag or revision unconfirmed")
    else:
        for key in ("health", "ready"):
            issue = stages._endpoint_problem(evidence[key], key, origin=origin, commit=commit,
                                             revision=revision, service=scope.service)
            if issue:
                ctx.problems.append(issue)
            else:
                setattr(ctx, key, evidence[key]["body"])
    if scope.service == "qcai-api":
        if ctx.health and _mode(ctx.health, commit) is None:
            ctx.problems.append("refused: candidate paid-request mode not recorded")
        if ctx.health and ctx.health.get("environment") != scope.environment:
            ctx.problems.append("refused: /health environment differs")
        if ctx.ready and ctx.ready.get("revision") != revision:
            ctx.problems.append("refused: /ready revision missing")
    if ctx.latest is None:
        if scope.service == "qcai-frontend" and default_package is not None:
            ctx.package, ctx.package_hash = default_package, default_package.sha256
        elif ctx.ready:
            pin = {"version": ctx.ready.get("config_package_version"), "sha256": ctx.ready.get("config_package_sha256")}
            try:
                major = records._comparison_major({"comparison_package": pin})
                ctx.package_hash = pin["sha256"]
                package = load(major)
                if package and package.package_version == pin["version"] and package.sha256 == pin["sha256"]:
                    ctx.package = package
            except BAD_EVIDENCE:
                pass
    if ctx.package is None:
        ctx.problems.append("refused: comparison package not established")
    elif scope.service == "qcai-api" and ctx.ready and (
            ctx.ready.get("config_package_sha256") != ctx.package_hash
            or ctx.ready.get("config_package_version") != ctx.package.package_version):
        ctx.problems.append("refused: /ready comparison package differs")


def context(packet, scope, *, package_for_major, default_package):
    ctx = Context(scope)
    if not isinstance(packet, dict):
        packet = {}
    _read_history(ctx, packet.get("record_files"), package_for_major)
    _read_endpoints(ctx, packet, package_for_major, default_package)
    return ctx


@dataclass(frozen=True)
class Target:
    code: int
    revision: str | None = None
    problem: str | None = None
    warnings: tuple[str, ...] = ()


def _mode(health, commit):
    if isinstance(health, dict) and health.get("status") == "ok" and health.get("commit") == commit:
        mode = health.get("tutor_submission_keys")
        if mode in MODES:
            return mode
    return None


def _last_candidate_mode(ctx):
    current = _mode(ctx.health, ctx.scope.candidate[1])
    if current:
        return current
    if ctx.health and "tutor_submission_keys" in ctx.health:
        return None  # An explicit unrecognised live mode cannot be overwritten by older evidence.
    for _, row in reversed(ctx.history):
        stage = _own_stage(row, ctx.scope)
        if stage is None:
            continue
        health = stage["candidate"].get("health")
        if health == UNREACHABLE or (isinstance(health, dict) and health.get("tutor_submission_keys") == UNREPORTED):
            continue
        return _mode(health, ctx.scope.candidate[1])
    return None


def _share_warnings(ctx):
    if (ctx.latest and ctx.current_share is not None and type(ctx.recorded_share) is int
            and 0 <= ctx.recorded_share <= 100 and ctx.current_share != ctx.recorded_share):
        return [f"warning: live candidate share {ctx.current_share}% differs from recorded {ctx.recorded_share}%"]
    return []


def rollback_target(ctx, manifest):
    """The caller supplies the governed incumbent corpus version and whether it approves a withdrawn item."""
    warnings = _share_warnings(ctx)

    def refuse(reason):
        return Target(4, problem=reason, warnings=tuple(warnings))

    if ctx.current_share is None:
        return refuse(NO_TRAFFIC)
    service = ctx.scope.service
    new = ctx.scope.candidate[0]
    old = ctx.incumbent[0] if ctx.incumbent else None
    others = sorted(r for r, n in ctx.live.values["shares"].items() if n and r not in (new, old))
    if not ctx.current_share:
        # An older zero cannot prove a later recorded split has ended.
        if (ctx.latest and type(ctx.recorded_share) is int and ctx.recorded_share > 0
                and ctx.live.values["observed"] <= instant(ctx.latest["recorded_utc"])):
            return refuse(NO_TRAFFIC)
        if others:
            warnings.append(f"warning: serving revision {others[0]} needs its own deployment record")
        return Target(3, warnings=tuple(warnings))
    if ctx.history is None:
        return refuse(INVALID_HISTORY)
    if not ctx.latest:
        return refuse(NO_STAGE)
    if not ctx.history_ok:
        warnings.append("warning: deployment history contains an invalid record or sequence")
    if others and old:
        return refuse(f"refused: a third revision serves: {others[0]}")
    previous = ctx.live.values["incumbent"]
    if (not previous or not previous["registry_ok"] or not old or previous["revision"] != old
            or previous["digest"] != ctx.incumbent[2]):
        problem = "refused: incumbent revision absent"
        if service == "qcai-frontend":
            problem += "; a full rollback by digest is the operator's (scripts/rollback_by_digest.py)"
            if ctx.recorded_share == 10:
                problem += "; it refuses until a full release is recorded"
        return refuse(problem)
    if service == "qcai-api":
        side = ctx.stage["incumbent"]
        old_mode = _mode(side.get("health"), ctx.incumbent[1])
        if not old_mode:
            return refuse("refused: incumbent paid-request mode not recorded")
        mode = _last_candidate_mode(ctx)
        if not mode:
            return refuse("refused: candidate paid-request mode not recorded")
        if old_mode != mode:
            return refuse(f"refused: incumbent mode {old_mode} differs from the candidate's {mode}")
        ready = side.get("ready")
        if (not isinstance(manifest, tuple) or len(manifest) != 2 or type(manifest[1]) is not bool
                or not isinstance(ready, dict) or not isinstance(manifest[0], str)
                or manifest[0] != ready.get("corpus_version")):
            return refuse(NO_MANIFEST)
        if manifest[1]:
            return refuse("refused: the incumbent's manifest approves a withdrawn item")
    current = ctx.live.values["candidate"]
    if (not ctx.latest_valid or not current or not current["registry_ok"] or current["revision"] != new
            or current["digest"] != ctx.scope.candidate[2]):
        return refuse(INVALID_STAGE)
    return Target(3, revision=old, warnings=tuple(warnings))


@dataclass
class Assessment:
    """Only fixed codes and validated fields can reach the operator."""
    problems: list[str] = field(default_factory=list)
    breached: dict[str, list[str]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    record: dict | None = None
    target: Target | None = None
    signals: set[str] = field(default_factory=set)
    bases: dict[str, set[tuple[str, str]]] = field(default_factory=dict)
    measurements: dict = field(default_factory=lambda: {
        name: UNAVAILABLE for name in ("window", "answer_requests", "timely_answer_requests", "slis")})

    def add(self, reason, *, evidence=None, metric=None):
        self.signals.add(reason)
        if evidence:
            self.bases.setdefault(reason, set()).add(evidence)
        if metric:
            names = self.breached.setdefault(reason, [])
            if metric not in names:
                names.append(metric)

    def hold(self, problem):
        self.add("evidence_missing")
        if problem and problem not in self.problems:
            self.problems.append(problem)

    @property
    def causes(self):
        return [name for name in CAUSES if name in self.signals] or ["checks_passed"]

    @property
    def decision(self):
        if self.signals.intersection(CAUSES[:7]):
            return "rollback"
        return "hold" if self.signals else "promote"


@dataclass
class Export:
    start: datetime | None = None
    end: datetime | None = None
    raw: list = field(default_factory=list, repr=False)
    lines: list = field(default_factory=list, repr=False)
    stops: list = field(default_factory=list, repr=False)
    chart: list = field(default_factory=list, repr=False)
    measured: bool = False
    signal_start: datetime | None = None
    signal_end: datetime | None = None


def _export(packet, ctx, reports, answer):
    """Preserve independently identified events even if the observation denominator is lost."""
    scope = ctx.scope
    data = packet.get("export")
    export = Export()
    if not isinstance(data, dict) or not isinstance(data.get("lines"), list):
        answer.hold("refused: export: lines")
        return export
    try:
        export.start = results._stamp(data.get("since"), "since", scope.now)
        export.end = results._stamp(data.get("until"), "until", scope.now)
        if set(data) != {"since", "until", "lines"} or export.start >= export.end:
            raise ValueError
    except BAD_EVIDENCE:
        answer.hold("refused: export: invalid bounds or fields")
        # An unusable window cannot establish a denominator. Still look for separately timestamped stops.
        export.start = export.end = None
    start = export.start or datetime.min.replace(tzinfo=UTC)
    end = export.end or scope.now
    if scope.now - end > results.HOUR:
        answer.hold("refused: export: stale")
    new = ctx.live.values.get("candidate")
    if not new or start > new["created"] or end <= new["created"]:
        answer.hold("refused: export: candidate lifetime not established")
    if scope.until is not None and export.end and export.end > scope.until:
        answer.warnings.append("warning: service levels after --until are not judged")
    outside = False
    if export.start is not None:
        for line in data["lines"]:
            try:
                stamp = instant(reports.slo_report.normalise(line)["time"])
            except BAD_EVIDENCE:
                continue  # The normal measurement parser rejects malformed lines.
            if stamp is not None and stamp <= scope.now and not start <= stamp < end:
                outside = True
                answer.hold("refused: export: line outside its bounds")
                break
    try:
        export.raw, export.lines = reports._export_lines(data["lines"], start, end, scope.now)
        export.chart = export.stops = export.lines
        export.measured = export.start is not None
    except BAD_EVIDENCE:
        answer.hold("refused: export: inconsistent observations")
    if outside or not export.measured:
        # Keep denominators constrained to the requested window. Independently
        # attributed stops may reach back before it or through the present instant.
        if outside or export.start is None:
            export.signal_start = start = datetime.min.replace(tzinfo=UTC)
            export.signal_end = end = scope.now + timedelta(microseconds=1)
        chart, stops = reports._canary_signals(data["lines"])
        export.chart, _ = reports._chart_lines(chart, ctx.package, since=start, until=end,
                                                candidate=scope.candidate, service=scope.service)
        export.stops, problems = reports._stop_lines(stops, SimpleNamespace(sha256=ctx.package_hash),
                                                      since=start, until=end, candidate=scope.candidate,
                                                      service=scope.service)
        for problem in problems:
            answer.hold("refused: export: " + problem)
    return export


def _cut(lines, start, end):
    return [line for line in lines if (at := instant(line.get("time"))) is None or start <= at < end]


def _chart(packet, ctx, export, start, end, created, answer):
    """Each replay uses the history before its own boundary, including preceding open windows."""
    scope = ctx.scope
    data = packet.get("live")
    evidence = {k: packet.get(k) for k in ("health", "ready", "ranking_rows", "x5_closures")}
    if isinstance(data, dict):
        evidence.update(service_export=data.get("service_export"), revision_export=data.get("candidate_export"))
    evidence.update(history_since=created, history_until=end, earlier_lines=_cut(export.chart, created, start))
    lines = _cut(export.chart, start, end)
    args = dict(service=scope.service, candidate=scope.candidate, since=start, until=end)
    try:
        # The website ranks nothing and reports no package, so it has no chart. An exported alarm still counts.
        chart = ({"decision": "pass", "state": "not_applicable", "problems": [], "stop_the_line": False}
                 if scope.service == records.WEBSITE else assess_cusum(evidence, lines, ctx.package, **args))
    except BAD_EVIDENCE:
        chart = {"decision": "hold", "state": "unreported", "problems": ["chart input invalid"],
                 "stop_the_line": False}
        answer.hold("refused: chart: malformed evidence")
    apply_exported_alarms(chart, lines, ctx.package, **args)
    return chart


def _check_signals(packet, ctx, export, answer):
    scope = ctx.scope
    start = export.signal_start or export.start or datetime.min.replace(tzinfo=UTC)
    end = export.signal_end or export.end or scope.now
    boundary = scope.since if scope.stage == "canary" else end-timedelta(days=1)
    if boundary is None or boundary > end:
        boundary = start
    stops = assess_stop_events(export.stops, SimpleNamespace(sha256=ctx.package_hash), service=scope.service,
                               candidate=scope.candidate, since=start, until=end, hold_since=boundary, require_startup=True)
    for name, count in stops["counts"].items():
        if count:
            answer.add("stop_the_line", evidence=(name, "log_export"))
    for problem in stops["problems"]:
        answer.hold("refused: export: " + problem)
    if ctx.package is None:
        return
    new = ctx.live.values.get("candidate")
    created = new["created"] if new else start
    if created >= end:
        answer.hold("refused: chart: invalid creation time")
        created = start
    if scope.stage == "canary":
        split = min((t for t in (ctx.split_at, scope.since) if t is not None), default=created)
    elif scope.stage == "production":
        split = ctx.full_at or created
    else:
        split = created
    replay_since = scope.since if scope.stage == "canary" else split
    if split >= end or replay_since is None or replay_since >= end:
        answer.hold("refused: chart: invalid window")
        split = replay_since = created
    lifetime = _chart(packet, ctx, export, created, end, created, answer)
    active = _chart(packet, ctx, export, split, end, created, answer)
    window = _chart(packet, ctx, export, replay_since, end, created, answer)
    if any(c["stop_the_line"] for c in (lifetime, active, window)):
        answer.add("stop_the_line", evidence=("sustained_cusum_alarm", "log_export"))
    elif active["decision"] == "rollback" or window["decision"] == "rollback":
        answer.add("cusum_alarm", evidence=("cusum_alarm", "log_export"))
    if (window.get("open_x5_windows") or lifetime.get("open_x5_windows") or
            (scope.stage == "canary" and (window["decision"] == "hold" or window["problems"]))):
        answer.hold("refused: chart: incomplete replay or open X5 window")


def _recorded_part(entry, name):
    """One part of a recorded service. Only an absent part or the exact gap of the tools is a gap. Else it is refused."""
    part = entry.get(name, UNREACHABLE)
    if part == UNREACHABLE:
        return {}
    if not isinstance(part, dict) or "not_measured" in part:
        raise ValueError("recorded part of the API is malformed")
    return part


def _record_environment(entry):
    """The one supported environment that all labels of the record name, None without a label.

    The API reports its setting as written and compares it without case. Any other label, a gap included, does not
    establish an environment.
    """
    parts = [_recorded_part(entry, name) for name in ("stage", "health")]
    labels = [part["environment"] for part in parts if "environment" in part]
    names = {label.lower() if isinstance(label, str) else None for label in labels}
    if labels and (len(names) != 1 or not names <= set(results.ENVIRONMENTS)):
        raise ValueError("environment of the API record not established")
    return names.pop() if names else None


def _recorded_api(entry):
    """The one API commit that the record shows, a split between two revisions, or None if neither is established."""
    shares = observed_shares(entry, "qcai-api")
    if shares is None or not all(records._revision(name, "qcai-api") for name in shares):
        return None
    # One revision has one image. Its tagged routes without a share count here too.
    images = {(row["revision"], row.get("image_digest")) for row in entry["traffic"]
              if row.get("revision") in shares and row.get("image_digest") is not None}
    if len(images) > len({name for name, _ in images}):
        return None
    if len(shares) > 1:
        return results.API_SPLIT
    parts = [_recorded_part(entry, name) for name in ("ready", "health")]
    commits = [part["commit"] for part in parts if part.get("commit", UNREPORTED) != UNREPORTED]
    # Any other value than an absent one must be a full commit, and two answers must agree.
    if any(not isinstance(value, str) or not results.COMMIT.fullmatch(value) for value in commits):
        return None
    return commits[0] if len(set(commits)) == 1 else None


def _api_commit(history, environment):
    """The API release of the newest record and the time of that record. A release of None is unknown.

    An older record never replaces a newest one that shows a split, no commit or no clear environment. Only a record
    that names another supported environment is not used.
    """
    for _, row in reversed(history or []):
        if row.get("kind", "deployment") != "deployment":
            continue
        entries = [entry for entry in row["services"] if entry.get("service") == "qcai-api"]
        if not entries:
            continue
        try:
            entry, = entries
            if _record_environment(entry) not in (None, environment):
                continue
            recorded = instant(row.get("recorded_utc"))
            return (None, None) if recorded is None else (_recorded_api(entry), recorded)
        except BAD_EVIDENCE:
            return None, None
    return None, None


def _external(packet, ctx, export, answer, index, question_set, question_set_sha256):
    scope = ctx.scope
    ci = results.read_main_ci(packet.get("main_ci", MISSING), now=scope.now, repository=scope.repository,
                              commit=scope.candidate[1])
    if ci.values.get("red_candidate"):
        answer.add("stop_the_line", evidence=("red_main", "result"))
    if ci.problem and not (ci.state == "failed" and ci.values.get("red_candidate")):
        answer.hold(ci.problem)
    statement = results.read_operator_statement(
        packet.get("operator_statement", MISSING), now=scope.now, service=scope.service, environment=scope.environment,
        candidate=scope.candidate, index=index, export_start=export.start, export_end=export.end)
    for name in statement.values.get("confirmed", ()):
        answer.add("stop_the_line", evidence=(name, "statement"))
    if statement.problem and not (statement.state == "failed" and statement.values.get("confirmed")):
        answer.hold(statement.problem)
    new = ctx.live.values.get("candidate")
    opened = (ctx.opening if scope.stage == "canary" else ctx.full_at if scope.stage == "production"
              else new["created"] if new else None)
    try:
        api_commit, api_recorded = ((scope.candidate[1], None) if scope.service == "qcai-api"
                                    else _api_commit(ctx.history, scope.environment))
    except BAD_EVIDENCE:
        api_commit = api_recorded = None
    mode = ctx.health.get("claude_tutor", "off") if ctx.health else None
    smoke = results.read_smoke(packet.get("smoke", MISSING), now=scope.now, service=scope.service,
                               environment=scope.environment, stage=scope.stage, candidate=scope.candidate,
                               api_commit=api_commit, api_recorded=api_recorded,
                               # An invalid stage record does not establish the package.
                               package_sha=ctx.package_hash if ctx.latest is None or ctx.latest_valid else None,
                               question_set=question_set, question_set_sha256=question_set_sha256,
                               tutor_mode=mode, opened=opened, since=scope.since, export_end=export.end)
    if smoke.state == "failed":
        answer.add("smoke_failed", evidence=("smoke_failed", "result"))
    elif smoke.problem:
        answer.hold(smoke.problem)
    return statement, smoke


def _split_clock(ctx, export, statement, smoke, routes, answer):
    """This deadline survives changes of the review window within a single canary attempt."""
    if not export.measured or ctx.canary_pass is not None:
        return
    scope = ctx.scope
    start = min((v for v in (ctx.split_at, scope.since) if v is not None), default=None)
    if start is None or export.end - start < records.SAMPLE_DEADLINE:
        return
    if start < export.start:
        answer.hold("refused: export: split start not covered")
        return
    stop = start + records.SAMPLE_DEADLINE
    total = 0
    seen = False
    smoke_known = smoke.state in ("passed", "no_verdict", "failed")
    for line in _cut(export.lines, start, stop):
        payload = line["payload"]
        if payload.get("event") != "http.request":
            continue
        if line["revision"] == "unknown" or instant(line["time"]) is None:
            answer.hold("refused: export: split request attribution missing")
            return
        if line["revision"] != scope.candidate[0]:
            continue
        if (line["commit"] != scope.candidate[1] or not isinstance(payload.get("method"), str) or not payload["method"]
                or not isinstance(payload.get("route"), str) or not payload["route"]):
            answer.hold("refused: export: split request evidence incomplete")
            return
        seen = True
        if payload["method"] == "POST" and payload["route"] in routes:
            if smoke_known and smoke.values["start"] <= instant(line["time"]) <= smoke.values["end"]:
                continue
            total += 1
    if not seen and not statement.values.get("covers"):
        answer.hold("refused: export: split volume unknown")
    elif total < records.MINIMUM_ANSWER_REQUESTS:
        answer.add("sample_deadline", evidence=("sample_deadline", "log_export"))


def _supplement(report, ctx, supplied, privacy):
    """Supply declared outside observations only. The Phase 11 counters always remain authoritative."""
    values = supplied.values.get("rows", {})
    for row in report["revisions"]:
        if row["revision"] == ctx.scope.candidate[0]:
            side = "candidate"
        elif row["revision"] == ctx.incumbent[0]:
            side = "incumbent"
        else:
            continue
        for entry in ctx.package.operations.slo:
            metric = row["slis"][entry.id]
            if metric["computed"]:
                continue
            if entry.source["kind"] == "incident_record":
                value = privacy.get(side)
                observation = {"value": value, "observations": 1} if isinstance(value, str) else None
            else:
                observation = values.get(entry.id, {}).get(side)
            if observation is None:
                continue
            objective = metric["objective"]
            missed = records._metric_missed({"objective": objective}, observation["value"])
            metric.update(computed=True, value=observation["value"], observation_source=entry.source,
                          counts={"observations": observation["observations"]},
                          meets=None if objective["comparator"] == "report_only" else not missed)


def _compare(ctx, export, statement, supplied, reports, answer):
    scope, package = ctx.scope, ctx.package
    report = reports.slo_report.report(export.raw, package, since=scope.since, until=scope.until,
                                      canary=scope.candidate[0], incumbent=ctx.incumbent[0])
    privacy = statement.values.get("privacy", {})
    _supplement(report, ctx, supplied, privacy)
    result = compare_slos(report, package, native_count_fields=reports.native_count_fields(package),
                          service=scope.service, candidate=scope.candidate, incumbent=ctx.incumbent,
                          since=scope.since, until=scope.until, undated=undated_observations(export.lines, package))
    catalogue = {e.id: e for e in package.operations.slo}
    # An unbound revision invalidates its log measurements, not the separately bound observations.
    # Rejudge both sides together. A missing incumbent log must not turn a shared miss into a rollback.
    independent = supplied.values.get("rows", {}) if result["problems"] else {}
    for name in result["rollback_slis"]:
        if name in independent:
            continue
        item = catalogue[name]
        if item.source["kind"] == "incident_record":
            answer.add("stop_the_line", evidence=("privacy_incident", "statement"), metric=name)
        else:
            answer.add("eg_sli_miss" if item.slo_class == "EG" else "ot_sli_miss", metric=name)
    for cause, key in (("shared_ot_miss", "shared_ot_misses"), ("hold_sli_miss", "hold_slis")):
        for name in result[key]:
            if name not in independent:
                answer.add(cause, metric=name)
    if result["not_reported"] or result["problems"]:
        answer.hold("refused: service levels not fully measured")
    if result.get("measurements"):
        values = {}
        for name, row in result["measurements"].items():
            values[name] = {"candidate": row["canary"] or UNAVAILABLE, "incumbent": row["incumbent"] or UNAVAILABLE}
            if catalogue[name].source["kind"] == "incident_record" and privacy:
                values[name] = privacy
        answer.measurements["slis"] = values
    if independent:
        _supplied_only(ctx, supplied, answer)


def _supplied_only(ctx, supplied, answer):
    """A lost denominator removes native measurements, not independent, bound observations."""
    rows = supplied.values.get("rows")
    if not rows:
        return
    measured = answer.measurements["slis"]
    slis = dict(measured) if measured != UNAVAILABLE else {
        item.id: dict.fromkeys(records.SIDES, UNAVAILABLE) for item in ctx.package.operations.slo}
    for entry in ctx.package.operations.slo:
        if entry.id not in rows:
            continue
        pair = rows[entry.id]
        values = {side: pair.get(side, {}).get("value", UNAVAILABLE) for side in records.SIDES}
        slis[entry.id] = values
        objective = {"objective": entry.objective}
        if not records._metric_missed(objective, values["candidate"]):
            continue
        if entry.slo_class == "OT":
            shared = records._metric_missed(objective, values["incumbent"])
            answer.add("shared_ot_miss" if shared else "ot_sli_miss", metric=entry.id)
        elif entry.slo_class == "EG":
            answer.add("eg_sli_miss", metric=entry.id)
        elif entry.slo_class == "plan" or entry.reuses == "v3.slo.escalation_share_max":
            answer.add("hold_sli_miss", metric=entry.id)
    answer.measurements["slis"] = slis


def website_counts(packet, ctx, export):
    scope = ctx.scope
    split = min((at for at in (ctx.split_at, scope.since) if at is not None), default=None)
    return results.read_request_counts(packet.get("request_counts", MISSING), now=scope.now, candidate=scope.candidate,
                                       incumbent=ctx.incumbent, since=scope.since, until=scope.until, split=split,
                                       export_end=export.end)


def _counted(row):
    return row["2xx"] + row["3xx"] + row["5xx"]


def website_share(part, side):
    """Good and counted requests. A line that cannot be read or attributed may only confirm a miss (D-58)."""
    row = part[side]
    unknown = row["unreadable"] + part["unattributed"]
    counted = _counted(row) + unknown
    good = counted - row["5xx"]
    if counted == unknown or (unknown and not records.website_missed(good, counted)):
        return None
    return good, counted


def website_misses(part, answer):
    new, old = (website_share(part, side) for side in records.SIDES)
    if new and records.website_missed(*new):
        shared = old and records.website_missed(*old)
        answer.add("shared_ot_miss" if shared else "ot_sli_miss", metric=records.WEBSITE_REQUESTS)


def _website_levels(ctx, parts, statement, supplied, answer):
    """Two catalogue rows and the request share. Every other row is recorded as not applicable."""
    slis = {entry.id: dict.fromkeys(records.SIDES, NOT_APPLICABLE) for entry in ctx.package.operations.slo}
    slis.update({name: dict.fromkeys(records.SIDES, UNAVAILABLE) for name in records.WEBSITE_SLIS})
    privacy = statement.values.get("privacy")
    if privacy:
        # A confirmed incident of the candidate is already a stop through the statement.
        slis["privacy-incidents"] = privacy
    shares = {side: website_share(parts["window"], side) if parts else None for side in records.SIDES}
    slis[records.WEBSITE_REQUESTS] = {side: f"{share[0]}/{share[1]}" if share else UNAVAILABLE
                                      for side, share in shares.items()}
    answer.measurements["slis"] = slis
    _supplied_only(ctx, supplied, answer)
    if parts:
        website_misses(parts["window"], answer)
    measured = answer.measurements["slis"]
    if any(not isinstance(value, str) for name in (*records.WEBSITE_SLIS, records.WEBSITE_REQUESTS)
           for value in measured[name].values()):
        answer.hold("refused: service levels not fully measured")


def _website_split(split, export, answer):
    """Seven days after the split the sample is full or the attempt ends. A later window cannot reset this."""
    start = instant(split["since"])
    if export.end - start < records.SAMPLE_DEADLINE:
        return
    row = split["candidate"]
    counted = _counted(row)
    if counted >= records.MINIMUM_ANSWER_REQUESTS:
        return
    # Lines may be missing after a long silence, so a small count proves no shortage. An empty log is one silence.
    if (split["unattributed"] or counted + row["unreadable"] >= records.MINIMUM_ANSWER_REQUESTS
            or split["longest_silence_s"] > results.SILENCE_LIMIT_S):
        answer.hold("refused: request_counts: split volume unknown")
    else:
        answer.add("sample_deadline", evidence=("sample_deadline", "log_export"))


def _website_sample(parts):
    """The candidate's requests in the window and in its first seven days, or nothing if the volume is unknown."""
    window, timely = parts["window"], parts["window_timely"]
    row = window["candidate"]
    if window["unattributed"] or (row["unreadable"] and website_share(window, "candidate") is None):
        return None
    total, early = (_counted(part["candidate"]) + part["candidate"]["unreadable"] for part in (window, timely))
    if early < records.MINIMUM_ANSWER_REQUESTS and timely["longest_silence_s"] > results.SILENCE_LIMIT_S:
        return None
    return total, early


def _website_window(packet, ctx, export, statement, answer):
    scope = ctx.scope
    counts = website_counts(packet, ctx, export)
    if counts.problem:
        answer.hold(counts.problem)
    supplied = results.read_supplied_slis(packet.get("supplied_slis", MISSING), package=ctx.package,
                                          now=scope.now, candidate=scope.candidate, incumbent=ctx.incumbent,
                                          since=scope.since, until=scope.until, names=results.WEBSITE_SUPPLIED)
    if supplied.problem:
        answer.hold(supplied.problem)
    parts = counts.values.get("parts")
    if ctx.package:
        _website_levels(ctx, parts, statement, supplied, answer)
    if parts and ctx.canary_pass is None:
        _website_split(parts["split"], export, answer)
    fault = split_fault(packet.get("traffic_intervals"), service=scope.service, candidate=scope.candidate,
                        incumbent=ctx.incumbent, since=scope.since, until=scope.until)
    sample = _website_sample(parts) if parts else None
    if fault or sample is None:
        answer.hold(WINDOW_PROBLEMS[fault or "count"])
        return
    total, timely = sample
    answer.measurements.update(window={"since": _utc(scope.since), "until": _utc(scope.until)},
                               answer_requests=total, timely_answer_requests=timely)
    elapsed = scope.until - scope.since
    enough = timely >= records.MINIMUM_ANSWER_REQUESTS
    if elapsed >= records.SAMPLE_DEADLINE and not enough and ctx.canary_pass is None:
        answer.add("sample_deadline", evidence=("sample_deadline", "log_export"))
    elif "sample_deadline" not in answer.signals:
        if not enough:
            answer.hold(WINDOW_PROBLEMS["volume"])
        if elapsed < records.MINIMUM_SOAK:
            answer.hold(WINDOW_PROBLEMS["time"])


def _window(packet, ctx, export, statement, smoke, reports, answer):
    scope = ctx.scope
    if ctx.opening is None:
        answer.hold("refused: opening record missing")
    if scope.service == records.WEBSITE:
        _website_window(packet, ctx, export, statement, answer)
        return
    routes = reports.slo_report.ANSWER_ROUTES
    _split_clock(ctx, export, statement, smoke, routes, answer)
    supplied = results.read_supplied_slis(packet.get("supplied_slis", MISSING), package=ctx.package,
                                          now=scope.now, candidate=scope.candidate, incumbent=ctx.incumbent,
                                          since=scope.since, until=scope.until)
    if supplied.problem:
        answer.hold(supplied.problem)
    if (not export.measured or not ctx.incumbent or scope.since is None or scope.until is None
            or not export.start <= scope.since < scope.until <= export.end):
        answer.hold("refused: export: observation window not established")
        _supplied_only(ctx, supplied, answer)
        return
    if ctx.package:
        try:
            _compare(ctx, export, statement, supplied, reports, answer)
        except BAD_EVIDENCE:
            answer.hold("refused: service level report malformed")
            _supplied_only(ctx, supplied, answer)
    soak = assess_soak(export.lines, packet.get("traffic_intervals"), answer_routes=routes, now=scope.now,
                       service=scope.service, candidate=scope.candidate, incumbent=ctx.incumbent,
                       since=scope.since, until=scope.until)
    if soak["answer_requests"] is not None:
        answer.measurements.update(window={"since": _utc(scope.since), "until": _utc(scope.until)},
                                   answer_requests=soak["answer_requests"],
                                   timely_answer_requests=soak["timely_answer_requests"])
    if soak["decision"] == "rollback" and ctx.canary_pass is None:
        answer.add("sample_deadline", evidence=("sample_deadline", "log_export"))
    elif soak["decision"] != "pass":
        # The split can expire before this window reaches seven days. Waiting then cannot help.
        for part in soak["failed"] or ["count"]:
            if part not in ("volume", "time") or "sample_deadline" not in answer.signals:
                answer.hold(WINDOW_PROBLEMS[part])


def _utc(value):
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _record_reason(stage, answer, package, now):
    cause = answer.causes[0]
    if stage["name"] not in ("canary", "production") or cause in records.EXTERNAL_STOPS:
        return cause
    catalogue = {row["id"]: row for row in package.raw["operations"]["slo"]["entries"]}
    actual = records._replay(stage, catalogue, now)
    if answer.decision == "rollback":
        return actual if actual in records.ROLLBACK_ORDER else "operator_decision"
    if answer.decision == "hold":
        return actual if actual in records.HOLD_ORDER else "operator_decision"
    return "checks_passed"


def _record_basis(answer, reason):
    pairs = set(answer.bases.get(reason, ()))
    if reason == "operator_decision" and answer.decision == "rollback":
        pairs.update(answer.bases.get("sample_deadline", ()))
    return [{"trigger": name, "basis": basis} for name, basis in sorted(pairs)]


def _trial_stage(ctx, answer, *, omit_window=False):
    scope = ctx.scope
    stage = deepcopy(ctx.stage)
    name = "production" if ctx.canary_pass is not None else scope.stage
    stage.update(name=name, outcome={"rollback": "rolled_back", "promote": "passed", "hold": "held"}[answer.decision])
    stage.pop("cohort", None)
    if name == "opt-in-cohort":
        stage["cohort"] = cohort_observation(scope.environment, scope.cohort_setting, scope.cohort_fixture)
    share = (0 if answer.decision == "rollback" else ctx.current_share if answer.decision == "hold"
             else records.STAGE_PERCENT[name])
    new, old = stage["candidate"], stage["incumbent"]
    new["percent"], old["percent"] = share, 100-share
    if name in ("canary", "production"):
        if scope.stage == "production" and ctx.canary_pass:
            stage.update({key: ctx.canary_pass[key] for key in answer.measurements})
        else:
            stage.update(answer.measurements)
        if omit_window:
            stage.update(window=UNAVAILABLE, answer_requests=UNAVAILABLE, timely_answer_requests=UNAVAILABLE)
    if ctx.health is None or ctx.ready is None:
        if answer.decision == "promote":
            raise records.StageRefused("endpoint evidence missing")
    for endpoint in ("health", "ready"):
        actual = getattr(ctx, endpoint)
        if actual is None:
            new[endpoint] = UNREACHABLE
            continue
        if endpoint == "health":
            keys = ("status", "commit", "tutor_submission_keys", "claude_tutor") if scope.service == "qcai-api" else ("status", "commit")
            new[endpoint] = {key: actual[key] for key in keys if key in actual}
            if scope.service == "qcai-api":
                new[endpoint].setdefault("tutor_submission_keys", UNREPORTED)
        elif scope.service == "qcai-api":
            keys = ("status", "revision", "commit", "config_package_version", "config_package_sha256",
                    "corpus_version", "asset_source", "governance_enforced", "source_assets", "source_assets_approved")
            new[endpoint] = {key: actual.get(key, UNREPORTED) for key in keys}
        else:
            new[endpoint] = {"status": actual["status"], "commit": actual["commit"], "revision": new["revision"],
                             "api_status": actual["api_status"], "config_package_sha256": UNREPORTED,
                             "corpus_version": UNREPORTED}
    stage["reason"] = _record_reason(stage, answer, ctx.package, scope.now)
    stage["stop_basis"] = _record_basis(answer, stage["reason"])
    return stage


def _trial(ctx, answer, load, *, omit_window=False):
    """Rebuild an in-memory observation and append only to a copy of the committed sequence."""
    stage = _trial_stage(ctx, answer, omit_window=omit_window)
    previous = ctx.latest
    entry = previous["services"][0]
    primary = stage["candidate"] if stage["candidate"]["percent"] == 100 else stage["incumbent"]
    observed = {key: previous[key] for key in ("project", "region", "backup_id", "sbom_ci_run")}
    observed.update({key: entry[key] for key in ("public_url", "run_url", "sbom_digest")})
    seen = ctx.live.values
    rows = []
    for key in records.SIDES:
        side = stage[key]
        live = seen[key]
        if (not live or live["revision"] != side["revision"] or live["digest"] != side["digest"]
                or not live["registry_ok"]):
            raise records.StageRefused("release identity unavailable")
        rows.append({"revision": side["revision"], "percent": side["percent"], "latest_revision": False,
                     "tag": None, "created_utc": live["created"].isoformat().replace("+00:00", "Z"),
                     "image_digest": f"{stages.IMAGE_REGISTRY}/{stage['service']}@{side['digest']}"})
    when = _utc(ctx.scope.now)
    observed.update(recorded_utc=when, traffic=rows, commit=primary["commit"],
                    health=primary["health"], ready=primary["ready"])
    candidate = records.build_stage_record(stage, observed, package=ctx.package.raw, repository=ctx.scope.repository)
    name = when.replace(":", "") + ".json"
    if name <= ctx.history[-1][0] or instant(ctx.history[-1][1]["recorded_utc"]) >= instant(when):
        raise records.StageRefused("trial timestamp is not later than committed history")
    records.check_history([*ctx.history, (name, candidate)], package_for_major=lambda n: _raw_package(load, n),
                          repository=ctx.scope.repository)
    result = {k: v for k, v in stage.items() if k not in ("service", "environment", "incumbent", "candidate")}
    result.update(share=stage["candidate"]["percent"], incumbent=stage["incumbent"]["revision"])
    return result


def _first_shadow(ctx):
    return ctx.scope.stage == "shadow" and ctx.history_ok and ctx.latest is None and ctx.current_share == 0


def _record_decision(ctx, answer, load):
    if answer.target and answer.target.code == 4:
        return  # No safe command, so there are no resulting shares to record.
    if answer.decision == "promote" and _first_shadow(ctx):
        answer.warnings.append("warning: no stage record of the candidate; write the first shadow record by the runbook")
        return
    if ((ctx.scope.stage == "production" and answer.decision != "rollback")
            or (ctx.scope.stage != "canary" and answer.decision == "hold")):
        return
    if not ctx.latest_valid or ctx.current_share is None or not ctx.incumbent:
        answer.hold("refused: trial record unavailable")
        return
    if any(share and name not in (ctx.scope.candidate[0], ctx.incumbent[0])
           for name, share in ctx.live.values["shares"].items()):
        answer.hold("refused: trial record includes a third revision")
        return
    for omit in (False, True):
        try:
            answer.record = _trial(ctx, answer, load, omit_window=omit)
            return
        except BAD_EVIDENCE as exc:
            # Only the two closed validators expose diagnostics. A failed
            # second attempt supplies its own refusal, never the first one's.
            if answer.decision != "rollback" or omit:
                if type(exc) in (records.StageRefused, OrderRefused):
                    answer.hold("refused: trial record: " + str(exc))
                else:
                    answer.hold("refused: trial record inconsistent with stage evidence or history")
                return


def decide(packet, scope, *, reports, package_for_major, default_package, question_set, index, manifest,
           question_set_sha256=None):
    """Combine independent conditions without allowing missing measurements to suppress a known stop."""
    ctx = context(packet, scope, package_for_major=package_for_major, default_package=default_package)
    answer = Assessment()
    if not isinstance(packet, dict):
        packet = {}
    keys = packet_keys(scope.service)
    if set(packet) - set(keys):
        answer.hold("refused: packet: unexpected field")
    for name in keys:
        if name not in packet:
            answer.hold(f"refused: packet: missing {name}")
    for problem in ctx.problems:
        if problem != NO_STAGE or not _first_shadow(ctx):
            answer.hold(problem)
    if scope.stage == "opt-in-cohort":
        cohort = cohort_observation(scope.environment, scope.cohort_setting, scope.cohort_fixture)
        if cohort["disposition"] == "held":
            answer.hold("refused: cohort held: " + cohort["reason"])
    for name in ("ranking_rows", "x5_closures"):
        rows = packet.get(name)
        if (not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows)
                or (rows and ctx.ready and ctx.ready.get("ranking_mode") == "off")):
            answer.hold(f"refused: {name}: inconsistent chart evidence")
    if scope.operator_rollback:
        answer.add("operator_decision", evidence=("operator_decision", "operator"))
    if ctx.current_share != records.STAGE_PERCENT[scope.stage]:
        answer.hold("refused: live share differs from stage")
    if scope.stage == "production" and (ctx.full_at is None or ctx.canary_pass is None):
        answer.hold("refused: no committed promotion")
    export = _export(packet, ctx, reports, answer)
    statement, smoke = _external(packet, ctx, export, answer, index, question_set, question_set_sha256)
    try:
        _check_signals(packet, ctx, export, answer)
    except BAD_EVIDENCE:
        answer.hold("refused: export: signal evidence malformed")
    if scope.stage == "canary":
        try:
            _window(packet, ctx, export, statement, smoke, reports, answer)
        except BAD_EVIDENCE:
            answer.hold("refused: export: window evidence malformed")
    if answer.decision == "rollback":
        answer.target = rollback_target(ctx, manifest)
        answer.warnings.extend(answer.target.warnings)
        if answer.target.problem:
            answer.problems.append(answer.target.problem)
    else:
        answer.warnings.extend(_share_warnings(ctx))
    _record_decision(ctx, answer, package_for_major)
    return answer
