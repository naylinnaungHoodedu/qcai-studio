"""Evaluate PD-258 against a complete snapshot of the operator's committed deployment records."""

from datetime import datetime, timezone
from hashlib import sha1
import json
import re

from app.services.rollout.stage_order import STAGES, STAGE_PERCENT, OrderRefused, _identity, _record_time, _traffic
from app.services.rollout.stages import SERVICES


PROTECTED_STAGES = ("canary", "production")
ACTIONS = (*STAGES, "rollback", "safe-kill-switch", "fix-forward")
FREEZE_AFTER = 2
# Same timestamp and optional disambiguators as deployment_record.write_record.
FILENAME = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{6}Z)(?:_(\d{6})_(\d{4}))?\.(json|freeze-clearance)")


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate evidence field")
    return fields


def _git_id(kind, content):
    header = kind + b" " + str(len(content)).encode("ascii") + b"\0"
    return sha1(header + content).digest()


def _staged(record):
    """The writer gives only a stage record the short name, so a record that lost its stage cannot pass as an ordinary one."""
    rows = record.get("services")
    return isinstance(rows, list) and any(isinstance(row, dict) and "stage" in row for row in rows)


def committed_history(files, tree, now):
    """Verify the complete flat Git tree against a separately supplied trusted deploy/records tree ID."""
    if not isinstance(tree, str) or not re.fullmatch("[0-9a-f]{40}", tree):
        raise OrderRefused("trusted deployment records tree missing")
    if not isinstance(files, dict) or not files:
        raise OrderRefused("committed deployment record files missing")
    entries = bytearray()
    history = []
    last_order = None
    for name, source in sorted(files.items()):
        match = FILENAME.fullmatch(name)
        if match is None or not isinstance(source, str):
            raise OrderRefused("unrecognised deployment record file")
        raw = source.encode("utf-8")
        entries.extend(b"100644 " + name.encode("ascii") + b"\0" + _git_id(b"blob", raw))
        record = json.loads(raw, object_pairs_hook=unique_fields)
        if not isinstance(record, dict):
            raise OrderRefused("invalid deployment history record")
        stamp = datetime.strptime(match[1], "%Y-%m-%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        order = (stamp, int(match[2] or 0), int(match[3] or 0))
        if (stamp != _record_time(record.get("recorded_utc")) or stamp.replace(microsecond=order[1]) > now
                or (last_order is not None and order <= last_order)):
            raise OrderRefused("ambiguous or invalid deployment record time")
        last_order = order
        if (match[4] == "freeze-clearance") != (record.get("kind") == "canary_freeze_clearance"):
            raise OrderRefused("clearance and deployment record types differ")
        if record.get("record_version") == 4 and match[4] == "json" and _staged(record) != (match[2] is None):
            raise OrderRefused("stage and ordinary record names differ")
        history.append((name, record))
    if _git_id(b"tree", bytes(entries)).hex() != tree:
        raise OrderRefused("deployment history differs from the trusted records tree")
    return history


def _service_stage(record, service):
    version = record.get("record_version", 1)
    kind = record.get("kind", "deployment")
    if type(version) is not int or version not in (1, 2, 3, 4) or kind not in ("deployment", "refused_attempt"):
        raise OrderRefused("unsupported deployment history record")
    if kind == "refused_attempt":
        return None
    services = record.get("services")
    if not isinstance(services, list) or any(not isinstance(row, dict) for row in services):
        raise OrderRefused("invalid deployment history services")
    if any("stage" in row and row.get("service") not in SERVICES for row in services):
        raise OrderRefused("unattributable deployment stage")
    matches = [row for row in services if row.get("service") == service]
    if len(matches) > 1:
        raise OrderRefused("ambiguous service in deployment history")
    if not matches or "stage" not in matches[0]:
        return None
    entry = matches[0]
    stage = entry["stage"]
    if (version != 4 or record.get("ok") is not True or record.get("problems") != []
            or entry.get("problems") != [] or not isinstance(stage, dict)):
        raise OrderRefused("unverified stage in deployment history")
    candidate = _identity(stage.get("candidate"), service)
    incumbent = _identity(stage.get("incumbent"), service)
    name, outcome = stage.get("name"), stage.get("outcome")
    if (candidate[0] == incumbent[0] or name not in STAGES or outcome not in ("passed", "held", "rolled_back")
            or not isinstance(stage.get("environment"), str) or not stage["environment"].strip()):
        raise OrderRefused("invalid historical stage")
    routes = _traffic(entry.get("traffic"), service, required=(candidate[0], incumbent[0]))
    side = candidate[0], candidate[2]
    if set(routes) != {side, (incumbent[0], incumbent[2])}:
        raise OrderRefused("stage traffic does not identify both released images")
    share = routes[side]
    if (outcome == "passed" and share != STAGE_PERCENT[name]) or (outcome == "rolled_back" and share != 0):
        raise OrderRefused("stage outcome contradicts observed traffic")
    return candidate, name, outcome, share


def _clearance_applies(record, service, trigger):
    if (record.get("service") not in SERVICES or record.get("owner_role") != "Platform Owner"
            or not isinstance(record.get("decision"), str) or not record["decision"].strip()
            or not isinstance(record.get("clears"), str)):
        raise OrderRefused("clearance lacks a service, Platform Owner decision or triggering record")
    return record["service"] == service and trigger is not None and record["clears"] == trigger


def assess_freeze(history, service):
    streak, trigger = 0, None
    terminals, identities = {}, {}
    live_attempts = set()
    for filename, record in history:
        if record.get("kind") == "canary_freeze_clearance":
            if _clearance_applies(record, service, trigger):
                streak, trigger = 0, None
            continue
        observation = _service_stage(record, service)
        if observation is None:
            continue
        candidate, name, outcome, share = observation
        if identities.setdefault(candidate[0], candidate) != candidate:
            raise OrderRefused("a revision changed identity in the deployment history")
        if name == "shadow" and outcome == "passed":
            live_attempts.discard(candidate)
            terminals.pop(candidate, None)  # A fresh attempt may reuse the same immutable revision.
        elif name == "canary" and share == STAGE_PERCENT["canary"]:
            live_attempts.add(candidate)
            terminals.pop(candidate, None)
        if (name not in PROTECTED_STAGES and not (outcome == "rolled_back" and candidate in live_attempts)
                or outcome == "held"):
            continue
        if outcome == "passed" and name != "production":
            continue
        if terminals.get(candidate) == outcome:
            continue  # Another capture of the same deployment outcome.
        if terminals.get(candidate) == "rolled_back":
            raise OrderRefused("promotion follows a rollback without a new stage attempt")
        terminals[candidate] = outcome
        live_attempts.discard(candidate)
        if outcome == "rolled_back":
            streak += 1
            if streak >= FREEZE_AFTER:
                trigger = filename
        elif trigger is None:
            streak = 0
    return {"consecutive_rollbacks": streak, "frozen": trigger is not None, "trigger_record": trigger,
            "problems": ["service frozen after consecutive canary rollbacks"] if trigger else []}
