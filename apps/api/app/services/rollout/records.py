"""Phase 12. Pure construction and replay of one service's deployment evidence (PD-265)."""

from copy import deepcopy
from datetime import datetime, timedelta
from fractions import Fraction
from hashlib import sha256
import json
import re


# PD-265. This pure section also runs in the standalone recorder, which cannot import the application.
# test_phase12_stage_records pins the two copies, including the decision order.
STAGE_PERCENT = {"shadow": 0, "internal": 0, "opt-in-cohort": 0, "canary": 10, "production": 100}
MINIMUM_SOAK = timedelta(hours=24)
SAMPLE_DEADLINE = timedelta(days=7)
MINIMUM_ANSWER_REQUESTS = 200
SIDES = ("candidate", "incumbent")
STAGE_KEYS = frozenset({
    "service", "name", "environment", "outcome", "reason", "comparison_package", *SIDES,
    "window", "slis", "answer_requests", "timely_answer_requests", "stop_basis",
})
SIDE_KEYS = frozenset({"revision", "commit", "digest", "percent", "provenance", "health", "ready"})
EXTERNAL_STOPS = ("stop_the_line", "cusum_alarm", "smoke_failed")
ROLLBACK_ORDER = ("stop_the_line", "eg_sli_miss", "ot_sli_miss", "sample_deadline")
HOLD_ORDER = ("shared_ot_miss", "hold_sli_miss", "evidence_missing")
STAGE_HOSTS = {"qcai-api": "https://api.qantumlearn.academy", "qcai-frontend": "https://qantumlearn.academy"}
# The website writes no request lines of its own. Its canary is judged from the platform's request log (PD-268).
WEBSITE = "qcai-frontend"
WEBSITE_SLIS = ("frontend-ready-availability", "privacy-incidents")
WEBSITE_REQUESTS = "website-request-success"


class StageRefused(ValueError):
    """Messages are fixed strings. Never echo a path, evidence value or JSON key."""


def _require(ok, problem):
    if not ok:
        raise StageRefused(problem)


def _fields(obj, keys):
    _require(isinstance(obj, dict) and set(obj) == set(keys), "missing or unexpected record field")


def _matches(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value, re.ASCII) is not None


def _count(value):
    return type(value) is int and 0 <= value < 2**63


def _stamp(text):
    _require(_matches(text, r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]Z"),
             "expected a UTC second")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        raise StageRefused("invalid observation date") from None


def _gap(code):
    return {"not_measured": code}


def _revision(name, service):
    return _matches(name, service + r"-[a-z0-9](?:[a-z0-9-]*[a-z0-9])?") and len(name) <= 63


def _validate_proof(side, repository):
    proof = side["provenance"]
    _fields(proof, {"commit", "digest", "verification", "refusal_reason", "signature", "binding",
                    "owner_exception", "builder", "source"})
    _require(proof["verification"] == "fields_verified" and proof["binding"] == "bound"
             and proof["refusal_reason"] is None and proof["owner_exception"] is None
             and proof["signature"] == "not_verified_od3", "stage provenance requires verified binding")
    _require(proof["commit"] == side["commit"] and proof["digest"] == side["digest"],
             "provenance differs from the named release")
    _require(proof["builder"] in ("https://cloudbuild.googleapis.com/GoogleHostedWorker",
                                  "https://cloudbuild.googleapis.com/GoogleHostedWorker@v0.3"),
             "unrecognized build service")
    source = proof["source"]
    _fields(source, {"kind", "branch", "uri", "commit"})
    _require(_matches(repository, r"https://github\.com/[A-Za-z0-9-]{1,39}/qcai-studio")
             and source["kind"] == "git" and source["branch"] == "main" and source["commit"] == side["commit"]
             and isinstance(source["uri"], str) and source["uri"] in {f"git+{repository}{suffix}" for suffix in ("", ".git", "@refs/heads/main",
                                                                               ".git@refs/heads/main")},
             "stage source is not the trusted repository and commit")


def _validate_side(side, service, repository, *, may_be_missing, package_sha):
    _fields(side, SIDE_KEYS)
    _require(_revision(side["revision"], service) and _matches(side["commit"], r"[0-9a-f]{40}")
             and _matches(side["digest"], r"sha256:[0-9a-f]{64}"), "invalid stage identity")
    _require(_count(side["percent"]) and side["percent"] <= 100, "invalid traffic percentage")
    _validate_proof(side, repository)
    health, ready = side["health"], side["ready"]
    api = service == "qcai-api"
    absent = _gap("not_reported_by_service")

    def missing(value):
        return may_be_missing and value == absent

    if not (may_be_missing and health == _gap("unreachable")):
        keys = {"status", "commit"}
        if api:
            keys.add("tutor_submission_keys")
            if isinstance(health, dict) and "claude_tutor" in health:
                keys.add("claude_tutor")
                _require(health["claude_tutor"] == "grounded", "invalid tutor observation")
        _fields(health, keys)
        _require(health["status"] == "ok" and (missing(health["commit"]) or health["commit"] == side["commit"]),
                 "release health differs")
        if api:
            mode = health["tutor_submission_keys"]
            _require(missing(mode) or mode in ("uuidv7", "replay-only"), "unknown paid-submission mode")
    if may_be_missing and ready == _gap("unreachable"):
        return
    _fields(ready, {"status", "revision", "commit", "config_package_sha256", "corpus_version"} |
            ({"asset_source", "governance_enforced", "source_assets", "source_assets_approved", "config_package_version"}
             if api else {"api_status"}))
    statuses = ("ready", "degraded", "building") if api else ("ready", "degraded")
    _require((ready["status"] in statuses if may_be_missing else ready["status"] == "ready")
             and (missing(ready["revision"]) or ready["revision"] == side["revision"])
             and (missing(ready["commit"]) or ready["commit"] == side["commit"]), "release readiness differs")
    if api:
        _require((missing(ready["asset_source"]) or ready["asset_source"] in ("mount", "checkout"))
                 and (missing(ready["governance_enforced"]) or type(ready["governance_enforced"]) is bool)
                 and all(missing(ready[k]) or _count(ready[k]) for k in ("source_assets", "source_assets_approved")),
                 "invalid asset measurements")
        if package_sha is not None and not may_be_missing:
            _require(ready["governance_enforced"] is True and ready["source_assets"] == ready["source_assets_approved"],
                     "unverified candidate assets")
        version, digest = ready["config_package_version"], ready["config_package_sha256"]
        _require((missing(ready["corpus_version"]) or _matches(ready["corpus_version"], r"corpus-[0-9a-f]{16}"))
                 and (missing(version) or _matches(version, r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}"))
                 and (missing(digest) or (_matches(digest, r"[0-9a-f]{64}") and
                      (package_sha is None or digest == package_sha))), "invalid package or corpus evidence")
    else:
        _require((ready["api_status"] == "ready" or (may_be_missing and (missing(ready["api_status"])
                  or ready["api_status"] in ("degraded", "building", "unavailable"))))
                 and ready["config_package_sha256"] == ready["corpus_version"] == absent,
                 "frontend readiness or missing-version marker invalid")


LOG_STOP_TRIGGERS = (
    "unresolvable_citation", "corpus_governance_override", "delivered_v1_hard_failure",
    "learner_state_in_prompt", "secret_in_logs",
)
STOP_SOURCES = {
    "stop_the_line": frozenset(
        {(trigger, basis) for trigger in LOG_STOP_TRIGGERS for basis in ("log_export", "statement")}
        | {("sustained_cusum_alarm", "log_export"), ("licensed_text_in_logs", "statement"),
           ("privacy_incident", "statement"), ("red_main", "result")}
    ),
    "cusum_alarm": frozenset({("cusum_alarm", "log_export")}),
    "smoke_failed": frozenset({("smoke_failed", "result")}),
    "sample_deadline": frozenset({("sample_deadline", "log_export")}),
}
OPERATOR_SOURCES = frozenset({("operator_decision", "operator"), ("sample_deadline", "log_export")})


def _check_stop_basis(stage):
    """Retain only the basis for the recorded reason. Other causes belong to the decision report."""
    entries = stage["stop_basis"]
    reason = stage["reason"]
    _require(isinstance(entries, list) and isinstance(reason, str), "invalid stop basis")
    if reason == "operator_decision" and stage["outcome"] == "rolled_back":
        allowed = OPERATOR_SOURCES
    else:
        allowed = STOP_SOURCES.get(reason, ())
    _require(len(entries) <= len(allowed) and (entries or reason not in STOP_SOURCES), "invalid stop basis count")
    previous = None
    for entry in entries:
        _fields(entry, ("trigger", "basis"))
        pair = entry["trigger"], entry["basis"]
        _require(all(isinstance(value, str) for value in pair) and pair in allowed
                 and (previous is None or previous < pair), "invalid or unordered stop basis")
        previous = pair


def _incident_gap(entry, pair):
    """Unknown attribution obscures both counts unless a candidate incident is also confirmed."""
    gap = _gap("incident_not_attributed")
    if gap not in pair.values():
        return False
    _require(entry["source"]["kind"] == "incident_record" and pair["incumbent"] == gap,
             "invalid incident attribution gap")
    value = pair["candidate"]
    if value != gap:
        _require(_matches(value, r"[0-9]{1,64}/[1-9][0-9]{0,63}") and Fraction(value) >= 1
                 and Fraction(value).denominator == 1, "invalid attributed incident count")
    return True


def _metric_missed(entry, raw):
    if raw == _gap("not_established"):
        return None
    _require(_matches(raw, r"[0-9]{1,64}/[1-9][0-9]{0,63}"), "invalid SLI value")
    value = Fraction(raw)
    objective = entry["objective"]
    _require(objective["unit"] != "share" or value <= 1, "invalid SLI share")
    if objective["comparator"] == "report_only":
        return False
    target = objective["target"]
    goal = (Fraction(target["numerator"], target["denominator"]) if isinstance(target, dict)
            else Fraction(str(target)))
    return {">=": value < goal, "<=": value > goal, "==": value != goal}[objective["comparator"]]


def website_missed(good, counted):
    """The objective is 199/200. One failure in a sample below 200 could still meet it, so it is no miss yet."""
    return (counted - good) * 200 > max(counted, MINIMUM_ANSWER_REQUESTS)


def _website_requests(raw):
    """Good over counted requests, never shortened. None if the side has no measurement."""
    if raw == _gap("not_established"):
        return None
    _require(_matches(raw, r"(?:0|[1-9][0-9]{0,17})/[1-9][0-9]{0,17}"), "invalid website request count")
    good, counted = map(int, raw.split("/"))
    _require(good <= counted, "invalid website request count")
    return good, counted


def _website_causes(pair, total):
    """Judge the request share of both sides. A measured total must be the candidate's own denominator."""
    _fields(pair, SIDES)
    new, old = (_website_requests(pair[key]) for key in SIDES)
    _require(total == _gap("not_established") or total == (new[1] if new else 0), "contradictory website request counts")
    causes = set() if new and old else {"evidence_missing"}
    if new and website_missed(*new):
        causes.add("shared_ot_miss" if old and website_missed(*old) else "ot_sli_miss")
    return causes


def _replay(stage, catalogue, recorded):
    """One half-open observation window for every measurement, on both sides."""
    window, total, timely, slis = (stage[k] for k in ("window", "answer_requests", "timely_answer_requests", "slis"))
    missing = _gap("not_established")
    causes = set()
    if window == missing:
        _require(total == timely == missing, "unbound counts without a window")
    else:
        _fields(window, ("since", "until"))
        since, until = _stamp(window["since"]), _stamp(window["until"])
        _require(since < until <= recorded, "invalid or future observation window")
        duration = until - since
    if total == timely == missing:
        causes.add("evidence_missing")
    else:
        _require(_count(total) and _count(timely) and timely <= total
                 and (duration > SAMPLE_DEADLINE or total == timely), "contradictory request counts")
        if duration >= SAMPLE_DEADLINE and timely < MINIMUM_ANSWER_REQUESTS:
            causes.add("sample_deadline")
        elif duration < MINIMUM_SOAK or timely < MINIMUM_ANSWER_REQUESTS:
            causes.add("evidence_missing")
    if slis == missing:
        causes.add("evidence_missing")
    else:
        website = stage["service"] == WEBSITE
        _fields(slis, (*catalogue, WEBSITE_REQUESTS) if website else catalogue)
        if website:
            causes |= _website_causes(slis[WEBSITE_REQUESTS], total)
        for name, entry in catalogue.items():
            pair = slis[name]
            _fields(pair, SIDES)
            if website and name not in WEBSITE_SLIS:
                _require(all(pair[key] == _gap("not_applicable") for key in SIDES), "website row is not applicable")
                continue
            if _incident_gap(entry, pair):
                causes.add("evidence_missing")
                if pair["candidate"] != _gap("incident_not_attributed"):
                    causes.add("stop_the_line")
                continue
            candidate, incumbent = (_metric_missed(entry, pair[key]) for key in SIDES)
            if candidate is None or incumbent is None:
                causes.add("evidence_missing")
            if not candidate:
                continue
            if entry["class"] == "EG":
                causes.add("eg_sli_miss")
            elif entry["class"] == "OT":
                causes.add("shared_ot_miss" if incumbent else "ot_sli_miss")
            elif entry["class"] == "plan":
                causes.add("stop_the_line" if entry["source"]["kind"] == "incident_record" else "hold_sli_miss")
            elif entry.get("reuses") == "v3.slo.escalation_share_max":
                causes.add("hold_sli_miss")
    return next((cause for cause in ROLLBACK_ORDER + HOLD_ORDER if cause in causes), "checks_passed")


def _reason_allowed(stage, catalogue, recorded):
    name, outcome, reason = stage["name"], stage["outcome"], stage["reason"]
    if name in ("canary", "production"):
        result = _replay(stage, catalogue, recorded)
        if outcome == "passed":
            return result == reason == "checks_passed"
        if outcome == "held":
            return result not in ROLLBACK_ORDER and reason == (
                "operator_decision" if result == "checks_passed" else result)
        return reason in EXTERNAL_STOPS or reason == (result if result in ROLLBACK_ORDER else "operator_decision")
    for key in ("window", "answer_requests", "timely_answer_requests", "slis"):
        _require(stage[key] == _gap("no_split"), "expected no-split evidence marker")
    if outcome == "passed":
        return reason == "checks_passed"
    if outcome == "held":
        return reason in ("operator_decision", *EXTERNAL_STOPS, *HOLD_ORDER) or (name == "opt-in-cohort" and reason == "cohort_held")
    return reason in (*ROLLBACK_ORDER, *EXTERNAL_STOPS, "operator_decision")


def _check_cohort(stage):
    cohort = stage["cohort"]
    _fields(cohort, ("setting", "fixture", "product_opt_in", "disposition", "reason"))
    dev = stage["environment"] == "development"
    enabled = cohort["setting"] == "on"
    _require(cohort["setting"] in ("on", "off") and cohort["fixture"] in (None, "opted-in", "declined")
             and (dev and enabled or cohort["fixture"] is None), "invalid cohort observation")
    eligible = dev and enabled and cohort["fixture"] == "opted-in"
    reason = ("H10, D-27" if not dev else "cohort disabled" if not enabled else
              "synthetic product opt-in" if eligible else "no synthetic product opt-in")
    _require(cohort["product_opt_in"] is eligible and cohort["reason"] == reason
             and cohort["disposition"] == ("eligible" if eligible else "held")
             and (eligible or stage["outcome"] != "passed"), "contradictory opt-in evidence")


def _comparison_major(stage):
    _require(isinstance(stage, dict), "stage must be an object")
    pin = stage.get("comparison_package")
    _fields(pin, ("version", "sha256"))
    _require(_matches(pin["version"], r"[1-9][0-9]{0,4}\.[0-9]{1,5}\.[0-9]{1,5}")
             and _matches(pin["sha256"], r"[0-9a-f]{64}"), "invalid comparison package")
    return int(pin["version"].split(".", 1)[0])


def validate_stage(stage, *, package, repository, recorded_utc):
    """Validate the operator's closed projection before reading a service or accepting its evidence."""
    _require(isinstance(stage, dict), "stage must be an object")
    _fields(stage, STAGE_KEYS | ({"cohort"} if stage.get("name") == "opt-in-cohort" else set()))
    service, name, outcome = stage["service"], stage["name"], stage["outcome"]
    _require(service in tuple(STAGE_HOSTS) and name in tuple(STAGE_PERCENT)
             and stage["environment"] in ("development", "staging", "preview", "production")
             and outcome in ("passed", "held", "rolled_back"), "unknown service, environment, stage or outcome")
    _check_stop_basis(stage)
    if name == "opt-in-cohort":
        _check_cohort(stage)
    recorded = _stamp(recorded_utc)
    _comparison_major(stage)
    sha = sha256(json.dumps(package, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    _require(stage["comparison_package"] == {"version": package["package_version"], "sha256": sha},
             "comparison package differs from stage evidence")
    for key in SIDES:
        _validate_side(stage[key], service, repository, may_be_missing=key == "candidate" and outcome != "passed",
                       package_sha=sha if key == "candidate" else None)
    new, old = stage["candidate"], stage["incumbent"]
    if new["ready"] != _gap("unreachable") and service == "qcai-api":
        version = new["ready"]["config_package_version"]
        _require(version == _gap("not_reported_by_service") or version == package["package_version"],
                 "candidate version differs from the comparison package")
    _require(new["revision"] != old["revision"], "stage needs two distinct revisions")
    _require(new["digest"] != old["digest"] or new["commit"] == old["commit"],
             "one image cannot identify two build commits")
    _require(new["percent"] + old["percent"] == 100, "stage traffic must add to 100")
    allowed = ({"canary": (0, 10), "production": (10,)}.get(name, (0,)) if outcome == "held"
               else (0,) if outcome == "rolled_back" else (STAGE_PERCENT[name],))
    _require(new["percent"] in allowed, "traffic does not match the stage outcome")
    catalogue = {entry["id"]: entry for entry in package["operations"]["slo"]["entries"]}
    _require(catalogue and _reason_allowed(stage, catalogue, recorded), "decision differs from stage evidence")
    return new if new["percent"] == 100 else old


def valid_stage_tag(tag, commit):
    """The exact build tag or one of the three documented revision suffixes."""
    return _matches(commit, r"[0-9a-f]{40}") and _matches(tag, "c-" + commit[:12] + r"(?:-pa|-t[0-9]{1,6}|-r[0-9a-f]{6})?")


def _observed_traffic(stage, rows):
    service = stage["service"]
    _require(isinstance(rows, list), "stage traffic missing")
    by_name = {stage[key]["revision"]: stage[key] for key in SIDES}
    totals, observed, tags = {}, [], set()
    for row in rows:
        _fields(row, {"revision", "percent", "latest_revision", "tag", "created_utc", "image_digest"})
        name, percent, tag = row["revision"], row["percent"], row["tag"]
        _require(_revision(name, service) and _count(percent) and percent <= 100
                 and row["latest_revision"] is False, "traffic must be explicitly pinned")
        if name not in by_name:
            _require(percent == 0, "traffic reaches an unnamed side")
            continue  # unrelated dormant tags are not part of this evidence
        side = by_name[name]
        if tag is not None:
            _require(valid_stage_tag(tag, side["commit"]) and tag not in tags, "invalid traffic tag")
            tags.add(tag)
        if row["created_utc"] is not None:
            _require(_matches(row["created_utc"], r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z"),
                     "invalid revision timestamp")
            created = _stamp(row["created_utc"][:19] + "Z")
            if side is stage["candidate"] and "since" in stage["window"]:
                since = _stamp(stage["window"]["since"])
                # Keep all nine fractional digits. datetime would truncate sub-microsecond creation times.
                _require(created < since or (created == since and not row["created_utc"][19:-1].strip(".0")),
                         "soak begins before the candidate existed")
        digest = f"us-central1-docker.pkg.dev/naylinnaung/qcai-repo/{service}@" + side["digest"]
        _require(row["image_digest"] == digest or (percent == 0 and row["image_digest"] is None),
                 "live image differs from stage evidence")
        totals[name] = totals.get(name, 0) + percent
        observed.append({**row, "image_digest": digest})
    for key in SIDES:
        side = stage[key]
        name = side["revision"]
        _require(name in totals, f"{key} {name} missing from traffic")
        _require(totals[name] == side["percent"], "traffic share differs from supplied observation")
    return observed


def _verify_public(stage, primary, field, actual):
    """Public GETs during a split are independent. Neither GET proves both sides."""
    sides = [stage[key] for key in SIDES if stage[key]["percent"]]
    _require(isinstance(actual, dict) and "error" not in actual, "public endpoint unavailable")
    if field == "health" and "environment" in actual:
        _require(actual["environment"] == stage["environment"], "live environment differs from stage")
    for side in sides:
        if actual.get("commit") != side["commit"] or actual.get("revision", side["revision"]) != side["revision"]:
            continue
        expected = side[field]
        if expected == _gap("unreachable") and side is not primary:
            statuses = ("ready", "degraded", "building") if stage["service"] == "qcai-api" else ("ready", "degraded")
            _require(actual.get("status") in (("ok",) if field == "health" else statuses), "invalid public status")
            return
        match = {k: v for k, v in expected.items() if v != _gap("not_reported_by_service")}
        if stage["service"] == "qcai-frontend":
            match.pop("revision", None)
        if all(type(actual.get(k)) is type(v) and actual[k] == v for k, v in match.items()):
            if field != "health" or expected.get("claude_tutor") == actual.get("claude_tutor"):
                return
    raise StageRefused("public health or readiness disagrees with serving evidence")


def build_stage_record(stage, observation, *, package, repository):
    """Build a single-service record. Inputs are observations, never shell commands or mutable settings."""
    _fields(observation, {"commit", "project", "region", "backup_id", "recorded_utc", "sbom_ci_run",
                          "sbom_digest", "public_url", "run_url", "traffic", "health", "ready"})
    primary = validate_stage(stage, package=package, repository=repository, recorded_utc=observation["recorded_utc"])
    service = stage["service"]
    _require(observation["commit"] == primary["commit"] and observation["project"] == "naylinnaung"
             and observation["region"] == "us-central1", "record scope or serving commit differs")
    _require(_matches(observation["backup_id"], "[0-9]{1,32}") and _matches(observation["sbom_ci_run"], "[1-9][0-9]{0,19}")
             and _matches(observation["sbom_digest"], "sha256:[0-9a-f]{64}"), "missing backup or SBOM evidence")
    _require(observation["public_url"] == STAGE_HOSTS[service]
             and _matches(observation["run_url"], rf"https://{service}-[a-z0-9-]{{1,63}}(?:\.[a-z0-9-]{{1,63}})?\.run\.app"),
             "invalid service URL")
    traffic = _observed_traffic(stage, observation["traffic"])
    for row in traffic:
        if row["created_utc"] is not None:
            _require(_stamp(row["created_utc"][:19] + "Z") <= _stamp(observation["recorded_utc"]),
                     "revision creation follows the deployment")
    for field in ("health", "ready"):
        _verify_public(stage, primary, field, observation[field])
    proof = primary["provenance"]
    entry = {key: observation[key] for key in ("public_url", "run_url", "sbom_digest")}
    entry.update(service=service, traffic=traffic, stage=stage, problems=[], provenance=proof, binding_note=None,
                 health=primary["health"], ready=primary["ready"])
    entry.update({k: proof[k] for k in ("verification", "binding", "owner_exception", "signature")})
    result = {key: observation[key] for key in ("commit", "project", "region", "recorded_utc", "backup_id", "sbom_ci_run")}
    result.update(record_version=4, kind="deployment", ok=True, problems=[], attempts=[], services=[entry])
    return deepcopy(result)


def check_stage_record(record, *, package, repository):
    """Rebuild the canonical record so redundant fields, missing keys and extra data cannot disagree."""
    try:
        _require(isinstance(record, dict) and isinstance(record.get("services"), list)
                 and len(record["services"]) == 1, "expected a single service")
        entry = record["services"][0]
        data = {k: record[k] for k in ("commit", "project", "region", "recorded_utc", "backup_id", "sbom_ci_run")}
        data.update({k: entry[k] for k in ("public_url", "run_url", "sbom_digest", "traffic", "health", "ready")})
        expected = build_stage_record(entry["stage"], data, package=package, repository=repository)
        _require(json.dumps(record, sort_keys=True, allow_nan=False) == json.dumps(expected, sort_keys=True, allow_nan=False),
                 "stage record differs from reconstructed evidence")
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        raise StageRefused("invalid deployment stage record") from None


def _remember_release(known, side):
    # Unknown observations neither conflict with nor erase an earlier measurement.
    for source, fields in ((side, ("commit", "digest")), (side["health"], ("tutor_submission_keys",)),
                           (side["ready"], ("config_package_version", "config_package_sha256", "corpus_version"))):
        for field in fields:
            value = source.get(field)
            if isinstance(value, str):
                _require(known.setdefault(field, value) == value, "revision changed a measured property")


def _observe_traffic(record, attempts):
    """A named route of any record can establish a zero, including a refusal. Unknown shares cannot."""
    from app.services.rollout.stage_order import _record_time, observed_shares

    if not attempts:
        return
    for entry in record["services"]:
        service = entry.get("service")
        environment = entry["stage"]["environment"] if "stage" in entry else None
        for (target, scope, revision), state in attempts.items():
            if target != service or (environment is not None and scope != environment):
                continue
            shares = observed_shares(entry, service)
            if shares is not None and revision not in shares:
                state.zeroes.append(_record_time(record["recorded_utc"]))


class _Attempt:
    """One candidate in one service and environment. Its windows survive restaging."""

    def __init__(self):
        self.previous = None
        self.shadow = None
        self.reset()

    def reset(self):
        self.zeroes = []
        self.canary = None
        self.canary_miss = None
        self.production_miss = None

    def measure(self, stage):
        window = stage["window"]
        if "since" not in window:
            return
        start, end = _stamp(window["since"]), _stamp(window["until"])
        if stage["outcome"] == "passed":
            _require(not self.zeroes or start >= self.zeroes[-1], "soak predates the last zero share")
            if stage["name"] == "canary" and self.canary_miss is not None:
                _require(end >= self.canary_miss, "soak ends before a measured canary miss")
        else:
            _require(self.shadow is not None and start >= self.shadow, "soak predates this attempt")
            _require(not any(start <= when < end for when in self.zeroes), "soak includes a zero share")
        values = tuple(stage[k] for k in ("answer_requests", "timely_answer_requests", "slis"))
        if self.previous is not None:
            earlier, until, measured = self.previous
            if start == earlier:
                _require(end > until or (end == until and values == measured),
                         "soak shortened or judged differently")
            else:
                _require(start >= until, "overlapping soak windows")
        self.previous = start, end, values

    def observe(self, stage, when):
        name, outcome = stage["name"], stage["outcome"]
        if name == "shadow":
            self.reset()
            self.shadow = when
        evidence = tuple(stage[k] for k in ("comparison_package", "window", "answer_requests", "timely_answer_requests", "slis"))
        repeated = name == "production" and self.canary is not None and self.canary == evidence
        if name == "production" and outcome == "passed" and self.production_miss is None:
            # An ordinary pause may have a longer window. Citing the original pass is not a new measurement.
            _require(repeated, "promotion differs from the recorded canary soak")
            _require(not self.zeroes or _stamp(stage["window"]["since"]) >= self.zeroes[-1], "soak predates the last zero share")
            return
        if not repeated or outcome == "passed":
            self.measure(stage)  # a hold or rollback may cite the recorded soak too
        if outcome == "rolled_back":
            self.reset()
        elif outcome == "held" and stage["reason"] in ("shared_ot_miss", "hold_sli_miss"):
            until = stage["window"].get("until")
            if name == "production":
                boundary = _stamp(until) if until else when
                self.production_miss = max(self.production_miss or boundary, boundary)
            elif name == "canary" and not until:
                self.canary_miss = when
        elif outcome == "passed":
            if name == "canary":
                self.canary = evidence
            elif name == "production":
                _require(self.canary is not None and self.canary[0] == stage["comparison_package"]
                         and _stamp(stage["window"]["since"]) >= self.production_miss,
                         "promotion needs a new clean soak after the hold")


def check_history(history, *, package_for_major, repository):
    """Replay a verified Git snapshot. Ordinary records keep the existing release-reader semantics."""
    from app.services.rollout.stage_order import assess_stage_order

    _require(_matches(repository, r"https://github\.com/[A-Za-z0-9-]{1,39}/qcai-studio"), "invalid release repository")
    stages = 0
    identities, attempts, last_stamp = {}, {}, None
    deployments = []
    for _, record in history:
        if record.get("kind") == "canary_freeze_clearance":
            continue
        version = record.get("record_version", 1)
        rows = record.get("services")
        kind = record.get("kind", "deployment")
        _require(type(version) is int and version in (1, 2, 3, 4)
                 and kind in ("deployment", "refused_attempt") and isinstance(rows, list)
                 and all(isinstance(row, dict) for row in rows), "invalid deployment history")
        if kind == "deployment":
            deployments.append(record)
        if version == 4:
            _require(isinstance(record.get("project"), str) and record["project"].strip()
                     and isinstance(record.get("region"), str) and record["region"].strip()
                     and {"commit", "kind", "ok", "problems"} <= record.keys() and rows,
                     "incomplete version-4 deployment")
        if not any("stage" in row for row in rows):
            _observe_traffic(record, attempts)
            continue
        # The reader supplies the checkout's governed package, never a path or catalogue from the packet.
        major = _comparison_major(rows[0].get("stage"))
        check_stage_record(record, package=package_for_major(major), repository=repository)
        when = _stamp(record["recorded_utc"])
        _require(last_stamp is None or last_stamp < when, "ambiguous stage timestamp")
        last_stamp = when
        stage = rows[0]["stage"]
        scope = stage["service"], stage["environment"]
        for key in SIDES:
            side = stage[key]
            _remember_release(identities.setdefault((*scope, side["revision"]), {}), side)
        candidate = stage["candidate"]
        order = assess_stage_order(deployments, service=scope[0], environment=scope[1],
                                   revision=candidate["revision"], digest=candidate["digest"], commit=candidate["commit"])
        _require(not order["problems"], "invalid stage sequence")
        attempt = (*scope, candidate["revision"])
        if attempt not in attempts:
            attempts[attempt] = _Attempt()
        attempts[attempt].observe(stage, when)
        # The current traffic snapshot follows its own half-open measurement window.
        _observe_traffic(record, attempts)
        stages += 1
    return stages
