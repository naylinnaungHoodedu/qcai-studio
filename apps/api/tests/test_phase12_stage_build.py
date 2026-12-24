"""Exercise three PD-252 conditions from exported evidence, with no GitHub or cloud reads."""

from pathlib import Path
import sys
import json

import pytest

import test_deployment_pipeline as phase11
import test_synthetic_probe as probes
from test_cloud_write_gate import imported_process_uses


def _packet(service):
    frontend = service == "qcai-frontend"
    revision = service + "-00001-new"
    commit = phase11.COMMIT
    tag = phase11.deploy.revision_tag(commit)
    origin = f"https://{tag}---{service}-example-uc.a.run.app"
    image = phase11.IMAGE.removesuffix("qcai-api") + service
    return {
        "run": {"path": ".github/workflows/ci.yml", "head_branch": "main", "head_sha": commit,
                "event": "push", "status": "completed", "conclusion": "success",
                "repository": {"html_url": phase11.REPOSITORY}},
        "service_export": {"metadata": {"name": service}, "status": {"traffic": [
            {"revisionName": revision, "tag": tag, "url": origin, "percent": 0}]}},
        "revision_export": {"metadata": {"name": revision}, "status": {"imageDigest": image + "@" + phase11.DIGEST}},
        "health": {"url": origin + "/health", "http_status": 200,
                   "body": dict(probes.FRONTEND_HEALTH if frontend else probes.API_HEALTH)},
        "ready": {"url": origin + "/ready", "http_status": 200,
                  "body": dict(probes.FRONTEND_READY if frontend else probes.API_READY, commit=commit)},
        "record_kind": "deployment",
        "provenance": phase11.deploy.provenance_result(
            phase11.DIGEST, commit, phase11._provenance_trigger(image=image), None, repository=phase11.REPOSITORY, image=image,
        ),
    }


def _check(packet, service="qcai-api"):
    from app.services.rollout.stages import candidate_build_problems

    return candidate_build_problems(packet, service=service, revision=service + "-00001-new",
                                    commit=phase11.COMMIT, digest=phase11.DIGEST, repository=phase11.REPOSITORY)


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
def test_phase12_complete_tagged_build_evidence_satisfies_the_three_conditions(service):
    assert _check(_packet(service), service) == []


@pytest.mark.parametrize("field,other", [
    ("path", ".github/workflows/another.yml"), ("head_branch", "feature/preview"), ("head_sha", phase11.OTHER_COMMIT),
    ("event", "pull_request"), ("status", "in_progress"), ("conclusion", "skipped"),
    ("repository", {"html_url": "https://example.invalid/other/repo"}),
])
def test_phase12_requires_completed_main_ci_on_the_exact_commit(field, other):
    evidence = _packet("qcai-api")
    evidence["run"][field] = other
    assert _check(evidence) == ["refused: green main CI not established for the candidate"]


@pytest.mark.parametrize("change", ["other-service", "other-tag", "other-revision", "ambiguous-tag", "untagged-url",
                                    "invalid-url", "deferred-revision"])
def test_phase12_requires_an_unambiguous_exported_tag_for_the_named_revision(change):
    evidence = _packet("qcai-api")
    service = evidence["service_export"]
    traffic = service["status"]["traffic"]
    row = traffic[0]
    if change == "other-service":
        service["metadata"]["name"] = "qcai-frontend"
    elif change == "other-tag":
        row["tag"] = "old"
    elif change == "other-revision":
        row["revisionName"] = "qcai-api-00002-old"
    elif change == "ambiguous-tag":
        traffic.append(dict(row))
    elif change == "deferred-revision":
        row["latestRevision"] = True
    else:
        row["url"] = "https://untagged.run.app" if change == "untagged-url" else "foo"
        for path in ("health", "ready"):
            evidence[path]["url"] = row["url"] + "/" + path
    assert _check(evidence) == ["refused: candidate tag or revision unconfirmed"]


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
@pytest.mark.parametrize("endpoint", ["health", "ready"])
@pytest.mark.parametrize("problem", ["public-host", "different-path", "http-failure", "wrong-commit", "bad-status"])
def test_phase12_endpoint_proofs_are_independent_and_bound_to_the_tag(service, endpoint, problem):
    evidence = _packet(service)
    row = evidence[endpoint]
    if problem == "public-host":
        row["url"] = "https://public.example.test/" + endpoint
    elif problem == "different-path":
        row["url"] += "?previous=true"
    elif problem == "http-failure":
        row["http_status"] = 503
    elif problem == "wrong-commit":
        row["body"]["commit"] = phase11.OTHER_COMMIT
    else:
        row["body"]["status"] = "degraded"
    problems = _check(evidence, service)
    assert len(problems) == 1 and "/" + endpoint in problems[0]


def test_phase12_pre_di421_frontend_without_ready_commit_holds_the_candidate():
    evidence = _packet("qcai-frontend")
    evidence["ready"]["body"] = dict(probes.FRONTEND_READY)
    assert _check(evidence, "qcai-frontend") == ["refused: /ready candidate commit not established"]


@pytest.mark.parametrize("service,changes", [
    ("qcai-api", {"source_assets_approved": True}), ("qcai-api", {"source_assets_approved": 0}),
    ("qcai-api", {"governance_enforced": 1}), ("qcai-frontend", {"api_status": "degraded"}),
])
def test_phase12_preserves_service_specific_readiness_evidence(service, changes):
    evidence = _packet(service)
    evidence["ready"]["body"].update(changes)
    assert _check(evidence, service) == ["refused: /ready service checks failed"]


@pytest.mark.parametrize("change", ["digest", "image", "registry", "revision", "reported-revision"])
def test_phase12_ties_the_provenance_digest_to_the_revision_serving_the_tag(change):
    packet = _packet("qcai-api")
    export = packet["revision_export"]
    if change == "revision":
        export["metadata"]["name"] = "qcai-api-00002-old"
    elif change == "reported-revision":
        packet["ready"]["body"]["revision"] = "qcai-api-00002-old"
    else:
        value = {"digest": phase11.IMAGE + "@sha256:" + "9" * 64,
                 "image": phase11.IMAGE.replace("qcai-api", "qcai-frontend") + "@" + phase11.DIGEST,
                 "registry": "example.invalid/project/qcai-api@" + phase11.DIGEST}[change]
        export["status"]["imageDigest"] = value
    assert _check(packet)


@pytest.mark.parametrize("field", ["run", "service_export", "revision_export", "health", "ready", "provenance", "record_kind"])
def test_phase12_missing_evidence_never_passes(field):
    evidence = _packet("qcai-api")
    del evidence[field]
    assert _check(evidence)


def test_phase12_offline_build_check_cli_reports_its_scope_and_fails_on_a_bad_digest(monkeypatch, capsys):
    from io import StringIO
    from scripts import rollout_stage

    args = ["--check-build", "--service", "qcai-api", "--revision", "qcai-api-00001-new",
            "--commit", phase11.COMMIT, "--digest", phase11.DIGEST, "--repository", phase11.REPOSITORY]
    for digest, status in ((phase11.DIGEST, 0), ("sha256:" + "9" * 64, 1)):
        evidence = _packet("qcai-api")
        evidence["provenance"]["digest"] = digest
        monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(evidence)))
        assert rollout_stage.main(args) == status
        out = json.loads(capsys.readouterr().out)
        assert out["conditions"] == ["main_ci", "tagged_health_ready", "build_provenance"]
        assert bool(out["problems"]) == bool(status)
        assert out["promotion_authorized"] is False
    source = Path(rollout_stage.__file__)
    assert imported_process_uses(source.name, source.read_text(encoding="utf-8"), path=source) == []


@pytest.mark.parametrize("text", ['{"x": 1, "x": 2}', '{', 'null'])
def test_phase12_cli_refuses_unreadable_or_ambiguous_evidence_without_echoing_it(text, monkeypatch, capsys):
    from io import StringIO
    from scripts import rollout_stage

    monkeypatch.setattr(sys, "stdin", StringIO(text))
    args = ["--check-build", "--service", "qcai-api", "--revision", "qcai-api-00001-new",
            "--commit", phase11.COMMIT, "--digest", phase11.DIGEST, "--repository", phase11.REPOSITORY]
    assert rollout_stage.main(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["problems"] in (["refused: malformed candidate evidence"], ["refused: missing candidate evidence"])
    assert result["promotion_authorized"] is False


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
@pytest.mark.parametrize("suffix", ["", "-pa", "-t0", "-t123456", "-r10abcf"])
def test_build_uses_the_endpoint_origin_among_same_commit_revisions_and_tags(service, suffix):
    from app.services.rollout.stages import tagged_ready_body

    packet = _packet(service)
    identity = (service + "-00001-new", phase11.COMMIT, phase11.DIGEST)
    rows = packet["service_export"]["status"]["traffic"]
    original = rows[0]

    def tagged_traffic(ending, **fields):
        tag = original["tag"] + ending
        url = original["url"].replace(original["tag"], tag)
        return dict(original, tag=tag, url=url, **fields)

    selected = tagged_traffic(suffix, percent=7)
    extra = tagged_traffic("-t8", percent=3)
    previous = tagged_traffic("-t9" if not suffix else "", revisionName=service + "-00002-old", percent=90)
    rows[:] = [previous, extra, selected]
    for path in ("health", "ready"):
        packet[path]["url"] = selected["url"] + "/" + path
    assert _check(packet, service) == []
    assert tagged_ready_body(packet, service, identity) == packet["ready"]["body"]
    rows.reverse()
    assert _check(packet, service) == []
    for other in (previous, extra):
        packet["health"]["url"] = other["url"] + "/health"
        assert _check(packet, service)
        assert tagged_ready_body(packet, service, identity) is None
    packet["health"]["url"] = selected["url"] + "/health"
    rows.append(dict(selected, revisionName=previous["revisionName"], percent=0))
    assert _check(packet, service) and tagged_ready_body(packet, service, identity) is None


@pytest.mark.parametrize("suffix", ["-pa-x", "-rABCDEF", "-r12345", "-r1234567", "-t", "-t1234567", "-t\u0663"])
def test_invalid_build_tag_never_passes_even_with_two_matching_urls(suffix):
    packet = _packet("qcai-api")
    row = packet["service_export"]["status"]["traffic"][0]
    row["url"] = row["url"].replace(row["tag"], row["tag"] + suffix)
    row["tag"] += suffix
    for endpoint in ("health", "ready"):
        packet[endpoint]["url"] = row["url"] + "/" + endpoint
    assert _check(packet) == ["refused: candidate tag or revision unconfirmed"]
