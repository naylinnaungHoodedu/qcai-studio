"""Offline admission above shadow (PD-252). Compute every applicable condition independently.

The reader is deliberately separate from rollback. A blocked promotion can never block the
operator's way back. Only the CLI can render a command, and only from an admitted result.
"""

from dataclasses import dataclass, field, replace
from fractions import Fraction

from app.services.rollout import decision, recommission_gate, records, results, stages
from app.services.rollout.cohort import cohort_observation
from app.services.rollout.provenance import stage_provenance_problems
from app.services.rollout.rollback_freeze import PROTECTED_STAGES, assess_freeze
from app.services.rollout.schema_window import check_schema_window
from app.services.rollout.stage_order import STAGES, assess_stage_order
from app.services.rollout.triggers import ENVIRONMENT_SLIS, compare_slos, environment_events, instant
from app.services.rollout.tutor_policy import assess_tutor_policy


CONDITIONS = ("main_ci", "tagged_health_ready", "build_provenance", "image_scan", "restore_drill", "recommission",
              "schema_window", "slo_catalogue", "escalation_share", "no_open_stop", "rollback_freeze")
REPORTS = ("provenance", "record_kind", "image_scan", "recommission", "restore_drill", "mixed_ledger", "tutor_policy")
EXIT_REQUIRED = "refused: ROLLOUT_CONTROLLER needs the verified Phase 12 exit (DI-400)"
NO_TAG = "refused: incumbent has no tag"
NO_SHARE = "refused: escalation share not reported"
HIGH_SHARE = "refused: escalation share above 10%"


@dataclass
class Admission:
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    failed_conditions: list[str] = field(default_factory=list)
    signals: set[str] = field(default_factory=set)
    breached: dict = field(default_factory=dict)
    incumbent: str | None = None
    record: dict | None = None

    @property
    def decision(self):
        return "refused" if self.problems else "admitted"

    @property
    def causes(self):
        return [name for name in decision.CAUSES if name in self.signals] or ["checks_passed"]

    def refuse(self, reason, condition=None):
        if condition is not None and condition not in self.failed_conditions:
            self.failed_conditions.append(condition)
        if reason not in self.problems:
            self.problems.append(reason)
        self.signals.add("evidence_missing")


def shadow(environment, package):
    """Only this check precedes the deployment tool's independent gate."""
    answer = Admission()
    policy = package.raw.get("flag_policy") if package is not None else None
    if environment != "development" and (not isinstance(policy, dict) or policy.get("phase12_exit_passed") is not True):
        answer.refuse(EXIT_REQUIRED)
    return answer


def _parts(packet, scope, answer):
    expected = decision.packet_keys(scope.service) + REPORTS
    if scope.service == "qcai-api":
        expected += ("incumbent_ready",)
    if set(packet) - set(expected):
        answer.refuse("refused: packet: unexpected field")
    for key in expected:
        if key not in packet:
            answer.refuse("refused: packet: missing " + key)


def _order(ctx, requested, answer):
    scope = ctx.scope
    if not ctx.history_ok:
        answer.refuse("refused: stage order not established")
        return
    deployments = [r for _, r in ctx.history if r.get("kind", "deployment") == "deployment"]
    order = assess_stage_order(deployments, service=scope.service, environment=scope.environment,
                               revision=scope.candidate[0], commit=scope.candidate[1], digest=scope.candidate[2],
                               requested=requested)
    for problem in order["problems"]:
        answer.refuse("refused: " + problem)
    # A recent snapshot may still describe an earlier state of this attempt.
    observed = ctx.live.values.get("observed")
    if ctx.latest and observed and observed < instant(ctx.latest["recorded_utc"]):
        ctx.live.mark("stale", "observed_utc")
        answer.refuse(ctx.live.problem)
    expected = records.STAGE_PERCENT[scope.stage]
    if ctx.current_share != expected or ctx.recorded_share != expected:
        answer.refuse("refused: live share differs from stage")


def _build(data, ctx, answer, scanners):
    scope = ctx.scope
    _, commit, digest = scope.candidate
    ci = results.read_main_ci(data.get("main_ci", decision.MISSING), now=scope.now,
                              repository=scope.repository, commit=commit)
    if ci.problem:
        answer.refuse(ci.problem, "main_ci")

    for problem in ctx.problems:
        answer.refuse(problem, "tagged_health_ready" if problem.startswith(("refused: /", "refused: candidate ")) else None)
    if not ctx.health or not ctx.ready:
        answer.refuse("refused: tagged endpoints not established", "tagged_health_ready")

    provenance = stage_provenance_problems(data.get("provenance"), record_kind=data.get("record_kind"),
                                           commit=commit, digest=digest, repository=scope.repository)
    if provenance:
        answer.refuse("refused: OD-3 / unbound provenance", "build_provenance")
        for problem in provenance:
            answer.refuse(problem, "build_provenance")

    scan = results.read_image_scan(data.get("image_scan", decision.MISSING), now=scope.now,
                                   environment=scope.environment, service=scope.service, digest=digest, scanners=scanners)
    if scan.problem:
        answer.refuse("refused: OD-3", "image_scan")
        answer.refuse(scan.problem, "image_scan")
    return ci


def _last_production(ctx):
    for _, row in reversed(ctx.history or []):
        for stage in decision._scoped_stages(row, ctx.scope):
            if stage.get("name") == "production" and stage.get("outcome") == "passed":
                return instant(row.get("recorded_utc"))
    return None


def _restore_and_schema(data, ctx, answer, schema, ci):
    sources, pins = schema or ({}, {})
    if ctx.scope.environment == "development":
        if ci.problem:
            answer.refuse("refused: restore drill requires green main CI in development", "restore_drill")
    else:
        operations = ctx.package.operations if ctx.package else None
        if not ctx.history_ok:
            answer.refuse("refused: last production record not established", "restore_drill")
        drill = results.read_restore_drill(data.get("restore_drill", decision.MISSING), now=ctx.scope.now,
                                           incumbent_head=pins.get("incumbent"),
                                           last_release=_last_production(ctx) if ctx.history_ok else None,
                                           dr=operations.dr if operations else None)
        if drill.state == "missing":
            answer.refuse("refused: restore-drill record missing (DI-154)", "restore_drill")
        elif drill.problem:
            answer.refuse(drill.problem, "restore_drill")

    if not all(pins.get(field) for field in ("candidate", "candidate_fingerprint", "incumbent", "incumbent_fingerprint")):
        answer.refuse("refused: migration history could not be read", "schema_window")
    else:
        for problem in check_schema_window(sources, **pins)["problems"]:
            answer.refuse("refused: " + problem, "schema_window")


def _incumbent_ready(data, ctx, answer):
    if not ctx.incumbent or ctx.live.values.get("service_matches") is not True:
        return None
    revision, commit, _ = ctx.incumbent
    live = data.get("live")
    rows = live["service_export"]["status"]["traffic"]
    origins = {row["url"] for row in rows if row["revisionName"] == revision and "url" in row
               and records.valid_stage_tag(row.get("tag"), commit)}
    if not origins:
        answer.refuse(NO_TAG, "recommission")
    proof = data.get("incumbent_ready")
    if (not isinstance(proof, dict) or set(proof) != {"url", "http_status", "body"}
            or not any(proof["url"] == origin + "/ready" for origin in origins)
            or type(proof["http_status"]) is not int or proof["http_status"] != 200):
        return None
    return proof["body"]


def _measured(side, ready, identity):
    if not isinstance(ready, dict) or not identity or not side or ready.get("status") != "ready":
        return None
    if ready.get("revision") != identity[0] or ready.get("commit") != identity[1]:
        return None
    recorded = side.get("ready")
    if not isinstance(recorded, dict) or not all(
            isinstance(ready.get(k), str) and ready[k] == recorded.get(k)
            for k in ("config_package_sha256", "corpus_version")):
        return None
    return (*identity, ready["config_package_sha256"], ready["corpus_version"],
            ready.get("retrieval_gate"), ready.get("threshold_version"))


@dataclass(frozen=True)
class MeasuredPair:
    candidate: tuple | None
    incumbent: tuple | None
    tutor_mode: str | None
    ranking_mode: str | None
    binding: recommission_gate.Binding

    def judge(self, report, scope, answer):
        observed = results.read_recommission(report, now=scope.now, service=scope.service,
                                              environment=scope.environment, candidate=self.candidate,
                                              incumbent=self.incumbent, tutor_mode=self.tutor_mode,
                                              ranking_mode=self.ranking_mode, binding=self.binding)
        if observed.problem:
            answer.refuse(observed.problem, "recommission")
        if self.binding.required and self.binding.required.shortfall:
            answer.refuse(recommission_gate.SHORT_SET, "recommission")
        if self.tutor_mode == "grounded":
            answer.warnings.append(recommission_gate.TUTOR_WARNING)


def _incumbent_package(ready, package_for_major):
    if not isinstance(ready, dict):
        return None
    pin = {"version": ready.get("config_package_version"), "sha256": ready.get("config_package_sha256")}
    try:
        major = records._comparison_major({"comparison_package": pin})
        package = package_for_major(major)
        if package and package.package_version == pin["version"] and package.sha256 == pin["sha256"]:
            return package
    except decision.BAD_EVIDENCE:
        pass
    return None


def measure_pair(data, ctx, answer, *, files, package_for_major, ci):
    """Bind both tools to the same measured pair, independently of the requested stage and report."""
    scope = ctx.scope
    stage = ctx.stage if ctx.latest_valid else {}
    old_ready = _incumbent_ready(data, ctx, answer)
    new = _measured(stage.get("candidate"), ctx.ready, scope.candidate)
    old = _measured(stage.get("incumbent"), old_ready, ctx.incumbent)
    ready = ctx.ready or {}
    package = ctx.package if ctx.package and ctx.package.package_version == ready.get("config_package_version") else None
    previous = _incumbent_package(old_ready, package_for_major) if old else None
    binding = recommission_gate.bind(candidate=new, incumbent=old, package=package, previous=previous,
                                     environment=scope.environment, gateway=ready.get("model_gateway"),
                                     ci_passed=ci.state == "passed", files=files)
    # /health emits claude_tutor only while grounded. An absent endpoint is never an observation of off.
    mode = ctx.health.get("claude_tutor", "off") if ctx.health else None
    return MeasuredPair(new, old, mode, ready.get("ranking_mode"), binding), old_ready


def _recommission(data, ctx, answer, requested, *, files, package_for_major, ci):
    pair, old_ready = measure_pair(data, ctx, answer, files=files, package_for_major=package_for_major, ci=ci)
    if requested == "canary" and isinstance(old_ready, dict):
        served, approved = old_ready.get("source_assets"), old_ready.get("source_assets_approved")
        if (old_ready.get("governance_enforced") is not True or type(served) is not int
                or type(approved) is not int or served < 0 or served != approved):
            answer.refuse("refused: incumbent /ready service checks failed", "tagged_health_ready")
    pair.judge(data.get("recommission", decision.MISSING), ctx.scope, answer)


def _mixed_ledger(data, ctx, answer):
    # The rehearsal binds to historical package hashes. Losing today's /ready measurement
    # must not also hide a failed rehearsal or create an equal-commit exemption.
    if ctx.latest_valid and ctx.incumbent and ctx.incumbent[1] == ctx.scope.candidate[1]:
        return

    def release(name):
        if not ctx.latest_valid:
            return None
        side = ctx.stage[name]
        package = side["ready"].get("config_package_sha256")
        return (side["commit"], package) if isinstance(package, str) else None

    ledger = results.read_mixed_ledger(data.get("mixed_ledger", decision.MISSING), now=ctx.scope.now,
                                       candidate=release("candidate"), incumbent=release("incumbent"))
    if ledger.problem:
        answer.refuse(ledger.problem)


def _escalation(data, ctx, answer):
    scope = ctx.scope
    report = results.read_supplied_slis(data.get("supplied_slis", decision.MISSING), now=scope.now,
                                        candidate=scope.candidate, incumbent=ctx.incumbent, package=ctx.package,
                                        since=scope.since, until=scope.until, before_canary=scope.stage != "canary")
    if report.problem:
        answer.refuse(report.problem, "escalation_share")
    if report.state not in ("passed", "no_verdict"):
        if report.state == "missing" and report.field == "supplied_slis":
            answer.refuse(NO_SHARE, "escalation_share")
        return
    pair = report.values.get("rows", {}).get("escalation-share", {})
    for side in records.SIDES:
        if side not in pair:
            answer.refuse(NO_SHARE, "escalation_share")
        elif Fraction(pair[side]["value"]) > Fraction(1, 10):
            answer.refuse(HIGH_SHARE, "escalation_share")


def _grounded(data, ctx, answer):
    scope = ctx.scope
    modes = []
    # A retry does not erase an earlier grounded observation of this candidate.
    for _, row in ctx.history or ():
        stage = decision._own_stage(row, scope)
        if stage is None:
            continue
        for name in records.SIDES:
            side = stage.get(name)
            health = side.get("health") if isinstance(side, dict) else None
            if isinstance(health, dict) and health.get("status") == "ok":
                modes.append(health.get("claude_tutor", "off"))
    status = assess_tutor_policy({"health": data.get("health"), "recorded_tutor_modes": modes,
                                  "tutor_policy": data.get("tutor_policy")},
                                 revision=scope.candidate[0], utc_day=scope.now.date())
    for problem in status["problems"]:
        answer.refuse(problem)


def _after_window(ctx, export, reports, signals):
    """A quiet interval is allowed. A lost observation is different from silence (D-59)."""
    scope = ctx.scope
    if not (ctx.package and ctx.incumbent and export.measured and scope.until and export.end > scope.until):
        return
    signals.warnings.append("warning: outside service levels after --until await the next report")
    new, old = scope.candidate, ctx.incumbent
    report = reports.slo_report.report(export.raw, ctx.package, since=scope.until, until=export.end,
                                      canary=new[0], incumbent=old[0])
    assessment = compare_slos(report, ctx.package, native_count_fields=reports.native_count_fields(ctx.package),
                              service=scope.service, candidate=new, incumbent=old, since=scope.until, until=export.end)
    # compare_slos expects a complete window. Here only rows with an actual sample are required.
    expected = {new[0]: new[1], old[0]: old[1]}
    events = environment_events(ctx.package)
    for line in export.lines:
        when = instant(line["time"])
        if line["revision"] == "unknown" and when is not None and scope.until <= when < export.end:
            event = line["payload"].get("event")
            if not isinstance(event, str) or event not in events:
                signals.hold("refused: revision after --until not established")
    for row in report["revisions"]:
        revision = row["revision"]
        if revision == "unknown":
            if any(row["slis"][name].get("counts", {}).get("unreadable") for name in ENVIRONMENT_SLIS):
                signals.hold("refused: unreadable native measurements after --until")
            continue
        if revision not in expected:
            continue
        if row["commits"] != [expected[revision]]:
            signals.hold("refused: revision after --until not established")
            continue
        label = "canary" if row["revision"] == new[0] else "incumbent"
        for name in assessment["not_reported"].get(label, ()):
            if name in ENVIRONMENT_SLIS:
                continue
            metric = row["slis"][name]
            if metric.get("counts", {}).get("unreadable") or metric.get("value") is not None:
                signals.hold("refused: unreadable native measurements after --until")
    catalogue = {entry.id: entry.slo_class for entry in ctx.package.operations.slo}
    for name in assessment["rollback_slis"]:
        signals.add("eg_sli_miss" if catalogue[name] == "EG" else "ot_sli_miss", metric=name)
    for name in assessment["shared_ot_misses"]:
        signals.add("shared_ot_miss", metric=name)
    for name in assessment["hold_slis"]:
        signals.add("hold_sli_miss", metric=name)


def _after_website(data, ctx, export, signals):
    """The same rule for the website, from the part of its request counts that follows --until."""
    parts = decision.website_counts(data, ctx, export).values.get("parts")
    if not parts or not export.end > ctx.scope.until:
        return
    signals.warnings.append("warning: outside service levels after --until await the next report")
    after = parts["after"]
    if after["other_revisions"] or after["unattributed"] or any(after[side]["unreadable"] for side in records.SIDES):
        signals.hold("refused: request counts after --until not established")
    decision.website_misses(after, signals)


def _signals(data, ctx, answer, reports, index, question_set, question_set_sha256):
    signals = decision.Assessment()
    for name in ("ranking_rows", "x5_closures"):
        rows = data.get(name)
        if (not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows)
                or (rows and ctx.ready and ctx.ready.get("ranking_mode") == "off")):
            signals.hold(f"refused: {name}: inconsistent chart evidence")
    export = decision._export(data, ctx, reports, signals)
    # The P1 warning applies to --decide. Admission separately measures the tail below.
    signals.warnings.clear()
    statement, smoke = decision._external(data, ctx, export, signals, index, question_set, question_set_sha256)
    if smoke.problem:
        answer.refuse(smoke.problem, "no_open_stop")
    if statement.problem:
        answer.refuse(statement.problem, "no_open_stop")
    try:
        decision._check_signals(data, ctx, export, signals)
    except decision.BAD_EVIDENCE:
        signals.hold("refused: export: signal evidence malformed")
    if ctx.scope.stage == "canary":
        try:
            decision._window(data, ctx, export, statement, smoke, reports, signals)
            if ctx.scope.service == records.WEBSITE:
                _after_website(data, ctx, export, signals)
            else:
                _after_window(ctx, export, reports, signals)
        except decision.BAD_EVIDENCE:
            signals.hold("refused: export: window evidence malformed")
    for trigger, _ in sorted(signals.bases.get("stop_the_line", ())):
        answer.refuse("refused: stop: " + trigger, "no_open_stop")
    for cause in signals.causes:
        if cause not in ("checks_passed", "evidence_missing", "stop_the_line", "smoke_failed"):
            answer.refuse("refused: " + cause, "no_open_stop")
    for problem in signals.problems:
        answer.refuse(problem, "no_open_stop")
    answer.signals.update(signals.signals)
    answer.breached = signals.breached
    answer.warnings.extend(signals.warnings)
    return signals


def _freeze(ctx, requested, answer):
    if requested not in PROTECTED_STAGES:
        return
    if not ctx.history_ok:
        answer.refuse("refused: rollback freeze not established", "rollback_freeze")
        return
    try:
        frozen = assess_freeze(ctx.history, ctx.scope.service)
    except decision.BAD_EVIDENCE:
        answer.refuse("refused: rollback freeze not established", "rollback_freeze")
        return
    for problem in frozen["problems"]:
        answer.refuse("refused: " + problem, "rollback_freeze")


def _prospective_split(ctx):
    """A trial has its own traffic snapshot. The live 0% must not short-circuit the rollback test."""
    new, old = ctx.scope.candidate[0], ctx.incumbent[0]
    share = records.STAGE_PERCENT["canary"]
    shares = {**ctx.live.values["shares"], new: share, old: 100-share}
    return replace(ctx, scope=replace(ctx.scope, stage="canary"),
                   live=replace(ctx.live, values={**ctx.live.values, "shares": shares}))


@dataclass
class _CohortHold:
    """The policy hold consumes the step outside development. It is never a pass."""
    decision = "hold"
    causes = ("cohort_held",)
    bases: dict = field(default_factory=dict)


def _ladder(ctx, requested, answer, signals, package_for_major, manifest):
    scope = ctx.scope
    if requested == "production" and not ctx.canary_pass:
        answer.refuse("refused: passed canary record missing")
    held = False
    if requested == "opt-in-cohort":
        cohort = cohort_observation(scope.environment, scope.cohort_setting, scope.cohort_fixture)
        held = cohort["disposition"] == "held"
        if held:
            answer.refuse("refused: cohort held: " + cohort["reason"])
    if not ctx.latest_valid or not ctx.history_ok or not ctx.incumbent or ctx.live.problem:
        return
    answer.incumbent = ctx.incumbent[0]
    trial_ctx = replace(ctx, scope=replace(scope, stage=requested))
    if requested == "canary":
        trial_ctx = _prospective_split(ctx)
        target = decision.rollback_target(trial_ctx, manifest)
        if target.revision != answer.incumbent:
            answer.refuse(target.problem or "refused: prospective rollback target not established")
    # A policy hold may account for the cohort step, but must never absorb a live stop.
    if answer.problems and (not held or signals.signals):
        return
    trial = decision.Assessment()
    if held:
        trial = _CohortHold()
    elif requested == "canary":
        trial.hold(None)
    elif requested == "production":
        # Reuse the freshly measured window, never the old canary pass in place of a new clean interval.
        trial_ctx = ctx
        trial = signals
    try:
        result = decision._trial(trial_ctx, trial, package_for_major)
    except decision.BAD_EVIDENCE as error:
        detail = str(error) if type(error) in (records.StageRefused, decision.OrderRefused) else "invalid evidence"
        answer.refuse("refused: trial record: " + detail)
        return
    if held or requested in PROTECTED_STAGES:
        answer.record = result


def admit(packet, scope, *, reports, package_for_major, default_package, question_set, index, manifest,
          schema, utc_day, scanners=frozenset(), files=None, question_set_sha256=None):
    """Judge the step requested by the caller against the stage that currently serves."""
    requested = scope.stage
    if requested == "shadow":
        return shadow(scope.environment, default_package)
    current = STAGES[STAGES.index(requested)-1]
    standing = replace(scope, stage=current)
    data = packet if isinstance(packet, dict) else {}
    ctx = decision.context(data, standing, package_for_major=package_for_major, default_package=default_package)
    answer = shadow(scope.environment, default_package)
    _parts(data, scope, answer)
    if utc_day != scope.now.date():
        answer.refuse("refused: --utc-day must be today")
    _order(ctx, requested, answer)
    ci = _build(data, ctx, answer, scanners)
    if scope.service == "qcai-api":
        _restore_and_schema(data, ctx, answer, schema, ci)
        _recommission(data, ctx, answer, requested, files=files, package_for_major=package_for_major, ci=ci)
        _grounded(data, ctx, answer)
        if requested == "canary":
            _mixed_ledger(data, ctx, answer)
    if not ctx.package or not ctx.package.operations or not ctx.package.operations.slo:
        answer.refuse("refused: SLO catalogue missing", "slo_catalogue")
    if scope.service == "qcai-api":
        _escalation(data, ctx, answer)
    signals = _signals(data, ctx, answer, reports, index, question_set, question_set_sha256)
    _freeze(ctx, requested, answer)
    answer.failed_conditions.sort(key=CONDITIONS.index)
    _ladder(ctx, requested, answer, signals, package_for_major, manifest)
    return answer
