"""Ledger audit of every shipped package (DI-49). One chain can contain different released packages and prompt generations."""

from collections import Counter
from dataclasses import replace
import json

import pytest
from sqlalchemy import event

from package_history import historical_package
from app.core import config_package
from app.core.config import Settings
from app.gateway import claude_tutor
from app.services import ledger
from test_response_ledger_provenance import (
    CLAIM, PACKAGE, _changed, _legacy, _load_verify_script, _run_worker, isolated,
)
from test_v2_ledger_records import on_record
from tutor_fakes import make_entry


INITIAL = "8931ec8bdea8c1c2aca116077dd6cf0f94653bcaa603d2287b6f97b0d2fe5604"
LESSON = "5f3899a7e79f33bc6c00d4934d900e880d62e3b492758713dbc0c6057e77553b"
READING = "a5290e9ea58b534b942493f2b62ad6df68da29b9aac854517d63779041032a9b"
MODELS = ("claude-opus-5-5", "claude-opus-5", "claude-opus-4-8")


@pytest.fixture(scope="module")
def packages():
    folder = config_package.DEFAULT_PACKAGE_PATH.parent
    return {n: config_package.load_config_package(folder / f"v{n}.json", governed=True)
            for n in range(config_package.FIRST_RETAINED_SCHEMA, config_package.LATEST_SCHEMA_VERSION + 1)}


def _entry(package, prompt=None, model=MODELS[0]):
    delivery = _legacy(claims=CLAIM)
    if prompt:
        delivery = replace(delivery, generator_id="claude-grounded-v1", model=model)
    entry = ledger.build_legacy_entry(delivery, settings=Settings(), package=package, manifest_sha256=None)
    return _changed(entry, entry_provenance={"evidential_prompt_hash": prompt}) if prompt else entry


def _stamp(entry, package):
    return entry.model_copy(update={"versions": entry.versions.model_copy(update={
        "config_package_version": package.package_version, "config_package_sha256": package.sha256,
    })})


def _append(factory, entry):
    ledger.append_ledger_entry(entry, session_factory=factory, budget_ms=5000)


def test_four_packages_share_one_sound_chain_and_use_their_own_pins(isolated, packages):
    _, factory = isolated
    two_pass = on_record().entry
    for n in (9, 10, 11, 12):
        p = packages[n]
        _append(factory, _entry(p))
        _append(factory, _entry(p, LESSON))
        _append(factory, _stamp(_changed(two_pass), p))
    with factory() as db:
        assert ledger.verify_response_ledger(db).ok
        report = ledger.ledger_provenance(db, PACKAGE)
    assert (report["records"], report["checked"], report["other_package"], report["not_compared"]) == (12, 12, 9, 0)
    assert report["problem_count"] == 0 and report["problems"] == []
    for n in (9, 10, 11, 12):
        assert report["by_package"][packages[n].package_version] == {"checked": 3, "not_compared": 0}


@pytest.mark.parametrize("n,prompt", [(9, INITIAL), (9, LESSON), (10, LESSON), (11, LESSON),
                                       (11, READING), (12, LESSON), (12, READING)])
def test_released_claude_pins_are_independent_of_the_running_writer(packages, monkeypatch, n, prompt):
    p = packages[n]
    entries = [_entry(p, prompt, model).model_dump(mode="json") for model in MODELS]
    monkeypatch.setattr(claude_tutor, "PROMPT_SHA256", "f" * 64)
    monkeypatch.setattr(claude_tutor, "GENERATOR_ID", "future")
    monkeypatch.setattr(claude_tutor, "ANSWERING_MODELS", ("future",))
    for entry in entries:
        assert not ledger._provenance_problems(1, entry, ledger.ledger_params(p), p.v1, ledger.phase5_blocks(p))


@pytest.mark.parametrize("n,prompt", [(8, LESSON), (9, READING), (10, READING), (10, INITIAL),
                                       (11, INITIAL), (12, INITIAL), (12, "d" * 64)])
def test_claude_digest_cannot_move_to_another_package(packages, n, prompt):
    # Exercise the archived v8 shape without adding it to the trusted runtime inventory.
    p = historical_package(n) if n < config_package.FIRST_RETAINED_SCHEMA else packages[n]
    entry = _entry(p, prompt).model_dump(mode="json")
    assert ledger._provenance_problems(1, entry, ledger.ledger_params(p), p.v1, ledger.phase5_blocks(p)) == [
        "seq 1 provenance.evidential_prompt_hash is not the package pin"]


def test_the_shipped_writer_has_a_registered_generator_models_and_both_prompts():
    for digest in (claude_tutor.PROMPT_SHA256, claude_tutor.READING_PROMPT_SHA256):
        for model in claude_tutor.ANSWERING_MODELS:
            delivery = replace(_legacy(claims=CLAIM), generator_id=claude_tutor.GENERATOR_ID, model=model, prompt_sha256=digest)
            entry = ledger.build_legacy_entry(delivery, settings=Settings(), package=PACKAGE, manifest_sha256=None)
            assert entry.versions.generator_id == claude_tutor.GENERATOR_ID
            assert entry.provenance.evidential_prompt_hash == digest
            assert not ledger._provenance_problems(1, entry.model_dump(mode="json"), ledger.ledger_params(PACKAGE),
                                                   PACKAGE.v1, ledger.phase5_blocks(PACKAGE))


def test_old_package_checker_and_clone_pins_cannot_be_borrowed_from_active(isolated, packages, monkeypatch):
    _, factory = isolated
    p = packages[9]
    # The real pins happen to coincide. Give only the old package distinct pins to detect a current-only reader.
    old = replace(p, tutor_pipeline=replace(p.tutor_pipeline, legacy_generator_model_id="historical"),
                  v1=replace(p.v1, rules_hash="e" * 64), v2=replace(p.v2, verifier_prompt_hash="a" * 64))
    actual = config_package.shipped_packages
    monkeypatch.setattr(config_package, "shipped_packages", lambda **kw: tuple(
        old if bound.sha256 == p.sha256 else bound for bound in actual(**kw)))
    _append(factory, _entry(p))
    two_pass = _stamp(on_record().entry, p)
    _append(factory, two_pass)
    observed = []
    original = ledger.clone_prompt_hashes

    def clones(package, *, environment):
        observed.append((package.sha256, environment))
        return original(package, environment=environment)

    monkeypatch.setattr(ledger, "clone_prompt_hashes", clones)
    with factory() as db:
        report = ledger.ledger_provenance(db, PACKAGE, environment="development")
    assert observed.count((p.sha256, "development")) == 1
    assert report["checked"] == 2
    assert report["problems"] == [
        "seq 1 provenance.generator_model_id is not the package pin",
        "seq 2 verification.policy.rules_hash is not the package pin",
        "seq 2 verification.v2.verifier_prompt_hash is not the package pin",
    ]


def test_first_ten_unknown_prefixes_only_and_no_v1_ledger_pins(isolated, monkeypatch):
    # Exercise the earlier inventory with a registered, pinless v1 as well as a missing digest.
    # The runtime inventory without v1 has a separate refusal test below.
    inventory = config_package.shipped_packages()
    legacy = historical_package(1)
    monkeypatch.setattr(config_package, "shipped_packages", lambda **kwargs: (legacy, *inventory))
    _, factory = isolated
    digests = [f"{i:012x}" + "a" * 52 for i in range(13)] + ["0" * 12 + "b" * 52]
    for digest in digests:
        _append(factory, _stamp(make_entry(), replace(PACKAGE, sha256=digest)))
    _append(factory, _stamp(make_entry(), legacy))
    with factory() as db:
        report = ledger.ledger_provenance(db, PACKAGE)
    assert report["records"] == report["not_compared"] == 15 and report["checked"] == 0
    assert report["by_package"]["1.0.0"] == {"checked": 0, "not_compared": 1}
    assert report["unknown_package"] == 14 and report["problem_count"] == 0
    assert report["unknown_hash_prefixes"] == {f"{i:012x}": 1 + (i == 0) for i in range(10)}
    assert all(digest not in json.dumps(report) for digest in digests)


def test_audit_pages_by_sequence_once_per_package_and_caps_problems(isolated, packages, monkeypatch):
    engine, factory = isolated
    p = packages[10]
    for _ in range(53):
        _append(factory, _entry(p, READING))
    counts = Counter()
    load = config_package.load_config_package

    def counted(path, *, governed):
        assert governed
        counts[path] += 1
        return load(path, governed=governed)

    monkeypatch.setattr(config_package, "load_config_package", counted)
    monkeypatch.setattr(ledger, "_PROVENANCE_PAGE", 10)
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lower())

    event.listen(engine, "before_cursor_execute", capture)
    try:
        with factory() as db:
            report = ledger.ledger_provenance(db, PACKAGE)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert all(sql.lstrip().startswith("select") for sql in statements)
    assert sum("limit" in sql and "order by" in sql for sql in statements) == 6
    assert set(counts) == set(config_package.DEFAULT_PACKAGE_PATH.parent.glob("v*.json")) - {PACKAGE.path}
    assert set(counts.values()) == {1}
    assert report["checked"] == report["problem_count"] == 53
    assert len(report["problems"]) == 50 and report["problems"][-1].startswith("seq 50 ")


def test_provenance_exit_precedence_for_empty_old_unknown_mixed_and_mismatch(
        fresh_database_url, isolated, packages, capsys):
    _, factory = isolated
    script = _load_verify_script()

    def check(code, status, checked, missing, problems):
        rc, worker = _run_worker(fresh_database_url, "--check-provenance")
        assert (rc, worker["status"]) == (code, status)
        assert script.main(["--database-url", fresh_database_url, "--check-provenance"]) == code
        cli = json.loads(capsys.readouterr().out)
        assert cli["status"] == status and cli["provenance"] == worker["provenance"]
        audit = cli["provenance"]
        assert (audit["checked"], audit["not_compared"], audit["problem_count"]) == (checked, missing, problems)
        if missing:
            assert audit["unknown_hash_prefixes"] == {"b" * 12: 1}
            assert worker["severity"] == "ERROR"

    check(0, "ok", 0, 0, 0)
    _append(factory, make_entry())
    check(1, "provenance_incomplete", 0, 1, 0)
    _append(factory, _entry(packages[9], INITIAL))
    check(1, "provenance_incomplete", 1, 1, 0)
    _append(factory, _entry(packages[10], READING))
    check(1, "provenance_mismatch", 2, 1, 1)
    assert script.main(["--database-url", fresh_database_url, "--check-provenance", "--expect-head", "1:" + "e" * 64]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "broken"


def test_old_clone_uses_its_own_shadow_hash_only_in_development(isolated, packages, monkeypatch):
    _, factory = isolated
    p = packages[9]
    generator, = ledger.clone_prompt_hashes(p, environment="development")
    original = ledger.clone_prompt_hashes

    def historical(bound, *, environment):
        if bound.sha256 == p.sha256 and environment == "development":
            return {generator: "9" * 64}
        return original(bound, environment=environment)

    monkeypatch.setattr(ledger, "clone_prompt_hashes", historical)
    base = _stamp(on_record().entry, p)
    clone = _changed(base, entry_provenance={"evidential_prompt_hash": "9" * 64})
    clone = clone.model_copy(update={"versions": clone.versions.model_copy(update={"generator_id": generator})})
    assert clone.delivery == "shadow"
    _append(factory, clone)
    with factory() as db:
        dev = ledger.ledger_provenance(db, PACKAGE, environment="development")
        prod = ledger.ledger_provenance(db, PACKAGE, environment="production")
    assert dev["checked"] == prod["checked"] == 1
    assert dev["problem_count"] == 0
    assert prod["problem_count"] == 2


def test_unknown_override_is_not_a_shipped_package_and_reports_stay_bounded(isolated, packages):
    _, factory = isolated
    override = replace(PACKAGE, sha256="b" * 64, hash_verified=False)
    _append(factory, _stamp(make_entry(), override))
    _append(factory, _stamp(_entry(packages[10], LESSON), replace(packages[10], package_version="11.0.0")))
    for n in range(12):
        _append(factory, _stamp(make_entry(), replace(override, package_version=f"{100 + n}.0.0")))
    with factory() as db:
        report = ledger.ledger_provenance(db, override)
    assert report["checked"] == report["other_package"] == 1
    assert report["not_compared"] == report["unknown_package"] == 13
    assert report["config_versions"] == {PACKAGE.package_version: 1, "11.0.0": 1, "unregistered": 12}
    assert report["problems"] == ["seq 2 versions.config_package_version is not the package pin"]


def test_no_untrusted_text_or_malformed_digest_in_the_report(monkeypatch):
    lines = [(1, "[]"), (2, "{")]
    for seq, digest in enumerate(["marker", "z" * 64, ["marker"], None], 3):
        lines.append((seq, json.dumps({"versions": {"config_package_sha256": digest, "config_package_version": "99.marker"}})))
    monkeypatch.setattr(ledger, "_provenance_rows", lambda db: iter(lines))
    report = ledger.ledger_provenance(None, PACKAGE)
    assert report["checked"] == 0 and report["not_compared"] == 6 and report["unknown_package"] == 4
    assert report["problem_count"] == 2 and report["unknown_hash_prefixes"] == {}
    assert "marker" not in json.dumps(report)


@pytest.mark.parametrize("n", (9, 10, 11, 12))
def test_claude_model_and_pedagogical_prompt_are_checked(packages, n):
    package = packages[n]
    good = _entry(package, LESSON)
    for change, problem in (
        ({"generator_model_id": "some-other-model"},
         "provenance.generator_model_id is not a Claude model the tutor can be served by"),
        ({"pedagogical_prompt_hash": "d" * 64}, "provenance.pedagogical_prompt_hash is not the package pin"),
    ):
        bad = _changed(good, entry_provenance=change).model_dump(mode="json")
        assert ledger._provenance_problems(
            1, bad, ledger.ledger_params(package), package.v1, ledger.phase5_blocks(package)
        ) == [f"seq 1 {problem}"]


def test_audit_stops_at_the_upper_bound_read_first(isolated, monkeypatch):
    _, factory = isolated
    monkeypatch.setattr(ledger, "_PROVENANCE_PAGE", 2)  # Page two would have room for the later append.
    for _ in range(3):
        _append(factory, _entry(PACKAGE, LESSON))
    with factory() as db:
        rows = ledger._provenance_rows(db)
        seen = [next(rows)[0]]
        db.rollback()
        _append(factory, _entry(PACKAGE, LESSON))
        seen.extend(seq for seq, _ in rows)
    assert seen == [1, 2, 3]


def test_script_passes_the_environment_and_reports_a_package_error(fresh_database_url, isolated, monkeypatch, capsys):
    script = _load_verify_script()
    args = ["--database-url", fresh_database_url, "--check-provenance"]
    seen = []

    def audit(db, package, *, environment=None):
        seen.append(environment)
        return {"problem_count": 0, "not_compared": 0}

    monkeypatch.setattr(script, "ledger_provenance", audit)
    monkeypatch.setattr(script, "get_settings", lambda: Settings(environment="staging"))
    assert script.main(args) == 0 and seen == ["staging"]

    def refuse(*args, **kwargs):
        raise config_package.ConfigPackageError("private detail")

    monkeypatch.setattr(script, "ledger_provenance", refuse)
    capsys.readouterr()
    assert script.main(args) == 2
    captured = capsys.readouterr()
    assert "private detail" not in captured.err + captured.out


def test_too_deeply_nested_entry_is_a_problem_not_a_crash(monkeypatch):
    raw = "[" * 200_000
    with pytest.raises(RecursionError):
        json.loads(raw)
    monkeypatch.setattr(ledger, "_provenance_rows", lambda db: iter([(1, raw)]))
    assert ledger.ledger_provenance(None, PACKAGE)["problems"] == ["seq 1 entry is not a JSON object"]


def test_every_retired_package_stamp_refuses_the_audit_without_breaking_the_chain(
        isolated, fresh_database_url, capsys):
    _, factory = isolated
    # Use the real historical digests, including a known major without ledger pins.
    for number in range(1, config_package.FIRST_RETAINED_SCHEMA):
        retired = historical_package(number)
        _append(factory, _stamp(make_entry(), retired))
        with factory() as db:
            assert ledger.verify_response_ledger(db).ok
            report = ledger.ledger_provenance(db, PACKAGE)
        assert report["records"] == report["not_compared"] == report["unknown_package"] == number
        assert retired.package_version not in report["by_package"]
        assert report["checked"] == report["problem_count"] == 0
        assert ledger.ledger_check_status(True, report) == "provenance_incomplete"

    _append(factory, _entry(PACKAGE))
    rc, worker = _run_worker(fresh_database_url, "--check-provenance")
    assert (rc, worker["status"], worker["severity"]) == (1, "provenance_incomplete", "ERROR")
    assert _load_verify_script().main(["--database-url", fresh_database_url, "--check-provenance"]) == 1
    cli = json.loads(capsys.readouterr().out)
    assert cli["status"] == "provenance_incomplete" and cli["provenance"] == worker["provenance"]
    assert cli["provenance"]["checked"] == 1 and cli["provenance"]["not_compared"] == config_package.FIRST_RETAINED_SCHEMA - 1
