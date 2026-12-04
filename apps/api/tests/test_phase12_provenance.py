"""The plan-only stage gate consumes the same result the deployment recorder accepts."""

from pathlib import Path

import pytest

from test_cloud_write_gate import imported_process_uses
import test_deployment_pipeline as phase11


def _result(**changes):
    result = phase11.deploy.provenance_result(
        phase11.DIGEST, phase11.COMMIT, phase11._provenance_trigger(), None,
        repository=phase11.REPOSITORY, image=phase11.IMAGE,
    )
    return {**result, **changes}


def _stage(result, **changes):
    from app.services.rollout.provenance import stage_provenance_problems

    context = {"record_kind": "deployment", "commit": phase11.COMMIT, "digest": phase11.DIGEST, "repository": phase11.REPOSITORY}
    return stage_provenance_problems(result, **{**context, **changes})


def test_phase12_provenance_constants_and_patterns_match_the_record_writer():
    from app.services.rollout import provenance

    for name in ("PROVENANCE_RESULT_KEYS", "VERIFICATIONS", "BINDINGS", "REFUSAL_REASONS", "SIGNATURE_NOT_VERIFIED",
                 "BINDING_UNVERIFIED_NOTE", "RECORD_KINDS", "COMMIT_PATTERN", "RESULT_DIGEST_PATTERN", "OWNER_EXCEPTION_PATTERN"):
        assert getattr(provenance, name) == getattr(phase11.record, name), name
    assert provenance.BUILDERS == (phase11.deploy.CLOUD_BUILD_BUILDER_ID, phase11.deploy.CLOUD_BUILD_BUILDER_ID_V1)
    assert provenance.SOURCE_BRANCH == phase11.deploy.SOURCE_BRANCH
    module = Path(provenance.__file__)
    assert imported_process_uses(module.name, module.read_text(encoding="utf-8"), path=module) == []


@pytest.mark.parametrize("changes", [
    {}, {"unrecognised": True}, {"commit": True, "digest": "wrong", "signature": "verified"},
    {"verification": "refused", "binding": None, "refusal_reason": "wrong_commit"},
    {"verification": "refused", "binding": "bound", "owner_exception": "R-1", "refusal_reason": []},
    {"verification": "fields_verified", "refusal_reason": "archive_source", "owner_exception": "R-1"},
    {"binding": "unbound_owner_exception", "owner_exception": "R-1"},
    {"binding": "unbound_owner_exception", "owner_exception": "contains spaces"},
    {"binding": False, "builder": [], "source": "wrong"}, {"verification": {}, "source": False},
])
def test_phase12_provenance_result_problems_equal_the_record_writer_including_order(changes):
    from app.services.rollout.provenance import provenance_result_problems

    result = _result(**changes)
    assert provenance_result_problems(result) == phase11.record.provenance_result_problems(result)


@pytest.mark.parametrize("result", [None, True, [], {}, {"commit": "only-one-field"}])
def test_phase12_missing_or_malformed_provenance_is_never_admitted(result):
    from app.services.rollout.provenance import provenance_result_problems

    assert provenance_result_problems(result) == phase11.record.provenance_result_problems(result)
    assert _stage(result)


@pytest.mark.parametrize("document", [phase11._provenance, phase11._provenance_v1, phase11._provenance_trigger])
def test_phase12_accepts_bound_provenance_from_each_supported_synthetic_build(document):
    result = phase11.deploy.provenance_result(
        phase11.DIGEST, phase11.COMMIT, document(), None, repository=phase11.REPOSITORY, image=phase11.IMAGE,
    )
    assert result["signature"] == "not_verified_od3"
    assert not _stage(result)


@pytest.mark.parametrize("changes,context", [
    ({}, {"record_kind": "refused_attempt"}), ({}, {"record_kind": None}),
    ({"binding": "unbound_owner_exception", "owner_exception": "D-32"}, {}),
    ({"verification": "refused", "binding": None, "refusal_reason": "wrong_commit"}, {}),
    ({}, {"commit": "b" * 40}), ({}, {"digest": "sha256:" + "a" * 64}),
    ({"signature": "verified"}, {}), ({"source": None}, {}), ({"builder": None}, {}),
    ({"builder": "unrecognised"}, {}), ({}, {"repository": "https://example.invalid/another/repository"}),
])
def test_phase12_stage_requires_deployment_with_exact_candidate_and_bound_result(changes, context):
    assert _stage(_result(**changes), **context)


@pytest.mark.parametrize("changes", [
    {"kind": "archive"}, {"commit": "b" * 40}, {"branch": "other"},
    {"uri": None}, {"uri": "git+https://example.invalid/another/repository"},
])
def test_phase12_stage_refuses_a_bound_label_contradicted_by_its_source(changes):
    result = _result()
    result["source"].update(changes)
    assert _stage(result)
