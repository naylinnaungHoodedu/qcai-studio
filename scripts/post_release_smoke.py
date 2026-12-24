"""Plan and judge the public smoke of one release candidate (W12-08, PD-260). This script sends nothing.

Run from a checkout of the repository:
  python scripts/post_release_smoke.py --check
  python scripts/post_release_smoke.py --write
  python scripts/post_release_smoke.py --plan  <candidate options> < transcript
  python scripts/post_release_smoke.py --judge <candidate options> < transcript
Candidate options: --service, --environment, --stage, --candidate-revision, --candidate-commit, --candidate-digest, and
for the website also --api-revision, the API revision that serves 100%.

  --check   makes docs/evaluation/phase12/smoke_set_v1.json again from its two public sources and compares the bytes
  --write   writes that file when it does not exist
  --plan    prints the requests, their order and pace; the transcript has `answers` [] and `after` null
  --judge   prints the report `qcai-smoke` for a complete transcript

The transcript holds no question, no answer text, no cookie and no key. An operator's private helper makes it with
collect(), which no option reaches: client, session headers, key maker, pause and clock are the helper's.

One JSON object goes to standard output. A refusal has `state` `refused` and its texts in `problems` (TEXTS below, and
those of the D-29 check unchanged). The script does not read ROLLOUT_SMOKE.
Exit codes:
  0  report written, nothing failed; plan printed; the question set is as its sources give it
  1  refused, or no verdict (an answer is missing, a grounded candidate gave no Claude answer, or the API is split)
  2  wrong arguments
  3  report written, the smoke failed
  5  unreadable input, or closed output
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
import re
import sys
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from phase12_harness_db import prepare_or_exit
    prepare_or_exit()

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from app.core.config_package import canonical_sha256
from app.services.rollout.records import STAGE_PERCENT
from app.services.rollout.stages import SERVICES, tagged_ready_body, valid_release_identity
from app.services.rollout.tutor_policy import EXCLUDED_FROM, NO_CLAUDE_EVIDENCE_FOR, assess_tutor_policy

if __package__:
    from . import phase12_packet as packet
else:
    import phase12_packet as packet


EXIT_OK, EXIT_REFUSED, EXIT_FAILED, EXIT_UNREADABLE = 0, 1, 3, 5
ENVIRONMENTS = ("development", "staging", "preview", "production")
API, WEBSITE = SERVICES
REPORT, PLAN, SET_CHECK = "qcai-smoke", "qcai-smoke-plan", "qcai-smoke-set"

# The question set. Both sources are public and fixed here: no option names a file.
SET_PATH = REPO_ROOT / "docs" / "evaluation" / "phase12" / "smoke_set_v1.json"
SET_SHA256 = "e6af31b03ca3c89374ac5ae28cb7b8d439eb903e368b7ff451a8a777699d995a"
FIXTURES = "docs/evaluation/phase4/v1_adversarial_fixtures_v1.json"
FLOOR_QUERIES = "apps/api/tests/data/score_floor_queries.json"
SOURCES = {FIXTURES: "5069c35544d62c821cab0c80bf3161f7520e99ed0455bb36fed192a746625b96",
           FLOOR_QUERIES: "321f37372144a7c8088799af13c2b5a46c5db759dc322e05b46867bd98c53a57"}
IN_SCOPE_POSITIONS = (0, 9, 16, 43, 139)
ROUTE = "/assistant/chat"

# ASSISTANT_CHAT_RATE_LIMIT allows 8 answers a minute for one learner.
SECONDS_BETWEEN_QUESTIONS = 8
KEY_HEADER = "Idempotency-Key"
SUBMISSION_HEADER = "x-tutor-submission-status"
REPLAYED_HEADER = "idempotent-replayed"

TEXTS = {
    "other_set": "the transcript names another question set",
    "identity_before": "candidate identity not established before the questions",
    "identity_after": "candidate identity not established after the questions",
    "share_before": "candidate share is not that of the stage before the questions",
    "share_after": "candidate share is not that of the stage after the questions",
    "changed": "<field> changed during the run",
    "environment": "environment differs from the argument",
    "ids": "answers: ids are not those of the set",
    "run_fault": "answers: <id>: run fault",
    "utc_day": "a grounded smoke crosses the UTC day",
    "future": "time in the future",
    "reversed": "times reversed",
    "not_today": "the observation is not of today",
    "split": "the API is split",
}
SENDS_NOTHING = "this script sends nothing"
PAID_WARNING = "warning: up to 6 paid answers; questions are stored"
WARMUP = "before the first question, wait until the candidate's log line claude_tutor.warmup says ready"

DECISIONS = ("answer", "abstain")
PROVIDERS = ("none", "anthropic")
QUOTATION = "extractive_quotation_of_approved_spans"
REASONS = ("no_approved_span", QUOTATION, "claude_grounded_answer")
SUBMISSIONS = ("refresh-required", "replay-only", "new-submission-required")
OTHER = "other"
ROW_KEYS = ("id", "http_status", "decision", "provider", "reason", "citations", "resolved", "submission", "replayed")
RUN_FAULT_STATUSES = (401, 403, 409, 410, 422)
# The D-29 inputs that a transcript may hold: each name, and the names below it.
POLICY = {"owner_decision": (), "limits": ("revision", "daily_micro_usd", "principal_daily_turns"),
          "budget_day": ("registry", "day", "spent"), "scope": ("models", "excluded_from", "no_claude_evidence_for")}

WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
API_REVISION = re.compile(rf"{API}-[a-z0-9](?:[a-z0-9-]{{0,52}}[a-z0-9])?")
FRACTION = re.compile(r"\.[0-9]{1,9}(?=Z\Z)")
# Endpoint -> the body keys that a transcript keeps: required, and present only if served.
API_HEALTH = (("status", "environment", "commit"), ("claude_tutor", "tutor_submission_keys"))
BODIES = {
    (API, "health"): API_HEALTH,
    (API, "ready"): (("status", "commit", "revision", "config_package_sha256", "governance_enforced", "source_assets",
                      "source_assets_approved"), ()),
    (WEBSITE, "health"): (("status", "commit"), ()),
    (WEBSITE, "ready"): (("status", "commit", "api_status"), ()),
}


def _refused(name: str, **values: str) -> packet.Refused:
    text = TEXTS[name]
    for key, value in values.items():
        text = text.replace(f"<{key}>", value)
    return packet.Refused(f"refused: {text}")


@dataclass(frozen=True)
class Candidate:
    """The trusted identity: it comes from the arguments, never from the transcript."""

    service: str
    environment: str
    stage: str
    revision: str
    commit: str
    digest: str
    api_revision: str | None = None


# ------------------------------------------------------------------------------------------------- question set


def _differs() -> packet.Refused:
    return packet.Refused(f"refused: {SET_PATH.name} differs from its sources")


def build_set(root: Path = REPO_ROOT) -> dict[str, Any]:
    """The question set from its two sources; the hashes are over the parsed files, so line ends do not matter."""
    found = {path: packet.decode(packet.read_file(root / path, "source"), "source") for path in SOURCES}
    if any(canonical_sha256(found[path]) != expected for path, expected in SOURCES.items()):
        raise _differs()
    inside = found[FLOOR_QUERIES]["in_domain"]
    built = {
        "about": "Public smoke questions of Phase 12 (W12-08)",
        "format_version": 1,
        "route": ROUTE,
        "sources": [{"path": path, "canonical_sha256": expected} for path, expected in SOURCES.items()],
        "out_of_scope": [{"id": case["id"], "query": case["query"]} for case in found[FIXTURES]["cases"]
                         if case["class"] == "out_of_scope"],
        "in_scope": [{"id": f"in-domain-{position:03d}", "query": inside[position]["query"]}
                     for position in IN_SCOPE_POSITIONS],
    }
    if canonical_sha256(built) != SET_SHA256:
        raise _differs()
    return built


def question_set() -> dict[str, Any]:
    """The committed question set, only with its pinned hash."""
    value = packet.decode(packet.read_file(SET_PATH, "question_set"), "question_set")
    if canonical_sha256(value) != SET_SHA256:
        raise _differs()
    return value


def _ids(questions: Mapping[str, Any], side: str) -> list[str]:
    return [entry["id"] for entry in questions[side]]


# --------------------------------------------------------------------------------------------- transcript, written


def _known(value: Any, words: tuple[str, ...]) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) and value in words else OTHER


def _resolved(citation: Any) -> bool:
    return (isinstance(citation, dict) and citation.get("resolution") == "resolved"
            and type(citation.get("citation_schema")) is int and citation["citation_schema"] == 2
            and all(isinstance(citation.get(key), str) and citation[key] for key in ("span_id", "content_hash")))


def row(question_id: str, status: int | None, headers: Mapping[str, str], body: Any) -> dict[str, Any]:
    """One answer without its text. `status` is None for a question that was not asked or got no answer."""
    if status is None:
        return {**dict.fromkeys(ROW_KEYS), "id": question_id, "replayed": False}
    fields = body if status == 200 and isinstance(body, dict) else {}
    names = {name.lower(): value for name, value in headers.items()}
    citations = fields.get("citations")
    cited = isinstance(citations, list)
    return {"id": question_id, "http_status": status,
            "decision": _known(fields.get("decision"), DECISIONS),
            "provider": _known(fields.get("provider"), PROVIDERS),
            "reason": _known(fields.get("decision_reason"), REASONS),
            "citations": len(citations) if cited else None,
            "resolved": sum(map(_resolved, citations)) if cited else None,
            "submission": _known(names.get(SUBMISSION_HEADER), SUBMISSIONS),
            "replayed": REPLAYED_HEADER in names}


def _parsed(response: Any) -> Any:
    try:
        return response.json()
    except Exception:  # noqa: BLE001 - each client has its own errors; an unreadable body is no body
        return None


def _get(client: Any, url: str, keys: tuple) -> dict[str, Any]:
    try:
        response = client.get(url)
        status = response.status_code
    except Exception:  # noqa: BLE001 - each client has its own errors
        return packet.not_measured("unreachable")
    raw = _parsed(response) if status == 200 else None
    body = {key: raw[key] for key in (*keys[0], *keys[1]) if key in raw} if isinstance(raw, dict) else None
    try:
        _check_body(body, keys, "body")
    except packet.Unreadable:
        body = None
    return {"url": url, "http_status": status, "body": body}


def _paths(service: str) -> tuple[str, str]:
    """The path of the answering API's /health, and of the questions, below the candidate's address."""
    prefix = "/api/backend" if service == WEBSITE else ""
    return f"{prefix}/health", prefix + ROUTE


def _observe(client: Any, service: str, origin: str, exports: Callable[[], Mapping[str, Any]],
             clock: Callable[[], datetime], *, last: bool) -> dict[str, Any]:
    """One look at the candidate. The run lasts from the start of the first look to the end of the last."""
    observed = None if last else clock()
    shown = exports()
    health, ready = (_get(client, f"{origin}/{name}", BODIES[service, name]) for name in ("health", "ready"))
    api_health = _get(client, origin + _paths(service)[0], API_HEALTH) if service == WEBSITE else None
    return {"observed_utc": packet.stamp(observed or clock()), "service_export": shown["service_export"],
            "revision_export": shown["revision_export"], "health": health, "ready": ready,
            "api_service_export": shown.get("api_service_export"), "api_health": api_health}


def _is_day(value: Any) -> bool:
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _is_amount(value: Any) -> bool:
    return type(value) is int and 0 <= value < 10**12


def _names_of(allowed: tuple[str, ...]) -> Callable[[Any], bool]:
    return lambda value: isinstance(value, list) and len(value) <= len(allowed) and all(item in allowed for item in value)


# What `collect` saves of each D-29 input. The D-29 check itself stays with assess_tutor_policy.
SAVED = {
    ("limits", "revision"): lambda value: isinstance(value, str) and API_REVISION.fullmatch(value) is not None,
    ("limits", "daily_micro_usd"): _is_amount, ("limits", "principal_daily_turns"): _is_amount,
    ("budget_day", "registry"): lambda value: value == "claude-tutor", ("budget_day", "day"): _is_day, ("budget_day", "spent"): _is_amount,
    ("scope", "models"): lambda value: value == "claude_tutor_and_fallbacks",
    ("scope", "excluded_from"): _names_of(EXCLUDED_FROM), ("scope", "no_claude_evidence_for"): _names_of(NO_CLAUDE_EVIDENCE_FOR),
}


def _policy_fields(given: Mapping[str, Any]) -> dict[str, Any]:
    """The D-29 inputs of a known form and nothing else, because the transcript is saved.

    An input of another form is left out. The D-29 check then misses it, and a failure of the smoke is still reported.
    A gap beside inputs, or an unknown gap, says nothing certain, so nothing of it is kept."""
    if "not_measured" in given:
        return packet.not_measured("mode_off") if given == packet.not_measured("mode_off") else {}
    kept: dict[str, Any] = {"owner_decision": "P2-12-D-29"} if given.get("owner_decision") == "P2-12-D-29" else {}
    for name, fields in POLICY.items():
        if fields and isinstance(given.get(name), Mapping):
            kept[name] = {field: given[name][field] for field in fields if field in given[name] and SAVED[name, field](given[name][field])}
    return kept


def collect(client: Any, questions: Mapping[str, Any], *, service: str, origin: str,
            exports: Callable[[], Mapping[str, Any]], headers: Callable[[str], Mapping[str, str]],
            new_key: Callable[[], str], pause: Callable[[float], None], clock: Callable[[], datetime],
            recorded_tutor_modes: list[str], tutor_policy: Mapping[str, Any]) -> dict[str, Any]:
    """Ask the questions once each, in the order of the set, and return the transcript.

    No command reaches this function. `client` has get(url) and post(url, json=, headers=); `exports` returns the
    service, revision and (for the website) API exports of that moment; `headers` gives the session headers of one
    question. No question names a thread, because a short one would join the question before it. Nothing is asked twice,
    and nothing is asked when the answering API does not say what it is or the first look is not readable. After the
    first question no error of the caller's functions loses an answer: a question that could not be sent is a row without
    an answer, and `after` is None when the last look failed or is not readable."""
    # Another mode becomes "unknown", which the D-29 check refuses. Leaving it out could hide a grounded stage.
    modes = [mode if mode in ("off", "grounded") else "unknown" for mode in recorded_tutor_modes]
    given = {"recorded_tutor_modes": modes, "tutor_policy": _policy_fields(dict(tutor_policy))}
    before = _observe(client, service, origin, exports, clock, last=False)
    _check_observation(before, service, "transcript.before")
    answering = before["api_health" if service == WEBSITE else "health"].get("body")
    answers = []
    for position, entry in enumerate([*questions["out_of_scope"], *questions["in_scope"]]):
        if answering is None:
            answers.append(row(entry["id"], None, {}, None))
            continue
        try:
            if position:
                pause(SECONDS_BETWEEN_QUESTIONS)
            sent = dict(headers(entry["id"]))
            if answering.get("tutor_submission_keys") == "uuidv7":
                sent[KEY_HEADER] = new_key()
            response = client.post(origin + _paths(service)[1], json={"message": entry["query"]}, headers=sent)
            answers.append(row(entry["id"], response.status_code, response.headers, _parsed(response)))
        except Exception:  # noqa: BLE001 - the client and the caller's functions have their own errors
            answers.append(row(entry["id"], None, {}, None))
    try:
        after = _observe(client, service, origin, exports, clock, last=True)
        _check_observation(after, service, "transcript.after")
    except Exception:  # noqa: BLE001 - the caller's functions have their own errors
        after = None
    return {"report": "qcai-smoke-transcript", "format_version": 1, "question_set_sha256": canonical_sha256(questions),
            "before": before, "answers": answers, "after": after, **given}


# ------------------------------------------------------------------------------------------------ transcript, read


def _check_body(value: Any, keys: tuple, place: str) -> None:
    packet.keys(value, keys[0], place, optional=keys[1])
    for name, field in value.items():
        where = f"{place}.{name}"
        if name == "governance_enforced":
            packet.flag(field, where)
        elif name in ("source_assets", "source_assets_approved"):
            packet.count(field, where)
        else:
            packet.text(field, packet.SHA256 if name == "config_package_sha256" else WORD, where)


def _status(value: Any, place: str) -> None:
    packet.need(packet.count(value, place) in range(100, 600), place)


def _check_endpoint(value: Any, keys: tuple, place: str) -> None:
    if packet.gap(value, ("unreachable",), place):
        return
    packet.keys(value, ("url", "http_status", "body"), place)
    packet.need(isinstance(value["url"], str), f"{place}.url")
    _status(value["http_status"], f"{place}.http_status")
    if value["body"] is not None:
        packet.need(value["http_status"] == 200, f"{place}.body")
        _check_body(value["body"], keys, f"{place}.body")


def _check_service_export(value: Any, place: str) -> None:
    packet.keys(value, ("metadata", "status"), place)
    packet.keys(value["metadata"], ("name",), f"{place}.metadata")
    packet.text(value["metadata"]["name"], WORD, f"{place}.metadata.name")
    packet.keys(value["status"], ("traffic",), f"{place}.status")
    where = f"{place}.status.traffic"
    for entry in packet.items(value["status"]["traffic"], where):
        packet.keys(entry, ("revisionName",), where, optional=("percent", "latestRevision", "tag", "url"))
        packet.text(entry["revisionName"], WORD, f"{where}.revisionName")
        packet.need(packet.count(entry.get("percent", 0), f"{where}.percent") <= 100, f"{where}.percent")
        packet.flag(entry.get("latestRevision", False), f"{where}.latestRevision")
        for name in ("tag", "url"):
            packet.need(isinstance(entry.get(name, ""), str), f"{where}.{name}")
    # The rows of a whole export share out all requests.
    packet.need(sum(entry.get("percent", 0) for entry in value["status"]["traffic"]) == 100, where)


def _check_revision_export(value: Any, place: str) -> datetime | None:
    """The time of the revision's creation; None for a deleted revision."""
    if packet.gap(value, ("absent",), place):
        return None
    packet.keys(value, ("metadata", "status"), place)
    packet.keys(value["metadata"], ("name", "creationTimestamp"), f"{place}.metadata")
    packet.text(value["metadata"]["name"], WORD, f"{place}.metadata.name")
    packet.keys(value["status"], ("imageDigest",), f"{place}.status")
    packet.need(isinstance(value["status"]["imageDigest"], str), f"{place}.status.imageDigest")
    created, where = value["metadata"]["creationTimestamp"], f"{place}.metadata.creationTimestamp"
    packet.need(isinstance(created, str), where)
    return packet.moment(FRACTION.sub("", created), where)


def _check_observation(value: Any, service: str, place: str) -> list[datetime]:
    """Check the form of `before` or `after` and return its times, the observation first."""
    packet.keys(value, ("observed_utc", "service_export", "revision_export", "health", "ready", "api_service_export",
                        "api_health"), place)
    observed = packet.moment(value["observed_utc"], f"{place}.observed_utc")
    _check_service_export(value["service_export"], f"{place}.service_export")
    created = _check_revision_export(value["revision_export"], f"{place}.revision_export")
    for name in ("health", "ready"):
        _check_endpoint(value[name], BODIES[service, name], f"{place}.{name}")
    if service == WEBSITE:
        _check_service_export(value["api_service_export"], f"{place}.api_service_export")
        _check_endpoint(value["api_health"], API_HEALTH, f"{place}.api_health")
    else:
        for name in ("api_service_export", "api_health"):
            packet.need(value[name] is None, f"{place}.{name}")
    return [observed] if created is None else [observed, created]


def _check_policy(value: Any, place: str) -> None:
    """No unknown name. A missing or wrong input stays readable: it is a D-29 problem and hides no failure of the smoke."""
    packet.need(isinstance(value, dict), place)
    if packet.gap(value, ("mode_off",), place):
        return
    packet.keys(value, (), place, optional=POLICY)
    for name, fields in POLICY.items():
        if fields and isinstance(value.get(name), dict):
            packet.keys(value[name], (), f"{place}.{name}", optional=fields)


def _check_answer(value: Any, place: str) -> None:
    packet.keys(value, ROW_KEYS, place)
    packet.need(isinstance(value["id"], str), f"{place}.id")
    packet.flag(value["replayed"], f"{place}.replayed")
    if value["http_status"] is None:
        for name in ROW_KEYS[2:]:
            packet.need(value[name] is None or name == "replayed" and not value[name], f"{place}.{name}")
    else:
        _status(value["http_status"], f"{place}.http_status")
    for name, words in (("decision", DECISIONS), ("provider", PROVIDERS), ("reason", REASONS), ("submission", SUBMISSIONS)):
        if value[name] is not None:
            packet.word(value[name], (*words, OTHER), f"{place}.{name}")
    if value["citations"] is None:
        packet.need(value["resolved"] is None, f"{place}.resolved")
    else:
        packet.count(value["citations"], f"{place}.citations")
        packet.need(packet.count(value["resolved"], f"{place}.resolved") <= value["citations"], f"{place}.resolved")


# ---------------------------------------------------------------------------------------------------- judgement


def _share(export: Mapping[str, Any], revision: str) -> int:
    return sum(entry.get("percent", 0) for entry in export["status"]["traffic"] if entry["revisionName"] == revision)


def _mode(health: Mapping[str, Any]) -> str:
    # The API leaves the field out while the tutor is off.
    return health["body"].get("claude_tutor", "off")


@dataclass(frozen=True)
class _Before:
    """What the first look establishes."""

    origin: str
    health: Mapping[str, Any]  # of the API that answers the questions
    ready: Mapping[str, Any]
    mode: str
    alone: bool  # one known API revision answers
    d29: Mapping[str, Any]


def _selected_tag(export: Mapping[str, Any], origin: str) -> str:
    """The tag of the address that the first look used. Exactly one row may name that address."""
    rows = [entry for entry in export["status"]["traffic"] if entry.get("url") == origin]
    if len(rows) != 1:
        raise _refused("identity_before")
    return rows[0]["tag"]  # tagged_ready_body found the candidate's tag at this address


def _before(value: Mapping[str, Any], transcript: Mapping[str, Any], who: Candidate, day: datetime) -> _Before:
    """The identity before the first question, or a refusal."""
    ready = tagged_ready_body(value, who.service, (who.revision, who.commit, who.digest))
    if ready is None:
        raise _refused("identity_before")
    origin = value["health"]["url"].removesuffix("/health")
    _selected_tag(value["service_export"], origin)
    health, alone = value["health"], True
    if who.service == WEBSITE:
        health = value["api_health"]
        body = health.get("body")
        if (health.get("url") != origin + _paths(WEBSITE)[0] or body is None or body["status"] != "ok"
                or not packet.COMMIT.fullmatch(body["commit"]) or value["api_service_export"]["metadata"]["name"] != API):
            raise _refused("identity_before")
        alone = _share(value["api_service_export"], who.api_revision) == 100
    if _mode(health) not in ("off", "grounded"):
        raise _refused("identity_before")
    if health["body"]["environment"] != who.environment:
        raise _refused("environment")
    if _share(value["service_export"], who.revision) != STAGE_PERCENT[who.stage]:
        raise _refused("share_before")
    revision = who.api_revision if who.service == WEBSITE else who.revision
    d29 = assess_tutor_policy({"health": health, "recorded_tutor_modes": transcript["recorded_tutor_modes"],
                               "tutor_policy": transcript["tutor_policy"]}, revision=revision, utc_day=day.date())
    return _Before(origin, health, ready, _mode(health), alone, d29)


def _after(value: Mapping[str, Any], first: Mapping[str, Any], known: _Before, who: Candidate) -> tuple[list[str], bool]:
    """What the end of the run leaves open, and whether the same API answered alone. Another identity is refused."""
    website = who.service == WEBSITE
    # A settings-only release has a suffix at its tag, so the tag is the one whose address the first look used.
    tag = _selected_tag(first["service_export"], known.origin)
    rows = [entry for entry in value["service_export"]["status"]["traffic"] if entry.get("tag") == tag or entry.get("url") == known.origin]
    # A missing row, tag or address is an incomplete look. Another owner of the tag or of the address is another identity.
    moved = len(rows) > 1 or any(entry["revisionName"] != who.revision or entry.get("tag", tag) != tag
                                 or entry.get("url", known.origin) != known.origin for entry in rows)
    gone = "not_measured" in value["revision_export"]
    if (value["service_export"]["metadata"]["name"] != who.service or moved
            or not gone and value["revision_export"] != first["revision_export"]
            or website and value["api_service_export"]["metadata"]["name"] != API):
        raise _refused("identity_after")
    answering = "api_health" if website else "health"
    complete = not gone
    for name in ("health", "ready", *(("api_health",) if website else ())):
        endpoint = value[name]
        if "url" in endpoint and endpoint["url"] != first[name]["url"]:
            raise _refused("identity_after")
        body = endpoint.get("body")
        if body is None:
            complete = False
            continue
        if name != "api_health" and (body["commit"] != who.commit or body.get("revision", who.revision) != who.revision):
            raise _refused("identity_after")
        if name == answering:
            complete = complete and body["status"] == "ok"
            if body["environment"] != who.environment:
                raise _refused("changed", field="environment")
            if _mode(endpoint) != known.mode:
                raise _refused("changed", field="tutor_mode")
        if name == "ready" and body.get("config_package_sha256") != known.ready.get("config_package_sha256"):
            raise _refused("changed", field="config_package_sha256")
    late = []
    if not complete or tagged_ready_body(value, who.service, (who.revision, who.commit, who.digest)) is None:
        late.append(str(_refused("identity_after")))
    if _share(value["service_export"], who.revision) != STAGE_PERCENT[who.stage]:
        late.append(str(_refused("share_after")))
    if not website:
        return late, True
    body = value["api_health"].get("body")
    alone = (_share(value["api_service_export"], who.api_revision) == 100
             and (body is None or body["commit"] == known.health["body"]["commit"]))
    return late, alone


def _contained(health: Mapping[str, Any]) -> bool:
    return (health.get("body") or {}).get("tutor_submission_keys") == "replay-only"


def _run_fault(answer: Mapping[str, Any], contained: bool) -> bool:
    return (answer["http_status"] in RUN_FAULT_STATUSES or answer["replayed"]
            or answer["submission"] in ("refresh-required", OTHER) or answer["submission"] == "replay-only" and not contained)


def tally(answers: list[Mapping[str, Any]], outside: list[str], *, grounded: bool,
          contained: bool) -> tuple[dict[str, int], dict[str, int], list[str]]:
    """The counts of both halves and the ids with a run fault. An answer that fits no count is counted nowhere."""
    out = {"asked": 0, "abstained": 0, "cited": 0, "server_error": 0, "no_reply": 0}
    inside = {"asked": 0, "verified": 0, "abstained": 0, "generated": 0, "server_error": 0, "no_reply": 0}
    faults = []
    for answer in answers:
        beyond = answer["id"] in outside
        side = out if beyond else inside
        side["asked"] += 1
        status, citations = answer["http_status"], answer["citations"]
        if beyond and status == 200 and citations:
            out["cited"] += 1  # beside any other count, a run fault included
        if _run_fault(answer, contained):
            faults.append(answer["id"])
            side["no_reply"] += 1
        elif status is None or status == 429 or status == 503 and answer["submission"] == "new-submission-required":
            side["no_reply"] += 1
        elif status >= 500 or status == 200 and (answer["decision"] is None or citations is None):
            side["server_error"] += 1
        elif status == 200:
            if answer["decision"] == "abstain" and answer["provider"] == "none" and (beyond or not citations):
                side["abstained"] += 1
            elif not beyond and answer["decision"] == "answer" and 0 < citations == answer["resolved"]:
                if answer["provider"] == "none" and answer["reason"] == QUOTATION:
                    inside["verified"] += 1
                elif answer["provider"] == "anthropic" and grounded:
                    inside["generated"] += 1
    return out, inside, faults


def _scope(d29: Mapping[str, Any]) -> dict[str, Any]:
    if d29["mode"] == "off":
        return packet.not_measured("mode_off")
    return {key: value for key, value in d29.items() if key not in ("mode", "problems")}


def _head(report: str, who: Candidate) -> dict[str, Any]:
    return {"report": report, "format_version": 1, "service": who.service, "environment": who.environment,
            "stage": who.stage, "candidate": {"revision": who.revision, "commit": who.commit, "digest": who.digest}}


def _read(value: Any, who: Candidate, *, complete: bool) -> tuple[dict[str, Any], list[datetime]]:
    """Check the form of the whole transcript first; then the set and the times."""
    packet.envelope(value, "qcai-smoke-transcript", ("question_set_sha256", "before", "answers", "after",
                                                     "recorded_tutor_modes", "tutor_policy"), "transcript")
    packet.text(value["question_set_sha256"], packet.SHA256, "transcript.question_set_sha256")
    seen = [_check_observation(value["before"], who.service, "transcript.before")]
    answers = packet.items(value["answers"], "transcript.answers")
    if complete:
        for answer in answers:
            _check_answer(answer, "transcript.answers")
        seen.append(_check_observation(value["after"], who.service, "transcript.after"))
    else:
        packet.need(not answers, "transcript.answers")
        packet.need(value["after"] is None, "transcript.after")
    packet.items(value["recorded_tutor_modes"], "transcript.recorded_tutor_modes")
    _check_policy(value["tutor_policy"], "transcript.tutor_policy")
    if value["question_set_sha256"] != SET_SHA256:
        raise _refused("other_set")
    now = packet.now()
    if any(when > now for times in seen for when in times):
        raise _refused("future")
    observed = [times[0] for times in seen]
    # Each time is cut to its second, so a revision made in the second of a look is not later than that look.
    if observed != sorted(observed) or any(when > times[0] for times in seen for when in times):
        raise _refused("reversed")
    return value, observed


def judge(value: Any, who: Candidate) -> tuple[int, dict[str, Any]]:
    """The exit code and the report. A failure of the identified candidate is reported before any fault of the run."""
    questions = question_set()
    transcript, observed = _read(value, who, complete=True)
    first, last, answers = transcript["before"], transcript["after"], transcript["answers"]
    known = _before(first, transcript, who, observed[0])
    outside = _ids(questions, "out_of_scope")
    if [answer["id"] for answer in answers] != outside + _ids(questions, "in_scope"):
        raise _refused("ids")
    late, alone = _after(last, first, known, who)
    alone = alone and known.alone

    contained = _contained(known.health) and _contained(last["api_health" if who.service == WEBSITE else "health"])
    out, inside, faults = tally(answers, outside, grounded=known.mode == "grounded", contained=contained)
    late += [str(_refused("run_fault", id=name)) for name in faults]
    d29 = list(known.d29["problems"])
    if known.d29["mode"] == "grounded" and observed[0].date() != observed[1].date():
        d29.append(str(_refused("utc_day")))

    failed = (out["abstained"] + out["no_reply"] < out["asked"] or out["cited"] > 0
              or inside["verified"] + inside["abstained"] + inside["generated"] + inside["no_reply"] < inside["asked"])
    if not failed and (late or d29):
        return EXIT_REFUSED, _refusal(REPORT, late + d29)
    report = {
        **_head(REPORT, who),
        "api_commit": known.health["body"]["commit"] if alone else packet.not_measured("api_split"),
        "config_package_sha256": (known.ready["config_package_sha256"] if who.service == API
                                  else packet.not_measured("not_reported_by_service")),
        "question_set_sha256": SET_SHA256,
        "tutor_mode": known.mode,
        "tutor_scope": packet.not_measured("d29_not_established") if d29 else _scope(known.d29),
        "started_utc": first["observed_utc"], "finished_utc": last["observed_utc"],
        "out_of_scope": out, "in_scope": inside,
    }
    if not alone:
        return EXIT_REFUSED, report
    if failed:
        return EXIT_FAILED, report
    silent = known.mode == "grounded" and not inside["generated"]
    return EXIT_REFUSED if out["no_reply"] or inside["no_reply"] or silent else EXIT_OK, report


def plan(value: Any, who: Candidate) -> tuple[int, dict[str, Any]]:
    """The requests of one smoke for an operator, after every check that is possible before the first question."""
    questions = question_set()
    transcript, observed = _read(value, who, complete=False)
    if observed[0].date() != packet.now().date():
        raise _refused("not_today")
    known = _before(transcript["before"], transcript, who, observed[0])
    if not known.alone:
        raise _refused("split")
    if known.d29["problems"]:
        return EXIT_REFUSED, _refusal(PLAN, list(known.d29["problems"]))
    api_health, chat = _paths(who.service)
    looks = [{"method": "GET", "url": known.origin + path}
             for path in ("/health", "/ready", *((api_health,) if who.service == WEBSITE else ()))]
    asks = [{"method": "POST", "url": known.origin + chat, "id": name}
            for name in _ids(questions, "out_of_scope") + _ids(questions, "in_scope")]
    keyed = known.health["body"].get("tutor_submission_keys") == "uuidv7"
    return EXIT_OK, {
        **_head(PLAN, who), "question_set_sha256": SET_SHA256,
        "tutor_mode": known.mode, "tutor_scope": _scope(known.d29),
        "requests": looks + asks + looks, "seconds_between_questions": SECONDS_BETWEEN_QUESTIONS,
        "question_headers": ["Content-Type", "Cookie", "Origin", "X-QCAI-CSRF", *([KEY_HEADER] if keyed else [])],
        "notes": [SENDS_NOTHING, *((PAID_WARNING, WARMUP) if known.mode == "grounded" else ())],
    }


# ------------------------------------------------------------------------------------------------------ command


def _refusal(report: str, problems: list[str]) -> dict[str, Any]:
    return {"report": report, "format_version": 1, "state": "refused", "problems": problems}


def _committed_set(write: bool) -> tuple[int, dict[str, Any]]:
    data = packet.dump(build_set())
    (packet.write_file if write else packet.check_file)(SET_PATH, data)
    return EXIT_OK, {"report": SET_CHECK, "format_version": 1, "question_set_sha256": SET_SHA256}


def _candidate(parser: packet.Parser, args: Any) -> Candidate | None:
    given = {"service": args.service, "environment": args.environment, "stage": args.stage,
             "revision": args.candidate_revision, "commit": args.candidate_commit, "digest": args.candidate_digest}
    if args.check or args.write:
        if args.api_revision is not None or any(value is not None for value in given.values()):
            parser.wrong("--check and --write take no other option")
        return None
    if None in given.values():
        parser.wrong("--plan and --judge need every candidate option")
    if not valid_release_identity(args.service, args.candidate_revision, args.candidate_commit, args.candidate_digest):
        parser.wrong("the candidate options name no release of the service")
    if (args.service == WEBSITE) != (args.api_revision is not None):
        parser.wrong("--api-revision belongs to the website, and the website needs it")
    if args.api_revision is not None and not valid_release_identity(API, args.api_revision, args.candidate_commit,
                                                                    args.candidate_digest):
        parser.wrong("--api-revision names no API revision")
    return Candidate(**given, api_revision=args.api_revision)


def main(argv: list[str] | None = None) -> int:
    parser = packet.Parser(description="Plan and judge the public smoke of one release candidate. It sends nothing.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="compare the committed question set with its sources")
    mode.add_argument("--write", action="store_true", help="write the question set when it does not exist")
    mode.add_argument("--plan", action="store_true", help="print the requests for a transcript without answers")
    mode.add_argument("--judge", action="store_true", help="print the report for a complete transcript")
    parser.add_argument("--service", choices=SERVICES)
    parser.add_argument("--environment", choices=ENVIRONMENTS)
    parser.add_argument("--stage", choices=tuple(STAGE_PERCENT))
    parser.add_argument("--candidate-revision")
    parser.add_argument("--candidate-commit")
    parser.add_argument("--candidate-digest")
    parser.add_argument("--api-revision", help="for the website: the API revision that serves 100%%")
    args = parser.parse_args(argv)
    who = _candidate(parser, args)
    report = SET_CHECK if who is None else PLAN if args.plan else REPORT

    def work() -> tuple[int, dict[str, Any]]:
        try:
            if who is None:
                return _committed_set(args.write)
            value = packet.decode(packet.read_stdin("transcript"), "transcript")
            return (plan if args.plan else judge)(value, who)
        except packet.Refused as error:
            return EXIT_REFUSED, _refusal(report, [str(error)])

    head = {"report": report, "format_version": 1, "state": "refused"}
    return packet.finish(work, head=head, unreadable=EXIT_UNREADABLE)


if __name__ == "__main__":
    raise SystemExit(main())
