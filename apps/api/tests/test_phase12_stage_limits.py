"""Phase 12 stage records: values a side may leave out, limits of one second, publication details and the package file of --check (D-44)."""

from copy import deepcopy
from datetime import timedelta
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from test_phase12_stage_records import (EARLY, NOW, REPO, SBOM, SERVICE, SIDES, START, WEB, _after, _cli_check, _example, _ladder,
                                        _observation, _packet, _recheck, _run_writer, _stamp, _two_packages, package)  # noqa: F401
from test_phase12_stage_rules import GAP, accept, refuse
from app.services.rollout import records
from scripts import deployment_record as writer

NO_ANSWER = GAP["unreachable"]
NOT_REPORTED = GAP["not_reported_by_service"]
SECOND, DAY = timedelta(seconds=1), timedelta(days=1)


def held(package, service=SERVICE, **change):
    return _example(package, service=service, outcome="held", reason="operator_decision", **change)


def at(hours):
    return START + timedelta(hours=hours)


def window(since, until):
    return lambda stage: stage.update(window={"since": _stamp(since), "until": _stamp(until)})


def no_window(stage):
    for key in ("window", "answer_requests", "timely_answer_requests"):
        stage[key] = dict(GAP["not_established"])


def early(stage):
    for key in ("window", "answer_requests", "timely_answer_requests", "slis"):
        stage[key] = dict(GAP["no_split"])


def pause(package, hour, reason="hold_sli_miss", **k):
    return _after(package, "production", hour, outcome="held", reason=reason, share=10, **k)


def refuse_history(package, rows):
    with pytest.raises(records.StageRefused):
        _recheck(package, rows)


# What one side may leave out, and what it may never say
@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_only_a_held_candidate_may_leave_a_reported_field_out(package, service):
    measured = _example(package, service=service)["candidate"]
    fields = [(end, name) for end in ("health", "ready") for name, value in measured[end].items() if name != "status" and value != NOT_REPORTED]
    assert len(fields) == (11 if service == SERVICE else 4)
    for end, name in fields:
        stage = held(package, service)
        stage["candidate"][end][name] = dict(NOT_REPORTED)
        accept(package, stage)
        for make, side in ((_example, "candidate"), (_example, "incumbent"), (held, "incumbent")):
            stage = make(package, service=service)
            stage[side][end][name] = dict(NOT_REPORTED)
            refuse(package, stage, _observation(make(package, service=service)))


@pytest.mark.parametrize("service", [SERVICE, WEB])
def test_no_field_of_a_side_takes_free_text(package, service):
    for make, side in ((held, "candidate"), (_example, "incumbent")):
        good = make(package, service=service)
        for end in ("health", "ready"):
            for name in good[side][end]:
                stage = deepcopy(good)
                stage[side][end][name] = "private-marker"
                refuse(package, stage, _observation(good))


def test_the_candidate_names_the_version_and_the_hash_of_one_package(package):
    for make in (_example, held):
        for name, other in (("config_package_sha256", "f" * 64), ("config_package_version", "10.0.0")):
            stage = make(package)
            stage["candidate"]["ready"][name] = other
            refuse(package, stage)


def test_statuses_of_the_website(package):
    stage = held(package, WEB)
    stage["candidate"]["ready"]["status"] = "building"  # a status of the API only
    refuse(package, stage)
    for value in ("degraded", "building", "unavailable"):
        stage = held(package, WEB)
        stage["candidate"]["ready"]["api_status"] = value
        accept(package, stage)
        for side in SIDES:
            stage = _example(package, service=WEB)
            stage[side]["ready"]["api_status"] = value
            refuse(package, stage)


def test_a_known_window_is_not_empty_and_has_ended(package):
    for since, until, good in ((START, START, False), (NOW - DAY, NOW + SECOND, False), (NOW - DAY, NOW, True)):
        stage = _example(package, outcome="held", reason="evidence_missing", percent=10)
        no_window(stage)
        window(since, until)(stage)
        (accept if good else refuse)(package, stage)


def test_no_window_begins_before_the_candidate_exists_at_zero_percent(package):
    stage = held(package, percent=0)
    seen = _observation(stage)
    seen["traffic"][0]["created_utc"] = _stamp(START + SECOND)
    refuse(package, stage, seen)


def test_the_public_host_may_answer_for_an_unreachable_candidate(package):
    stage = held(package, percent=10)
    seen = _observation(stage)
    seen["health"], seen["ready"] = (deepcopy(stage["candidate"][end]) for end in ("health", "ready"))
    stage["candidate"].update(health=dict(NO_ANSWER), ready=dict(NO_ANSWER))
    for status in ("ready", "degraded", "building"):
        seen["ready"]["status"] = status
        accept(package, stage, seen)
    seen["ready"]["status"] = "private-marker"
    refuse(package, stage, seen)
    seen["ready"]["status"], seen["health"]["environment"] = "ready", ""
    refuse(package, stage, seen)


# The rules over the whole history, at their limits
@pytest.mark.parametrize("name", ["commit", "digest"])
def test_a_revision_keeps_its_commit_and_its_digest(package, name):
    rows = _ladder(package)
    stage = _example(package, "shadow")
    old, new = stage["incumbent"], stage["candidate"]
    new["revision"] = new["ready"]["revision"] = f"{SERVICE}-00003-abc"
    good = _after(package, "shadow", 40, change=lambda s: (s.clear(), s.update(deepcopy(stage)), early(s)))
    assert _recheck(package, [*rows, good]) == 6
    other = "7" * 40 if name == "commit" else "sha256:" + "7" * 64
    old[name] = old["provenance"][name] = other
    if name == "commit":
        old["provenance"]["source"]["commit"] = old["health"]["commit"] = old["ready"]["commit"] = other
    refuse_history(package, [*rows, accept(package, stage, _observation(stage, at(40)))])


def test_an_unknown_value_never_contradicts_a_measured_one(package):
    first = _ladder(package)[:3]
    for change in (lambda s: s["candidate"]["ready"].update(corpus_version=dict(NOT_REPORTED)),
                   lambda s: s["candidate"].update(health=dict(NO_ANSWER), ready=dict(NO_ANSWER))):
        back = _after(package, "canary", 26, outcome="rolled_back", reason="operator_decision", share=0, change=change)
        assert _recheck(package, [*first, back]) == 4


def test_the_newest_window_is_the_one_that_counts(package):
    missing = dict(outcome="held", reason="evidence_missing", share=10)
    rows = [*_ladder(package)[:3], _after(package, "canary", 13, until=13, **missing), _after(package, "canary", 21, since=13, until=20, **missing)]
    assert _recheck(package, rows) == 5
    refuse_history(package, [*rows, _after(package, "canary", 45, since=19, until=44)])


def test_a_rollback_ends_the_need_for_a_new_production_soak(package):
    miss = lambda s: s["slis"]["escalation-share"].update(candidate="11/100")  # noqa: E731
    rows = [*_ladder(package)[:4], pause(package, 50, since=1, until=49),
            _after(package, "production", 51, since=1, until=49, outcome="rolled_back", reason="operator_decision", share=0, change=miss),
            *(_after(package, name, 60, second=n, change=early) for n, name in enumerate(EARLY)), _after(package, "canary", 90, since=61, until=85)]
    assert _recheck(package, [*rows, _after(package, "production", 91, since=61, until=85)]) == 11
    refuse_history(package, [*rows, _after(package, "production", 120, since=85, until=119)])


def test_a_canary_hold_for_a_miss_may_grow_into_a_pass(package):
    rows = [*_ladder(package)[:3], _after(package, "canary", 26, outcome="held", reason="hold_sli_miss", share=10), _after(package, "canary", 50, until=49)]
    assert _recheck(package, [*rows, _after(package, "production", 51, until=49)]) == 6


def test_missing_evidence_at_production_keeps_the_canary_soak(package):
    rows = [*_ladder(package)[:4], pause(package, 50, "evidence_missing", change=no_window)]
    assert _recheck(package, [*rows, _after(package, "production", 51)]) == 6


def test_the_new_soak_counts_from_the_end_of_the_held_window_not_from_the_record(package):
    rows = [*_ladder(package)[:4], pause(package, 60, since=25, until=52)]
    assert _recheck(package, [*rows, _after(package, "production", 80, since=53, until=79)]) == 6


@pytest.mark.parametrize("reason", ["shared_ot_miss", "hold_sli_miss"])
def test_a_production_miss_without_a_window_counts_from_its_record(package, reason):
    rows = [*_ladder(package)[:4], pause(package, 60, reason, change=no_window)]
    for start, good in ((at(60), True), (at(60) - SECOND, False)):
        last = _after(package, "production", 90, change=window(start, start + DAY))
        assert _recheck(package, [*rows, last]) == 6 if good else refuse_history(package, [*rows, last]) is None


def test_a_second_production_miss_counts_too(package):
    rows = [*_ladder(package)[:4], pause(package, 40, since=25, until=39), pause(package, 60, change=no_window)]
    assert _recheck(package, [*rows, _after(package, "production", 90, since=60, until=89)]) == 7
    refuse_history(package, [*rows, _after(package, "production", 90, since=45, until=89)])


def test_a_new_production_soak_keeps_the_comparison_package(package, tmp_path, monkeypatch):
    # The website reports no package, so only the comparison package can show the change.
    before, later = _two_packages(tmp_path, monkeypatch, add_sli=False)

    def production(which, hour, since, until, **k):
        stage = _example(which, "production", service=WEB, **k)
        window(at(since), at(until))(stage)
        if stage["reason"] == "shared_ot_miss":
            stage["slis"]["website-request-success"] = dict.fromkeys(SIDES, "198/200")
        return accept(which, stage, _observation(stage, at(hour)))

    rows = [*_ladder(before, WEB)[:4], production(before, 60, 25, 52, outcome="held", reason="shared_ot_miss", percent=10)]

    def check(last):
        packages = {11: before.raw, 12: later.raw}
        return records.check_history(list(enumerate([*rows, last])), package_for_major=packages.get, repository=REPO)

    assert check(production(before, 80, 53, 79)) == 6
    with pytest.raises(records.StageRefused):
        check(production(later, 80, 53, 79))


def test_each_limit_of_a_soak_is_exact_to_the_second(package):
    first = _ladder(package)[:3]
    dark = START + 2 * SECOND  # the time of the last record with 0%
    short = _after(package, "canary", 13, until=13, outcome="held", reason="evidence_missing", share=10)
    miss = pause(package, 60, since=25, until=52)
    for limit, before, name, hour in ((dark, first, "canary", 26), (at(13), [*first, short], "canary", 90), (at(52), [*_ladder(package)[:4], miss], "production", 90)):
        for start, good in ((limit, True), (limit - SECOND, False)):
            rows = [*before, _after(package, name, hour, change=window(start, start + DAY))]
            assert _recheck(package, rows) == len(rows) if good else refuse_history(package, rows) is None


def test_a_promotion_may_cite_a_soak_from_the_second_of_the_last_zero(package):
    dark = START + 2 * SECOND
    rows = [*_ladder(package)[:3], *(_after(package, name, hour, change=window(dark, dark + DAY)) for name, hour in (("canary", 26), ("production", 27)))]
    assert _recheck(package, rows) == 5


def test_the_window_of_a_hold_begins_after_shadow_and_holds_no_zero(package):
    dark = START + 2 * SECOND  # shadow is the record at START, and the candidate is one hour older here
    for since, until, good in ((dark + SECOND, at(12), True), (dark, at(12), False), (START - SECOND, START, False)):
        stage = _example(package, outcome="held", reason="evidence_missing", percent=10)
        window(since, until)(stage)
        seen = _observation(stage, at(13))
        seen["traffic"][0]["created_utc"] = _stamp(at(-1))
        rows = [*_ladder(package)[:3], accept(package, stage, seen)]
        assert _recheck(package, rows) == 4 if good else refuse_history(package, rows) is None


def test_a_canary_miss_with_a_window_counts_from_the_window_and_not_from_the_record(package):
    rows = [*_ladder(package)[:3], _after(package, "canary", 40, until=25, outcome="held", reason="hold_sli_miss", share=10)]
    assert _recheck(package, [*rows, _after(package, "canary", 41, until=30)]) == 5


# The publication
def publish(package, tmp_path, monkeypatch, capsys):
    stage = _example(package, "shadow")
    return _run_writer(tmp_path, monkeypatch, capsys, stage, _observation(stage))


def test_other_files_of_the_record_folder_are_no_records(package, tmp_path, monkeypatch, capsys):
    folder = tmp_path / "records"
    folder.mkdir()
    (folder / f"{_stamp(NOW).replace(':', '')}.freeze-clearance").write_text("{}\n", encoding="utf-8")
    (folder / ".gitkeep").write_text("", encoding="utf-8")
    assert publish(package, tmp_path, monkeypatch, capsys)[0] == 0


def test_a_stage_record_of_the_same_second_under_the_long_name_is_a_collision(package, tmp_path, monkeypatch, capsys):
    folder = tmp_path / "records"
    folder.mkdir()
    (folder / f"{_stamp(NOW).replace(':', '')}_000100_0000.json").write_text(json.dumps(accept(package, _example(package, "shadow"))), encoding="utf-8")
    code, out, error, _ = publish(package, tmp_path, monkeypatch, capsys)
    assert (code, out) == (1, "") and "second" in error and len(list(folder.iterdir())) == 1


def test_a_temporary_file_that_cannot_be_made_has_its_own_text(package, tmp_path, monkeypatch, capsys):
    real, tried = writer.os.open, []

    def denied(path, *args, **kwargs):
        if ".stage-" in str(path):
            tried.append(path)
            raise PermissionError("private-marker")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(writer.os, "open", denied)
    code, out, error, _ = publish(package, tmp_path, monkeypatch, capsys)
    assert (code, out) == (1, "") and "cannot create a temporary stage file" in error and "private-marker" not in error
    assert len(tried) == 1 and not list((tmp_path / "records").glob("*"))


def test_a_stage_record_has_unix_line_ends_on_every_system(package, tmp_path, monkeypatch, capsys):
    real, modes = writer.os.fdopen, []

    def seen(*args, **kwargs):
        modes.append(kwargs.get("newline"))
        return real(*args, **kwargs)

    monkeypatch.setattr(writer.os, "fdopen", seen)
    assert publish(package, tmp_path, monkeypatch, capsys)[0] == 0
    path, = (tmp_path / "records").iterdir()
    assert modes == ["\n"] and b"\r" not in path.read_bytes() and path.read_bytes().endswith(b"\n")


def prepared(package):
    stage = _example(package, "shadow")
    seen = _observation(stage)
    service = {key: seen[key] for key in ("run_url", "traffic", "ready", "health", "public_url")}
    return stage, {**{key: seen[key] for key in ("commit", "project", "region", "backup_id", "recorded_utc")}, "services": [service]}


class Closed(StringIO):
    def __init__(self, error):
        super().__init__()
        self.error = error

    def write(self, text):
        raise self.error

    def flush(self):
        raise self.error


@pytest.mark.parametrize("error", [BrokenPipeError(), ValueError("I/O operation on closed file")])
@pytest.mark.parametrize("write", [True, False])
def test_lost_output_is_a_failure_only_when_nothing_was_published(package, tmp_path, monkeypatch, error, write):
    stage, snapshot = prepared(package)
    args = SimpleNamespace(sbom_digest=[(SERVICE, SBOM)], sbom_ci_run="123", repository=REPO, write=tmp_path / "records" if write else None)
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", Closed(error))
        code = writer._finish_stage(args, (stage, package.raw), snapshot)
    assert code == (0 if write else 1)
    assert len(list((tmp_path / "records").glob("*"))) == (1 if write else 0)


def test_a_real_process_ends_quietly_when_its_reader_is_gone(package, tmp_path):
    (tmp_path / "input.json").write_text(json.dumps(prepared(package)), encoding="utf-8")
    program = f"""
import json, os, runpy, sys
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
from pathlib import Path
from types import SimpleNamespace
space = runpy.run_path({str(writer.__file__)!r}, run_name="stage_writer")["main"].__globals__
space["__name__"] = "__main__"
stage, snapshot = json.loads(Path({str(tmp_path / "input.json")!r}).read_text(encoding="utf-8"))
args = SimpleNamespace(sbom_digest=[({SERVICE!r}, {SBOM!r})], sbom_ci_run="123", repository={REPO!r}, write=Path({str(tmp_path / "records")!r}))
sys.exit(space["_finish_stage"](args, (stage, space["_stage_package"]()), snapshot))
"""
    with subprocess.Popen([sys.executable, "-I", "-B", "-S", "-c", program], cwd=tmp_path,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        process.stdout.close()
        try:
            assert (process.wait(timeout=60), process.stderr.read()) == (0, b"")
        finally:
            if process.poll() is None:
                process.kill()
    assert len(list((tmp_path / "records").iterdir())) == 1


@pytest.mark.parametrize("option", ["--stage-input", "--commit", "--repository", "--project", "--region", "--sbom-ci-run", "--backup-id", "--write"])
def test_each_option_of_a_stage_is_given_once(package, tmp_path, monkeypatch, capsys, option):
    real = writer.main
    defaults = {"--project": writer.DEFAULT_PROJECT, "--region": writer.DEFAULT_REGION}

    def twice(arguments):
        arguments = [*arguments, *([] if option in arguments else [option, defaults[option]])]
        return real([*arguments, option, arguments[arguments.index(option) + 1]])

    monkeypatch.setattr(writer, "main", twice)
    code, out, _, calls = publish(package, tmp_path, monkeypatch, capsys)
    assert (code, out, calls) == (2, "", []) and not (tmp_path / "records").exists()


# The offline check
@pytest.mark.parametrize("suffix", [".json", ".json.sha256"])
def test_check_follows_no_link_in_place_of_the_named_package(package, tmp_path, monkeypatch, capsys, suffix):
    before, _ = _two_packages(tmp_path, monkeypatch, add_sli=False)
    files = _packet(_ladder(before))
    assert _cli_check(monkeypatch, capsys, files)["checked_stages"] == 5
    linked, real = before.path.with_suffix(suffix), Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == linked or real(self))
    result = _cli_check(monkeypatch, capsys, files)
    assert result["problems"] and result["checked_stages"] == 0
