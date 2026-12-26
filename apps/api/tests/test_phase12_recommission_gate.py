"""Recommissioning is determined by both observed releases, independently of the proposed report."""

from copy import deepcopy
from dataclasses import replace
from itertools import product

import pytest

from app.core.config_package import canonical_sha256
import test_phase12_admission as evidence


DELTA = "fake-delta-v1"
STATIC = "extractive-d19-v1"
ROWS = ("F-1", "F-2", "V-1", "V-3")


@pytest.fixture(scope="module")
def package():
    return evidence._package()


def _member(package, adapter=DELTA, *, remove=False, **changes):
    registries = package.gateway.registries
    members = tuple(
        replace(item, **changes) if item.adapter_id == adapter else item
        for item in registries["development"] if not (remove and item.adapter_id == adapter))
    return replace(package, gateway=replace(package.gateway, registries={**registries, "development": members}))


def _size(package, items, target=50):
    block = deepcopy(package.ranking.block)
    block["recommission"]["golden_set"].update(items=items, target_items=target)
    ranking = replace(package.ranking, block=block, parameters_sha256=canonical_sha256(block), golden_set_items=items)
    return replace(package, ranking=ranking)


def _requirements(old, new, *, environment="development", corpus=False, gate=False):
    from app.services.rollout import recommission_gate

    return recommission_gate.requirements(old, new, environment, corpus_changed=corpus, gate_changed=gate)


@pytest.mark.parametrize("different,model,corpus,gate", list(product((False, True), repeat=4)))
def test_evidence_is_the_union_of_observed_changes(package, different, model, corpus, gate):
    new = replace(package, sha256="a"*64) if different else package
    if model:
        new = _member(new, model_version="v-next")
    policy = _requirements(package, new, corpus=corpus, gate=gate)
    expected = tuple(name for name, changed in (
        ("package", different), ("model", model), ("corpus", corpus), ("gate", gate)) if changed)
    assert policy.changes == expected
    assert policy.needs_golden is bool(expected)
    steps = set(ROWS) if expected else set()
    if model:
        steps.update(("pin_behind_flag", "panel_without_generator"))
    if corpus:
        steps.add("corpus_release")
    assert policy.steps == steps
    assert [m.adapter_id for m in policy.models] == ([DELTA] if model else [])
    assert policy.shortfall is model


@pytest.mark.parametrize("items,target,blocked", [(40, 50, True), (49, 50, True), (50, 50, False),
                                                   (51, 50, False), (50, 51, True)])
def test_only_the_candidate_package_sets_the_item_target(package, items, target, blocked):
    new = _size(_member(package, model_version="v-next"), items, target)
    assert _requirements(package, new).shortfall is blocked
    assert not _requirements(new, new).shortfall


def test_identity_changes_are_scoped_by_environment_and_pass_capability(package):
    changed = _member(package, model_version="v-next")
    model, = _requirements(package, changed).models
    assert (model.adapter_id, model.model_id, model.from_version, model.version, model.can_pass) == (
        DELTA, "fake-delta-verifier", "2026-11-21", "v-next", True)
    assert not _requirements(package, changed, environment="production").models
    renamed = _member(package, model_id="different")
    model, = _requirements(package, renamed).models
    assert model.version == model.from_version and not model.can_pass
    assert not _requirements(package, _member(package, remove=True)).models
    added, = _requirements(_member(package, remove=True), package).models
    assert added.from_version == "none" and added.can_pass
    old = replace(package, ranking=None)
    assert STATIC in {m.adapter_id for m in _requirements(old, package).models}


def test_verifiers_embeddings_and_v1_have_no_generator_pass(package):
    updated = _member(package, "fake-beta-v1", model_version="changed")
    updated = replace(updated, v1=replace(package.v1, checker_model_id="new-checker"),
                      gateway=replace(updated.gateway, embeddings=replace(
                          package.gateway.embeddings, model_id="vector", model_version="e2")))
    changes = _requirements(package, updated).models
    assert [(m.adapter_id, m.kind) for m in changes] == [
        ("embeddings", "embeddings"), ("fake-beta-v1", "registry"), ("v1-checker", "v1-checker")]
    assert all(not m.can_pass for m in changes)
    assert changes[-1].version == "none"
    removed = replace(package, sha256="0"*64)
    back = _requirements(updated, removed)
    assert [m.adapter_id for m in back.models] == ["fake-beta-v1"]
    assert _requirements(replace(package, gateway=None), package).models


@pytest.mark.parametrize("block,field", [
    ("tutor_pipeline", "evidential_prompt_hash"), ("tutor_pipeline", "resolver_prompt_hash"),
    ("tutor_pipeline", "pedagogical_prompt_hash"), ("v2", "verifier_prompt_hash"), ("v2", "alignment_prompt_hash"),
])
def test_only_the_evidential_prompt_also_changes_a_static_generator(package, block, field):
    changed = replace(package, sha256="c"*64, **{block: replace(getattr(package, block), **{field: "a"*64})})
    policy = _requirements(package, changed)
    assert policy.needs_golden
    if field == "evidential_prompt_hash":
        model, = policy.models
        assert (model.adapter_id, model.kind, model.version) == (STATIC, "generator", "p-"+"a"*16)
    else:
        assert policy.changes == ("package",) and not policy.models


def test_step_hashes_bind_models_observed_mode_panel_and_green_candidate_files(package):
    from app.services.rollout import recommission_gate as gate

    new = _member(package, model_version="v-next")
    policy = _requirements(package, new)
    files = {row: dict.fromkeys(gate.ROW_FILES[row], "6"*64) for row in ROWS}
    args = (new, "development", policy, evidence.NEW[1], files)
    got = gate.step_hashes(*args, ci_passed=True, gateway="shadow")
    expected = {row: canonical_sha256({"row": row, "commit": evidence.NEW[1], "files": files[row]}) for row in ROWS}
    expected["pin_behind_flag"] = canonical_sha256({
        "models": [[DELTA, "fake-delta-verifier", "v-next"]], "model_gateway": "shadow"})
    expected["panel_without_generator"] = canonical_sha256({
        STATIC: ["fake-alpha", "fake-beta", "fake-gamma"], DELTA: ["fake-alpha", "fake-beta", "fake-gamma"]})
    assert got == expected
    limited = gate.step_hashes(*args, ci_passed=False, gateway="on")
    assert limited == {"panel_without_generator": expected["panel_without_generator"]}
    prod = replace(package, tutor_pipeline=replace(package.tutor_pipeline, evidential_prompt_hash="a"*64))
    policy = _requirements(package, prod, environment="production")
    hashes = gate.step_hashes(prod, "production", policy, evidence.NEW[1], files, ci_passed=True, gateway="off")
    assert hashes["panel_without_generator"] == canonical_sha256({STATIC: []})


def test_section_15_file_sets_are_exact_and_independent_of_the_reports():
    from app.services.rollout import recommission_gate as gate

    assert gate.ROW_FILES == {
        "F-1": ("scripts/run_v2_fixtures.py", "apps/api/tests/test_phase5_acceptance.py"),
        "F-2": ("apps/api/tests/test_phase3_acceptance.py",),
        "V-1": ("scripts/run_golden_set.py", "apps/api/tests/test_phase2_acceptance.py"),
        "V-3": ("scripts/run_v3_residual_report.py", "apps/api/tests/test_phase6_acceptance.py"),
    }
    assert set(gate.SECTION_15) == {
        "F-1", "F-2", "F-3", "V-1", "V-2", "V-3", "V-4", "HR-1", "HR-2", "HR-3",
        "LQ-1", "LQ-2", "LQ-3", "UE-1", "UE-2", "UE-3", "MR-1", "MR-2", "MR-3"}


@pytest.mark.parametrize("changed,expected", [
    ("none", ()), ("manifest", ("corpus",)), ("corpus", ("corpus",)),
    ("threshold", ("gate",)), ("retrieval", ("gate",)),
])
def test_measured_pair_not_the_report_selects_the_required_steps(package, changed, expected):
    from app.services.rollout import recommission_gate as gate

    old = evidence.OLD + evidence.BINDING
    measured = list(evidence.NEW + evidence.BINDING)
    if changed == "threshold":
        measured[6] = "next"
    if changed == "retrieval":
        measured[5] = "p1-floor"
    if changed == "corpus":
        measured[4] = "corpus-"+"4"*16
    candidate = tuple(measured)
    files = gate.Files((old[4], "c"*64), (candidate[4], ("d" if changed == "manifest" else "c")*64),
                       {}, "bm25f-v1")
    args = dict(candidate=candidate, incumbent=old, package=package, previous=package,
                environment="development", gateway="off", ci_passed=True)
    check = gate.bind(**args, files=files)
    assert check.missing is None and check.required.changes == expected
    for side in ("candidate", "incumbent"):
        for value in (None, ("corpus-"+"f"*16, "a"*64)):
            assert gate.bind(**args, files=replace(files, **{side: value})).missing == "corpus_version"


MISSING = {"not_measured": "missing"}
UNCHANGED = {"not_measured": "no_change"}


def _files(old, new, *, changed=False):
    from app.services.rollout import recommission_gate as gate

    return gate.Files((old[4], "e"*64), (new[4], ("a" if changed else "e")*64),
                      {row: dict.fromkeys(gate.ROW_FILES[row], "d"*64) for row in ROWS}, "bm25f-v1")


def _trial(package, *, new=None, corpus=False, gateway="shadow", ci=True, environment="development",
           retrieval="bm25f-v1", threshold="next", ranking="shadow"):
    from app.services.rollout import recommission_gate as gate

    old = evidence.OLD + (package.sha256, *evidence.BINDING[1:])
    new = new or package
    candidate = evidence.NEW + (new.sha256, old[4], retrieval, threshold)
    bound = gate.bind(candidate=candidate, incumbent=old, package=new, previous=package, environment=environment,
                      gateway=gateway, ci_passed=ci, files=_files(old, candidate, changed=corpus))
    controls = dict(candidate=candidate, incumbent=old, environment=environment, ranking_mode=ranking, binding=bound)
    report = evidence._recommission()
    report.update(environment=environment, capped_models=0)
    for side, value in (("incumbent", old), ("candidate", candidate)):
        report[side] = dict(zip(report[side], value, strict=True))
    if bound.required.needs_golden:
        report["golden_run"] = dict(commit=candidate[1], record_sha256="f"*64, items=bound.items, unmet=0,
                                     golden_set_sha256=bound.golden_set_sha256, retrieval_gate="bm25f-v1",
                                     citations=47, citations_resolved=47)
    for model in bound.required.models:
        report["models"].append(dict(adapter_id=model.adapter_id, from_version=model.from_version,
                                     to_version=model.version, generated=bound.items, failed=0, skipped=0,
                                     run_sha256="a"*64, recommission_pass_sha256="b"*64))
    for name in bound.required.steps:
        report["steps"][name] = bound.hashes.get(name, "c"*64 if name == "corpus_release" else MISSING)
    return report, controls


@pytest.mark.parametrize("field,bad,state", [
    ("commit", evidence.OLD[1], "other_candidate"), ("golden_set_sha256", "0"*64, "other_candidate"),
    ("unmet", 1, "failed"), ("items", 50, "failed"), ("citations_resolved", 46, "failed"),
    ("citations", 0, "no_verdict"), ("retrieval_gate", "p1-floor", "no_verdict"),
    ("record_sha256", "x", "malformed"), ("items", True, "malformed"),
])
def test_a_golden_result_is_bound_and_has_no_surrogate_for_missing_evidence(package, field, bad, state):
    report, controls = _trial(package)
    assert evidence._read(report, **controls).state == "passed"
    report["golden_run"][field] = bad
    if field == "citations":
        report["golden_run"]["citations_resolved"] = 0
    assert evidence._read(report, **controls).problem == f"refused: recommission: {state}: golden_run.{field}"


def test_a_run_must_cover_the_measured_retrieval_gate_even_if_the_report_says_it_does(package):
    report, controls = _trial(package, retrieval="p1-floor")
    for gate in ("bm25f-v1", "p1-floor"):
        report["golden_run"]["retrieval_gate"] = gate
        assert evidence._read(report, **controls).problem == (
            "refused: recommission: no_verdict: golden_run.retrieval_gate")


@pytest.mark.parametrize("gap", [UNCHANGED, MISSING])
def test_a_report_cannot_hide_a_measured_difference(package, gap):
    report, controls = _trial(package, corpus=True)
    for field in ("golden_run", "capped_models", "corpus_release", *ROWS):
        if field == "capped_models" and gap == UNCHANGED:
            continue
        changed = deepcopy(report)
        (changed["steps"] if field in changed["steps"] else changed)[field] = gap
        failed = evidence._read(changed, **controls)
        assert failed.state == "no_verdict" and failed.field.endswith(field)
    report["steps"]["corpus_release"] = "2"*64
    assert evidence._read(report, **controls).state == "passed"
    prod, mode = _trial(package, environment="production", corpus=True)
    assert evidence._read(prod, **mode).problem == "refused: recommission: no_verdict: steps.corpus_release"


@pytest.mark.parametrize("name", ["pin_behind_flag", "panel_without_generator", *ROWS])
def test_reproducible_steps_must_match_candidate_and_green_files(package, name):
    updated = _size(_member(package, model_version="v-next"), 50)
    report, controls = _trial(package, new=updated)
    assert evidence._read(report, **controls).state == "passed"
    report["steps"][name] = "b"*64
    assert evidence._read(report, **controls).problem == "refused: recommission: other_candidate: steps." + name
    _, unverified = _trial(package, new=updated, ci=False, gateway="on")
    if name != "panel_without_generator":
        assert evidence._read(report, **unverified).state != "passed"


def test_recommission_requires_exactly_the_changed_models_and_complete_pass_evidence(package):
    new = _size(_member(package, model_version="v-next"), 50)
    new = replace(new, tutor_pipeline=replace(new.tutor_pipeline, evidential_prompt_hash="a"*64))
    report, controls = _trial(package, new=new)
    assert evidence._read(report, **controls).state == "passed"
    models = report["models"]
    for bad in ([], models[:1], models[::-1], models*2, [models[0] | {"from_version": "old"}, models[1]]):
        assert evidence._read(report | {"models": bad}, **controls).problem == (
            "refused: recommission: other_candidate: models")
    for field in ("generated", "failed", "skipped", "run_sha256", "recommission_pass_sha256"):
        partial = [models[0] | {field: MISSING}, models[1]]
        assert evidence._read(report | {"models": partial}, **controls).state == "malformed"
    for field in ("generated", "failed", "skipped"):
        failed = [models[0] | {field: 1}, models[1]]
        assert evidence._read(report | {"models": failed}, **controls).problem == (
            "refused: recommission: failed: models." + field)
    gap = dict.fromkeys(("generated", "failed", "skipped", "run_sha256", "recommission_pass_sha256"), MISSING)
    assert evidence._read(report | {"models": [models[0], models[1] | gap]}, **controls).state == "no_verdict"
    assert evidence._read(report | {"capped_models": 1}, **controls).state == "failed"


def test_no_report_can_establish_a_pass_that_the_log_cannot_prove(package):
    for changed in (_member(package, model_id="reused-version"),
                    _member(package, "fake-beta-v1", model_version="v-next")):
        report, controls = _trial(package, new=_size(changed, 50))
        assert evidence._read(report, **controls).state == "no_verdict"
    new = _size(_member(package, model_version="v-next"), 50)
    report, controls = _trial(package, new=new, ranking="off")
    assert evidence._read(report, **controls).state == "no_verdict"


STAGES = ("internal", "opt-in-cohort", "canary", "production")


def _release(package, stage, *, model=True):
    """Serve a synthetic previous major while the checked-in candidate is being assessed."""
    import json
    from test_phase12_rollback_freeze import _pin

    old = replace(package, sha256="7"*64, package_version="10.0.0")
    if model:
        old = _member(old, model_version="previous")
    data, scope = evidence._pair(stage)
    pin = dict(config_package_version=old.package_version, config_package_sha256=old.sha256)
    data["incumbent_ready"]["body"].update(pin)
    data["ready"]["body"].update(model_gateway="shadow", ranking_mode="shadow", ranking_setting="shadow",
                                  ranking={"parameters_sha256": package.ranking.parameters_sha256, "available": True},
                                  gateway={"registry": "development"})
    for name, text in data["record_files"].items():
        row = json.loads(text)
        for service in row["services"]:
            if "stage" in service:
                service["stage"]["incumbent"]["ready"].update(pin)
                if service["ready"]["revision"] == evidence.OLD[0]:
                    service["ready"].update(pin)
        data["record_files"][name] = json.dumps(row)
    scope["records_tree"] = _pin(data["record_files"])
    mixed = data["mixed_ledger"]
    mixed["incumbent"]["config_package_sha256"] = old.sha256
    mixed["by_package"] = {old.sha256: 12, package.sha256: 12}
    report, _ = _trial(old, new=package, threshold=evidence.BINDING[-1])
    for side in ("incumbent", "candidate"):
        report[side].update(data["recommission"][side])
    report["incumbent"].update(config_package_sha256=old.sha256)
    data["recommission"] = report
    files = _files(tuple(report["incumbent"].values()), tuple(report["candidate"].values()))
    return data, scope, dict(package_for_major={evidence.MAJOR: package, 10: old}.get, files=files)


@pytest.mark.parametrize("stage", STAGES)
def test_a_new_package_requires_only_the_golden_run_and_repository_rows(package, stage):
    data, scope, options = _release(package, stage, model=False)
    approved = evidence._admit(data, scope, **options)
    assert approved.decision == "admitted", approved.problems
    data["recommission"]["golden_run"] = UNCHANGED
    refused = evidence._admit(data, scope, **options)
    assert "refused: recommission: no_verdict: golden_run" in refused.problems


@pytest.mark.parametrize("fault", ["missing", "hash", "version", "unreadable"])
def test_incumbent_package_must_resolve_by_its_own_major_and_exact_pin(package, fault):
    data, scope, options = _release(package, "internal", model=False)
    old = options["package_for_major"](10)

    def lookup(n):
        if n == evidence.MAJOR:
            return package
        assert n == 10
        if fault == "unreadable":
            raise OSError("private-marker")
        return {"hash": replace(old, sha256="9"*64), "version": replace(old, package_version="10.0.1")}.get(fault)

    denied = evidence._admit(data, scope, **(options | dict(package_for_major=lookup)))
    assert "refused: recommission: missing: incumbent.config_package_sha256" in denied.problems


@pytest.mark.parametrize("stage", STAGES)
def test_ac_12_4_the_release_gate_blocks_promotion_while_the_recommission_set_is_short_of_target_items(package, stage):
    for candidate in (package, _size(package, 49), _size(package, 50)):
        data, scope, options = _release(candidate, stage)
        answer = evidence._admit(data, scope, **options)
        if candidate.ranking.golden_set_items == 50:
            assert answer.decision == "admitted", answer.problems
        else:
            assert answer.problems == ["refused: DI-409"]
            data["recommission"]["golden_run"]["items"] = 50
            denied = evidence._admit(data, scope, **options)
            assert denied.problems == ["refused: recommission: failed: golden_run.items", "refused: DI-409"]
            data.pop("recommission")
            assert "refused: DI-409" in evidence._admit(data, scope, **options).problems


def test_both_governed_manifests_must_agree_with_the_measured_pair_even_without_a_change(package):
    data, scope = evidence._pair("internal")
    values = data["recommission"]
    proofs = _files(tuple(values["incumbent"].values()), tuple(values["candidate"].values()))
    assert evidence._admit(data, scope, files=proofs).decision == "admitted"
    for side in ("candidate", "incumbent"):
        for bad in (None, ("corpus-"+"1"*16, "e"*64), (proofs.candidate[0], "invalid")):
            answer = evidence._admit(data, scope, files=replace(proofs, **{side: bad}))
            assert "refused: recommission: missing: corpus_version" in answer.problems
    changed = replace(proofs, candidate=(proofs.candidate[0], "9"*64))
    assert "refused: recommission: no_verdict: golden_run" in evidence._admit(data, scope, files=changed).problems


def test_absent_ranking_mode_cannot_be_laundered_by_an_explicit_zero_count(package):
    report, controls = _trial(package)
    controls["ranking_mode"] = None
    assert evidence._read(report, **controls).problem == "refused: recommission: no_verdict: capped_models"


def test_admission_hashes_the_governed_snapshot_once_even_if_the_source_changes(tmp_path, monkeypatch, package):
    import json
    from pathlib import Path
    from scripts import rollout_plan
    from test_rollback_by_digest import MANIFESTS

    path = tmp_path / "public.json"
    path.write_text(json.dumps(MANIFESTS[1]), encoding="utf-8")
    read_bytes = Path.read_bytes
    reads = []

    def swap(file):
        value = read_bytes(file)
        if file == path:
            reads.append(file)
            file.write_bytes(b"{}")
        return value

    monkeypatch.setattr(Path, "read_bytes", swap)
    observed = rollout_plan._public_manifest(path, package)
    assert reads == [path]
    assert observed[0] == (MANIFESTS[1]["corpus_version"], canonical_sha256(MANIFESTS[1]))
    assert rollout_plan._public_manifest(path, package) == (None, None)


def test_admission_uses_the_exact_files_of_each_row_and_only_normalises_crlf(tmp_path, monkeypatch):
    import hashlib
    from scripts import rollout_plan

    files = {"F-1": ("scripts/run_v2_fixtures.py", "apps/api/tests/test_phase5_acceptance.py"),
             "F-2": ("apps/api/tests/test_phase3_acceptance.py",),
             "V-1": ("scripts/run_golden_set.py", "apps/api/tests/test_phase2_acceptance.py"),
             "V-3": ("scripts/run_v3_residual_report.py", "apps/api/tests/test_phase6_acceptance.py")}
    expected = {}
    for row, names in files.items():
        expected[row] = {}
        for name in names:
            path = tmp_path / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(name.encode() + b"\r\nlast \r")
            expected[row][name] = hashlib.sha256(name.encode() + b"\nlast \r").hexdigest()
    monkeypatch.setattr(rollout_plan, "ROOT", tmp_path)
    assert rollout_plan._row_hashes() == expected
    (tmp_path / files["V-1"][0]).unlink()
    expected.pop("V-1")
    assert rollout_plan._row_hashes() == expected


def test_a_new_generation_role_is_an_addition_even_when_an_identity_already_verifies(package):
    from package_history import historical_package
    from scripts import rollout_plan

    before = _member(package, capabilities=("verify",))
    added, = _requirements(before, package).models
    assert (added.adapter_id, added.kind, added.from_version, added.can_pass) == (DELTA, "generator", "none", True)
    for old, new in ((replace(package, ranking=None), package),
                     (historical_package(6), rollout_plan._package(7))):
        changes = {row.adapter_id: row for row in _requirements(old, new).models}
        assert {STATIC, DELTA} <= changes.keys()
        assert all(changes[name].from_version == "none" and changes[name].can_pass for name in (STATIC, DELTA))
    other = replace(_member(before, capabilities=("verify", "align")), sha256="f"*64)
    assert _requirements(before, other).changes == ("package",)
    assert not _requirements(package, before).models


def test_only_the_registry_generator_itself_can_have_a_second_listing(package):
    from app.services.rollout import recommission_gate as gate

    registry = gate.identities(package, "development")
    assert registry[DELTA].kind == "generator" and registry[STATIC].kind == "generator"
    for capabilities in (("verify",), ("generate", "verify")):
        masked = _member(package, "fake-beta-v1", adapter_id=STATIC, capabilities=capabilities,
                         model_id=STATIC, model_version=registry[STATIC].version)
        with pytest.raises(ValueError, match="ambiguous model identity"):
            gate.identities(masked, "development")
        assert gate.identities(masked, "production") == gate.identities(package, "production")


def test_reintroduced_generator_keeps_the_candidate_model_id_for_log_binding(package):
    before = _member(package, remove=True)
    candidate = _member(package, model_id="replacement")
    change, = _requirements(before, candidate).models
    assert (change.adapter_id, change.model_id, change.from_version, change.can_pass) == (
        DELTA, "replacement", "none", True)
    assert not _requirements(package, candidate).models[0].can_pass


@pytest.mark.parametrize("field,alteration", [("to_version", "other-version"), ("adapter_id", "other-adapter")])
def test_each_model_row_binds_the_exact_adapter_and_target(package, field, alteration):
    report, controls = _trial(package, new=_size(_member(package, model_version="next"), 50))
    assert evidence._read(report, **controls).state == "passed"
    report["models"][0][field] = alteration
    assert evidence._read(report, **controls).problem == "refused: recommission: other_candidate: models"


@pytest.mark.parametrize("region", ["production", "development"])
def test_measure_pair_uses_the_registry_of_the_release_environment(package, region):
    from app.services.rollout import admission, decision, results

    data, scope, options = _release(package, "internal", model=False)
    previous = options["package_for_major"](10)
    registries = package.gateway.registries
    member = next(m for m in registries["development"] if m.adapter_id == "fake-beta-v1")

    def in_production(pkg, version):
        gateway = replace(pkg.gateway, registries={**pkg.gateway.registries,
                                                  "production": (replace(member, model_version=version),)})
        return replace(pkg, gateway=gateway)

    old = in_production(previous, "first")
    candidate = in_production(package, "second" if region == "production" else "first")
    if region == "development":
        candidate = _member(candidate, member.adapter_id, model_version="second")
    lookup = {10: old, evidence.MAJOR: candidate}.get
    # Reuse a fully checked history, then vary only the registry selected by the scope.
    tagged = replace(decision.Scope(**scope), stage="shadow")
    ctx = decision.context(data, tagged, package_for_major=lookup, default_package=candidate)
    assert ctx.latest_valid and ctx.package is candidate
    for environment in ("production", "development"):
        observed, _ = admission.measure_pair(
            data, replace(ctx, scope=replace(tagged, environment=environment)), admission.Admission(),
            files=options["files"], package_for_major=lookup, ci=results.Observation("main_ci"))
        assert not observed.binding.missing
        assert [m.adapter_id for m in observed.binding.required.models] == (
            [member.adapter_id] if environment == region else [])


@pytest.mark.parametrize("environment", ["development", "preview", "staging", "production"])
def test_only_development_accepts_refresh_evidence(package, environment):
    report, controls = _trial(package, corpus=True, environment=environment)
    expected = None if environment == "development" else "refused: recommission: no_verdict: steps.corpus_release"
    assert evidence._read(report, **controls).problem == expected


def test_embedding_version_alone_is_a_model_change(package):
    def with_embedding(version):
        vector = replace(package.gateway.embeddings, model_id="fixture-vector", model_version=version)
        return replace(package, gateway=replace(package.gateway, embeddings=vector))

    change, = _requirements(with_embedding("e1"), with_embedding("e2")).models
    assert (change.adapter_id, change.from_version, change.version, change.can_pass) == ("embeddings", "e1", "e2", False)


def test_a_nonfake_verifier_cannot_escape_the_gate(package):
    old = _member(package, "fake-beta-v1", provider="external", model_version="v1")
    changed = _member(old, "fake-beta-v1", model_version="v2")
    change, = _requirements(old, changed).models
    assert (change.adapter_id, change.kind, change.provider, change.can_pass) == (
        "fake-beta-v1", "registry", "external", False)


def test_the_panel_hash_excludes_the_generators_family_before_the_cutoff(package):
    from app.services.rollout import recommission_gate as gate

    updated = _member(package, model_version="next")
    registry = updated.gateway.registries
    delta = next(m for m in registry["development"] if m.adapter_id == DELTA)
    first = (delta, *(m for m in registry["development"] if m.adapter_id != DELTA))
    updated = replace(updated, gateway=replace(updated.gateway, registries={**registry, "development": first}))
    hashes = gate.step_hashes(updated, "development", _requirements(package, updated), evidence.NEW[1], {},
                              ci_passed=False, gateway="off")
    expected = {STATIC: ["fake-delta", "fake-alpha", "fake-beta"], DELTA: ["fake-alpha", "fake-beta", "fake-gamma"]}
    assert delta.family in expected[STATIC] and delta.family not in expected[DELTA]
    assert hashes["panel_without_generator"] == canonical_sha256(expected)


@pytest.mark.parametrize("gateway", [None, "unknown", "on", "off", "shadow"])
def test_pin_requires_an_explicit_safe_gateway(package, gateway):
    report, controls = _trial(package, new=_size(_member(package, model_version="next"), 50), gateway=gateway)
    if gateway in ("off", "shadow"):
        assert evidence._read(report, **controls).state == "passed"
    else:
        assert report["steps"]["pin_behind_flag"] == MISSING
        assert evidence._read(report, **controls).problem == "refused: recommission: no_verdict: steps.pin_behind_flag"


@pytest.mark.parametrize("field,extra", [("citations_resolved", 48), ("generated", 51)])
def test_both_counts_have_an_upper_bound_as_well_as_a_lower_bound(package, field, extra):
    report, controls = _trial(package, new=_size(_member(package, model_version="next"), 50))
    assert evidence._read(report, **controls).state == "passed"
    target, label = ((report["golden_run"], "golden_run") if field == "citations_resolved"
                     else (report["models"][0], "models"))
    target[field] = extra
    assert evidence._read(report, **controls).problem == f"refused: recommission: failed: {label}.{field}"


def test_a_model_change_without_candidate_ranking_has_no_target_waiver(package):
    absent = replace(_member(package, "fake-beta-v1", model_version="next"), ranking=None)
    assert _requirements(package, absent).shortfall
    assert not _requirements(package, replace(package, ranking=None)).shortfall
