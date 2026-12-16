"""Replay the stage-order portion of supplied release records. Admission and execution are separate."""

from datetime import datetime, timedelta
import json
import re

from app.services.rollout.cohort import cohort_observation
from app.services.rollout.provenance import RESULT_DIGEST_PATTERN
from app.services.rollout.stages import IMAGE_REGISTRY, valid_release_identity


STAGES = ("shadow", "internal", "opt-in-cohort", "canary", "production")
STAGE_PERCENT = {"shadow": 0, "internal": 0, "opt-in-cohort": 0, "canary": 10, "production": 100}


class OrderRefused(ValueError):
    """Only fixed diagnostic text is returned to the caller."""


def _identity(side, service):
    if isinstance(side, dict):
        identity = tuple(side.get(field) for field in ("revision", "commit", "digest"))
        if valid_release_identity(service, *identity):
            return identity
    raise OrderRefused("invalid stage revision, commit or digest")


def _stage_entry(record, service, environment, candidate, serving):
    if not isinstance(record, dict):
        raise OrderRefused("invalid deployment record")
    version = record.get("record_version", 1)
    if type(version) is not int or version not in (1, 2, 3, 4):
        raise OrderRefused("unsupported deployment record version")
    services = record.get("services")
    if not isinstance(services, list) or not all(isinstance(entry, dict) for entry in services):
        raise OrderRefused("invalid service list")
    entries = [entry for entry in services if entry.get("service") == service]
    if len(entries) > 1:
        raise OrderRefused("ambiguous service in deployment record")
    if not entries:
        return None
    entry = entries[0]
    if "stage" not in entry:
        if serving is not None and _traffic(entry.get("traffic"), service) != serving:
            raise OrderRefused("intervening deployment changed the serving revisions")
        return None
    stage = entry["stage"]
    if version != 4 or not isinstance(stage, dict) or not isinstance(stage.get("environment"), str):
        raise OrderRefused("invalid stage record")
    if stage["environment"] != environment:
        return None
    identity = _identity(stage.get("candidate"), service)
    if identity[0] != candidate[0]:
        if serving is not None and _traffic(entry.get("traffic"), service) != serving:
            raise OrderRefused("another candidate changed the serving revisions")
        return None
    if identity != candidate:
        raise OrderRefused("candidate revision has conflicting identity")
    if (record.get("kind") != "deployment" or record.get("ok") is not True
            or record.get("problems") != [] or entry.get("problems") != []):
        raise OrderRefused("stage lacks a successful deployment record")
    return entry


def _record_time(value):
    try:
        stamp = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise OrderRefused("invalid stage time") from None
    if stamp.utcoffset() != timedelta(0):
        raise OrderRefused("stage time must be UTC")
    return stamp


def _traffic(traffic, service, required=()):
    shares = {}
    if not isinstance(traffic, list):
        raise OrderRefused("stage traffic missing")
    for row in traffic:
        if not isinstance(row, dict):
            raise OrderRefused("invalid stage traffic")
        name, percent = row.get("revision"), row.get("percent")
        if not isinstance(name, str) or type(percent) is not int or not 0 <= percent <= 100:
            raise OrderRefused("invalid stage traffic")
        if name not in required and percent == 0:
            continue
        image = row.get("image_digest")
        prefix = f"{IMAGE_REGISTRY}/{service}@"
        if (row.get("latest_revision") is not False or not isinstance(image, str) or not image.startswith(prefix)
                or not RESULT_DIGEST_PATTERN.fullmatch(image[len(prefix):])):
            raise OrderRefused("traffic is not pinned to the recorded revision and image")
        key = (name, image[len(prefix):])
        shares[key] = shares.get(key, 0) + percent
    if sum(shares.values()) != 100:
        raise OrderRefused("stage does not account for both revisions and all traffic")
    return shares


def observed_canary_split(interval, service, candidate, incumbent):
    """Match both release identities and all observed traffic to the same canary stage."""
    if not isinstance(interval, dict) or interval.get("service") != service:
        return False
    try:
        if (_identity(interval.get("candidate"), service) != tuple(candidate)
                or _identity(interval.get("incumbent"), service) != tuple(incumbent)):
            return False
        shares = _traffic(interval.get("traffic"), service, required=(candidate[0], incumbent[0]))
    except OrderRefused:
        return False
    percent = STAGE_PERCENT["canary"]
    return shares == {(candidate[0], candidate[2]): percent, (incumbent[0], incumbent[2]): 100 - percent}


def _cohort(stage, environment):
    cohort = stage.get("cohort")
    if not isinstance(cohort, dict) or type(cohort.get("product_opt_in")) is not bool:
        raise OrderRefused("invalid product opt-in record")
    try:
        expected = cohort_observation(environment, cohort.get("setting"), cohort.get("fixture"))
    except ValueError:
        raise OrderRefused("invalid product opt-in record") from None
    if cohort != expected:
        raise OrderRefused("product opt-in record conflicts with cohort policy")
    return expected


def _stage_outcome(stage, expected, previous, environment, share, previous_share):
    name, outcome = stage.get("name"), stage.get("outcome")
    if name not in STAGES or outcome not in ("passed", "held", "rolled_back"):
        raise OrderRefused("unrecognised stage or outcome")
    if name != expected and not (outcome == "rolled_back" and name == previous):
        raise OrderRefused("record skips or repeats a stage")
    if name != "opt-in-cohort" and "cohort" in stage:
        raise OrderRefused("product opt-in belongs only to the cohort step")
    cohort = _cohort(stage, environment) if name == "opt-in-cohort" else None
    if cohort and outcome == "passed" and not cohort["product_opt_in"]:
        raise OrderRefused("cohort outcome conflicts with its eligibility")
    if outcome == "rolled_back":
        if share != 0:
            raise OrderRefused("rollback did not restore traffic to the incumbent")
    else:
        allowed = {STAGE_PERCENT[name]} if outcome == "passed" else {previous_share}
        if outcome == "held" and name == "canary":
            allowed.add(STAGE_PERCENT[name])
        if share not in allowed:
            raise OrderRefused("traffic differs from the recorded stage")
    return name, outcome, cohort


def assess_stage_order(records, *, service, revision, commit, digest, environment, requested=None):
    """Determine the next stage in this release attempt, from ordered operator-supplied records."""
    passes, holds = [], []
    result = {"next_stage": None, "recorded_passes": passes, "held_stages": holds, "rolled_back_attempts": 0,
              "problems": [], "promotion_authorized": False}
    candidate = (revision, commit, digest)
    index, previous_time, previous_record, incumbent, serving = 0, None, None, None, None
    try:
        if (not valid_release_identity(service, *candidate) or not isinstance(environment, str)
                or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", environment) or not isinstance(records, list)):
            raise OrderRefused("stage history or target identity missing")
        for record in records:
            entry = _stage_entry(record, service, environment, candidate, serving)
            if entry is None:
                continue
            stamp = _record_time(record.get("recorded_utc"))
            if stamp == previous_time and json.dumps(record, sort_keys=True) == json.dumps(previous_record, sort_keys=True):
                continue  # Replaying the same exported record once more is idempotent.
            if previous_time is not None and stamp <= previous_time:
                raise OrderRefused("stage records are ambiguous or out of order")
            previous_time, previous_record = stamp, record
            stage = entry["stage"]
            side = _identity(stage.get("incumbent"), service)
            if side[0] == revision or (incumbent is not None and side != incumbent):
                raise OrderRefused("incumbent identity differs within the attempt")
            incumbent = side
            routes = _traffic(entry.get("traffic"), service, required=(revision, incumbent[0]))
            candidate_key = (revision, digest)
            if routes.keys() != {candidate_key, (incumbent[0], incumbent[2])}:
                raise OrderRefused("traffic does not name the exact candidate and incumbent")
            share = routes[candidate_key]
            previous_share = serving.get(candidate_key, 0) if serving is not None else 0
            expected = STAGES[index] if index < len(STAGES) else None
            previous = STAGES[index - 1] if index else None
            name, outcome, cohort = _stage_outcome(stage, expected, previous, environment, share, previous_share)
            serving = {key: value for key, value in routes.items() if value}
            if outcome == "rolled_back":
                result["rolled_back_attempts"] += 1
                index, incumbent, serving = 0, None, None
                passes.clear()
                holds.clear()
                continue
            if outcome == "held":
                reason = cohort["reason"] if cohort and cohort["disposition"] == "held" else "stage held"
                holds.append({"stage": name, "reason": reason})
                if cohort and environment != "development":
                    index += 1  # PD-253 consumes the held step without recording a pass.
                continue
            passes.append(name)
            index += 1
        result["next_stage"] = STAGES[index] if index < len(STAGES) else None
        if requested is not None and (requested not in STAGES or requested != result["next_stage"]):
            raise OrderRefused("requested stage is not next for this service and candidate")
    except OrderRefused as error:
        result["problems"].append(str(error))
    return result
