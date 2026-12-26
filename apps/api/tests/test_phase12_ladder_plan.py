"""Admission plans are printed only after current evidence and the prospective record agree."""

from copy import deepcopy
from datetime import timedelta
import io
import json
from pathlib import Path
import shlex
import sys

import pytest

import test_phase12_admission as gates
import test_phase12_rollback_decision as d
from test_phase12_rollback_freeze import _pin
from test_phase12_rollback_plan import _pipe, _write_and_replay
from scripts import rollout_plan as cli


STEPS = ("shadow", "internal", "opt-in-cohort", "canary", "production")
ROOT = Path(__file__).resolve().parents[3]


def _args(scope, stage, manifest=None):
    name, commit, digest = scope["candidate"]
    args = ["--admit", stage, "--service", scope["service"], "--environment", scope["environment"],
            "--candidate-commit", commit, "--candidate-digest", digest]
    if stage == "shadow":
        return args
    args += ["--candidate-revision", name, "--records-tree", scope["records_tree"], "--repository", scope["repository"],
             "--utc-day", scope["now"].date().isoformat()]
    if stage == "production":
        args += ["--since", d.utc(scope["since"]), "--until", d.utc(scope["until"])]
    if scope["service"] == d.API:
        for field, value in gates._schema()[1].items():
            option = field if field.endswith("_fingerprint") else field+"_head"
            args += ["--"+option.replace("_", "-"), value]
        args += ["--incumbent-manifest", str(manifest or "public-manifest.json")]
    if stage == "opt-in-cohort":
        args += ["--cohort-setting", scope["cohort_setting"]]
        if scope["cohort_fixture"]:
            args += ["--cohort-fixture", scope["cohort_fixture"]]
    return args


def _command(monkeypatch, capsys, args, data, *, now=d.NOW, synthetic=True, manifest=None, questions=d.QUESTIONS):
    with monkeypatch.context() as m:
        m.setattr(cli, "_now", lambda: now)
        m.setattr(cli, "_index", lambda: d.INDEX)
        m.setattr(cli, "_question_set", lambda: questions)
        if synthetic:
            m.setattr(cli, "ACCEPTED_SCANNERS", gates.SCANNERS, raising=False)
        m.setattr(cli, "read_migrations", lambda directory: gates._schema()[0], raising=False)
        if manifest is None:
            m.setattr(cli, "recommission_files", lambda *args: (gates._files(), {}))
            m.setattr(cli, "_rollback_observation", lambda _: ("corpus-"+"e"*16, False))
        if data is None:
            m.setattr(sys, "stdin", None)  # Shadow may never wait for input.
        else:
            raw = data if isinstance(data, bytes) else json.dumps(data).encode()
            m.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw), encoding="cp1252"))
        code = cli.main(args)
        out, err = capsys.readouterr()
    assert err == "" and out.count("\n") == 1 and "private-marker" not in out
    result = json.loads(out)
    assert set(result) == {"decision", "cause", "causes", "breached", "problems", "record", "plan",
                           "warnings", "promotion_authorized"}
    assert result["promotion_authorized"] is False
    assert result["cause"] == next(iter(result["causes"]), None)
    assert code in {"admitted": (0,), "refused": (1,), None: (2, 5)}[result["decision"]]
    assert (not result["problems"]) == (code == 0)
    if code:
        assert result["plan"] == []
    assert all(word not in out for word in ("--execute", "--to-latest", "gcloud run deploy", "rollback_by_digest.plan"))
    return code, result


def _shadow(service=d.API, environment="development"):
    return dict(service=service, environment=environment, candidate=d.sides(service)[0])


@pytest.mark.parametrize("service", [d.API, d.WEB])
def test_ac_12_1_a_shadow_revision_receives_no_learner_traffic_in_any_plan(monkeypatch, capsys, service):
    import test_deployment_pipeline as deployment

    scope = _shadow(service)
    code, result = _command(monkeypatch, capsys, _args(scope, "shadow"), None)
    assert code == 0 and result["record"] is None
    line, = result["plan"]
    assert line == (f"python scripts/deploy_by_digest.py --service {service} --commit {gates.NEW[1]} "
                    f"--digest {gates.NEW[2]} --no-pin --project naylinnaung --region us-central1")
    parsed = deployment.deploy.build_parser().parse_args(shlex.split(line)[2:])
    assert parsed.no_pin and not parsed.execute and not parsed.allow_unbound_provenance
    assert len(result["warnings"]) == 2 and "100%" in result["warnings"][0]
    assert "settings-only" in result["warnings"][1]
    for step in ("internal", "opt-in-cohort"):
        data, scope = gates._pair(step, service=service)
        code, result = _command(monkeypatch, capsys, _args(scope, step), data)
        assert code == 0 and not result["plan"] and not result["record"], result["problems"]


@pytest.mark.parametrize("environment", ["production", "staging", "preview"])
def test_shadow_needs_the_shipped_exit_even_if_the_operator_sets_the_controller(monkeypatch, capsys, environment):
    monkeypatch.setenv("ROLLOUT_CONTROLLER", "plan")
    code, result = _command(monkeypatch, capsys, _args(_shadow(environment=environment), "shadow"), None)
    assert code == 1 and result["problems"] == ["refused: ROLLOUT_CONTROLLER needs the verified Phase 12 exit (DI-400)"]


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("bounds", [0, 1, 2])
def test_only_production_admission_takes_the_trusted_interval(monkeypatch, capsys, step, bounds):
    data, scope = (None, _shadow()) if step == "shadow" else gates._pair(step)
    args = _args(scope, step)
    for option in ("--since", "--until"):
        if option in args:
            at = args.index(option)
            del args[at:at+2]
    args += ["--since", d.utc(d.START), "--until", d.utc(d.END)][:2*bounds]
    code, result = _command(monkeypatch, capsys, args, data)
    assert code == (0 if bounds == (2 if step == "production" else 0) else 2), result["problems"]


@pytest.mark.parametrize("step", STEPS[1:])
def test_no_step_up_is_admitted_without_the_question_set(monkeypatch, capsys, step):
    data, scope = gates._pair(step)
    monkeypatch.setattr(cli, "SMOKE_SHA256", d.canonical_sha256(d.QUESTIONS))
    assert _command(monkeypatch, capsys, _args(scope, step), data)[0] == 0
    code, result = _command(monkeypatch, capsys, _args(scope, step), data, questions=None)
    assert code == 1 and result["problems"] == ["refused: smoke: missing: question_set"]
    data["smoke"]["out_of_scope"]["cited"] = 1
    code, result = _command(monkeypatch, capsys, _args(scope, step), data, questions=None)
    assert code == 1 and "refused: smoke: failed: out_of_scope" in result["problems"]
    assert result == _command(monkeypatch, capsys, _args(scope, step), data)[1]


@pytest.mark.parametrize("step", ["canary", "production"])
def test_the_ladder_prints_10_90_and_then_100_for_one_service(tmp_path, monkeypatch, capsys, step):
    data, scope = gates._pair(step)
    code, report = _command(monkeypatch, capsys, _args(scope, step), data)
    assert code == 0, report["problems"]
    shares = "qcai-api-00110-abc=10,qcai-api-00109-def=90" if step == "canary" else "qcai-api-00110-abc=100"
    first = (f"gcloud run services update-traffic qcai-api --to-revisions '{shares}' "
             "--project naylinnaung --region us-central1 --quiet  # cloud write, D-05 approval")
    readback = ("gcloud run services describe qcai-api --project naylinnaung --region us-central1 "
                "--format='json(metadata.name,status.traffic)'")
    assert report["plan"] == ([first, readback] if step == "canary" else [first])
    assert any("ASSUMPTION A-21" in text for text in report["warnings"]) is (step == "canary")
    assert report["record"]["name"] == step
    assert report["record"]["share"] == (10 if step == "canary" else 100)
    _write_and_replay(tmp_path, monkeypatch, capsys, data, scope, report)


@pytest.mark.parametrize("bad", ["--operator-rollback", "--exec", "--admit=shadow", "--admit=canary",
                                 "--candidate-commit=private-marker", "--candidate-commit="+gates.NEW[1],
                                 "--cohort-fixture=opted-in", "--scanner=synthetic-test", "--decide=canary"])
def test_incompatible_or_repeated_arguments_return_no_plan(monkeypatch, capsys, bad):
    data, scope = gates._pair()
    code, _ = _command(monkeypatch, capsys, [*_args(scope, "canary"), bad], data)
    assert code == 2


@pytest.mark.parametrize("flag", ["--candidate-revision", "--repository", "--incumbent-manifest", "--records-tree",
                                  "--utc-day", "--incumbent-head", "--candidate-fingerprint", "--cohort-setting"])
def test_shadow_takes_no_observation_options(monkeypatch, capsys, flag):
    code, _ = _command(monkeypatch, capsys, _args(_shadow(), "shadow")+[flag, "private-marker"], None)
    assert code == 2


@pytest.mark.parametrize("name", ["lqs/manifest.jsonl", "evaluation/fixtures/seeded_faults_v1.json",
                                   "lqs/private-marker.json", "evaluation/private-marker.json",
                                   "corpus/private/private-marker.json", r"LQS\private-marker.json",
                                   "evaluation/../private-marker.json"])
def test_plan_h_a_stage_plan_citing_a_non_public_fixture_is_refused(monkeypatch, capsys, name):
    data, scope = gates._pair()
    monkeypatch.setattr(cli, "_capture_manifest", lambda *a, **kw: pytest.fail("private path reached the reader"))
    code, result = _command(monkeypatch, capsys, _args(scope, "canary", name), data, manifest=name)
    assert code == 2 and result["problems"] == ["refused: arguments: public manifest required"]
    assert not result["plan"]
    code, result = _command(monkeypatch, capsys, _args(scope, "canary"), data | {"fixture": name})
    assert code == 1 and result["problems"] == ["refused: packet: unexpected field"]


def test_a_forged_scanner_cannot_turn_a_report_into_authority(monkeypatch, capsys):
    data, scope = gates._pair()
    code, result = _command(monkeypatch, capsys, _args(scope, "canary"), data, synthetic=False)
    assert code == 1 and "refused: OD-3" in result["problems"] and not result["record"]


def test_plan_j_canary_soak_promotes_only_after_the_window_and_the_minimum_sample(monkeypatch, capsys):
    data, scope = gates._pair("production")
    args = _args(scope, "production")
    assert _command(monkeypatch, capsys, args, data)[0] == 0
    missing = deepcopy(data)
    missing["export"]["lines"].remove(next(x for x in missing["export"]["lines"] if x["event"] == "http.request"))
    early = deepcopy(data)
    early["traffic_intervals"][0]["since"] = early["supplied_slis"]["since"] = d.utc(d.START+timedelta(seconds=1))
    for packet, start in ((missing, d.START), (early, d.START+timedelta(seconds=1))):
        options = _args(scope | {"since": start}, "production")
        code, denied = _command(monkeypatch, capsys, options, packet)
        problem = "refused: canary window: minimum candidate requests not reached" if packet is missing else "refused: canary window: minimum time not reached"
        assert code == 1 and problem in denied["problems"]


def test_real_cli_imports_in_isolation_and_outputs_a_single_shadow_plan(tmp_path):
    result = _pipe(tmp_path, "rollout_plan.py", _args(_shadow(), "shadow"), b"")
    assert result.returncode == 0 and not result.stderr
    assert json.loads(result.stdout)["decision"] == "admitted"
    assert "--no-pin" in json.loads(result.stdout)["plan"][0]


@pytest.mark.parametrize("bad", [b"[]", b'{"copy":1,"copy":2}', b'{"bad":NaN}', b"\xff"])
def test_bad_admission_packets_are_refused_as_one_json_error(monkeypatch, capsys, bad):
    _, scope = gates._pair()
    code, _ = _command(monkeypatch, capsys, _args(scope, "canary"), bad)
    assert code == 5


def test_a_closed_output_never_reports_admission(monkeypatch):
    class Closed:
        def write(self, value):
            raise BrokenPipeError

    with monkeypatch.context() as local:
        for stream in (Closed(), None):
            local.setattr(sys, "stdout", stream)
            assert cli.main(_args(_shadow(), "shadow")) == 5


@pytest.mark.parametrize("option,value", [
    ("--candidate-head", "wrong"), ("--incumbent-head", "wrong"),
    ("--candidate-fingerprint", "a"*64), ("--incumbent-fingerprint", "a"*64),
    ("--utc-day", "2027-01-12"), ("--records-tree", "a"*40), ("--repository", "https://github.com/wrong/qcai-studio"),
    ("--candidate-commit", "9"*40), ("--candidate-digest", "sha256:"+"9"*64),
    ("--candidate-revision", "qcai-api-00011-bbb"), ("--environment", "production"),
])
def test_operator_arguments_are_independent_of_the_packet(monkeypatch, capsys, option, value):
    data, scope = gates._pair()
    args = _args(scope, "canary")
    args[args.index(option)+1] = value
    code, report = _command(monkeypatch, capsys, args, data)
    assert code == 1 and not report["record"]


@pytest.mark.parametrize("field", ["main_ci", "health", "ready", "live", "record_files", "provenance",
                                    "record_kind", "image_scan", "recommission", "supplied_slis", "smoke",
                                    "incumbent_ready", "operator_statement", "export", "mixed_ledger"])
def test_missing_evidence_cannot_print_even_a_partial_command(monkeypatch, capsys, field):
    data, scope = gates._pair()
    data[field] = d.MISSING
    code, result = _command(monkeypatch, capsys, _args(scope, "canary"), data)
    assert code == 1 and not result["record"] and result["problems"]


def test_verified_capture_of_an_incumbent_manifest_is_required_for_the_split(tmp_path, monkeypatch, capsys):
    from test_rollback_by_digest import MANIFESTS

    data, scope = gates._pair()
    path = tmp_path/"public.json"
    args = _args(scope, "canary", path)
    assert _command(monkeypatch, capsys, args, data, manifest=path)[0] == 1
    monkeypatch.setattr(cli, "CANDIDATE_MANIFEST", path)
    path.write_text(json.dumps(MANIFESTS[1]), encoding="utf-8")
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    version = MANIFESTS[1]["corpus_version"]
    for field in ("ready", "incumbent_ready"):
        data[field]["body"]["corpus_version"] = version
    for side in ("candidate", "incumbent"):
        data["recommission"][side]["corpus_version"] = version
    data["record_files"] = {k: v.replace("corpus-" + "e"*16, version) for k, v in data["record_files"].items()}
    scope["records_tree"] = _pin(data["record_files"])
    code, result = _command(monkeypatch, capsys, _args(scope, "canary", path), data, manifest=path)
    assert code == 0, result["problems"]


def _add_pause(data, scope, reason):
    from test_phase12_stage_records import _build, _observation, _packet

    history = data["record_files"]
    pause = json.loads(history[max(history)])["services"][0]["stage"]
    pause.update(name="production", outcome="held", reason=reason)
    if reason != "operator_decision":
        pause["window"] = {"since": d.utc(d.END), "until": d.utc(d.END+timedelta(minutes=5))}
        if reason == "shared_ot_miss":
            pause["slis"]["api-availability"] = dict.fromkeys(("candidate", "incumbent"), "0/1")
        else:
            pause["slis"]["escalation-share"]["candidate"] = "11/100"
    observed = _observation(pause, d.END+timedelta(minutes=6))
    history.update(_packet([_build(gates._package(), pause, observed)]))
    scope["records_tree"] = _pin(history)


def _later(data, scope, *, fresh):
    delta = timedelta(days=8)
    scope["now"] += delta
    for half in ("vulnerabilities", "licensed_text"):
        data["image_scan"][half]["scanned_utc"] = d.utc(scope["now"])
    data["image_scan"]["vulnerabilities"]["database_utc"] = d.utc(scope["now"])
    data["live"]["observed_utc"] = data["main_ci"]["observed_utc"] = d.utc(scope["now"])
    data["recommission"]["checked_utc"] = data["operator_statement"]["stated_utc"] = d.utc(scope["now"])
    data["export"]["until"] = data["operator_statement"]["covers"]["until"] = d.utc(scope["now"])
    if fresh:
        # Keep the first soak and add a second, disjoint one. Every append has a new sequence.
        for line in list(data["export"]["lines"])[1:]:
            added = deepcopy(line)
            added["time"] = d.utc(d.datetime.fromisoformat(line["time"]) + delta)
            if "seq" in added:
                added["seq"] += 100
                added["record_hash"] = f"{added['seq']:064x}"
            data["export"]["lines"].append(added)
        for field in ("since", "until"):
            scope[field] += delta
            data["supplied_slis"][field] = data["traffic_intervals"][0][field] = d.utc(scope[field])
        data["smoke"].update(started_utc=d.utc(d.START+delta-timedelta(minutes=5)),
                             finished_utc=d.utc(d.START+delta-timedelta(minutes=1)))


@pytest.mark.parametrize("reason", ["operator_decision", "shared_ot_miss", "hold_sli_miss"])
@pytest.mark.parametrize("fresh", [False, True])
def test_admission_on_day_nine_reuses_only_a_discretionary_pause(tmp_path, monkeypatch, capsys, reason, fresh):
    data, scope = gates._pair("production")
    _add_pause(data, scope, reason)
    _later(data, scope, fresh=fresh)
    result, report = _command(monkeypatch, capsys, _args(scope, "production"), data, now=scope["now"])
    if fresh == (reason != "operator_decision"):
        assert result == 0, report["problems"]
        assert report["record"]["window"]["since"] == d.utc(scope["since"])
        _write_and_replay(tmp_path, monkeypatch, capsys, data, scope, report)
    else:
        assert result == 1 and not report["record"]


@pytest.mark.parametrize("service", [d.API, d.WEB])
def test_utc_day_is_a_date_of_the_current_run_even_for_a_website(monkeypatch, capsys, service):
    data, scope = gates._pair("internal", service=service)
    args = _args(scope, "internal")
    for day, expected in (("2027-02-31", 2), ("2027-01-12", 1), ("2027-01-14", 1)):
        args[args.index("--utc-day")+1] = day
        assert _command(monkeypatch, capsys, args, data)[0] == expected


def _early(stage, when, same):
    """A live observation just after the preceding zero-share record, before any canary traffic."""
    data, scope = gates._pair(stage, same=same)
    scope["now"] = when
    now = d.utc(when)
    data["live"]["observed_utc"] = data["main_ci"]["observed_utc"] = now
    for name in ("candidate_run", "latest_run"):
        data["main_ci"][name]["created_at"] = d.utc(when-timedelta(minutes=10))
    data["operator_statement"]["stated_utc"] = now
    data["export"]["until"] = data["operator_statement"]["covers"]["until"] = now
    data["export"]["lines"] = data["export"]["lines"][:1]
    data["recommission"]["checked_utc"] = now
    data["supplied_slis"].update(since=d.utc(when-timedelta(days=7)), until=now)
    data["smoke"].update(started_utc=d.utc(when-timedelta(minutes=4)), finished_utc=d.utc(when))
    return data, scope


def _capture(files, report, when):
    """An independent record of the operator's observed post-step shares."""
    import test_phase12_stage_records as t
    from test_phase12_stage_rules import accept

    latest = json.loads(files[max(files)])["services"][0]["stage"]
    fields = report["record"]
    stage = {key: latest[key] for key in ("candidate", "incumbent", "service", "environment")}
    stage.update({k: v for k, v in fields.items() if k not in ("incumbent", "share")})
    stage["candidate"]["percent"] = fields["share"]
    stage["incumbent"]["percent"] = 100 - fields["share"]
    seen = t._observation(stage, when)
    if stage["candidate"]["commit"] == stage["incumbent"]["commit"]:
        seen["traffic"][1]["tag"] += "-pa"
    files.update(t._packet([accept(gates._package(), stage, seen)]))


def _production_pair(same):
    data, scope = gates._pair("production")
    if same:
        pair, _ = gates._pair("canary", same=True)
        for name in ("incumbent_ready", "recommission", "mixed_ledger", "live"):
            data[name] = pair[name]
        data["live"]["observed_utc"] = d.utc(d.NOW)
        rows = data["live"]["service_export"]["status"]["traffic"]
        rows[0]["percent"], rows[1]["percent"] = 10, 90
        interval = data["traffic_intervals"][0]
        interval["traffic"][1]["image_digest"] = interval["traffic"][0]["image_digest"]
        interval["incumbent"].update(commit=gates.NEW[1], digest=gates.NEW[2])
        data["supplied_slis"]["incumbent"]["commit"] = gates.NEW[1]
        for line in data["export"]["lines"]:
            if line["versions"]["cloud_run_revision"] == gates.OLD[0]:
                line["versions"]["commit"] = gates.NEW[1]
    return data, scope


@pytest.mark.parametrize("same", [False, True])
def test_one_complete_synthetic_path_reaches_production(monkeypatch, capsys, same):
    import test_phase12_stage_records as t
    from app.services.rollout import decision, records, stage_order
    from test_phase12_rollback_plan import _call_plan

    pkg = gates._package()
    code, result = _command(monkeypatch, capsys, _args(_shadow(), "shadow"), None)
    assert code == 0 and "--no-pin" in result["plan"][0]
    files = t._packet(d.release_rows(pkg, settings_only=same, split=False)[:1])
    for step, minutes in (("internal", 2), ("opt-in-cohort", 1), ("canary", 0)):
        when = d.OPENED - timedelta(minutes=minutes)
        data, scope = _early(step, when, same)
        data["record_files"], scope["records_tree"] = files, _pin(files)
        rc, admission = _command(monkeypatch, capsys, _args(scope, step), data, now=when)
        assert rc == 0, admission["problems"]
        if step == "canary":
            assert admission["record"]["outcome"] == "held"
            _capture(files, admission, when)
        else:
            assert admission["plan"] == [] and admission["record"] is None
            data["smoke"]["stage"] = step
            extra = ("--cohort-setting", "on", "--cohort-fixture", "opted-in") if step == "opt-in-cohort" else ()
            rc, passed = _call_plan(monkeypatch, capsys, {k: data[k] for k in decision.PACKET_KEYS},
                                    scope, None, extra=extra)
            assert rc == 0, passed["problems"]
            _capture(files, passed, when)
    data, scope = _production_pair(same)
    data["record_files"], scope["records_tree"] = files, _pin(files)
    data["live"]["observed_utc"] = data["operator_statement"]["stated_utc"] = d.utc(d.END)
    rc, passed = _call_plan(monkeypatch, capsys, {k: data[k] for k in decision.PACKET_KEYS},
                            scope | {"stage": "canary", "now": d.END+timedelta(seconds=1)}, None)
    assert rc == 0, passed["problems"]
    _capture(files, passed, d.END+timedelta(seconds=1))
    data["live"]["observed_utc"] = data["operator_statement"]["stated_utc"] = d.utc(d.NOW)
    scope["records_tree"] = _pin(files)
    rc, final = _command(monkeypatch, capsys, _args(scope, "production"), data)
    assert rc == 0, final["problems"]
    assert final["record"]["share"] == 100 and final["record"]["incumbent"] == gates.OLD[0]
    _capture(files, final, scope["now"])
    history = [(name, json.loads(text)) for name, text in sorted(files.items())]
    assert records.check_history(history, package_for_major=lambda _: pkg.raw, repository=d.REPO) == 6
    order = stage_order.assess_stage_order([row for _, row in history], service=d.API, environment="development",
                                           **d.identity(gates.NEW))
    assert not order["problems"] and order["recorded_passes"] == list(STEPS)
    assert order["next_stage"] is None


def test_admission_documentation_matches_the_conditions_and_operator_limits():
    from app.services.rollout import admission

    spec = (ROOT / "docs/architecture/phase12-implementation-spec.md").read_text(encoding="utf-8")
    book = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    for text in (spec, book):
        section = text.split("Admission to the next stage (W12-05)", 1)[1].split("\n### ", 1)[0]
        for number, field in enumerate(admission.CONDITIONS, 1):
            assert f"| {number} | `{field}` |" in section
        for name in (*admission.REPORTS, "incumbent_ready", "retrieval_gate", "threshold_version",
                     "observation", "mixed_ledger", "P2-12-D-59", "ASSUMPTION A-21", "DI-400", "DI-426",
                     "seven days", "48 hours", "92 days", "10%", "24 hours", "unreadable",
                     "--admit shadow", "--admit production", "--utc-day", "--since", "--until",
                     "outside", "next report", "promotion_authorized", "cohort_held", "W12-10"):
            assert name in section, name
        assert "Exit 0 for admitted, 1 for refused." in section
    for refusal in (admission.NO_SHARE, admission.HIGH_SHARE, admission.EXIT_REQUIRED,
                    admission.NO_TAG, "refused: OD-3 / unbound provenance",
                    "refused: restore-drill record missing (DI-154)", "refused: SLO catalogue missing"):
        assert refusal in book
    for flag in ("--incumbent-manifest", "--candidate-head", "--incumbent-head", "--candidate-fingerprint",
                 "--incumbent-fingerprint", "--cohort-setting", "--cohort-fixture", "--records-tree"):
        assert flag in book.split("Admission to the next stage (W12-05)", 1)[1], flag
    assert "Admission and the ladder remain pending" not in spec
    assert "Only `rollout_plan.py --decide` can print" not in spec


@pytest.mark.parametrize("stage", ["internal", "canary", "production"])
@pytest.mark.parametrize("damage", ["missing", "list", "null"])
def test_damaged_incumbent_keeps_the_confirmed_stop_in_the_cli(stage, damage, monkeypatch, capsys):
    data, scope = gates._pair(stage)
    data["operator_statement"]["triggers"] = [
        {"trigger": "privacy_incident", "attribution": "candidate", "incident": "INC-2027-01-12"}]

    def break_side(row):
        if damage == "missing":
            del row["incumbent"]
        else:
            row["incumbent"] = [] if damage == "list" else None

    gates._repin(data, scope, break_side)
    data["image_scan"] = gates.MISSING
    code, result = _command(monkeypatch, capsys, _args(scope, stage), data)
    assert code == 1 and result["cause"] == "stop_the_line"
    assert "refused: deployment history inconsistent" in result["problems"]
    assert "refused: stop: privacy_incident" in result["problems"]
    assert "refused: OD-3" in result["problems"]


def test_shipped_scanner_set_is_empty():
    assert cli.ACCEPTED_SCANNERS == frozenset()


@pytest.mark.parametrize("service", [d.API, d.WEB])
@pytest.mark.parametrize("option,bad", [
    ("--candidate-commit", "a"*39), ("--candidate-commit", "HEAD --execute"),
    ("--candidate-commit", "a"*40+"\n"), ("--candidate-digest", "a"*64),
    ("--candidate-digest", "sha256:"+"a"*64+"\n"),
])
def test_shadow_rejects_invalid_arguments_before_building_a_command(service, option, bad, monkeypatch, capsys):
    args = _args(_shadow(service), "shadow")
    args[args.index(option)+1] = bad
    code, result = _command(monkeypatch, capsys, args, None)
    assert code == 2 and result["plan"] == []


def test_admission_refuses_a_secret_like_name_before_reading_any_manifest(tmp_path, monkeypatch, capsys):
    data, scope = gates._pair()
    path = tmp_path / ".env.synthetic.json"  # A name only. No file is created.
    regular, read_bytes = cli._regular, Path.read_bytes

    def no_read(candidate):
        if candidate == path:
            pytest.fail("path read before approval")
        return read_bytes(candidate)

    monkeypatch.setattr(cli, "_regular", lambda candidate: candidate == path or regular(candidate))
    monkeypatch.setattr(Path, "read_bytes", no_read)
    monkeypatch.setattr(cli.rollback_by_digest, "read_target_manifest", lambda _: pytest.fail("unexpected manifest read"))
    code, result = _command(monkeypatch, capsys, _args(scope, "canary", path), data, manifest=path)
    assert code == 2 and result["problems"] == ["refused: arguments: public manifest required"]


@pytest.mark.parametrize("option,value", [
    ("--candidate-fingerprint", "a"*63), ("--incumbent-fingerprint", "g"*64),
    ("--until", d.utc(d.NOW+timedelta(seconds=1))), ("--cohort-setting", "off"),
    ("--candidate-head", "one"), ("--incumbent-manifest", "public.json"),
])
def test_admission_rejects_misplaced_or_malformed_options(option, value, monkeypatch, capsys):
    service = d.WEB if option in ("--candidate-head", "--incumbent-manifest") else d.API
    stage = "production" if option == "--until" else "internal"
    data, scope = gates._pair(stage, service=service)
    args = _args(scope, stage)
    if option in args:
        args[args.index(option)+1] = value
    else:
        args.extend([option, value])
    code, result = _command(monkeypatch, capsys, args, data)
    assert code == 2 and result["plan"] == []


def test_production_command_discloses_the_outside_reporting_gap(monkeypatch, capsys):
    data, scope = gates._tail_case()
    code, result = _command(monkeypatch, capsys, _args(scope, "production"), data)
    assert code == 0 and result["causes"] == ["checks_passed"]
    assert "warning: outside service levels after --until await the next report" in result["warnings"]


def test_shadow_process_with_no_stdout_at_start_cannot_succeed(tmp_path):
    import os
    import subprocess
    from scripts.phase12_harness_db import in_memory_child_environment

    # Start the interpreter with fd 1 closed on POSIX. Windows cannot exec with an
    # absent standard handle, so reproduce CPython's missing stream before run_path.
    child = (
        "import os, runpy, sys\n"
        "os.close(1)\n"
        "if os.name == 'nt':\n"
        "    sys.stdout = sys.__stdout__ = None\n"
        "    sys.argv = sys.argv[1:]\n"
        "    runpy.run_path(sys.argv[0], run_name='__main__')\n"
        "else:\n"
        "    os.execv(sys.executable, [sys.executable, '-I', '-B', *sys.argv[1:]])\n"
    )
    args = [sys.executable, "-I", "-B", "-c", child, str(ROOT / "scripts" / "rollout_plan.py"),
            *_args(_shadow(), "shadow")]
    proc = subprocess.run(args, cwd=tmp_path, env=in_memory_child_environment(os.environ),
                          capture_output=True, input=b"", timeout=60)
    assert proc.returncode == 5 and proc.stdout == proc.stderr == b""


def test_admission_guide_binds_the_two_revisions_and_the_drill():
    spec = (ROOT / "docs/architecture/phase12-implementation-spec.md").read_text(encoding="utf-8")
    book = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    for text in (spec, book):
        section = text.split("Admission to the next stage (W12-05)", 1)[1].split("\n### ", 1)[0]
        for clause in ("every committed attempt", "refused: last production record not established",
                       "refused: incumbent /ready service checks failed", "source_assets_approved",
                       "ranking_off", "capped_models", "unknown"):
            assert clause in section, clause
    step = book.split("3. **Bind the API pair.**", 1)[1].split("4. **Prepare the evidence.**", 1)[0]
    for clause in ("absolute path", "`..`", "`lqs`", "`evaluation`", "`private`", "`c-`", "first 12",
                   "`-pa`", "`-t`", "one to six", "`-r`", "six lowercase hexadecimal", "refused: incumbent has no tag"):
        assert clause in step, clause


def test_decide_cannot_report_a_successful_promotion_without_stdout(monkeypatch):
    from test_phase12_rollback_plan import _plan_args

    packet, scope = d.passed_case(gates._package())
    args = _plan_args(scope, "public-manifest.json")
    with monkeypatch.context() as local:
        local.setattr(cli, "_now", lambda: scope["now"])
        local.setattr(cli, "_index", lambda: d.INDEX)
        local.setattr(cli, "_question_set", lambda: d.QUESTIONS)
        local.setattr(cli, "_manifest", lambda path: ("corpus-"+"e"*16, False))
        output = io.StringIO()
        local.setattr(sys, "stdin", io.StringIO(json.dumps(packet)))
        local.setattr(sys, "stdout", output)
        assert cli.main(args) == 0
        assert json.loads(output.getvalue())["decision"] == "promote"
        local.setattr(sys, "stdin", io.StringIO(json.dumps(packet)))
        local.setattr(sys, "stdout", None)
        assert cli.main(args) == 5
