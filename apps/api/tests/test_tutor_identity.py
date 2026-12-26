"""DI-419. Public identity is a bounded observation, independent of the release verdict."""

from datetime import UTC, datetime, timedelta
import hashlib
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import main
from app.core.structured_logging import FIELDS
from app.gateway import claude_tutor as tutor
from app.services import ledger
from app.services.rollout import recommission_gate, records
from scripts import deployment_record, post_release_smoke as smoke, synthetic_probe
import test_phase12_admission as admission
import test_phase12_recommission_check as command
import test_phase12_stage_records as stages


FIELD = "claude_tutor_identity"
NOW = datetime(2030, 1, 1, tzinfo=UTC)
ACTIVE = tutor.ClaudeTutorSettings(mode="grounded", expires_at=NOW + timedelta(seconds=1))
MEMBERS = ("configured_model", "lesson_prompt_sha256", "reading_prompt_sha256", "output_schema_sha256")


def _sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _expected():
    schema = tutor.OUTPUT_SCHEMA
    return dict(configured_model=ACTIVE.model,
                lesson_prompt_sha256=_sha({"system": tutor.STABLE_SYSTEM_PROMPT, "schema": schema}),
                reading_prompt_sha256=_sha({"system": tutor.READING_SYSTEM_PROMPT, "schema": schema}),
                output_schema_sha256=_sha(schema))


@pytest.fixture
def grounded(monkeypatch):
    monkeypatch.setattr(tutor, "get_claude_tutor_settings", lambda: ACTIVE)
    monkeypatch.setattr(tutor, "_utc_now", lambda: NOW)
    # Exercise the real application lifespan without preparing any provider.
    monkeypatch.setattr(main.tutor_warmup, "start", lambda _: None)
    if hasattr(main, "_registered_tutor_identity"):
        main._registered_tutor_identity.cache_clear()
    yield
    if hasattr(main, "_registered_tutor_identity"):
        main._registered_tutor_identity.cache_clear()


def test_ready_identity_matches_the_writer_excludes_sensitive_fields_and_expires_during_polling(grounded, monkeypatch):
    with TestClient(main.app) as client:
        expected = _expected()
        assert expected["lesson_prompt_sha256"] == tutor.PROMPT_SHA256
        assert expected["reading_prompt_sha256"] == tutor.READING_PROMPT_SHA256
        assert expected["lesson_prompt_sha256"] != expected["reading_prompt_sha256"]
        health = client.get("/health").json()
        assert health["claude_tutor"] == "grounded" and FIELD not in health
        for _ in range(3):
            ready = client.get("/ready")
            assert ready.status_code == 200 and ready.json()["status"] == "ready"
            obj = ready.json()[FIELD]
            assert obj == expected and set(obj) == set(MEMBERS)
            text = json.dumps(obj).lower()
            for word in ("key", "price", "budget", "cap", "prompt text", "question", "secret", "token", "cost"):
                assert word not in text
            for prompt in (tutor.STABLE_SYSTEM_PROMPT, tutor.READING_SYSTEM_PROMPT):
                assert prompt not in text
        assert main._registered_tutor_identity.cache_info().misses == 1
        monkeypatch.setattr(tutor, "_utc_now", lambda: ACTIVE.expires_at)
        assert FIELD not in client.get("/ready").json()
        assert "claude_tutor" not in client.get("/health").json()


@pytest.mark.parametrize("case", ["off", "expired", "invalid", "building", "degraded"])
def test_no_identity_outside_successful_grounded_readiness(grounded, monkeypatch, case):
    if case == "off":
        monkeypatch.setattr(tutor, "get_claude_tutor_settings", lambda: ACTIVE.model_copy(update={"mode": "off"}))
    if case == "expired":
        monkeypatch.setattr(tutor, "_utc_now", lambda: ACTIVE.expires_at)
    if case == "invalid":
        monkeypatch.setattr(tutor, "current_settings", lambda *args: None)
    if case == "building":
        monkeypatch.setattr(main, "get_course_store", lambda: SimpleNamespace(lessons=[]))
    if case == "degraded":
        def unavailable():
            raise RuntimeError("unavailable")
        monkeypatch.setattr(main, "SessionLocal", unavailable)
    if case in ("building", "degraded"):
        monkeypatch.setattr(main, "_build_fields", lambda: {})
    response = TestClient(main.app).get("/ready")
    assert response.status_code == (503 if case in ("building", "degraded") else 200)
    assert FIELD not in response.json()


@pytest.mark.parametrize("change,member", [
    ("model", "configured_model"), ("PROMPT_SHA256", "lesson_prompt_sha256"),
    ("READING_PROMPT_SHA256", "reading_prompt_sha256"), ("STABLE_SYSTEM_PROMPT", "lesson_prompt_sha256"),
    ("READING_SYSTEM_PROMPT", "reading_prompt_sha256"), ("OUTPUT_SCHEMA", "output_schema_sha256"),
    ("package", "lesson_prompt_sha256"), ("unserializable", "output_schema_sha256"),
])
def test_startup_reports_unregistered_members_once_without_values(grounded, monkeypatch, caplog, change, member):
    marker = "unregistered-private-marker"
    if change == "model":
        monkeypatch.setattr(tutor, "get_claude_tutor_settings", lambda: ACTIVE.model_copy(update={"model": marker}))
    elif change == "package":
        monkeypatch.setattr(ledger, "_CLAUDE_PROMPTS", {})
    elif change == "unserializable":
        monkeypatch.setattr(tutor, "OUTPUT_SCHEMA", {"x": object()})
    else:
        monkeypatch.setattr(tutor, change, {"test": marker} if change == "OUTPUT_SCHEMA" else marker)
    with TestClient(main.app) as client:
        def events():
            fields = [getattr(row, FIELDS, {}) for row in caplog.records]
            return [data for data in fields if data.get("event") == "claude_tutor.identity_unregistered"]

        line, = events()  # Before the first probe.
        assert set(line) == {"event", "members"} and member in line["members"]
        assert set(line["members"]) <= set(MEMBERS)
        row, = [row for row in caplog.records if (getattr(row, FIELDS, {}) or {}).get("event") == line["event"]]
        assert row.levelname == "WARNING"
        if change == "unserializable":
            assert line["members"] == list(MEMBERS)
        for _ in range(2):
            ready = client.get("/ready")
            assert ready.status_code == 200 and FIELD not in ready.json()
        assert client.get("/health").json()["claude_tutor"] == "grounded"
        assert events() == [line] and marker not in caplog.text and marker not in str(line)


def test_swapping_valid_prompt_roles_hides_the_identity_without_changing_audit_membership(grounded, monkeypatch):
    from dataclasses import replace

    package = main.get_config_package(main.settings)
    pins = ledger._CLAUDE_PROMPTS[package.sha256]
    assert pins.lesson_prompt_sha256 == tutor.PROMPT_SHA256
    assert pins.reading_prompt_sha256 == tutor.READING_PROMPT_SHA256
    assert all(None not in row.allowed_prompts() for row in ledger._CLAUDE_PROMPTS.values())
    swapped = replace(pins, lesson_prompt_sha256=pins.reading_prompt_sha256,
                      reading_prompt_sha256=pins.lesson_prompt_sha256)
    assert set(swapped.allowed_prompts()) == set(pins.allowed_prompts())
    monkeypatch.setitem(ledger._CLAUDE_PROMPTS, package.sha256, swapped)
    assert FIELD not in TestClient(main.app).get("/ready").json()


def _warnings(body):
    return [text for text in body["warnings"] if "tutor identity" in text]


def test_recommission_reports_each_change_without_modifying_the_strict_report_or_gate(tmp_path, monkeypatch, capsys):
    data, scope, options, args, _, _ = command._setup(monkeypatch, tmp_path)
    data["health"]["body"]["claude_tutor"] = "grounded"
    before, original, old = command._submit(monkeypatch, capsys, data, scope, options, args)
    current = _expected()
    first = dict(configured_model="claude-opus-5", lesson_prompt_sha256="a"*64,
                 reading_prompt_sha256="b"*64, output_schema_sha256="c"*64)
    data["incumbent_ready"]["body"][FIELD] = first
    data["ready"]["body"][FIELD] = current
    after, result, new = command._submit(monkeypatch, capsys, data, scope, options, args)
    assert before == after == 0 and original["recommission"] == result["recommission"]
    assert result["recommission"]["claude_tutor"] == "not_covered"
    assert recommission_gate.TUTOR_WARNING in result["warnings"]
    assert old.decision == new.decision == "refused" and old.problems == new.problems
    assert _warnings(result) == [
        f"warning: tutor identity changed: {key}: {first[key][:12] if key != 'configured_model' else first[key]}"
        f" -> {current[key][:12] if key != 'configured_model' else current[key]}" for key in MEMBERS
    ]
    for name in MEMBERS[1:]:
        assert current[name] not in str(result) and first[name] not in str(result)


def test_recommission_compares_complete_hashes_even_when_display_prefixes_match(tmp_path, monkeypatch, capsys):
    data, _, _, args, _, _ = command._setup(monkeypatch, tmp_path)
    data["health"]["body"]["claude_tutor"] = "grounded"
    obj = _expected()
    data["ready"]["body"][FIELD] = obj
    data["incumbent_ready"]["body"][FIELD] = obj.copy()
    code, report = command._command(monkeypatch, capsys, args, data)
    assert code == 0 and _warnings(report) == ["warning: tutor identity unchanged"]
    short = obj["lesson_prompt_sha256"][:12]
    data["incumbent_ready"]["body"][FIELD]["lesson_prompt_sha256"] = short + "a"*52
    code, report = command._command(monkeypatch, capsys, args, data)
    assert code == 0 and _warnings(report) == [f"warning: tutor identity changed: lesson_prompt_sha256: {short} -> {short}"]


@pytest.mark.parametrize("missing", ["ready", "incumbent_ready", "both"])
def test_an_older_side_is_not_reported_even_when_the_other_is_grounded(tmp_path, monkeypatch, capsys, missing):
    data, _, _, args, _, _ = command._setup(monkeypatch, tmp_path)
    data["health"]["body"]["claude_tutor"] = "grounded"
    absent = []
    for side, name in (("incumbent_ready", "incumbent"), ("ready", "candidate")):
        if missing in (side, "both"):
            absent.append(f"warning: tutor identity: {name} not reported")
        else:
            data[side]["body"][FIELD] = _expected()
    code, result = command._command(monkeypatch, capsys, args, data)
    assert code == 0 and result["recommission"]["claude_tutor"] == "not_covered"
    assert _warnings(result) == absent


@pytest.mark.parametrize("bad", [None, [], {}, {"configured_model": "private-marker"},
                                 {"configured_model": ["private-marker"]}, {"lesson_prompt_sha256": "private-marker"},
                                 {"output_schema_sha256": "f"*63}, {"unexpected": "private-marker"},
                                 {"lesson_prompt_sha256": 1}, {"lesson_prompt_sha256": None},
                                 {"reading_prompt_sha256": "F"*64}, {"output_schema_sha256": "f"*64 + "private-marker"},
                                 {"output_schema_sha256": "f"*64 + "\n"}])
def test_malformed_readiness_cannot_echo_values_or_change_the_outcome(tmp_path, monkeypatch, capsys, bad):
    data, _, _, args, _, _ = command._setup(monkeypatch, tmp_path)
    data["health"]["body"]["claude_tutor"] = "grounded"
    data["incumbent_ready"]["body"][FIELD] = _expected()
    data["ready"]["body"][FIELD] = _expected() | bad if bad and isinstance(bad, dict) else bad
    code, result = command._command(monkeypatch, capsys, args, data)
    assert code == 0 and _warnings(result) == ["warning: tutor identity: candidate not reported"]


def test_strict_records_and_smoke_keep_their_projection_and_the_probe_ignores_the_extension():
    package = admission._package()
    side = stages._example(package)["candidate"]
    ready = side["ready"]
    enriched = {**ready, FIELD: _expected()}
    assert deployment_record.ready_versions(ready) == deployment_record.ready_versions(enriched) == ready
    assert FIELD not in deployment_record.READY_VERSION_KEYS
    inputs = dict(service=stages.SERVICE, repository=stages.REPO, may_be_missing=False, package_sha=package.sha256)
    records._validate_side(side, **inputs)
    with pytest.raises(records.StageRefused, match="unexpected record field"):
        records._validate_side({**side, "ready": enriched}, **inputs)

    def transcript(body):
        response = SimpleNamespace(status_code=200, json=lambda: body)
        client = SimpleNamespace(get=lambda _: response)
        return smoke._get(client, "https://example.invalid/ready", smoke.BODIES[smoke.API, "ready"])["body"]

    projected = transcript(ready)
    assert projected and projected == transcript(enriched) and FIELD not in projected
    with pytest.raises(smoke.packet.Unreadable):
        smoke._check_body({**projected, FIELD: _expected()}, smoke.BODIES[smoke.API, "ready"], "body")
    checks = synthetic_probe.api_checks("example.invalid", {"body": side["health"]}, {"body": enriched}, side["commit"])
    assert checks and all(check.ok for check in checks)


@pytest.mark.parametrize("member", MEMBERS)
def test_a_change_of_one_member_alone_is_named(tmp_path, monkeypatch, capsys, member):
    data, _, _, args, _, _ = command._setup(monkeypatch, tmp_path)
    data["health"]["body"]["claude_tutor"] = "grounded"
    current = _expected()
    old = "claude-opus-5" if member == "configured_model" else "a" * 64
    data["ready"]["body"][FIELD] = current
    data["incumbent_ready"]["body"][FIELD] = current | {member: old}
    code, report = command._command(monkeypatch, capsys, args, data)
    before, after = (old, current[member]) if member == "configured_model" else (old[:12], current[member][:12])
    assert code == 0 and _warnings(report) == [f"warning: tutor identity changed: {member}: {before} -> {after}"]


@pytest.mark.parametrize("side,name", [("incumbent_ready", "incumbent"), ("ready", "candidate")])
def test_an_unmeasured_side_is_not_compared(tmp_path, monkeypatch, capsys, side, name):
    data, _, _, args, _, _ = command._setup(monkeypatch, tmp_path)
    data["health"]["body"]["claude_tutor"] = "grounded"
    for part in ("ready", "incumbent_ready"):
        data[part]["body"][FIELD] = _expected()
    data[side]["body"]["config_package_sha256"] = "9" * 64
    code, report = command._command(monkeypatch, capsys, args, data)
    assert code == 1 and report["recommission"] is None
    assert _warnings(report) == [f"warning: tutor identity: {name} not reported"]
