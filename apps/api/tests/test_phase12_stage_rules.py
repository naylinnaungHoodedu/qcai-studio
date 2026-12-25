"""Phase 12 stage input, operator CLI and release-shaped replay controls under D-44."""

from copy import deepcopy
from datetime import datetime, timedelta
from io import StringIO
import json
from pathlib import Path
import sys

import pytest

import test_phase12_stage_records as t
from test_phase12_stage_records import (NOW, REPO, SBOM, SERVICE, SIDES, START, WEB, _cli_check, _example, _history, _ladder,
                                        _observation, _packet, _reader_packet, _side, _stamp, package)  # noqa: F401
from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package
from app.services.rollout import records
from app.services.rollout.cohort import cohort_observation
from scripts import deployment_record as writer, rollout_stage
from scripts.deploy_by_digest import source_repository

GAP = {k: {"not_measured": k} for k in ("unreachable", "not_established", "no_split", "not_reported_by_service")}
MEASURES = ("window", "answer_requests", "timely_answer_requests", "slis")


def refuse(package, stage, seen=None):
    seen = _observation(stage) if seen is None else seen
    for code in (writer, records):
        with pytest.raises(code.StageRefused):
            code.build_stage_record(stage, seen, package=package.raw, repository=REPO)


def accept(package, stage, seen=None):
    seen = _observation(stage) if seen is None else seen
    one, two = (code.build_stage_record(stage, seen, package=package.raw, repository=REPO) for code in (writer, records))
    assert one == two
    records.check_stage_record(one, package=package.raw, repository=REPO)
    return one


def shares(stage, new, old=None):
    stage["candidate"]["percent"], stage["incumbent"]["percent"] = new, 100 - new if old is None else old
    return stage


def lost(stage, side="candidate", gap="unreachable"):
    stage[side].update(health=dict(GAP[gap]), ready=dict(GAP[gap]))
    return stage


def rename(side, commit=None, digest=None, revision=None):
    if commit:
        side["commit"] = side["health"]["commit"] = side["ready"]["commit"] = commit
        side["provenance"]["commit"] = side["provenance"]["source"]["commit"] = commit
    if digest:
        side["digest"] = side["provenance"]["digest"] = digest
    if revision:
        side["revision"] = side["ready"]["revision"] = revision


# Reasons and their order (q6, note 14 section 1)
def test_reason_priorities_and_codes_are_closed(package):
    assert records.EXTERNAL_STOPS == ("stop_the_line", "cusum_alarm", "smoke_failed")
    assert records.ROLLBACK_ORDER == ("stop_the_line", "eg_sli_miss", "ot_sli_miss", "sample_deadline")
    assert records.HOLD_ORDER == ("shared_ot_miss", "hold_sli_miss", "evidence_missing")


@pytest.mark.parametrize("faults,first", [
    (("privacy", "eg", "ot", "late"), "stop_the_line"), (("eg", "ot", "late"), "eg_sli_miss"), (("ot", "late"), "ot_sli_miss"),
    (("late",), "sample_deadline"), (("shared", "escalation", "few"), "shared_ot_miss"), (("escalation", "few"), "hold_sli_miss"),
])
def test_the_first_cause_wins(package, faults, first):
    held = first in ("shared_ot_miss", "hold_sli_miss")
    values = {"privacy": ("privacy-incidents", "1/1"), "eg": ("verification-completion", "0/1"), "ot": ("api-availability", "0/1"),
              "escalation": ("escalation-share", "11/100"), "shared": ("answer-rate", "0/1")}
    causes = ("stop_the_line", "eg_sli_miss", "ot_sli_miss", "sample_deadline", "shared_ot_miss", "hold_sli_miss", "evidence_missing")
    for reason in causes:
        stage = _example(package, outcome="held" if held else "rolled_back", reason=reason)
        for fault in faults:
            if fault in values:
                name, value = values[fault]
                stage["slis"][name]["candidate"] = value
                if fault == "shared":
                    stage["slis"][name]["incumbent"] = value
            elif fault == "late":
                stage["window"]["until"] = _stamp(START + timedelta(days=8))
                stage["timely_answer_requests"] = 199
            else:
                stage.update(answer_requests=0, timely_answer_requests=0)
        (accept if reason == first or not held and reason == "stop_the_line" else refuse)(package, stage)


@pytest.mark.parametrize("stage_name", ("shadow", "internal", "opt-in-cohort"))
def test_early_stage_pairings(package, stage_name):
    allowed = {"passed": {"checks_passed"},
               "held": {"operator_decision", *records.EXTERNAL_STOPS, *records.HOLD_ORDER} | ({"cohort_held"} if stage_name == "opt-in-cohort" else set()),
               "rolled_back": {"stop_the_line", "eg_sli_miss", "ot_sli_miss", "sample_deadline", "cusum_alarm", "smoke_failed", "operator_decision"}}
    for outcome, good in allowed.items():
        for reason in {"checks_passed", "cohort_held", "unknown", *allowed["held"], *allowed["rolled_back"]}:
            (accept if reason in good else refuse)(package, _example(package, stage_name, outcome=outcome, reason=reason))


@pytest.mark.parametrize("key", MEASURES)
def test_early_stage_has_no_measurements(package, key):
    stage = _example(package, "shadow")
    stage[key] = _example(package)[key]
    refuse(package, stage)


# Gaps (rule 9, note 14 section 3)
@pytest.mark.parametrize("name", ("shadow", "internal", "canary", "production"))
def test_passed_never_has_an_unreachable_candidate(package, name):
    refuse(package, lost(_example(package, name)))


@pytest.mark.parametrize("outcome,reason", [("held", "operator_decision"), ("rolled_back", "smoke_failed")])
def test_the_incumbent_always_answers_and_the_candidate_may_not(package, outcome, reason):
    accept(package, lost(_example(package, outcome=outcome, reason=reason)))
    refuse(package, lost(_example(package, outcome=outcome, reason=reason), "incumbent"), _observation(_example(package, outcome=outcome, reason=reason)))
    for gap in ("not_established", "no_split", "not_reported_by_service"):
        refuse(package, lost(_example(package, outcome=outcome, reason=reason), gap=gap))


@pytest.mark.parametrize("part", ("counts", "slis", "candidate value", "incumbent value", "all"))
def test_not_established_never_goes_with_passed(package, part):
    for outcome, reason in (("passed", "checks_passed"), ("held", "evidence_missing"), ("rolled_back", "smoke_failed")):
        stage = _example(package, outcome=outcome, reason=reason)
        if part in ("counts", "all"):
            stage.update(answer_requests=dict(GAP["not_established"]), timely_answer_requests=dict(GAP["not_established"]))
        if part in ("slis", "all"):
            stage["slis"] = dict(GAP["not_established"])
        if part == "all":
            stage["window"] = dict(GAP["not_established"])
        if part.endswith("value"):
            stage["slis"]["api-availability"][part.split()[0]] = dict(GAP["not_established"])
        (refuse if outcome == "passed" else accept)(package, stage)


def test_measurements_need_their_window(package):
    stage = _example(package, outcome="held", reason="evidence_missing")
    stage["window"] = dict(GAP["not_established"])
    refuse(package, stage)


# Window and counts (note 14 section 2)
def test_less_than_24_hours_never_passes(package):
    for seconds, good in ((3600, False), (86399, False), (86400, True)):
        stage = _example(package)
        stage["window"]["until"] = _stamp(START + timedelta(seconds=seconds))
        (accept if good else refuse)(package, stage)
        stage.update(outcome="held", reason="evidence_missing")
        (refuse if good else accept)(package, stage)


@pytest.mark.parametrize("days,total,timely", [(8, 200, 201), (7, 201, 200), (1, True, True), (1, -1, -1), (1, 200.0, 200.0)])
def test_contradictory_counts(package, days, total, timely):
    for outcome, reason in (("passed", "checks_passed"), ("held", "evidence_missing"), ("rolled_back", "sample_deadline")):
        stage = _example(package, outcome=outcome, reason=reason)
        stage["window"]["until"] = _stamp(START + timedelta(days=days))
        stage.update(answer_requests=total, timely_answer_requests=timely)
        refuse(package, stage)


def test_window_bounds(package):
    stage = _example(package, outcome="held", reason="evidence_missing")
    stage["window"]["until"] = stage["window"]["since"]
    refuse(package, stage)
    stage = _example(package)
    for end, good in ((NOW, True), (NOW + timedelta(seconds=1), False)):
        stage["window"] = {"since": _stamp(NOW - timedelta(days=2)), "until": _stamp(end)}
        (accept if good else refuse)(package, stage)
    stage = _example(package)
    for form in ("+00:00", "+02:00"):
        stage["window"] = {key: value.replace("Z", form) for key, value in _example(package)["window"].items()}
        refuse(package, stage)


# Free text and unknown keys (rule 10)
@pytest.mark.parametrize("place", ("side", "window", "slis", "pair", "cohort", "canary cohort", "ready", "provenance", "source"))
def test_no_place_for_free_text(package, place):
    stage = _example(package, "opt-in-cohort" if place == "cohort" else "canary")
    target = {"side": stage["candidate"], "window": stage["window"], "slis": stage["slis"], "cohort": stage.get("cohort"),
              "pair": stage["slis"].get("answer-rate"), "canary cohort": stage, "ready": stage["candidate"]["ready"],
              "provenance": stage["candidate"]["provenance"], "source": stage["candidate"]["provenance"]["source"]}[place]
    target["cohort" if place == "canary cohort" else "note"] = "unapproved synthetic learner text"
    refuse(package, stage)


def test_no_free_text_in_a_route_of_a_written_record(package):
    row = accept(package, _example(package))
    row["services"][0]["traffic"][0]["note"] = "private"
    with pytest.raises(records.StageRefused):
        records.check_stage_record(row, package=package.raw, repository=REPO)


@pytest.mark.parametrize("field,value", [
    ("run_url", "https://qcai-api-abc-uc.a.run.app/?token=secret"), ("run_url", "https://qcai-api-abc-uc.a.run.app@localhost"),
    ("public_url", "https://other.example"), ("backup_id", "1764 private"), ("backup_id", ""), ("sbom_ci_run", "12 private"), ("sbom_digest", "sha256:x"),
    ("project", "other"), ("region", "europe-west1")])
def test_closed_top_level_fields(package, field, value):
    stage = _example(package)
    refuse(package, stage, {**_observation(stage), field: value})


@pytest.mark.parametrize("key", SIDES)
@pytest.mark.parametrize("field,value", [
    ("corpus_version", "corpus-" + "e" * 16 + " anna"), ("config_package_version", "eleven"), ("config_package_sha256", "none")])
def test_api_ready_fields_when_the_public_host_says_the_same(package, key, field, value):
    # The public read repeats the evidence, so only the rule itself can refuse.
    stage = _example(package, "production" if key == "candidate" else "shadow")
    stage[key]["ready"][field] = value
    refuse(package, stage)


@pytest.mark.parametrize("field", ("source_assets", "source_assets_approved"))
def test_only_the_candidate_needs_all_its_assets(package, field):
    for key, rule in (("candidate", refuse), ("incumbent", accept)):
        stage = _example(package, "production" if key == "candidate" else "shadow")
        stage[key]["ready"][field] = 13
        rule(package, stage)


@pytest.mark.parametrize("key", SIDES)
def test_boolean_asset_counts(package, key):
    stage = _example(package, "production" if key == "candidate" else "shadow")
    stage[key]["ready"].update(source_assets=True, source_assets_approved=True)
    refuse(package, stage)


@pytest.mark.parametrize("key", SIDES)
def test_frontend_fields_when_the_public_host_says_the_same(package, key):
    for field, value in (("api_status", "degraded"), ("corpus_version", ""), ("corpus_version", "private"), ("config_package_sha256", ""),
                         ("config_package_sha256", dict(GAP["unreachable"]))):
        stage = _example(package, "production" if key == "candidate" else "shadow", service=WEB)
        stage[key]["ready"][field] = value
        refuse(package, stage)


# The real production shape
def test_the_tutor_mode_that_production_reports(package):
    stage = _example(package)
    for key in SIDES:
        stage[key]["health"]["claude_tutor"] = "grounded"
    accept(package, stage)
    seen = _observation(stage)
    del seen["health"]["claude_tutor"]
    refuse(package, stage, seen)
    plain = _example(package)
    seen = _observation(plain)
    seen["health"]["claude_tutor"] = "grounded"
    refuse(package, plain, seen)
    for key in SIDES:
        stage[key]["health"]["claude_tutor"] = "free text"
    refuse(package, stage)


def test_dormant_tagged_revisions_and_creation_times_with_a_fraction(package):
    stage = _example(package)
    seen = _observation(stage)
    seen["traffic"].insert(0, {"revision": "qcai-api-00071-tag", "percent": 0, "latest_revision": False, "tag": "c-77953a98ad71",
                               "created_utc": None, "image_digest": None})
    seen["traffic"][1]["created_utc"] = "2025-12-31T04:55:53.072790Z"
    seen["traffic"][1]["tag"] += "-pa"
    row = accept(package, stage, seen)
    assert [route["revision"] for route in row["services"][0]["traffic"]] == [stage[key]["revision"] for key in SIDES]
    seen["traffic"][0]["percent"] = 5
    refuse(package, stage, seen)


def test_both_paid_modes(package):
    stage = _example(package)
    stage["candidate"]["health"]["tutor_submission_keys"] = "replay-only"
    accept(package, stage)


def test_a_release_that_changes_the_package(package):
    stage = _example(package)
    stage["incumbent"]["ready"].update(config_package_version="10.0.0", config_package_sha256="a" * 64)
    accept(package, stage)
    for change in ({"config_package_version": "10.0.0"}, {"config_package_sha256": "a" * 64}):
        stage = _example(package, "production")
        stage["candidate"]["ready"].update(change)
        refuse(package, stage)


def test_builders_and_source_forms(package):
    stage = _example(package)
    stage["candidate"]["provenance"]["builder"] += "@v0.3"
    stage["candidate"]["provenance"]["source"]["uri"] = f"git+{REPO}@refs/heads/main"
    accept(package, stage)
    for bad in ("http://github.com/example/qcai-studio", "https://github.com/example/other"):
        stage = _example(package)
        for key in SIDES:
            stage[key]["provenance"]["source"]["uri"] = f"git+{bad}.git"
        for code in (writer, records):
            with pytest.raises(code.StageRefused):
                code.build_stage_record(stage, _observation(stage), package=package.raw, repository=bad)


# Identities (rules 1, 3, 5)
@pytest.mark.parametrize("change", ({"commit": "abc"}, {"digest": "sha256:abc"}, {"revision": "qcai-frontend-00002-abc"}, {"revision": "qcai-api-" + "a" * 60}))
@pytest.mark.parametrize("key", SIDES)
def test_identity_shape_when_every_copy_agrees(package, key, change):
    stage = _example(package)
    rename(stage[key], **change)
    refuse(package, stage)
    with pytest.raises(records.StageRefused):
        records.validate_stage(stage, package=package.raw, repository=REPO, recorded_utc=_stamp(NOW))


def test_two_revisions_before_any_read(package):
    stage = _example(package, "shadow")
    stage["candidate"] = {**deepcopy(stage["incumbent"]), "percent": 0}
    with pytest.raises(records.StageRefused):
        records.validate_stage(stage, package=package.raw, repository=REPO, recorded_utc=_stamp(NOW))


@pytest.mark.parametrize("name,outcome,reason,new,old", [
    ("canary", "passed", "checks_passed", 0, 100), ("canary", "passed", "checks_passed", 100, 0), ("shadow", "passed", "checks_passed", 10, 90),
    ("production", "passed", "checks_passed", 10, 90), ("canary", "rolled_back", "smoke_failed", 10, 90), ("production", "rolled_back", "smoke_failed", 10, 90),
    ("shadow", "held", "operator_decision", 10, 90), ("production", "held", "operator_decision", 0, 100), ("production", "held", "operator_decision", 100, 0),
    ("canary", "passed", "checks_passed", 10, 80), ("canary", "held", "operator_decision", 11, 89)])
def test_shares_of_each_outcome(package, name, outcome, reason, new, old):
    refuse(package, shares(_example(package, name, outcome=outcome, reason=reason), new, old))


def test_unknown_outcome_with_a_known_reason(package):
    stage = shares(_example(package), 0)
    stage.update(outcome="paused", reason="smoke_failed")
    refuse(package, stage)


# Live traffic (rules 2, 3, 5)
@pytest.mark.parametrize("index,change", [
    (1, {"image_digest": None}), (0, {"image_digest": None}), (0, {"tag": "c-" + "9" * 12}), (1, {"tag": "c-" + "9" * 12}),
    (0, {"created_utc": "2026-01-01T00:00:00Z private"}), (1, {"created_utc": _stamp(NOW + timedelta(seconds=1))}), (0, {"percent": 10.0})])
def test_live_routes_of_a_split(package, index, change):
    stage = _example(package)
    seen = _observation(stage)
    seen["traffic"][index].update(change)
    refuse(package, stage, seen)


def test_a_wrong_image_at_zero_percent(package):
    for name, index in (("shadow", 0), ("production", 1)):
        stage = _example(package, name)
        seen = _observation(stage)
        seen["traffic"][index]["image_digest"] = "us-central1-docker.pkg.dev/naylinnaung/qcai-repo/qcai-api@sha256:" + "f" * 64
        refuse(package, stage, seen)


def test_a_side_on_two_routes(package):
    stage = _example(package)
    seen = _observation(stage)
    second = {**seen["traffic"][0], "percent": 4, "tag": None}
    seen["traffic"][0]["percent"] = 6
    seen["traffic"].append(second)
    accept(package, stage, seen)


def test_one_tag_names_one_route(package):
    stage = _example(package, "shadow")
    rename(stage["candidate"], commit=stage["incumbent"]["commit"], digest=stage["incumbent"]["digest"])
    refuse(package, stage)  # both routes carry c-<the same commit>


# The public host (rule 7)
@pytest.mark.parametrize("name,wrong", [("shadow", "candidate"), ("internal", "candidate"), ("production", "incumbent")])
def test_the_public_host_of_a_full_release_is_the_serving_side(package, name, wrong):
    stage = _example(package, name)
    for field in ("health", "ready"):
        refuse(package, stage, {**_observation(stage), field: deepcopy(stage[wrong][field])})


def test_public_answers_beside_an_unreachable_candidate(package):
    new = _example(package)["candidate"]
    stage = lost(shares(_example(package, outcome="held", reason="operator_decision"), 10))
    seen = _observation(stage)
    accept(package, stage, {**seen, "health": deepcopy(new["health"]), "ready": deepcopy(new["ready"])})
    refuse(package, stage, {**seen, "health": {**new["health"], "commit": "f" * 40}})
    refuse(package, stage, {**seen, "health": {**new["health"], "status": "degraded"}})
    refuse(package, stage, {**seen, "ready": {**new["ready"], "revision": "qcai-api-00077-noj"}})


def test_public_value_types(package):
    stage = _example(package, "shadow")
    seen = _observation(stage)
    seen["ready"]["governance_enforced"] = 1
    refuse(package, stage, seen)


# Sli values
@pytest.mark.parametrize("value", ("1/0", "3/2", "-1/2", "1.0", "1/2 "))
def test_sli_values(package, value):
    for key in SIDES:
        stage = _example(package)
        stage["slis"]["api-availability"][key] = value
        refuse(package, stage)


# The cohort block
@pytest.mark.parametrize("change", ({"fixture": "opted-in"}, {"product_opt_in": True}, {"reason": "synthetic-identifier"}, {"disposition": "eligible"}))
def test_cohort_block_of_production(package, change):
    stage = _example(package, "opt-in-cohort", outcome="held", reason="cohort_held")
    stage["environment"] = "production"
    stage["cohort"] = cohort_observation("production", "on", None)
    accept(package, stage)
    stage["cohort"].update(change)
    refuse(package, stage)


# The record's own shape
def test_a_stage_record_has_the_keys_of_an_ordinary_one(package):
    row = accept(package, _example(package))
    assert set(row) == {"record_version", "kind", "attempts", "services", "commit", "recorded_utc", "project", "region", "backup_id",
                        "sbom_ci_run", "ok", "problems"} and row["attempts"] == []
    assert set(row["services"][0]) == {"service", "public_url", "run_url", "traffic", "health", "ready", "problems", "provenance", "verification",
                                       "binding", "binding_note", "owner_exception", "signature", "sbom_digest", "stage"}


# The writer's arguments (rules 10, 12)
def run(tmp_path, monkeypatch, capsys, stage, seen, edit=lambda args: args, change=None):
    """The module's _run_writer with a hook on the argument list."""
    real = writer.main
    monkeypatch.setattr(writer, "main", lambda args: real(edit(list(args))))
    try:
        return t._run_writer(tmp_path, monkeypatch, capsys, stage, seen, change=change)
    finally:
        monkeypatch.setattr(writer, "main", real)


def swap(option, value):
    def edit(args):
        args[args.index(option) + 1] = value
        return args
    return edit


def drop(option):
    def edit(args):
        at = args.index(option)
        return args[:at] + args[at + 2:]
    return edit


@pytest.mark.parametrize("name,edit", [
    ("another host", swap("--service", "qcai-api=https://other.example")), ("no repository", drop("--repository")),
    ("no sbom digest", drop("--sbom-digest")), ("two sbom digests", lambda a: [*a, "--sbom-digest", f"qcai-api={SBOM}"]), ("no sbom run", drop("--sbom-ci-run")),
    ("no backup", drop("--backup-id")), ("backup shape", swap("--backup-id", "abc-1")), ("sbom of the other service", swap("--sbom-digest", f"qcai-frontend={SBOM}")),
    ("project", lambda a: [*a, "--project", "other"]), ("region", lambda a: [*a, "--region", "europe-west1"]),
    ("commit of the candidate", swap("--commit", "2" * 40)), ("two commits", lambda a: [*a, "--commit", "1" * 40]), ("two outputs", lambda a: [*a, "--write", str(Path(a[a.index("--write") + 1]).with_name("second"))]),
    ("abbreviation", lambda a: [x.replace("--backup-id", "--backup") for x in a]),
    ("provenance result", lambda a: [*a, "--provenance-result", str(Path(a[a.index("--write") + 1]).with_name("proof.json"))]),
    ("frontend for an API file", lambda a: [x.replace("qcai-api=https://api.qantumlearn", "qcai-frontend=https://qantumlearn").replace("qcai-api=sha256", "qcai-frontend=sha256") for x in a]),
])
def test_usage_errors_before_any_read(package, tmp_path, monkeypatch, capsys, name, edit):
    (tmp_path / "proof.json").write_text(json.dumps(_side(package, SERVICE, "1", 0)["provenance"]), encoding="utf-8")
    stage = _example(package, "shadow")
    code, out, error, calls = run(tmp_path, monkeypatch, capsys, stage, _observation(stage), edit)
    assert (code, out, calls) == (2, "", []) and len(error.splitlines()) == 1 and not (tmp_path / "records").exists()


def test_repository_belongs_to_a_stage(monkeypatch, capsys):
    monkeypatch.setattr(writer, "gcloud_json", lambda *a: pytest.fail("read"))
    monkeypatch.setattr(writer, "fetch_health", lambda *a: pytest.fail("read"))
    with pytest.raises(SystemExit) as stop:
        writer.main(["--commit", "1" * 40, "--repository", REPO])
    assert stop.value.code == 2


def test_the_refusal_names_its_cause(package, tmp_path, monkeypatch, capsys):
    stage = _example(package)
    seen = _observation(stage)
    seen["traffic"][0]["percent"] = 8
    error = run(tmp_path, monkeypatch, capsys, stage, seen)[2]
    assert "share" in error


def test_the_described_service_is_the_named_one(package, tmp_path, monkeypatch, capsys):
    stage = _example(package)

    def other(export, descriptions, work):
        export["metadata"]["name"] = "qcai-frontend"

    code, out, err, calls = run(tmp_path, monkeypatch, capsys, stage, _observation(stage), change=other)
    assert code == 1 and not out and calls == ["service"]
    assert err.splitlines() == ["record: unexpected service description"]


def test_reads_of_a_split_stay_two(package, tmp_path, monkeypatch, capsys):
    stage = _example(package)
    seen = _observation(stage)
    seen["traffic"].append({**seen["traffic"][0], "percent": 4, "tag": None})
    seen["traffic"][0]["percent"] = 6
    code, _, error, calls = run(tmp_path, monkeypatch, capsys, stage, seen)
    assert code == 0, error
    assert calls.count(stage["candidate"]["revision"]) == 1


def test_a_failed_service_read_ends_the_run(package, tmp_path, monkeypatch, capsys):
    stage = _example(package)

    def broken(export, descriptions, work):
        export.clear()
        export["metadata"] = {"name": SERVICE}

    code, out, error, calls = run(tmp_path, monkeypatch, capsys, stage, _observation(stage), change=broken)
    assert code == 1 and not out and calls == ["service"]
    assert error.splitlines() == ["record: service or revision observation failed"]


@pytest.mark.parametrize("read", ["describe_service", "describe_revision"])
def test_failed_description_never_exposes_process_text(package, tmp_path, monkeypatch, capsys, read):
    stage = _example(package)
    main = writer.main

    def fail(*args, **kwargs):
        raise OSError("private-marker")

    def invoke(args):
        monkeypatch.setattr(writer, read, fail)
        return main(args)

    monkeypatch.setattr(writer, "main", invoke)
    code, out, err, calls = t._run_writer(tmp_path, monkeypatch, capsys, stage, _observation(stage))
    assert code == 1 and not out and calls == (["service"] if read == "describe_revision" else [])
    assert err.splitlines() == ["record: service or revision observation failed"]
    assert not (tmp_path / "records").exists()


def test_mismatched_revision_retains_only_its_fixed_reason(package, tmp_path, monkeypatch, capsys):
    stage = _example(package)

    def mismatch(export, descriptions, work):
        descriptions[stage["candidate"]["revision"]]["metadata"]["name"] = "private-marker"

    code, out, err, calls = run(tmp_path, monkeypatch, capsys, stage, _observation(stage), change=mismatch)
    assert code == 1 and not out and calls == ["service", stage["candidate"]["revision"]]
    assert err.splitlines() == ["record: revision description mismatch"]
    assert not (tmp_path / "records").exists()


def test_the_same_second_in_the_older_name_form(package, tmp_path, monkeypatch, capsys):
    stage = _example(package)
    seen = _observation(stage)
    folder = tmp_path / "records"
    folder.mkdir()
    older = folder / (_stamp(NOW).replace(":", "") + "_000001_0000.json")
    older.write_text(json.dumps({"services": [{"service": SERVICE}]}), encoding="utf-8")
    assert run(tmp_path, monkeypatch, capsys, stage, seen)[0] == 0  # an ordinary record does not block
    (folder / (_stamp(NOW).replace(":", "") + ".json")).unlink()
    older.write_text(json.dumps({"services": [{"service": SERVICE, "stage": {}}]}), encoding="utf-8")
    assert run(tmp_path, monkeypatch, capsys, stage, seen)[0] == 1 and len(list(folder.iterdir())) == 1


@pytest.mark.parametrize("probe", ("is_symlink", "is_junction"))
def test_a_linked_output_folder(package, tmp_path, monkeypatch, capsys, probe):
    stage = _example(package)
    real = getattr(Path, probe)
    monkeypatch.setattr(Path, probe, lambda path: path.name == "records" or real(path))
    assert run(tmp_path, monkeypatch, capsys, stage, _observation(stage))[0] == 1


def test_a_junction_as_the_stage_file(package, tmp_path, monkeypatch, capsys):
    stage = _example(package)
    real = Path.is_junction
    monkeypatch.setattr(Path, "is_junction", lambda path: path.name == "incoming.json" or real(path))
    assert run(tmp_path, monkeypatch, capsys, stage, _observation(stage))[0] == 2


# --check over a history
def clearance(row_name, **change):
    return {"kind": "canary_freeze_clearance", "recorded_utc": _stamp(NOW + timedelta(hours=1)), "service": SERVICE, "owner_role": "Platform Owner",
            "decision": "P2-12-D-99", "clears": row_name, **change}


def attempts(package, number):
    rows = []
    for turn in range(number):
        for name in ("shadow", "internal", "opt-in-cohort", "canary"):
            stage = _example(package, name) if name != "canary" else _example(package, name, outcome="rolled_back", reason="smoke_failed")
            moment = START + timedelta(days=2 * turn, seconds=len(rows))
            if name == "canary":
                stage["window"] = {"since": _stamp(moment + timedelta(hours=1)), "until": _stamp(moment + timedelta(hours=25))}
                moment += timedelta(hours=26)
            rows.append(t._build(package, stage, _observation(stage, moment)))
    return rows


def test_check_reads_a_freeze_and_its_clearance(package, monkeypatch, capsys):
    files = _packet(attempts(package, 2))
    result = _cli_check(monkeypatch, capsys, files)
    assert result["problems"] == [] and result["checked_stages"] == 8  # a real freeze is a valid history
    name = _stamp(NOW + timedelta(hours=1)).replace(":", "") + ".freeze-clearance"
    good = {**files, name: json.dumps(clearance(sorted(files)[-1])) + "\n"}
    assert _cli_check(monkeypatch, capsys, good)["checked_stages"] == 8
    bad = {**files, name: json.dumps(clearance(sorted(files)[-1], owner_role="Reviewer")) + "\n"}
    assert _cli_check(monkeypatch, capsys, bad)["problems"]


def ordinary(recorded, **change):
    return {"record_version": 4, "kind": "deployment", "ok": True, "problems": [], "attempts": [], "commit": "1" * 40, "project": "naylinnaung",
            "region": "us-central1", "recorded_utc": _stamp(recorded), "backup_id": "1", "sbom_ci_run": "1", "services": [{"service": WEB}], **change}


@pytest.mark.parametrize("change", ({"project": ""}, {"project": None}, {"region": " "}, {"services": []}))
def test_check_needs_the_scope_of_an_ordinary_version_4_record(package, monkeypatch, capsys, change):
    assert not _cli_check(monkeypatch, capsys, _reader_packet([ordinary(NOW)]))["problems"]
    assert _cli_check(monkeypatch, capsys, _reader_packet([ordinary(NOW, **change)]))["problems"]


@pytest.mark.parametrize("change", ({"record_version": 5}, {"kind": "stage"}))
def test_history_versions_and_kinds(package, change):
    with pytest.raises(records.StageRefused):
        records.check_history([("a", ordinary(NOW, **change))], package_for_major=lambda _: package.raw, repository=REPO)


def test_check_skips_a_refused_attempt_with_unread_traffic(package, monkeypatch, capsys):
    rows = _ladder(package)
    late = NOW + timedelta(seconds=3, microseconds=0)
    refused = ordinary(late, kind="refused_attempt", record_version=3, services=[{"service": SERVICE, "traffic": None}])
    files = _packet(rows)
    files[_stamp(late).replace(":", "") + "_000001_0000.json"] = json.dumps(refused) + "\n"
    assert _cli_check(monkeypatch, capsys, files)["checked_stages"] == 5


def test_check_refuses_two_stage_records_in_one_second(package):
    # Two short filenames cannot coexist at a single second. Exercise the time guard directly,
    # rather than depending on a malformed filename being rejected by the earlier tree check.
    rows = [_ladder(package, service)[0] for service in (SERVICE, WEB)]
    with pytest.raises(records.StageRefused, match="ambiguous stage timestamp"):
        t._recheck(package, rows)


def test_check_refuses_a_revision_that_changes_its_image(package, monkeypatch, capsys):
    first = _ladder(package)[0]
    stage = _example(package, "shadow")
    stage["candidate"] = _side(package, SERVICE, "3", 0)
    rename(stage["incumbent"], digest="sha256:" + "9" * 64)
    second = t._build(package, stage, _observation(stage, NOW + timedelta(seconds=9)))
    assert _cli_check(monkeypatch, capsys, _packet([first, second]))["problems"]


@pytest.mark.parametrize("repository", ("https://example.org/qcai-studio", REPO + ".git"))
def test_check_needs_the_trusted_repository_form(package, monkeypatch, capsys, repository):
    from test_phase12_rollback_freeze import _pin
    files = _reader_packet([ordinary(NOW)])
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps({"record_files": files})))
    assert rollout_stage.main(["--check", "--repository", repository, "--records-tree", _pin(files)]) == 1


@pytest.mark.parametrize("missing", ("--repository", "--records-tree"))
def test_check_needs_both_trusted_inputs(package, monkeypatch, capsys, missing):
    args = ["--check", "--repository", REPO, "--records-tree", "0" * 40]
    at = args.index(missing)
    monkeypatch.setattr(sys, "stdin", StringIO("{}"))
    with pytest.raises(SystemExit) as stop:
        rollout_stage.main(args[:at] + args[at + 2:])
    assert stop.value.code == 2


@pytest.mark.parametrize("text", ('{"record_files": %s, "note": "x"}', '{"record_files": {}, "record_files": %s}'))
def test_check_packet_shape(package, monkeypatch, capsys, text):
    from test_phase12_rollback_freeze import _pin
    files = _reader_packet([ordinary(NOW)])
    monkeypatch.setattr(sys, "stdin", StringIO(text % json.dumps(files)))
    assert rollout_stage.main(["--check", "--repository", REPO, "--records-tree", _pin(files)]) == 1


# Sharper cases for k046, k133 and k019
@pytest.mark.parametrize("outcome,reason", [("held", "operator_decision"), ("rolled_back", "smoke_failed")])
def test_an_unreachable_incumbent_is_a_usage_error_before_any_read(package, tmp_path, monkeypatch, capsys, outcome, reason):
    stage = _example(package, outcome=outcome, reason=reason)
    seen = _observation(stage)
    code, out, _, calls = run(tmp_path, monkeypatch, capsys, lost(stage, "incumbent"), seen)
    assert (code, out, calls) == (2, "", [])


def test_unknown_outcome_at_the_stage_share(package):
    stage = _example(package)
    stage.update(outcome="paused", reason="smoke_failed")
    refuse(package, stage)


def test_counts_have_an_upper_limit(package):
    stage = _example(package)
    stage.update(answer_requests=2**63, timely_answer_requests=2**63)
    refuse(package, stage)


# W10 and w04
def test_the_stage_package_must_equal_its_hash_file(monkeypatch):
    class Other:
        def hexdigest(self):
            return "0" * 64

    monkeypatch.setattr(writer, "sha256", lambda data: Other())
    with pytest.raises(writer.StageRefused):
        writer._stage_package()


@pytest.mark.parametrize("change", ({"latestRevision": True}, {"revisionName": None}))
def test_a_floating_route_ends_the_run_after_one_read(package, tmp_path, monkeypatch, capsys, change):
    stage = _example(package)
    seen = _observation(stage)
    seen["traffic"].append({**seen["traffic"][0], "revision": "qcai-api-00009-xyz", "percent": 0, "tag": None})

    def floating(export, descriptions, work):
        export["status"]["traffic"][2].update(change)

    code, out, err, calls = run(tmp_path, monkeypatch, capsys, stage, seen, change=floating)
    assert code == 1 and not out and calls == ["service"]
    assert err.splitlines() == ["record: unnamed or floating route"]


# The operator learns which revision is missing (note 05, q1)
@pytest.mark.parametrize("key", SIDES)
def test_the_refusal_names_the_missing_revision(package, tmp_path, monkeypatch, capsys, key):
    stage = _example(package, "shadow" if key == "candidate" else "production")
    seen = _observation(stage)
    seen["traffic"] = [row for row in seen["traffic"] if row["revision"] != stage[key]["revision"]]
    code, out, error, _ = run(tmp_path, monkeypatch, capsys, stage, seen)
    assert code == 1 and not out and stage[key]["revision"] in error


# Multi-route service snapshots, including settings-only changes.
def _candidate_entry():
    # Preserve the recorded release shape and bind its readiness to the package under test.
    entry = json.loads((t.ROOT / "deploy/records/2026-12-23T055259Z_664506_0000.json").read_text(encoding="utf-8"))["services"][0]
    shipped = load_config_package(DEFAULT_PACKAGE_PATH, governed=True)
    entry["ready"].update(config_package_version=shipped.package_version, config_package_sha256=shipped.sha256)
    return entry


ENTRY = _candidate_entry()
HEALTH = ("status", "commit", "tutor_submission_keys", "claude_tutor")


def observed_side(revision, commit, digest, percent):
    """The recorded evidence of 00098-lez, renamed to another release of the same service."""
    row = {"revision": revision, "commit": commit, "digest": digest, "percent": percent, "provenance": deepcopy(ENTRY["provenance"]),
           "health": {key: ENTRY["health"][key] for key in HEALTH}, "ready": deepcopy(ENTRY["ready"])}
    row["provenance"].update(commit=commit, digest=digest)
    row["provenance"]["source"]["commit"] = row["health"]["commit"] = row["ready"]["commit"] = commit
    row["ready"]["revision"] = revision
    return row


OLD = ("qcai-api-00098-lez", ENTRY["health"]["commit"], ENTRY["provenance"]["digest"])


@pytest.mark.parametrize("name,outcome,reason", [
    ("shadow", "passed", "checks_passed"), ("internal", "passed", "checks_passed"), ("canary", "passed", "checks_passed"),
    ("canary", "held", "operator_decision"), ("canary", "rolled_back", "smoke_failed"), ("production", "passed", "checks_passed")])
@pytest.mark.parametrize("kind", ("new release", "settings only"))
def test_production_shape(package, tmp_path, monkeypatch, capsys, name, outcome, reason, kind):
    repository = source_repository()
    monkeypatch.setattr(t, "REPO", repository)
    new = ("qcai-api-00101-abc", *(("a" * 40, "sha256:" + "b" * 64) if kind == "new release" else OLD[1:]))
    base = _example(package, name, outcome=outcome, reason=reason)
    stage = {**base, "environment": "production", "candidate": observed_side(*new, base["candidate"]["percent"]), "incumbent": observed_side(*OLD, base["incumbent"]["percent"])}
    seen = _observation(stage)
    image = ENTRY["traffic"][-1]["image_digest"].split("@")[0]
    rows = deepcopy(ENTRY["traffic"][:-1])  # nine dormant tagged revisions at 0 percent
    for row, tag in zip(seen["traffic"], ("c-" + new[1][:12] + ("-t2" if kind != "new release" else ""), "c-" + OLD[1][:12] + "-t1")):
        row.update(tag=tag, created_utc="2025-12-31T04:55:53.072790Z" if row["percent"] else None,
                   image_digest=f"{image}@{stage['candidate' if row is seen['traffic'][0] else 'incumbent']['digest']}" if row["percent"] else None)
        rows.append(row)
    seen.update(traffic=rows, run_url=ENTRY["run_url"], backup_id="1798001686185")
    serving = stage["candidate"] if stage["candidate"]["percent"] == 100 else stage["incumbent"]
    seen["health"] = {**ENTRY["health"], "commit": serving["commit"]}  # all six fields, app and environment included
    seen["ready"] = {**ENTRY["ready"], "commit": serving["commit"], "revision": serving["revision"]}
    code, out, error, calls = t._run_writer(tmp_path, monkeypatch, capsys, stage, seen)
    assert code == 0 and calls and json.loads(out)["ok"], error
    written = json.loads(next((tmp_path / "records").iterdir()).read_text(encoding="utf-8"))
    records.check_stage_record(written, package=package.raw, repository=repository)
    assert written["commit"] == serving["commit"] and written["ok"] is True and written["problems"] == []
    assert [row["revision"] for row in written["services"][0]["traffic"]] == [new[0], OLD[0]]


def capture_window(package, service, step, when, since, until, outcome="passed", reason="checks_passed",
                   share=None, unknown_window=False):
    stage = _example(package, step, service=service, outcome=outcome, reason=reason, percent=share)
    stage["window"] = {"since": _stamp(START + timedelta(hours=since)),
                       "until": _stamp(START + timedelta(hours=until))}
    if reason == "evidence_missing" and until - since >= 24:
        stage["answer_requests"] = stage["timely_answer_requests"] = 3
        if service == WEB:
            stage["slis"]["website-request-success"]["candidate"] = "3/3"
    if reason == "shared_ot_miss" and service == WEB:
        stage["slis"]["website-request-success"] = dict.fromkeys(SIDES, "198/200")
    elif reason == "shared_ot_miss":
        stage["slis"]["api-availability"] = dict.fromkeys(SIDES, "0/1")
    elif reason == "hold_sli_miss":
        stage["slis"]["escalation-share"]["candidate"] = "11/100"
    if unknown_window:
        for field in ("window", "answer_requests", "timely_answer_requests"):
            stage[field] = dict(GAP["not_established"])
    return accept(package, stage, _observation(stage, START + timedelta(hours=when)))


@pytest.mark.parametrize("service", [SERVICE, WEB])
@pytest.mark.parametrize("reason", ["operator_decision", "evidence_missing"])
@pytest.mark.parametrize("start", [1, 26])
def test_promotion_citing_the_canary_does_not_open_a_second_window(package, service, reason, start):
    head = _ladder(package, service)[:3]
    passed = capture_window(package, service, "canary", 26, 1, 25)
    pause = capture_window(package, service, "production", 53, start, 52, "held", reason, 10)
    promote = capture_window(package, service, "production", 54, 1, 25)
    assert t._recheck(package, [*head, passed, pause, promote]) == 6
    # The pause must not let an operator choose different evidence at promotion.
    altered = capture_window(package, service, "production", 78, 53, 77)
    with pytest.raises(records.StageRefused):
        t._recheck(package, [*head, passed, pause, altered])


def snapshot(package, service, hour, kind):
    stage = _example(package, "shadow", service=service)
    stage["candidate"] = _side(package, service, "3", 0)
    row = accept(package, stage, _observation(stage, START + timedelta(hours=hour)))
    entry = row["services"][0]
    if kind in ("another_stage", "other_environment"):
        if kind == "other_environment":
            entry["stage"]["environment"] = "preview"
    else:
        del entry["stage"]
        row["kind"] = "refused_attempt" if kind == "refusal" else "deployment"
        if kind == "partial":
            entry["traffic"][1]["image_digest"] = None
        if kind == "unread":
            entry["traffic"][1]["percent"] = 99
    return row


@pytest.mark.parametrize("service", [SERVICE, WEB])
@pytest.mark.parametrize("kind", ["ordinary", "refusal", "another_stage", "partial"])
def test_a_zero_observation_invalidates_a_pass_across_it(package, service, kind):
    rows = [*_ladder(package, service)[:3], snapshot(package, service, 20, kind)]
    stale = capture_window(package, service, "canary", 46, 1, 25)
    with pytest.raises(records.StageRefused):
        t._recheck(package, [*rows, stale])
    good = capture_window(package, service, "canary", 46, 20, 45)
    assert t._recheck(package, [*rows, good]) == 4 + int(kind == "another_stage")


@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_an_unknown_share_or_another_scope_is_not_a_zero(package, service):
    rows = _ladder(package, service)[:3]
    passed = capture_window(package, service, "canary", 46, 1, 25)
    for kind in ("unread", "other_environment"):
        assert t._recheck(package, [*rows, snapshot(package, service, 20, kind), passed]) >= 4
    other = WEB if service == SERVICE else SERVICE
    assert t._recheck(package, [*rows, snapshot(package, other, 20, "ordinary"), passed]) == 4


# No row of a website stage can give hold_sli_miss (PD-268).
@pytest.mark.parametrize("service,reason", [(SERVICE, "hold_sli_miss"), (SERVICE, "shared_ot_miss"), (WEB, "shared_ot_miss")])
@pytest.mark.parametrize("step", ["canary", "production"])
def test_an_undated_miss_cannot_be_overruled_with_an_older_pass(package, service, reason, step):
    rows = _ladder(package, service)[:3]
    if step == "production":
        rows.append(capture_window(package, service, "canary", 26, 1, 25))
    rows.append(capture_window(package, service, step, 49, 1, 25, "held", reason, 10, unknown_window=True))
    stale = capture_window(package, service, step, 80, 1, 25)
    with pytest.raises(records.StageRefused):
        t._recheck(package, [*rows, stale])
    if step == "canary":
        extended = capture_window(package, service, step, 80, 1, 49)
        assert t._recheck(package, [*rows, extended]) == len(rows) + 1
    later = capture_window(package, service, step, 80, 50, 75)
    assert t._recheck(package, [*rows, later]) == len(rows) + 1


@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_zero_after_the_soak_allows_a_hold_and_rollback_to_cite_it(package, service):
    head = _ladder(package, service)[:3]
    held = capture_window(package, service, "canary", 14, 1, 13, "held", "evidence_missing", 0)
    for reason in ("operator_decision", "smoke_failed"):
        back = capture_window(package, service, "canary", 15, 1, 13, "rolled_back", reason, 0)
        assert t._recheck(package, [*head, held, back]) == 5
        crossing = capture_window(package, service, "canary", 16, 1, 15, "rolled_back", reason, 0)
        with pytest.raises(records.StageRefused):
            t._recheck(package, [*head, held, crossing])


@pytest.mark.parametrize("service", [SERVICE, WEB])
@pytest.mark.parametrize("outcome", ["rolled_back", "held"])
def test_pause_or_rollback_must_end_before_containment(package, service, outcome):
    head = _ladder(package, service)[:3]
    latest = snapshot(package, service, 26, "ordinary")
    allowed = capture_window(package, service, "canary", 28, 1, 26, outcome, "operator_decision", 0)
    assert t._recheck(package, [*head, latest, allowed]) == 4
    # Even when another zero occurs after the window, the earlier zero in it must still count.
    blocked = capture_window(package, service, "canary", 29, 1, 27, outcome, "operator_decision", 0)
    with pytest.raises(records.StageRefused):
        t._recheck(package, [*head, latest, snapshot(package, service, 28, "refusal"), blocked])


@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_production_replacement_soak_must_follow_last_zero(package, service):
    rows = _ladder(package, service)[:3]
    rows.append(capture_window(package, service, "canary", 26, 1, 25))
    miss = "shared_ot_miss" if service == WEB else "hold_sli_miss"
    rows.append(capture_window(package, service, "production", 52, 26, 52, "held", miss, 10))
    rows.append(snapshot(package, service, 53, "refusal"))
    bad = capture_window(package, service, "production", 80, 52, 77)
    with pytest.raises(records.StageRefused):
        t._recheck(package, [*rows, bad])
    good = capture_window(package, service, "production", 80, 53, 77)
    assert t._recheck(package, [*rows, good]) == 6


@pytest.mark.parametrize("service", [SERVICE, WEB])
@pytest.mark.parametrize("cause", ["stop_the_line", "smoke_failed", "cusum_alarm", "operator_decision", "evidence_missing"])
def test_cohort_stop_does_not_complete_the_policy_hold(package, service, cause, monkeypatch, capsys):
    def record(name, minute, reason=None):
        stage = _example(package, name, service=service)
        stage["environment"] = "production"
        if name == "opt-in-cohort":
            stage.update(outcome="held", reason=reason, stop_basis=t._basis(reason),
                         cohort=cohort_observation("production", "off", None))
        if name == "canary":
            stage["window"] = {"since": _stamp(START + timedelta(hours=1)), "until": _stamp(START + timedelta(hours=25))}
        return accept(package, stage, _observation(stage, START + timedelta(minutes=minute)))

    stopped = record("opt-in-cohort", 2, cause)
    decided = record("opt-in-cohort", 3, "cohort_held")
    rows = [record("shadow", 0), record("internal", 1), stopped]
    target = stopped["services"][0]["stage"]
    check = t._order_for(rows, target)
    assert check["next_stage"] == "opt-in-cohort" and not check["problems"]
    assert check["held_stages"] == [{"stage": "opt-in-cohort", "reason": "stage held"}]
    canary = record("canary", 26 * 60)
    assert _cli_check(monkeypatch, capsys, _packet([*rows, canary]))["problems"]
    assert _cli_check(monkeypatch, capsys, _packet([*rows, decided, canary]))["checked_stages"] == 5
    assert t._order_for([*rows, decided], target)["held_stages"][-1]["reason"] == "H10, D-27"
    legacy = deepcopy(decided)
    del legacy["services"][0]["stage"]["reason"]
    assert t._order_for([*rows, legacy], target)["next_stage"] == "canary"


@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_promotion_rechecks_the_zero_observation_after_canary(package, service, monkeypatch, capsys):
    rows = _ladder(package, service)[:3]
    rows.append(capture_window(package, service, "canary", 26, 1, 25))
    promotion = capture_window(package, service, "production", 80, 1, 25)
    for share in (0, 10):
        stage = _example(package, "canary", service=service, outcome="held", reason="operator_decision", percent=share)
        refusal = accept(package, stage, _observation(stage, START + timedelta(hours=40)))
        refusal.update(kind="refused_attempt", ok=False)
        del refusal["services"][0]["stage"]
        result = _cli_check(monkeypatch, capsys, _reader_packet([*rows, refusal, promotion]))
        assert bool(result["problems"]) is (share == 0)
        assert result["checked_stages"] == (5 if share else 0)


@pytest.mark.parametrize("service", [SERVICE, WEB])
@pytest.mark.parametrize("pause_start", [1, 26])
@pytest.mark.parametrize("outcome", ["held", "rolled_back"])
def test_original_soak_can_be_cited_again_without_a_new_measurement(package, service, pause_start, outcome):
    rows = _ladder(package, service)[:3]
    rows.append(capture_window(package, service, "canary", 26, 1, 25))
    rows.append(capture_window(package, service, "production", 53, pause_start, 52, "held", "operator_decision", 10))
    repeat = capture_window(package, service, "production", 80, 1, 25, outcome, "operator_decision",
                            10 if outcome == "held" else 0)
    assert t._recheck(package, [*rows, repeat]) == 6
    target = rows[0]["services"][0]["stage"]
    order = t._order_for([*rows, repeat], target)
    assert order["next_stage"] == ("production" if outcome == "held" else "shadow")
    changed = deepcopy(repeat)
    changed["services"][0]["stage"].update(answer_requests=201, timely_answer_requests=201)
    with pytest.raises(records.StageRefused):
        t._recheck(package, [*rows, changed])


# D-54. These literal expectations exercise the standalone writer and the replay validator independently.
LOG_TRIGGERS = ("corpus_governance_override", "delivered_v1_hard_failure", "learner_state_in_prompt",
                "secret_in_logs", "unresolvable_citation")
BASIS_PAIRS = (
    *(("stop_the_line", trigger, source) for trigger in LOG_TRIGGERS for source in ("log_export", "statement")),
    ("stop_the_line", "sustained_cusum_alarm", "log_export"),
    ("stop_the_line", "licensed_text_in_logs", "statement"),
    ("stop_the_line", "privacy_incident", "statement"),
    ("stop_the_line", "red_main", "result"),
    ("cusum_alarm", "cusum_alarm", "log_export"),
    ("smoke_failed", "smoke_failed", "result"),
    ("sample_deadline", "sample_deadline", "log_export"),
    ("operator_decision", "operator_decision", "operator"),
    ("operator_decision", "sample_deadline", "log_export"),
)


@pytest.mark.parametrize("reason,trigger,basis", BASIS_PAIRS)
def test_each_stop_basis_requires_the_exact_trigger_source_and_reason(package, reason, trigger, basis):
    stage = _example(package, outcome="rolled_back", reason=reason)
    if reason == "sample_deadline":
        stage["window"]["until"] = _stamp(START + timedelta(days=7))
        stage.update(answer_requests=199, timely_answer_requests=199)
    pair = {"trigger": trigger, "basis": basis}
    stage["stop_basis"] = [pair]
    saved = accept(package, stage)
    assert saved["services"][0]["stage"]["stop_basis"] == [pair]
    for source in ("statement", "log_export", "operator", "result", "other"):
        if (reason, trigger, source) not in BASIS_PAIRS:
            refuse(package, dict(stage, stop_basis=[dict(pair, basis=source)]))
    for other in ("stop_the_line", "cusum_alarm", "smoke_failed", "operator_decision"):
        if (other, trigger, basis) not in BASIS_PAIRS:
            refuse(package, dict(stage, reason=other))
    for bad in (None, False, {}, [pair, pair], [pair, {}], ["bad"], [dict(pair, extra=True)],
                [dict(pair, trigger=[])], [dict(pair, basis={})], [dict(pair, trigger="unknown")]):
        refuse(package, dict(stage, stop_basis=bad))
    if reason != "operator_decision":
        refuse(package, dict(stage, stop_basis=[]))
    del stage["stop_basis"]
    refuse(package, stage)


def test_stop_basis_is_strictly_ordered_and_does_not_authorize_a_hold(package):
    stage = _example(package, outcome="rolled_back", reason="stop_the_line")
    pairs = [{"trigger": "secret_in_logs", "basis": "log_export"},
             {"trigger": "secret_in_logs", "basis": "statement"},
             {"trigger": "unresolvable_citation", "basis": "log_export"}]
    accept(package, dict(stage, stop_basis=pairs))
    for entries in (pairs[::-1], [pairs[1], pairs[0]], [pairs[0], pairs[1], pairs[0]]):
        refuse(package, dict(stage, stop_basis=entries))
    action = [{"trigger": "operator_decision", "basis": "operator"}]
    operator = _example(package, outcome="rolled_back", reason="operator_decision")
    accept(package, dict(operator, stop_basis=action + [{"trigger": "sample_deadline", "basis": "log_export"}]))
    for outcome, reason in (("held", "operator_decision"), ("passed", "checks_passed")):
        quiet = _example(package, outcome=outcome, reason=reason)
        accept(package, dict(quiet, stop_basis=[]))
        for bad in (action, pairs):
            refuse(package, dict(quiet, stop_basis=bad))


def test_unattributed_incident_has_exactly_two_legal_shapes_and_never_passes(package):
    gap = {"not_measured": "incident_not_attributed"}
    stage = _example(package, outcome="held", reason="evidence_missing", percent=10)
    values = stage["slis"]
    values["privacy-incidents"] = dict.fromkeys(SIDES, gap)
    accept(package, stage)
    refuse(package, dict(stage, outcome="passed", reason="checks_passed"))
    for name in values.keys() - {"privacy-incidents"}:
        changed = deepcopy(stage)
        changed["slis"][name] = dict.fromkeys(SIDES, gap)
        refuse(package, changed)
    for bad in (("0/1", gap), ("1/2", gap), (gap, "0/1"), (gap, "1/1"), (GAP["not_established"], gap),
                (gap, GAP["not_established"])):
        values["privacy-incidents"] = dict(zip(SIDES, bad, strict=True))
        refuse(package, stage)
    values["privacy-incidents"] = {"candidate": "2/1", "incumbent": gap}
    refuse(package, stage)
    back = _example(package, outcome="rolled_back", reason="stop_the_line")
    back["slis"] = values
    back["stop_basis"] = [{"trigger": "privacy_incident", "basis": "statement"}]
    accept(package, back)
    for invalid in ("0/1", "1/2", "3/2", GAP["not_established"]):
        values["privacy-incidents"]["candidate"] = invalid
        refuse(package, back)
