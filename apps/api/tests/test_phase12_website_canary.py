"""A website canary is judged from the platform's request log (DI-426, PD-268). All evidence here is synthetic."""

from copy import deepcopy
from datetime import timedelta
import io
import json
import random

import pytest

import test_phase12_rollback_decision as d
import test_phase12_stage_records as t
from app.core.config_package import canonical_sha256
from app.services.rollout import decision, records, results
from scripts import export_request_counts as exporter

package = d.package
WEB = d.WEB
NEW, OLD = d.sides(WEB)
ROW = "website-request-success"
GAP = {"not_measured": "not_established"}
NOT_APPLICABLE = {"not_measured": "not_applicable"}
WEEK = timedelta(days=7)
LOG = "projects/example/logs/run.googleapis.com%2Frequests"
SAMPLE = "refused: canary window: minimum candidate requests not reached"
SHORT = "refused: canary window: minimum time not reached"
INTERVAL = "refused: canary window: traffic_intervals leave a gap or do not match --since and --until"
SPLIT = "refused: canary window: traffic_intervals do not show 10/90 on both releases"


def entry(when, revision=NEW[0], status=200, number=[0]):
    number[0] += 1
    return {"logName": LOG, "insertId": f"id{number[0]}", "timestamp": when.isoformat().replace("+00:00", "Z"),
            "resource": {"labels": {"service_name": WEB, "revision_name": revision}}, "httpRequest": {"status": status}}


def traffic(new=200, old=1800, *, bad=0, old_bad=0, start=d.OPENED, end=d.END, extra=()):
    """Requests spread over the whole read, so that the log is never silent for long."""
    lines = []
    for revision, total, failed in ((NEW[0], new, bad), (OLD[0], old, old_bad)):
        step = (end - d.START - timedelta(minutes=2)) / max(total, 1)
        lines += [entry(d.START + timedelta(minutes=1) + step*i, revision, 503 if i < failed else 200) for i in range(total)]
    return lines + [entry(start, OLD[0], 404)] + list(extra)


def counted(lines, *, split=d.OPENED, since=d.START, until=d.END, read_until=None):
    return exporter.build_report(lines, candidate=NEW[0], incumbent=OLD[0], split=split, since=since, until=until,
                                 read_until=read_until or until)


def web_case(package, lines=None, *, until=d.END, read_until=None):
    from test_phase12_rollback_freeze import _pin

    end = read_until or until
    now = end + timedelta(minutes=30)
    packet, _ = d.full_case(package)
    base, scope = d.case(package, WEB)
    packet.update(base)
    packet["record_files"]["2027-01-01T000000Z_000001_0000.json"] = json.dumps({
        "recorded_utc": "2027-01-01T00:00:00Z", "record_version": 3, "kind": "deployment",
        "services": [{"service": d.API, "traffic": [{"percent": 100, "revision": d.sides()[1][0]}],
                      "health": {"commit": "7"*40}}]})
    scope.update(records_tree=_pin(packet["record_files"]), until=until, now=now)
    packet["smoke"] = d.smoke(WEB)
    packet["operator_statement"].update(service=WEB, candidate=d.identity(NEW), stated_utc=d.utc(now))
    packet["operator_statement"]["covers"]["until"] = d.utc(end)
    packet["main_ci"]["observed_utc"] = packet["live"]["observed_utc"] = d.utc(end)
    ready = {side: {"value": "288/288", "observations": 288} for side in ("candidate", "incumbent")}
    packet["supplied_slis"].update(until=d.utc(until), candidate={"revision": NEW[0], "commit": NEW[1]},
                                   incumbent={"revision": OLD[0], "commit": OLD[1]})
    packet["supplied_slis"]["rows"] = {
        name: ready if name == "frontend-ready-availability" else dict.fromkeys(ready, d.MISSING)
        for name in results.SUPPLIED_SLIS}
    packet["traffic_intervals"] = [{
        "service": WEB, "since": d.utc(d.START), "until": d.utc(until), "candidate": d.identity(NEW),
        "incumbent": d.identity(OLD), "traffic": [
            {"revision": who[0], "image_digest": f"{d.REGISTRY}/{WEB}@{who[2]}", "latest_revision": False, "percent": share}
            for who, share in ((NEW, 10), (OLD, 90))]}]
    packet["export"].update(until=d.utc(end), lines=[])
    packet["request_counts"] = counted(traffic(end=until) if lines is None else lines, until=until, read_until=end)
    return packet, scope


def judge(package, lines=None, change=None, **case):
    packet, scope = web_case(package, lines, **case)
    if change:
        change(packet, scope)
    return d.assess(packet, scope, package)


def read(data, **changes):
    arguments = dict(now=d.NOW, candidate=NEW, incumbent=OLD, since=d.START, until=d.END, split=d.OPENED, export_end=d.END)
    return results.read_request_counts(data, **(arguments | changes))


# The exporter

def test_the_exporter_counts_each_class_once_and_only_its_own_part():
    lines = [entry(d.START + timedelta(minutes=i), status=code) for i, code in enumerate(
        [200]*189 + [301]*10 + [404]*633 + [502, 101])]
    lines.append(entry(d.START + timedelta(minutes=1), OLD[0], 200))
    window = counted(lines)["parts"]["window"]
    assert window["candidate"] == {"lines": 834, "1xx": 1, "2xx": 189, "3xx": 10, "4xx": 633, "5xx": 1, "unreadable": 0,
                                   "first": d.utc(d.START), "last": d.utc(d.START + timedelta(minutes=833))}
    assert decision.website_share(window, "candidate") == (199, 200)
    assert window["incumbent"]["lines"] == 1 and window["other_revisions"] == window["unattributed"] == 0


def test_the_borders_include_the_start_and_exclude_the_end():
    until, end = d.START + timedelta(days=8), d.START + timedelta(days=8, hours=1)
    second = timedelta(seconds=1)
    lines = [entry(when) for when in (d.OPENED, d.START - second, d.START, d.START + WEEK - second, d.START + WEEK,
                                      d.OPENED + WEEK - second, d.OPENED + WEEK, until - second, until, end - second)]
    parts = counted(lines, until=until, read_until=end)["parts"]
    assert {name: part["candidate"]["lines"] for name, part in parts.items()} == {
        "split": 4, "window": 6, "window_timely": 4, "after": 2}
    assert parts["split"]["until"] == d.utc(d.OPENED + WEEK) and parts["window_timely"]["until"] == d.utc(d.START + WEEK)
    empty = counted(lines[:1], until=until)["parts"]["after"]
    assert empty["candidate"]["lines"] == 0 == empty["longest_silence_s"] and empty["candidate"]["first"] is None


def test_the_longest_silence_includes_both_ends():
    lines = [entry(d.START + timedelta(hours=5)), entry(d.START + timedelta(hours=9), OLD[0], 404)]
    assert counted(lines)["parts"]["window"]["longest_silence_s"] == 15*3600
    assert counted(lines[1:])["parts"]["split"]["longest_silence_s"] == 15*3600
    assert counted([])["parts"]["window"]["longest_silence_s"] == 24*3600


@pytest.mark.parametrize("status", [True, "200", 0, 99, 600, 200.0, None, "absent"])
def test_an_odd_or_missing_status_is_counted_as_unreadable(status):
    line = entry(d.START)
    line["httpRequest"] = {} if status == "absent" else {"status": status}
    for request in (line["httpRequest"], None) if status is None else (line["httpRequest"],):
        line["httpRequest"] = request
        side = counted([line])["parts"]["window"]["candidate"]
        assert side["unreadable"] == side["lines"] == 1


@pytest.mark.parametrize("revision", [None, "", "absent"])
def test_a_line_without_a_revision_is_unattributed(revision):
    line = entry(d.START, revision)
    if revision == "absent":
        del line["resource"]["labels"]["revision_name"]
    window = counted([line, entry(d.START, "qcai-frontend-00001-xyz")])["parts"]["window"]
    assert window["unattributed"] == 1 == window["other_revisions"] and window["candidate"]["lines"] == 0


def _run(monkeypatch, capsys, data, *arguments):
    base = {"--candidate-revision": NEW[0], "--incumbent-revision": OLD[0], "--split-since": "2026-12-01T09:20:00Z",
            "--since": "2026-12-01T10:00:00Z", "--until": "2026-12-02T10:00:00Z", "--read-until": "2026-12-02T10:10:00Z"}
    base.update(zip(arguments[::2], arguments[1::2], strict=True))
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))
    try:
        code = exporter.main([part for pair in base.items() for part in pair])
    except SystemExit as stop:
        code = stop.code
    return code, capsys.readouterr()


def _early(**changes):
    line = entry(d.START)
    line["timestamp"] = "2026-12-01T10:00:00.123456789Z"
    return line | changes


@pytest.mark.parametrize("field", ["requestUrl", "remoteIp", "userAgent", "referer", "latency"])
def test_an_address_agent_or_path_is_refused_and_never_repeated(monkeypatch, capsys, field):
    for line in (_early(httpRequest={"status": 200, field: "private-marker"}), _early(**{field: "private-marker"})):
        code, seen = _run(monkeypatch, capsys, json.dumps([line]).encode())
        assert code == 1 and seen.out == "" and seen.err == "refused: unexpected_field\n"


@pytest.mark.parametrize("change,code", [
    ({"logName": "projects/example/logs/stdout"}, "other_log"), ({"logName": None}, "other_log"),
    ({"resource": {"labels": {"service_name": "qcai-api"}}}, "other_service"), ({"resource": None}, "other_service"),
    ({"timestamp": "2026-12-01"}, "line_without_time"), ({"insertId": ""}, "line_without_time"),
    ({"timestamp": "2026-12-01T09:19:59Z"}, "line_outside_the_read"),
    ({"timestamp": "2026-12-02T10:10:00Z"}, "line_outside_the_read"),
    ({"resource": {"labels": {"service_name": WEB, "revision_name": ["private-marker"]}}}, "unexpected_field"),
])
def test_each_refusal_prints_only_its_code(monkeypatch, capsys, change, code):
    status, seen = _run(monkeypatch, capsys, json.dumps([_early(), _early(insertId="other", **change)
                                                         if "insertId" not in change else _early(**change)]).encode())
    assert status == 1 and seen.out == "" and seen.err == f"refused: {code}\n"


def test_an_identical_copy_counts_once_and_a_different_copy_refuses(monkeypatch, capsys):
    line = _early(insertId="same")
    code, seen = _run(monkeypatch, capsys, json.dumps([line, deepcopy(line)]).encode())
    assert code == 0 and json.loads(seen.out)["parts"]["window"]["candidate"]["lines"] == 1
    for copy in (line | {"httpRequest": {"status": 500}}, line | {"logName": LOG, "resource": {"labels": {"service_name": WEB, "revision_name": OLD[0]}}}):
        code, seen = _run(monkeypatch, capsys, json.dumps([line, copy]).encode())
        assert (code, seen.out, seen.err) == (1, "", "refused: conflicting_copies\n")


def test_one_delivery_name_at_two_times_is_two_requests():
    first, second = entry(d.START), entry(d.START + timedelta(minutes=1))
    second["insertId"] = first["insertId"]
    assert counted([first, second])["parts"]["window"]["candidate"]["lines"] == 2
    # One nanosecond is enough. Two spellings of one time are one delivery, and their contents differ.
    second["timestamp"] = first["timestamp"].replace("Z", ".000000001Z")
    assert counted([first, second])["parts"]["window"]["candidate"]["lines"] == 2
    for time in (".5Z", ".500000000Z"):
        first["timestamp"], second["timestamp"] = second["timestamp"], d.utc(d.START).replace("Z", time)
    with pytest.raises(exporter.Refused, match="conflicting_copies"):
        counted([first, second])


@pytest.mark.parametrize("extra,silence", [("Z", 3*3600), (".000000001Z", 3*3600 + 1), (".9Z", 3*3600 + 1)])
def test_the_silence_is_rounded_up(extra, silence):
    until = d.START + timedelta(hours=4)
    lines = [entry(d.START), entry(d.START + timedelta(hours=3))]
    lines[1]["timestamp"] = lines[1]["timestamp"].replace("Z", extra)
    assert counted(lines, until=until)["parts"]["window"]["longest_silence_s"] == silence


def test_closed_input_and_output_end_with_the_documented_code(monkeypatch, capsys):
    code, seen = _run(monkeypatch, capsys, b"[]")
    assert code == 0 and seen.out

    class Full(io.StringIO):
        def write(self, _text):
            raise OSError

    for closed in (None, Full()):
        with monkeypatch.context() as change:
            change.setattr("sys.stdout", closed)
            assert _run(change, capsys, b"[]")[0] == 5
    with monkeypatch.context() as change:
        change.setattr(exporter, "_arguments", lambda _argv: {})
        change.setattr("sys.stdin", None)
        assert exporter.main([]) == 5
    seen = capsys.readouterr()
    assert not seen.out and "refused: input unreadable or too large" in seen.err


@pytest.mark.parametrize("again", [("--until", "2026-12-02T09:00:00Z"), ("--until=2026-12-02T09:00:00Z",)])
def test_each_argument_may_be_given_only_once(monkeypatch, capsys, again):
    names = {"--candidate-revision": NEW[0], "--incumbent-revision": OLD[0], "--split-since": "2026-12-01T09:20:00Z",
             "--since": "2026-12-01T10:00:00Z", "--until": "2026-12-02T10:00:00Z", "--read-until": "2026-12-02T10:10:00Z"}
    monkeypatch.setattr("sys.stdin", io.StringIO("[]"))
    with pytest.raises(SystemExit) as stop:
        exporter.main([part for pair in names.items() for part in pair] + list(again))
    code, seen = stop.value.code, capsys.readouterr()
    assert code == 2 and not seen.out and "refused: invalid arguments" in seen.err


@pytest.mark.parametrize("data", [b"", b"[", b'[{"logName": 1', b"\xff", b"[NaN]", b'[{"a":1,"a":2}]'])
def test_a_cut_or_unreadable_read_gives_no_report(monkeypatch, capsys, data):
    code, seen = _run(monkeypatch, capsys, data)
    assert code == 5 and seen.out == "" and "Traceback" not in seen.err


def test_the_read_may_be_larger_than_a_packet_but_has_a_limit(monkeypatch, capsys):
    text = json.dumps([_early()]).encode()
    monkeypatch.setattr(results, "PACKET_LIMIT", 10)
    assert _run(monkeypatch, capsys, text)[0] == 0
    assert results.REQUEST_READ_LIMIT == 256*1024*1024
    monkeypatch.setattr(exporter, "REQUEST_READ_LIMIT", len(text))
    assert _run(monkeypatch, capsys, text)[0] == 0
    assert _run(monkeypatch, capsys, text + b" ")[0] == 5


@pytest.mark.parametrize("arguments", [
    ("--candidate-revision", OLD[0]), ("--candidate-revision", "qcai-api-00110-abc"), ("--since", "2026-12-01T09:19:59Z"),
    ("--since", "2026-12-02T10:00:00Z"), ("--until", "2026-12-02T10:10:01Z"), ("--since", "2026-12-01T10:00:00.5Z"),
    ("--read-until", "2999-01-01T00:00:00Z"), ("--until", "private-marker"), ("--private-marker", "1"),
])
def test_wrong_arguments_are_refused_without_repeating_them(monkeypatch, capsys, arguments):
    code, seen = _run(monkeypatch, capsys, b"[]", *arguments)
    assert code == 2 and seen.out == "" and "private-marker" not in seen.err


# The reader

def test_the_reader_accepts_the_exporters_report_in_any_window():
    assert read(counted(traffic())).state == "passed"
    rng = random.Random(426)
    for _ in range(300):
        until = d.START + timedelta(hours=rng.randint(1, 240))
        end = until + timedelta(minutes=rng.choice((0, 10, 300, 20000)))
        lines = [entry(d.OPENED + (end-d.OPENED)*rng.random(), rng.choice((NEW[0], OLD[0], None, "qcai-frontend-00001-x")),
                       rng.choice((200, 302, 404, 500, None))) for _ in range(rng.randint(0, 60))]
        got = read(counted(lines, until=until, read_until=end), until=until, export_end=end, now=end)
        assert got.state in ("passed", "failed", "no_verdict"), got.problem


def _set(path, value):
    def change(data):
        *parents, last = path.split(".")
        for name in parents:
            data = data[name]
        data[last] = value
    return change


@pytest.mark.parametrize("change", [
    _set("extra", 1), _set("format_version", True), _set("service", "qcai-other"), _set("candidate", "private marker"),
    _set("parts.window.candidate.lines", 201), _set("parts.window.candidate.2xx", True), _set("parts.window.extra", 1),
    _set("parts.window.candidate.first", None), _set("parts.window.candidate.last", d.utc(d.END)),
    _set("parts.window.candidate.first", d.utc(d.OPENED)), _set("parts.window.other_revisions", -1),
    _set("parts.window.longest_silence_s", 86401), _set("parts.after.longest_silence_s", 1),
    _set("parts.split.until", d.utc(d.START)), _set("parts.window_timely.unattributed", 1),
    _set("parts.window_timely.candidate.2xx", 199), _set("parts.after.unattributed", 1), _set("read.until", d.utc(d.START)),
    _set("read.until", "2027-01-13T11:00:01Z"), _set("parts.window.since", d.utc(d.END)),
])
def test_an_inconsistent_report_is_malformed_and_measures_nothing(change):
    data = counted(traffic())
    change(data)
    got = read(data)
    assert got.state == "malformed" and not got.values and "private" not in got.problem


def _everywhere(field, value, *, names=results.REQUEST_PARTS[:3]):
    """One fault in every part that shares the lines, so that only the rule about a single part can see it."""
    def change(data):
        for name in names:
            _set(f"parts.{name}.{field}", value)(data)
    return change


@pytest.mark.parametrize("change,field", [
    (_everywhere("candidate.lines", 201), "split.candidate"),
    (_everywhere("candidate.lines", 199), "split.candidate"),
    (_everywhere("candidate.first", d.utc(d.OPENED - timedelta(seconds=1))), "split.candidate"),
    (_everywhere("candidate.last", d.utc(d.START)), "split.candidate"),
    (_everywhere("candidate.first", None), "split.candidate"),
    (_everywhere("longest_silence_s", 88801), "split"),
    (_set("parts.after.candidate.first", d.utc(d.END)), "after.candidate"),
    (_set("parts.after.other_revisions", 1), "after"),
    (_set("parts.window_timely.longest_silence_s", 7), "window_timely"),
    (_everywhere("candidate.first", d.utc(d.END - timedelta(minutes=1))), "split.candidate"),
    (_set("read.since", d.utc(d.START + timedelta(seconds=1))), "window"),
])
def test_each_part_is_checked_on_its_own(change, field):
    data = counted(traffic())
    change(data)
    assert read(data).problem == f"refused: request_counts: malformed: {field}"


def test_a_part_without_lines_was_silent_for_its_whole_length():
    until, end = d.END - timedelta(hours=1), d.END
    data = counted([line for line in traffic() if line["timestamp"] < d.utc(until)], until=until, read_until=end)
    assert read(data, until=until).state == "passed" and data["parts"]["after"]["longest_silence_s"] == 3600
    data["parts"]["after"]["longest_silence_s"] = 3599
    assert read(data, until=until).problem == "refused: request_counts: malformed: after"


def test_an_empty_part_holds_no_line_of_any_kind():
    data = counted(traffic(extra=[entry(d.START, None)]))
    assert read(data).state == "no_verdict"
    data["parts"]["after"]["unattributed"] = 1
    assert read(data).problem == "refused: request_counts: malformed: after"


def test_a_side_with_only_uncounted_requests_is_not_measured(package):
    lines = [line for line in traffic() if line["resource"]["labels"]["revision_name"] == NEW[0]]
    lines += [entry(d.START + timedelta(minutes=i), OLD[0], 404) for i in range(1400)]
    answer = judge(package, lines)
    assert answer.decision == "hold" and answer.problems == ["refused: service levels not fully measured"]
    assert answer.record["slis"][ROW]["incumbent"] == GAP


@pytest.mark.parametrize("side", t.SIDES)
def test_a_website_canary_needs_a_measured_opening_record(package, side):
    packet, scope = web_case(package)
    d.alter_latest(packet, scope, lambda stage: stage[side]["ready"].update(api_status="unavailable"))
    answer = d.assess(packet, scope, package)
    assert answer.decision == "hold" and "refused: opening record missing" in answer.problems


def test_a_third_revision_after_the_window_holds_too(package):
    line = entry(d.END + timedelta(minutes=5), "qcai-frontend-00001-xyz")
    answer = judge(package, [*traffic(), line], read_until=d.END + timedelta(minutes=10))
    assert answer.decision == "hold" and answer.problems == ["refused: request_counts: failed: after.other_revisions"]
    line["resource"]["labels"]["revision_name"] = NEW[0]
    assert judge(package, [*traffic(), line], read_until=d.END + timedelta(minutes=10)).decision == "promote"


@pytest.mark.parametrize("field", ["other_revisions", "unattributed"])
def test_the_parts_agree_on_unnamed_lines(field):
    data = counted(traffic())
    _everywhere(field, 1, names=("window", "window_timely"))(data)
    assert read(data).problem == f"refused: request_counts: malformed: parts.{field}"


def _seal(data):
    """The same report as if the exporter had made it, so that only the rules about its content can refuse it."""
    data["sha256"] = canonical_sha256({name: value for name, value in data.items() if name != "sha256"})
    return data


def test_an_edited_report_measures_nothing():
    data = counted(traffic(bad=1))
    assert read(data).state == "passed"
    for name in results.REQUEST_PARTS[:3]:
        data["parts"][name]["candidate"].update({"2xx": 200, "5xx": 0})
    assert read(data).problem == "refused: request_counts: malformed: sha256"
    assert read(_seal(data)).state == "passed"
    del data["sha256"]
    assert read(data).problem == "refused: request_counts: malformed: sha256"


SECONDS = timedelta(seconds=1)
HALF = timedelta(hours=12)


@pytest.mark.parametrize("lines,real", [
    # First all requests of one side, much later all of the other.
    ([(d.START + SECONDS*i, 0) for i in range(200)] + [(d.END - SECONDS*(1800-i), 1) for i in range(1800)], 84401),
    # One side inside the other, whose two lines are already its first and last.
    ([(d.START + HALF + SECONDS*i, 0) for i in range(200)] + [(d.START, 1), (d.END - SECONDS, 1)], 43200),
    # Ten free lines cannot fill two long gaps around a busy hour, although either gap alone could be filled.
    ([(d.START, 0), *((d.START + timedelta(minutes=i), 0) for i in range(1, 11)), (d.END - SECONDS, 0)]
     + [(d.START + HALF + SECONDS*i, 1) for i in range(1800)], 42600),
])
def test_no_silence_is_accepted_where_no_line_can_be(package, lines, real):
    data = counted([entry(at, (NEW, OLD)[side][0]) for at, side in lines] + [entry(d.OPENED, OLD[0], 404)])
    window = data["parts"]["window"]
    assert window["longest_silence_s"] == real and read(data).state == "no_verdict"
    _everywhere("longest_silence_s", 5400)(data)
    assert read(_seal(data)).problem == "refused: request_counts: malformed: parts.longest_silence_s"
    assert judge(package, change=_report(data)).decision == "hold"


def _spread(first, last, total):
    """A first and a last line, and the others directly after the first."""
    return [first, *(first + SECONDS*(i + 1) for i in range(total - 2)), last]


@pytest.mark.parametrize("new,old,possible", [
    # The two long gaps need five lines each. The first and the last line of a side can fill neither.
    (_spread(d.START, d.END - SECONDS, 12), [d.START + HALF + SECONDS*i for i in range(1800)], True),
    (_spread(d.START, d.END - SECONDS, 11), [d.START + HALF + SECONDS*i for i in range(1800)], False),
    # Only the new side reaches the first gap. Both reach the second one, and each line serves once.
    (_spread(d.START, d.END - SECONDS, 7), _spread(d.START + HALF, d.END - SECONDS, 7), True),
    (_spread(d.START, d.END - SECONDS, 7), _spread(d.START + HALF, d.END - SECONDS, 6), False),
])
def test_every_line_can_fill_only_one_gap(new, old, possible):
    data = counted([entry(at) for at in new] + [entry(at, OLD[0]) for at in old] + [entry(d.OPENED, OLD[0], 404)])
    _everywhere("longest_silence_s", 7200)(data)
    problem = read(_seal(data)).problem
    assert problem == (None if possible else "refused: request_counts: malformed: parts.longest_silence_s")


def test_a_silence_across_the_start_of_the_window_is_seen(package):
    gap = [line for line in traffic() if not d.utc(d.START) <= line["timestamp"] < d.utc(d.START + timedelta(hours=2))]
    split = d.START - timedelta(hours=2)
    lines = gap + [entry(split, OLD[0])]
    lines = [line for line in lines if line["timestamp"] != d.utc(d.OPENED)]
    data = counted(lines, split=split)
    real = data["parts"]["split"]["longest_silence_s"]
    assert 4*3600 <= real < 5*3600 and read(data, split=split).values
    # Neither side of the border is silent for three hours. Together they are.
    data["parts"]["split"]["longest_silence_s"] = 10800
    assert read(_seal(data), split=split).problem == "refused: request_counts: malformed: parts.longest_silence_s"


def test_a_class_is_compared_where_two_parts_hold_the_same_lines():
    """All lines lie in the time that the split part and the longer window share."""
    until = d.START + timedelta(days=9)
    data = counted(traffic(end=d.START + timedelta(days=3))[:-1], until=until)
    scope = dict(until=until, now=until, export_end=until)
    assert read(data, **scope).values
    row = data["parts"]["split"]["candidate"]
    assert row["lines"] == data["parts"]["window"]["candidate"]["lines"]
    row.update({"2xx": row["2xx"] - 1, "5xx": 1})
    assert read(_seal(data), **scope).problem == "refused: request_counts: malformed: parts.candidate"


def test_a_silence_before_the_window_cannot_be_hidden(package):
    until = d.OPENED + WEEK
    since = until - timedelta(days=2)
    lines = [entry(d.OPENED + timedelta(seconds=60))] + [entry(since + timedelta(minutes=5*i), OLD[0]) for i in range(576)]
    data = counted(lines, since=since, until=until)
    scope = dict(since=since, until=until, now=until, export_end=until)
    assert data["parts"]["split"]["longest_silence_s"] == 431940 and read(data, **scope).values
    data["parts"]["split"]["longest_silence_s"] = 10800
    assert read(_seal(data), **scope).problem == "refused: request_counts: malformed: parts.longest_silence_s"


def _swap(new, old, *names):
    """A report with some parts of an older read."""
    data = deepcopy(new)
    for name in names:
        data["parts"][name] = deepcopy(old["parts"][name])
    return _seal(data)


def _report(data):
    return lambda packet, _scope: packet.update(request_counts=data)


def test_an_old_window_cannot_hide_a_second_failure(package):
    lines = traffic(201, bad=2)
    assert judge(package, lines).decision == "rollback"
    hidden = [line for line in lines if line is not lines[0]]
    assert lines[0]["httpRequest"]["status"] == 503
    for names in (("window", "window_timely"), ("window",), ("window_timely",)):
        answer = judge(package, lines, change=_report(_swap(counted(lines), counted(hidden), *names)))
        assert answer.decision == "hold" and any("malformed: parts.candidate" in text for text in answer.problems)


def test_an_empty_tail_cannot_hide_failures_after_the_window(package):
    end = d.END + timedelta(minutes=10)
    lines = traffic()
    late = [entry(d.END + timedelta(minutes=i), status=503) for i in (1, 2)]
    new, old = (counted(rows, read_until=end) for rows in (lines + late, lines))
    scope = dict(now=end, export_end=end)
    assert read(new, **scope).values and read(old, **scope).values
    assert read(_swap(new, old, "after"), **scope).problem == "refused: request_counts: malformed: parts.candidate"
    # The same part of another revision or an unnamed one is seen as well.
    for revision, field in ((OLD[0], "incumbent"), (None, "unattributed"), ("qcai-frontend-00001-xyz", "other_revisions")):
        new = counted([*lines, entry(d.END + timedelta(minutes=1), revision)], read_until=end)
        if revision == OLD[0]:
            assert read(_swap(new, old, "after"), **scope).problem == f"refused: request_counts: malformed: parts.{field}"
        else:
            assert read(_swap(old, new, "after"), **scope).problem == f"refused: request_counts: malformed: parts.{field}"


def test_requests_before_the_window_are_no_contradiction(package):
    early = [entry(d.OPENED + timedelta(minutes=i), status=status) for i, status in ((2, 503), (3, 200), (4, 404))]
    data = counted(traffic(extra=early))
    assert read(data).state == "passed" and data["parts"]["split"]["candidate"]["lines"] == 203
    # They must have been there: the split cannot hold them if its first line lies in the window.
    data["parts"]["split"]["candidate"]["first"] = data["parts"]["window"]["candidate"]["first"]
    assert read(data).problem == "refused: request_counts: malformed: parts.candidate"


def test_parts_that_overlap_only_in_part_are_compared_too():
    """The split part ends seven days after the split, inside a longer window."""
    until = d.START + timedelta(days=9)
    lines = traffic(300, 2700, end=until)
    data = counted(lines, until=until)
    assert read(data, until=until, now=until, export_end=until).values
    assert data["parts"]["split"]["until"] < data["parts"]["window_timely"]["until"] < data["parts"]["window"]["until"]
    cut = d.utc(d.OPENED + WEEK)
    first_week = sum(line["timestamp"] < cut for line in lines if line["resource"]["labels"]["revision_name"] == NEW[0])
    row = data["parts"]["split"]["candidate"]
    assert row["lines"] == first_week
    row.update(lines=first_week + 80, **{"2xx": first_week + 80})
    assert read(data, until=until, now=until, export_end=until).problem == "refused: request_counts: malformed: parts.candidate"


def test_one_line_cannot_break_a_week_of_silence(package):
    until = d.OPENED + WEEK
    lines = [entry(d.START + timedelta(minutes=1), OLD[0])]
    assert judge(package, lines, until=until).decision == "hold"
    data = counted(lines, until=until)
    data["parts"]["split"]["longest_silence_s"] = 10800
    answer = judge(package, change=_report(data), until=until)
    assert answer.decision == "hold" and "refused: request_counts: malformed: split" in answer.problems
    assert "sample_deadline" not in answer.causes


@pytest.mark.parametrize("silence,problem", [(3600, None), (3599, "malformed: split"), (3601, None), (3602, "malformed: split")])
def test_the_silence_fits_the_first_and_last_lines(silence, problem):
    """100 lines in the last minutes: enough lines for short gaps, but the first one shows a long wait."""
    lines = [entry(d.OPENED + timedelta(hours=1, seconds=i)) for i in range(2400)]
    until = d.OPENED + timedelta(hours=1, seconds=2400)
    data = counted(lines, until=until)
    assert data["parts"]["split"]["longest_silence_s"] == 3600
    data["parts"]["split"]["longest_silence_s"] = silence
    got = read(_seal(data), until=until, now=until, export_end=until)
    assert (got.problem or "").endswith(problem or "") and bool(got.values) == (problem is None)


def test_few_lines_leave_a_long_gap_wherever_they_are():
    """Lines at both ends and one between them: at least one gap is half of the time."""
    until = d.OPENED + timedelta(hours=4)
    lines = [entry(at) for at in (d.OPENED, d.OPENED + timedelta(hours=2), until - timedelta(seconds=1))]
    data = counted(lines, since=d.OPENED, until=until)
    scope = dict(since=d.OPENED, until=until, now=until, export_end=until)
    assert read(data, **scope).values and data["parts"]["split"]["longest_silence_s"] == 7200
    _everywhere("longest_silence_s", 3599)(data)
    assert read(data, **scope).problem == "refused: request_counts: malformed: split"


def test_the_silence_of_a_part_is_never_longer_than_around_it():
    data = counted(traffic())
    data["parts"]["split"]["longest_silence_s"] -= 1
    data["parts"]["window"]["longest_silence_s"] = data["parts"]["window_timely"]["longest_silence_s"] = \
        data["parts"]["split"]["longest_silence_s"] + 1
    assert read(_seal(data)).problem == "refused: request_counts: malformed: parts.longest_silence_s"


@pytest.mark.parametrize("extra", [0, 1])
def test_a_report_never_counts_more_lines_than_a_read_can_hold(package, extra):
    data = counted(traffic())
    lines = results.REQUEST_READ_LIMIT + extra - data["parts"]["split"]["incumbent"]["lines"]
    for name in results.REQUEST_PARTS[:3]:
        data["parts"][name]["candidate"].update(lines=lines, **{"2xx": 0, "5xx": lines})
    answer = judge(package, change=_report(_seal(data)))
    if extra:
        assert answer.decision == "hold" and "refused: request_counts: malformed: split" in answer.problems
        # An independent stop still counts beside the damaged report.
        def both(packet, scope):
            _report(data)(packet, scope)
            packet["main_ci"]["candidate_run"]["conclusion"] = "failure"
        assert judge(package, change=both).decision == "rollback"
    else:
        assert answer.decision == "rollback" and answer.record["reason"] == "ot_sli_miss", answer.problems


def test_a_part_never_holds_more_than_the_part_around_it():
    data = counted(traffic())
    for side in ("window", "window_timely"):
        data["parts"][side]["candidate"].update({"5xx": 1, "2xx": 199})
    assert read(data).problem == "refused: request_counts: malformed: parts.candidate"


@pytest.mark.parametrize("scope,field", [
    ({"candidate": OLD, "incumbent": NEW}, "candidate"), ({"candidate": ("qcai-frontend-00111-abc", *NEW[1:])}, "candidate"),
    ({"incumbent": ("qcai-frontend-00108-def", *OLD[1:])}, "incumbent"), ({"since": d.OPENED}, "window.since"),
    ({"until": d.NOW}, "window.until"), ({"split": d.START}, "read.since"), ({"export_end": d.NOW}, "read.until"),
    ({"since": None}, "window.since"), ({"export_end": None}, "read.until"),
])
def test_a_report_about_something_else_measures_nothing(scope, field):
    data = counted(traffic(bad=50))
    got = read(data, **scope)
    assert got.problem == f"refused: request_counts: other_candidate: {field}" and not got.values
    assert read(data, incumbent=None).state == "missing" and not read(data, incumbent=None).values
    data["service"] = d.API
    assert read(_seal(data)).problem == "refused: request_counts: other_candidate: service"


@pytest.mark.parametrize("extra,problem", [
    ([entry(d.START, "qcai-frontend-00001-xyz")], "failed: window.other_revisions"),
    ([entry(d.START, None)], "no_verdict: window.unattributed"),
    ([entry(d.START, status=None)], "no_verdict: window.candidate.unreadable"),
    ([entry(d.START, OLD[0], None)], "no_verdict: window.incumbent.unreadable"),
])
def test_unclear_lines_in_the_window_hold(package, extra, problem):
    answer = judge(package, traffic(extra=extra))
    assert answer.decision == "hold" and f"refused: request_counts: {problem}" in answer.problems, answer.problems


def test_silence_absent_sides_and_age_hold(package):
    limit = results.SILENCE_LIMIT_S
    assert limit == 3*3600
    for seconds, state in ((limit, "passed"), (limit+1, "no_verdict")):
        hole = d.START + timedelta(hours=8)
        lines = [line for line in traffic(old=0, new=2880) if not hole <= results.datetime.fromisoformat(line["timestamp"])
                 < hole + timedelta(seconds=seconds)]
        lines += [entry(hole, OLD[0]), entry(hole + timedelta(seconds=seconds))]
        assert read(counted(lines)).state == state
    assert read(counted(traffic(old=0))).problem == "refused: request_counts: no_verdict: window.incumbent.lines"
    data = counted(traffic())
    assert read(data, now=d.END + timedelta(hours=1)).state == "passed"
    assert read(data, now=d.END + timedelta(hours=1, seconds=1)).problem == "refused: request_counts: stale: read.until"


# The rule for a miss, and the decision

@pytest.mark.parametrize("good,total,missed", [
    (9, 10, False), (8, 10, True), (199, 200, False), (198, 200, True), (198, 199, False), (197, 199, True),
    (1031, 1036, False), (1030, 1036, True), (0, 1, False), (0, 2, True),
])
def test_one_failure_below_two_hundred_requests_is_no_miss_yet(good, total, missed):
    assert records.website_missed(good, total) is missed is t.writer.website_missed(good, total)


def test_a_healthy_website_canary_is_promoted_and_recorded(package):
    answer = judge(package, traffic(bad=1))
    assert (answer.decision, answer.causes, answer.problems) == ("promote", ["checks_passed"], [])
    record = answer.record
    assert record["answer_requests"] == record["timely_answer_requests"] == 200
    assert record["slis"][ROW] == {"candidate": "199/200", "incumbent": "1800/1800"}
    assert record["slis"]["frontend-ready-availability"] == dict.fromkeys(t.SIDES, "288/288")
    assert record["slis"]["privacy-incidents"] == dict.fromkeys(t.SIDES, "0/1")
    others = {name: pair for name, pair in record["slis"].items()
              if name not in (ROW, "frontend-ready-availability", "privacy-incidents")}
    assert len(others) == len(package.operations.slo) - 2
    assert all(pair == dict.fromkeys(t.SIDES, NOT_APPLICABLE) for pair in others.values())


@pytest.mark.parametrize("new,until,state", [(200, d.END, "promote"), (199, d.END, "hold"),
                                             (200, d.END - timedelta(seconds=1), "hold")])
def test_both_minima_are_needed(package, new, until, state):
    answer = judge(package, traffic(new, end=until), until=until)
    assert answer.decision == state
    assert answer.problems == ([] if state == "promote" else [SAMPLE if new < 200 else SHORT])


@pytest.mark.parametrize("bad,old_bad,old,state,cause", [
    (2, 0, 1800, "rollback", "ot_sli_miss"), (2, 10, 1800, "hold", "shared_ot_miss"), (2, 9, 1800, "rollback", "ot_sli_miss"),
    (1, 10, 1800, "promote", "checks_passed"), (2, 0, 0, "rollback", "ot_sli_miss"),
])
def test_a_miss_is_compared_with_the_incumbent(package, bad, old_bad, old, state, cause):
    answer = judge(package, traffic(old=old, bad=bad, old_bad=old_bad))
    assert (answer.decision, answer.causes[0]) == (state, cause), answer.problems
    assert answer.breached == ({} if cause == "checks_passed" else {cause: [ROW]})
    assert answer.record["reason"] == cause
    if not old:
        assert "refused: request_counts: no_verdict: window.incumbent.lines" in answer.problems


@pytest.mark.parametrize("revision", [NEW[0], None])
def test_an_unknown_line_may_confirm_a_miss_but_never_cause_one(package, revision):
    unknown = [entry(d.START + timedelta(minutes=i), revision, None if revision else 200) for i in range(5)]
    held = judge(package, traffic(new=195, bad=1, extra=unknown))
    assert held.decision == "hold" and held.record["slis"][ROW]["candidate"] == GAP
    assert held.record["answer_requests"] == held.record["timely_answer_requests"] == held.record["window"] == GAP
    back = judge(package, traffic(new=195, bad=2, extra=unknown))
    assert back.decision == "rollback" and back.record["reason"] == "ot_sli_miss"
    assert back.record["slis"][ROW]["candidate"] == "198/200"
    assert back.record["answer_requests"] == back.record["timely_answer_requests"] == (200 if revision else GAP)
    # Enough unknown lines could dilute the two failures, so they are no confirmed miss.
    many = [entry(d.START + timedelta(seconds=i), revision, None if revision else 200) for i in range(205)]
    assert judge(package, traffic(new=195, bad=2, extra=many)).decision == "hold"


@pytest.mark.parametrize("seconds,new,state", [(0, 199, "rollback"), (0, 0, "rollback"), (0, 200, "promote"), (-1, 199, "hold")])
def test_seven_days_after_the_split_the_sample_is_full_or_the_attempt_ends(package, seconds, new, state):
    until = d.OPENED + WEEK + timedelta(seconds=seconds)
    answer = judge(package, traffic(new, end=until), until=until)
    assert answer.decision == state, answer.problems
    if state == "rollback":
        assert answer.causes[0] == "sample_deadline" and answer.record["reason"] == "operator_decision"
        assert answer.record["stop_basis"] == [{"trigger": "sample_deadline", "basis": "log_export"}]


@pytest.mark.parametrize("lines", [
    lambda end: traffic(199, end=end, extra=[entry(d.START, status=None)]),
    lambda end: traffic(199, end=end, extra=[entry(d.START, None)]),
    lambda end: [],
])
def test_an_unknown_split_volume_is_no_deadline(package, lines):
    until = d.OPENED + WEEK
    answer = judge(package, lines(until), until=until)
    assert answer.decision == "hold" and "refused: request_counts: split volume unknown" in answer.problems


def _silent(lines, first, last):
    """The same log with every line of some days missing."""
    return [line for line in lines if not d.utc(first) <= line["timestamp"] < d.utc(last)]


@pytest.mark.parametrize("until", [d.START + WEEK, d.OPENED + WEEK])
def test_a_silent_log_never_proves_a_shortage(package, until):
    day = timedelta(days=1)
    full = traffic(280, 2520, end=until)
    assert judge(package, full, until=until).decision == "promote"
    for lines in ([], _silent(full, d.START + 2*day, d.START + 5*day)):
        answer = judge(package, lines, until=until)
        assert answer.decision == "hold" and "sample_deadline" not in answer.causes
        assert "refused: request_counts: split volume unknown" in answer.problems
        assert answer.record["window"] == answer.record["answer_requests"] == GAP
    failed = _silent(traffic(280, 2520, bad=5, end=until), d.START + 2*day, d.START + 5*day)
    answer = judge(package, failed, until=until)
    assert answer.decision == "rollback" and answer.causes[0] == "ot_sli_miss" and "sample_deadline" not in answer.causes
    # A real shortage without a silence still ends the attempt.
    short = judge(package, traffic(150, 2520, end=until), until=until)
    assert short.decision == "rollback" and short.causes[0] == "sample_deadline"


def test_a_full_sample_is_recorded_beside_a_silence(package):
    until = d.START + WEEK
    lines = _silent(traffic(600, 2520, end=until), d.START + timedelta(days=2), d.START + timedelta(days=3))
    answer = judge(package, lines, until=until)
    assert answer.decision == "hold" and answer.causes == ["evidence_missing"]
    assert 200 <= answer.record["answer_requests"] == answer.record["timely_answer_requests"] < 600


def test_a_silence_after_the_first_week_keeps_the_shortage(package):
    until = d.START + timedelta(days=9)
    lines = _silent(traffic(150, 2520, end=until), d.START + WEEK, d.START + timedelta(days=8))
    answer = judge(package, lines, until=until)
    assert answer.decision == "rollback" and answer.record["reason"] == "sample_deadline"


def test_a_silence_before_the_window_leaves_the_split_volume_open(package):
    until = d.OPENED + WEEK
    since = until - timedelta(days=2)
    lines = _silent(traffic(280, 2520, end=until), d.START + timedelta(hours=1), since - timedelta(hours=1))

    def later(packet, scope):
        scope["since"] = since
        packet["request_counts"] = counted(lines, since=since, until=until)
        packet["supplied_slis"]["since"] = packet["traffic_intervals"][0]["since"] = d.utc(since)
        packet["smoke"].update(started_utc=d.utc(since-timedelta(minutes=5)), finished_utc=d.utc(since-timedelta(minutes=2)))

    answer = judge(package, change=later, until=until)
    assert answer.decision == "hold" and "refused: request_counts: split volume unknown" in answer.problems


def test_a_new_window_does_not_restart_the_split_clock(package):
    until = d.OPENED + WEEK
    since = until - timedelta(days=2)
    lines = traffic(1300, end=until)
    lines = [line for i, line in enumerate(lines) if line["resource"]["labels"]["revision_name"] == OLD[0] or not i % 7]

    def later(packet, scope):
        scope["since"] = since
        packet["request_counts"] = counted(lines, since=since, until=until)
        packet["supplied_slis"]["since"] = packet["traffic_intervals"][0]["since"] = d.utc(since)
        packet["smoke"].update(started_utc=d.utc(since-timedelta(minutes=5)), finished_utc=d.utc(since-timedelta(minutes=2)))

    answer = judge(package, change=later, until=until)
    assert answer.decision == "rollback" and answer.causes[0] == "sample_deadline"


def test_a_window_of_seven_days_ends_by_its_first_week(package):
    until = d.START + WEEK + timedelta(hours=5)
    late = [entry(d.START + WEEK + timedelta(minutes=i)) for i in range(60)]
    answer = judge(package, traffic(150, end=d.START + WEEK, extra=[
        *late, *(entry(d.START + WEEK + timedelta(minutes=i), OLD[0]) for i in range(299))]), until=until)
    assert answer.decision == "rollback" and answer.record["reason"] == "sample_deadline"
    assert (answer.record["answer_requests"], answer.record["timely_answer_requests"]) == (210, 150)


def test_a_full_split_does_not_replace_the_sample_of_the_window(package):
    until = d.START + WEEK
    early = [entry(d.OPENED + timedelta(seconds=i)) for i in range(60)]
    answer = judge(package, traffic(150, end=until, extra=early), until=until)
    assert answer.decision == "rollback" and answer.record["reason"] == "sample_deadline"
    assert answer.record["answer_requests"] == answer.record["timely_answer_requests"] == 150


@pytest.mark.parametrize("fault", ["gap", "share", "digest", "none"])
def test_the_split_must_be_observed_without_a_gap(package, fault):
    def change(packet, scope):
        row = packet["traffic_intervals"][0]
        if fault == "gap":
            row["since"] = d.utc(d.START + timedelta(seconds=1))
        elif fault == "share":
            row["traffic"][0]["percent"], row["traffic"][1]["percent"] = 11, 89
        elif fault == "digest":
            row["candidate"]["digest"] = "sha256:" + "f"*64
        else:
            packet["traffic_intervals"] = d.MISSING

    held = judge(package, change=change)
    assert held.decision == "hold" and held.problems == [SPLIT if fault in ("share", "digest") else INTERVAL]
    assert held.record["window"] == held.record["answer_requests"] == GAP
    assert held.record["slis"][ROW]["candidate"] == "200/200"
    back = judge(package, traffic(bad=2), change)
    assert back.decision == "rollback" and back.record["reason"] == "ot_sli_miss" and back.record["answer_requests"] == GAP


@pytest.mark.parametrize("side,value,state", [("candidate", "286/288", "rollback"), ("candidate", "287/288", "promote"),
                                              ("both", "286/288", "hold"), ("candidate", None, "hold")])
def test_the_ready_row_is_still_judged_and_the_other_outside_rows_are_not_needed(package, side, value, state):
    def change(packet, scope):
        row = packet["supplied_slis"]["rows"]["frontend-ready-availability"]
        for name in t.SIDES if side == "both" else (side,):
            row[name] = {"value": value, "observations": 288} if value else d.MISSING

    answer = judge(package, change=change)
    assert answer.decision == state, answer.problems
    if value is None:
        assert "refused: supplied_slis: no_verdict: frontend-ready-availability" in answer.problems


def test_a_privacy_incident_still_stops_the_website(package):
    index = d.INDEX + d.incident("2027-01-13")
    packet, scope = web_case(package)
    statement = packet["operator_statement"]
    statement.update(index_sha256=d.sha256(index.encode()).hexdigest(), triggers=[
        {"trigger": "privacy_incident", "attribution": "candidate", "incident": "INC-2027-01-13"}])
    answer = d.assess(packet, scope, package, index=index)
    assert answer.decision == "rollback" and answer.record["reason"] == "stop_the_line"
    assert answer.record["slis"]["privacy-incidents"]["candidate"] == "1/1"
    statement["triggers"][0]["attribution"] = "unknown"
    assert d.assess(packet, scope, package, index=index).decision == "hold"


def test_the_part_belongs_to_the_website_only(package):
    packet, scope = web_case(package)
    del packet["request_counts"]
    answer = d.assess(packet, scope, package)
    assert answer.decision == "hold" and "refused: packet: missing request_counts" in answer.problems
    packet, scope = d.full_case(package)
    assert d.assess(packet, scope, package).decision == "promote"
    packet["request_counts"] = d.MISSING
    answer = d.assess(packet, scope, package)
    assert answer.decision == "hold" and "refused: packet: unexpected field" in answer.problems


def test_only_the_website_has_no_chart_and_its_exported_alarm_still_counts(package):
    def alarm(packet, scope):
        packet["export"]["lines"] = [d.log(
            package, NEW, d.START + timedelta(hours=1), "ranking.alarm", stream=f"canary:{WEB}:{NEW[0]}",
            statistic="99", observations=3, sustained=False)]

    answer = judge(package, change=alarm)
    assert answer.decision == "rollback" and "cusum_alarm" in answer.causes
    packet, scope = d.full_case(package)
    packet["ready"]["body"]["config_package_sha256"] = GAP
    assert "refused: chart: incomplete replay or open X5 window" in d.assess(packet, scope, package).problems


def test_the_older_log_check_still_cannot_pass_a_website(package):
    from app.services.rollout.canary_cusum import assess_cusum

    packet, _ = web_case(package)
    evidence = {"service_export": packet["live"]["service_export"], "revision_export": packet["live"]["candidate_export"],
                "health": packet["health"], "ready": packet["ready"], "ranking_rows": [], "x5_closures": [],
                "history_since": d.START - timedelta(hours=2), "history_until": d.END, "earlier_lines": []}
    assert assess_cusum(evidence, [], package, service=WEB, candidate=NEW, since=d.START, until=d.END)["decision"] == "hold"


# The record

def test_the_record_keeps_the_two_kinds_of_service_apart(package):
    stage = t._example(package, service=WEB)
    assert t._build(package, stage)["services"][0]["stage"]["slis"][ROW]["candidate"] == "199/200"

    def refused(change, service=WEB):
        bad = t._example(package, service=service)
        change(bad)
        with pytest.raises(records.StageRefused):
            t._build(package, bad)

    for name in ("frontend-ready-availability", "privacy-incidents", ROW):
        refused(lambda s, name=name: s["slis"][name].update(candidate=NOT_APPLICABLE))
        refused(lambda s, name=name: s["slis"].pop(name))
    refused(lambda s: s["slis"]["api-availability"].update(candidate="1/1"))
    refused(lambda s: s["slis"]["api-availability"].update(candidate=GAP))
    refused(lambda s: s["slis"]["api-availability"].update(candidate=NOT_APPLICABLE), d.API)
    refused(lambda s: s["slis"].update({ROW: dict.fromkeys(t.SIDES, "200/200")}), d.API)
    for value in ("200/199", "201/200", "0/0", "1/1", "200/200.0", "0199/0200", 1, None, GAP):
        refused(lambda s, value=value: s["slis"][ROW].update(candidate=value))
    for key in ("answer_requests", "timely_answer_requests"):
        refused(lambda s, key=key: s.update({key: 201}))


@pytest.mark.parametrize("new,old,reason", [("198/200", "1998/1998", "ot_sli_miss"), ("198/200", GAP, "ot_sli_miss"),
                                           ("198/200", "1980/1998", "shared_ot_miss"), ("199/200", GAP, "evidence_missing")])
def test_a_recorded_reason_is_replayed_from_the_requests(package, new, old, reason):
    back = reason == "ot_sli_miss"
    stage = t._example(package, service=WEB, outcome="rolled_back" if back else "held", reason=reason)
    stage["slis"][ROW] = {"candidate": new, "incumbent": old}
    t._build(package, stage)
    # A confirmed miss stands without a window. The second attempt of a rollback record writes this form.
    stage.update(window=GAP, answer_requests=GAP, timely_answer_requests=GAP)
    t._build(package, stage)
    stage["slis"][ROW]["candidate"] = "200/200"
    if back:
        with pytest.raises(records.StageRefused):
            t._build(package, stage)


# Admission

def passed_web(package, **case):
    """The committed canary pass of the website, ready for the step to production."""
    from test_phase12_admission import MISSING, _scan
    from test_phase12_rollback_freeze import _pin
    from test_phase12_stage_rules import rename

    packet, scope = web_case(package, case.pop("lines", None))
    first = d.assess(packet, scope, package)
    assert first.decision == "promote", first.problems
    packet, scope = web_case(package, case.pop("again", None), **case)
    stage = t._example(package, service=WEB)
    for key, who in zip(t.SIDES, (NEW, OLD), strict=True):
        rename(stage[key], who[1], who[2], who[0])
    stage.update({key: first.record[key] for key in first.measurements})
    row = t._build(package, stage, t._observation(stage, d.END + timedelta(seconds=1)))
    packet["record_files"]["2027-01-13T103001Z.json"] = json.dumps(row)
    scope.update(records_tree=_pin(packet["record_files"]), stage="production")
    packet["live"]["observed_utc"] = d.utc(scope["now"])
    packet.update(provenance=stage["candidate"]["provenance"], record_kind="deployment", image_scan=_scan(),
                  restore_drill=MISSING, mixed_ledger=MISSING, recommission=MISSING, tutor_policy={"not_measured": "mode_off"})
    packet["image_scan"]["service"] = WEB
    return packet, scope


READ_UNTIL = d.END + timedelta(minutes=20)


def admit(package, after=(), lines=None):
    from test_phase12_admission import _admit

    lines = lines or traffic()
    packet, scope = passed_web(package, lines=traffic(), again=[*lines, *after], read_until=READ_UNTIL)
    return _admit(packet, scope, schema=None, manifest=None)


def test_production_repeats_the_recorded_pass(package):
    answer = admit(package)
    assert answer.decision == "admitted", answer.problems
    assert answer.record["share"] == 100 and answer.record["answer_requests"] == 200
    # One line that arrives late changes the denominator of the recorded pass.
    late = admit(package, lines=traffic(extra=[entry(d.END - timedelta(minutes=1))]))
    assert late.decision == "refused" and any("trial record" in problem for problem in late.problems)


@pytest.mark.parametrize("lines,cause", [
    ([(NEW[0], 503)]*2, "ot_sli_miss"), ([(NEW[0], 503)]*2 + [(OLD[0], 503)]*2, "shared_ot_miss"),
    ([(NEW[0], 503)], None), ([(OLD[0], 503)]*2, None), ([(NEW[0], None)], "unknown"), ([(None, 200)], "unknown"),
    ([("qcai-frontend-00001-xyz", 200)], "unknown"),
])
def test_the_time_after_the_window_is_judged_too(package, lines, cause):
    answer = admit(package, [entry(d.END + timedelta(minutes=i), *line) for i, line in enumerate(lines)])
    assert (answer.decision == "admitted") is (cause is None), answer.problems
    if cause == "unknown":
        assert "refused: request counts after --until not established" in answer.problems
    elif cause:
        assert "refused: " + cause in answer.problems


def test_the_runbook_reads_no_address_path_or_agent_of_a_visitor():
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    book = (root / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    section = book.split("#### Measure a website canary (PD-268)", 1)[1].split("\n#### ", 1)[0]
    query, projection = section.split("gcloud logging read", 1)[1].split("```", 1)[0].split("--format=", 1)
    assert projection.split("'")[1] == ("json(logName,insertId,timestamp,resource.labels.service_name,"
                                         "resource.labels.revision_name,httpRequest.status)")
    for part in ('log_id(\\"run.googleapis.com/requests\\")', 'service_name=\\"qcai-frontend\\"',
                 '=~\\"^https://qantumlearn[.]academy(/|[?]|\\$)\\"', 'NOT httpRequest.requestUrl=~\\"^https://[^/]+/(health|ready)/?([?]|\\$)\\"',
                 'timestamp>=\\"$SPLIT\\" AND timestamp<\\"$READ_UNTIL\\"'):
        assert part in query, part
    assert section.count("|| { rm -f") == 2 and "request_counts.first.json" in section and "are empty arrays" in section
    assert "Choose `SINCE` at least one minute" in section
    assert "--limit" not in section and "Ask in the same request for the probe" in section
    spec = (root / "docs/architecture/phase12-implementation-spec.md").read_text(encoding="utf-8")
    assert "max(counted, 200)" in spec and "three hours" in spec and results.SILENCE_LIMIT_S == 3*3600
    for text in (section, spec):
        assert "export_request_counts.py" in text and "4xx" in text


# The API release behind the website. Both commands read the same deployment records.

RELEASED = d.sides()[1][0]
API_COMMIT = "refused: smoke: {}: api_commit"


def _routed(monkeypatch, capsys, package, step, *records, failed=False, smoke_commit="7"*40):
    """Run the real --decide canary or --admit production with API records that follow the website smoke."""
    import test_phase12_ladder_plan as ladder
    from test_phase12_rollback_freeze import _pin
    from test_phase12_rollback_plan import _call_plan

    if step == "decide":
        packet, scope = web_case(package)
    else:
        packet, scope = passed_web(package, lines=traffic(), again=traffic(), read_until=READ_UNTIL)
    base = json.loads(packet["record_files"]["2027-01-01T000000Z_000001_0000.json"])
    base["services"][0]["health"]["commit"] = packet["smoke"]["api_commit"] = smoke_commit
    packet["record_files"]["2027-01-01T000000Z_000001_0000.json"] = json.dumps(base)
    if failed:
        packet["smoke"]["out_of_scope"]["cited"] = 1
    end = d.datetime.fromisoformat(packet["smoke"]["finished_utc"])
    for number, build in enumerate(records, 1):
        record = build(end + timedelta(seconds=number))
        name = record["recorded_utc"].replace(":", "")
        name += ".json" if "stage" in record["services"][0] else "_000001_0000.json"
        packet["record_files"][name] = json.dumps(record)
    scope["records_tree"] = _pin(packet["record_files"])
    if step == "decide":
        return _call_plan(monkeypatch, capsys, packet, scope, None)
    return ladder._command(monkeypatch, capsys, ladder._args(scope, "production"), packet, now=scope["now"])


def _ordinary(commit="8"*40, shares=((RELEASED, 100),), **labels):
    """An ordinary record from the entry builder of the deployment tool."""
    from scripts import deployment_record as writer

    def build(when):
        names = {name for name, _ in shares}
        revisions = {name: {"metadata": {"creationTimestamp": "2027-01-01T00:00:00Z"},
                            "status": {"imageDigest": f"{d.REGISTRY}/{d.API}@sha256:" + "4"*64}} for name in names}
        row = writer.service_entry(
            d.API, "https://api.qantumlearn.academy",
            {"status": {"url": "https://qcai-api-abc.a.run.app",
                        "traffic": [{"revisionName": name, "percent": share} for name, share in shares]}},
            revisions, {"status": "ok", "commit": commit, **labels}, commit, {"status": "ready", "commit": commit})
        assert row["problems"] == []
        return {"recorded_utc": d.utc(when), "record_version": 3, "kind": "deployment", "services": [row]}
    return build


STEPS = ("decide", "admit")


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("label", ["", " ", "unknown", None, GAP, "DEVELOPMENT", "development"])
def test_an_unclear_environment_never_brings_an_older_api_release_back(package, monkeypatch, capsys, step, label):
    known = isinstance(label, str) and label.lower() == "development"
    code, result = _routed(monkeypatch, capsys, package, step, _ordinary(environment=label))
    assert code == 1 and API_COMMIT.format("other_candidate" if known else "missing") in result["problems"]
    code, result = _routed(monkeypatch, capsys, package, step, _ordinary(environment=label), failed=True)
    # Only a known move of the API takes the failure away. Neither command goes up.
    assert ("smoke_failed" in result["causes"]) is not known
    assert code == (1 if known or step == "admit" else 3)
    if step == "decide":
        assert len(result["plan"]) == (0 if known else 1)


@pytest.mark.parametrize("step", STEPS)
def test_an_api_record_of_a_real_other_environment_changes_nothing(package, monkeypatch, capsys, step):
    for labels in ({"environment": "preview"}, {"environment": "staging"}, {"environment": "Production"}):
        assert _routed(monkeypatch, capsys, package, step, _ordinary(**labels))[0] == 0
        code, result = _routed(monkeypatch, capsys, package, step, _ordinary(**labels), failed=True)
        assert code == (3 if step == "decide" else 1) and "smoke_failed" in result["causes"]


@pytest.mark.parametrize("step", STEPS)
def test_an_older_ordinary_record_without_an_environment_still_decides(package, monkeypatch, capsys, step):
    assert _routed(monkeypatch, capsys, package, step, _ordinary("7"*40))[0] == 0
    code, result = _routed(monkeypatch, capsys, package, step, _ordinary())
    assert code == 1 and API_COMMIT.format("other_candidate") in result["problems"]


ONE, TWO = "qcai-api-00001-abc", "qcai-api-00002-abc"


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("shares,state", [
    (((ONE, 60), (ONE, 40)), None), (((ONE, 100), (TWO, 0)), None), (((ONE, 60), (TWO, 40)), "other_candidate"),
    (((ONE, 50), (TWO, 10), (ONE, 40)), "other_candidate"), (((ONE, 60), (ONE, 30)), "missing")])
def test_two_routes_to_one_api_revision_are_not_a_split(package, monkeypatch, capsys, step, shares, state):
    record = _ordinary("7"*40, shares)
    code, result = _routed(monkeypatch, capsys, package, step, record)
    assert code == (0 if state is None else 1), result["problems"]
    assert state is None or API_COMMIT.format(state) in result["problems"]
    code, result = _routed(monkeypatch, capsys, package, step, record, failed=True)
    assert ("smoke_failed" in result["causes"]) is (state != "other_candidate")
    assert code == (3 if step == "decide" and state != "other_candidate" else 1)


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("damage,good", [
    ({"ready": {"commit": {"not_measured": False}}}, False), ({"ready": {"commit": {"not_measured": []}}}, False),
    ({"ready": {"commit": {"not_measured": "not_supplied", "commit": "8"*40}}}, False),
    ({"ready": "private-marker"}, False), ({"ready": {"not_measured": "unreachable", "commit": "8"*40}}, False),
    ({"health": {"commit": {"not_measured": "private-marker"}}}, False), ({"health": "private-marker"}, False),
    ({"dormant": (ONE, "5"*64)}, False), ({"dormant": (ONE, "4"*64)}, True), ({"dormant": (TWO, "5"*64)}, True),
    ({"ready": {"not_measured": "unreachable"}}, True),
    ({"health": {"commit": {"not_measured": "not_reported_by_service"}}}, True)])
def test_a_damaged_api_record_neither_passes_nor_takes_a_failure_away(package, monkeypatch, capsys, step, damage, good):
    def record(when):
        row = _ordinary("7"*40, ((ONE, 60), (ONE, 40)))(when)
        service = row["services"][0]
        service.update({name: value for name, value in damage.items() if name != "dormant"})
        if "dormant" in damage:
            name, image = damage["dormant"]
            service["traffic"].append(dict(service["traffic"][0], revision=name, percent=0, tag="old",
                                           image_digest=f"{d.REGISTRY}/{d.API}@sha256:{image}"))
        return row

    code, result = _routed(monkeypatch, capsys, package, step, record)
    assert code == (0 if good else 1), result["problems"]
    assert good or API_COMMIT.format("missing") in result["problems"]
    code, result = _routed(monkeypatch, capsys, package, step, record, failed=True)
    assert code == (3 if step == "decide" else 1) and "smoke_failed" in result["causes"]


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("outcome", ["passed", "rolled_back"])
@pytest.mark.parametrize("repeated", [False, True])
def test_an_api_shadow_with_repeated_routes_keeps_the_website_verdict(
        package, monkeypatch, capsys, step, outcome, repeated):
    def shadow(when):
        stage = t._example(package, "shadow", outcome=outcome,
                           reason="checks_passed" if outcome == "passed" else "smoke_failed")
        seen = t._observation(stage, when)
        for row in seen["traffic"]:
            row["created_utc"] = None
        if repeated:
            row = next(row for row in seen["traffic"] if row["revision"] == ONE)
            seen["traffic"].append(dict(row, tag=None, percent=40))
            row["percent"] = 60
        return t._build(package, stage, seen)

    code, result = _routed(monkeypatch, capsys, package, step, shadow, smoke_commit="1"*40)
    assert code == 0, result["problems"]
    code, result = _routed(monkeypatch, capsys, package, step, shadow, smoke_commit="1"*40, failed=True)
    assert "smoke_failed" in result["causes"] and code == (3 if step == "decide" else 1)
    if step == "decide":
        assert len(result["plan"]) == 1
