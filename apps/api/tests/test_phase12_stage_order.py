"""Replay a single service's release order, retaining the difference between a pass and a hold."""

from copy import deepcopy
from io import StringIO
import json
import sys

import pytest


SERVICE = "qcai-api"
TARGET = {"revision": "qcai-api-00002-new", "commit": "a" * 40, "digest": "sha256:" + "a" * 64}
OLD = {"revision": "qcai-api-00001-old", "commit": "b" * 40, "digest": "sha256:" + "b" * 64}
ORDER = ("shadow", "internal", "opt-in-cohort", "canary", "production")


def _record(stage, *, outcome="passed", environment="development", stamp=None):
    from app.services.rollout.cohort import cohort_observation

    percent = {"canary": 10, "production": 100}.get(stage, 0) if outcome == "passed" else 0
    observation = {"name": stage, "outcome": outcome, "environment": environment,
                   "candidate": TARGET.copy(), "incumbent": OLD.copy()}
    if stage == "opt-in-cohort":
        observation["cohort"] = cohort_observation(environment, "on", "opted-in")
    from app.services.rollout.stages import IMAGE_REGISTRY
    traffic = [{"revision": side["revision"], "percent": p, "latest_revision": False,
                "image_digest": f"{IMAGE_REGISTRY}/{SERVICE}@" + side["digest"]} for side, p in ((TARGET, percent), (OLD, 100-percent))]
    return {"record_version": 4, "kind": "deployment", "ok": True, "problems": [],
            "recorded_utc": stamp or f"2026-12-04T12:{ORDER.index(stage):02d}:00Z",
            "services": [{"service": SERVICE, "stage": observation, "traffic": traffic, "problems": []}]}


def _check(records, requested=None, environment="development", **candidate):
    from app.services.rollout.stage_order import assess_stage_order

    return assess_stage_order(records, service=SERVICE, environment=environment, requested=requested,
                              **(TARGET | candidate))


@pytest.mark.parametrize("length", range(6))
def test_phase12_replays_each_prefix_of_the_development_ladder(length):
    result = _check([_record(name) for name in ORDER[:length]])
    assert result["problems"] == [] and result["recorded_passes"] == list(ORDER[:length])
    assert result["next_stage"] == (ORDER[length] if length < len(ORDER) else None)
    assert result["promotion_authorized"] is False


@pytest.mark.parametrize("stage", ORDER[1:])
def test_phase12_cannot_start_an_empty_ladder_above_shadow(stage):
    assert _check([], requested=stage)["problems"]
    assert _check([_record(stage)])["problems"]


@pytest.mark.parametrize("env", ["production", "staging", "preview"])
def test_phase12_a_held_cohort_is_an_explicit_step_and_never_counts_as_passed(env):
    history = [_record(stage, environment=env) for stage in ORDER[:2]]
    assert _check(history, "canary", env)["problems"]
    held = _record("opt-in-cohort", outcome="held", environment=env)
    result = _check([*history, held], "canary", env)
    assert result["problems"] == [] and result["next_stage"] == "canary"
    assert result["recorded_passes"] == ["shadow", "internal"]
    assert result["held_stages"] == [{"stage": "opt-in-cohort", "reason": "H10, D-27"}]
    held["services"][0]["stage"]["outcome"] = "passed"
    assert _check([*history, held], "canary", env)["problems"]


@pytest.mark.parametrize("fixture", ["declined", None])
def test_phase12_a_development_cohort_without_product_opt_in_cannot_advance(fixture):
    from app.services.rollout.cohort import cohort_observation

    history = [_record(stage) for stage in ORDER[:3]]
    cohort = history[-1]["services"][0]["stage"]
    cohort["cohort"] = cohort_observation("development", "on", fixture)
    assert _check(history)["problems"]
    cohort["outcome"] = "held"
    result = _check(history)
    assert not result["problems"] and result["next_stage"] == "opt-in-cohort"
    assert _check(history, "canary")["problems"]


@pytest.mark.parametrize("path,value", [
    (("recorded_utc",), "2020-01-01T00:00:00Z"), (("recorded_utc",), None), (("kind",), "refused_attempt"),
    (("ok",), False), (("services", 0, "problems"), ["unconfirmed"]), (("services", 0, "stage", "name"), "shadow"),
    (("services", 0, "stage", "candidate", "digest"), OLD["digest"]),
    (("services", 0, "stage", "incumbent", "revision"), TARGET["revision"]),
    (("services", 0, "stage", "incumbent", "commit"), TARGET["commit"]),
    (("services", 0, "traffic", 1, "percent"), 95), (("services", 0, "traffic", 0, "percent"), 0.0),
    (("services", 0, "traffic", 1, "latest_revision"), True),
])
def test_phase12_malformed_or_crossed_stage_evidence_never_advances(path, value):
    first, second = _record("shadow"), _record("internal")
    field = second
    for key in path[:-1]:
        field = field[key]
    field[path[-1]] = value
    assert _check([first, second], requested="opt-in-cohort")["problems"]


@pytest.mark.parametrize("fault", ["learner-traffic", "crossed-image", "duplicate-service", "missing-route"])
def test_phase12_early_stage_needs_both_pinned_routes_and_zero_learner_traffic(fault):
    first, second = _record("shadow"), _record("internal")
    entry = second["services"][0]
    if fault == "learner-traffic":
        entry["traffic"][0]["percent"], entry["traffic"][1]["percent"] = 1, 99
    elif fault == "crossed-image":
        entry["traffic"][0]["image_digest"] = entry["traffic"][1]["image_digest"]
    elif fault == "duplicate-service":
        second["services"].append(deepcopy(entry))
    else:
        entry["traffic"].pop(0)
    assert _check([first, second], requested="opt-in-cohort")["problems"]


def test_phase12_legacy_and_other_service_histories_cannot_supply_a_stage():
    legacy = {"record_version": 3, "kind": "deployment", "ok": True, "services": [{"service": SERVICE}]}
    other = _record("shadow")
    other["services"][0]["service"] = "qcai-frontend"
    first = _record("shadow")
    result = _check([legacy, other, first], "internal")
    assert not result["problems"] and result["recorded_passes"] == ["shadow"]
    assert _check([legacy, other], "internal")["problems"]
    assert _check([first], "internal", environment="production")["problems"]
    assert _check([first], "internal", revision="qcai-api-00003-new")["problems"]


def test_phase12_a_rollback_ends_the_attempt_and_replay_requires_a_new_shadow():
    history = [_record(stage) for stage in ORDER[:3]] + [_record("canary", outcome="rolled_back")]
    result = _check(history)
    assert not result["problems"] and result["next_stage"] == "shadow"
    assert result["recorded_passes"] == [] and result["rolled_back_attempts"] == 1
    assert _check(history, "production")["problems"]
    history.append(_record("shadow", stamp="2026-12-04T13:00:00Z"))
    assert _check(history, "internal")["problems"] == []


def test_phase12_order_cli_reports_the_next_stage_without_granting_promotion(monkeypatch, capsys):
    from scripts import rollout_stage

    args = ["--check-stage-order", "--service", SERVICE, "--revision", TARGET["revision"], "--digest", TARGET["digest"],
            "--commit", TARGET["commit"], "--environment", "development"]
    for requested, status in (("internal", 0), ("canary", 1)):
        monkeypatch.setattr(sys, "stdin", StringIO(json.dumps({"stage_records": [_record("shadow")]})))
        assert rollout_stage.main([*args, "--stage", requested]) == status
        answer = json.loads(capsys.readouterr().out)
        assert answer["promotion_authorized"] is False and answer["next_stage"] == "internal"


def test_phase12_repeated_export_is_idempotent_but_conflicting_records_at_one_time_refuse():
    first = _record("shadow")
    assert _check([first, deepcopy(first)], "internal")["problems"] == []
    ambiguous = _record("internal", stamp=first["recorded_utc"])
    assert _check([first, ambiguous])["problems"]


def test_phase12_an_intervening_service_deployment_cannot_leave_stale_canary_credit():
    history = [_record(stage) for stage in ORDER[:4]]
    receipt = _record("shadow", stamp="2026-12-04T15:00:00Z")
    another = receipt["services"][0]
    another["stage"]["candidate"]["revision"] = "qcai-api-00003-new"
    another["traffic"][0]["revision"] = "qcai-api-00003-new"
    assert _check([*history, receipt], "production")["problems"]
    assert _check([*history, {"record_version": 3, "services": [{"service": SERVICE}]}], "production")["problems"]


def test_phase12_hold_before_production_keeps_canary_traffic_and_requires_new_evidence():
    history = [_record(stage) for stage in ORDER[:4]]
    hold = _record("production", outcome="held")
    hold["services"][0]["traffic"] = deepcopy(history[-1]["services"][0]["traffic"])
    result = _check([*history, hold])
    assert not result["problems"] and result["next_stage"] == "production"
    assert "production" not in result["recorded_passes"]
    hold["services"][0]["traffic"][0]["percent"] = 100
    hold["services"][0]["traffic"][1]["percent"] = 0
    assert _check([*history, hold])["problems"]


def test_phase12_candidate_and_incumbent_may_share_a_digest_but_have_distinct_revisions():
    history = [_record("shadow"), _record("internal")]
    for record in history:
        entry = record["services"][0]
        entry["stage"]["incumbent"]["digest"] = TARGET["digest"]
        entry["traffic"][1]["image_digest"] = entry["traffic"][0]["image_digest"]
    assert not _check(history, "opt-in-cohort")["problems"]


def test_phase12_stage_order_checks_all_traffic_revisions_against_the_service_image():
    first = _record("shadow")
    row = first["services"][0]["traffic"][1]
    row["image_digest"] = row["image_digest"].replace("qcai-api@", "qcai-frontend@")
    assert _check([first])["problems"]


def test_phase12_frontend_and_api_replay_independently_in_the_same_history():
    from app.services.rollout.stage_order import assess_stage_order

    api_record = _record("shadow")
    frontend = "qcai-frontend"
    records = [api_record]
    for name in ORDER[:3]:
        records.append(json.loads(json.dumps(_record(name)).replace(SERVICE, frontend)))
    target = TARGET | {"revision": TARGET["revision"].replace(SERVICE, frontend)}
    result = assess_stage_order(records, service=frontend, environment="development", requested="canary", **target)
    assert not result["problems"] and result["recorded_passes"] == list(ORDER[:3])
    assert _check(records, "internal")["problems"] == []


def test_phase12_only_the_ordered_ladder_completes_across_all_permutations():
    from itertools import permutations

    for names in permutations(ORDER):
        # Independent chronological timestamps ensure the order check itself distinguishes these histories.
        records = [_record(name, stamp=f"2026-12-04T15:{index:02d}:00Z") for index, name in enumerate(names)]
        result = _check(records)
        assert bool(result["problems"]) == (names != ORDER), names
        if names == ORDER:
            assert result["recorded_passes"] == list(ORDER) and result["next_stage"] is None


@pytest.mark.parametrize("stage,pct", [("canary", 0), ("canary", 100), ("production", 10)])
def test_phase12_passed_stage_requires_its_actual_routing_split(stage, pct):
    history = [_record(name) for name in ORDER[:ORDER.index(stage)+1]]
    routes = history[-1]["services"][0]["traffic"]
    routes[0]["percent"], routes[1]["percent"] = pct, 100-pct
    assert _check(history)["problems"]


def test_phase12_rollback_needs_all_traffic_on_the_incumbent():
    history = [_record(stage) for stage in ORDER[:3]]
    rollback = _record("canary", outcome="rolled_back")
    routes = rollback["services"][0]["traffic"]
    routes[0]["percent"], routes[1]["percent"] = 10, 90
    result = _check([*history, rollback])
    assert result["problems"] and result["rolled_back_attempts"] == 0


def test_phase12_malformed_stage_order_input_never_reports_build_evidence(monkeypatch, capsys):
    from scripts import rollout_stage

    monkeypatch.setattr(sys, "stdin", StringIO("{"))
    rc = rollout_stage.main(["--check-stage-order", "--environment", "production", "--service", SERVICE,
                             "--revision", TARGET["revision"], "--digest", TARGET["digest"], "--commit", TARGET["commit"]])
    result = json.loads(capsys.readouterr().out)
    assert rc == 1 and result["problems"] and result["conditions"] == ["stage_order"]
