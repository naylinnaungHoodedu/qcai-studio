"""Judge the quarterly audit of the X6 draw from exported inputs (W12-12, AC-12-5, PD-261, DI-406). Offline, read only.

  python scripts/x6_quarterly_audit.py --environment E --quarter 2027-Q1 --statement FILE --records DIR --records-tree ID
  python scripts/x6_quarterly_audit.py --check
  python scripts/x6_quarterly_audit.py --write

The first form reads the snapshot of scripts/export_x6_audit_snapshot.py on standard input. FILE is the owner's
statement of people, release authors and release approvers. DIR is a copy of deploy/records and ID its trusted Git tree.
--check makes the expected report of docs/evaluation/phase12/x6_quarterly_audit_v1.json again and compares the bytes.
--write reads such a sample without `expected` on standard input and writes that file; it never overwrites.

A quarter is a UTC calendar quarter by the ledger's time, start included, end excluded. The tool draws again from each
row's draw value. X5 is listed apart and never counts as X6. Each command prints one JSON object. The application's
settings, from the process environment or a settings file, do not change the result. Only DATABASE_URL and
TEST_DATABASE_URL are read, and a target that is not disposable is refused before anything else (phase12_harness_db.py).

States, the first that fits:
  refused        no reviewer is admitted, an input names another environment, or an input is unreadable; no numbers
  failed         `problems` is not empty
  no_draw        the ledger was never scanned; x6 and x5 then hold the gap never_scanned instead of numbers
  nothing_drawn  no X6 draw in the quarter
  open           an X6 review is not closed, or was closed without a round
  covered        each X6 delivery stands there once, and an independent reviewer closed each review

Problem codes:
  other_environment_or_quarter         snapshot or statement differs from the options
  reviewer_pool_unstaffed              outside development and reviewer_admitted is false
  time_in_the_future                   any time after the clock
  quarter_not_over                     exported_utc before the quarter's end
  ledger_check_failed                  status not ok, first_seq not 1, or records not last_seq
  ledger_check_too_short               ledger_check.last_seq is below ledger.last_seq or draw.scanned_to_seq
  empty_quarter_with_records           gap no_records beside a class count or delivery
  quarter_cut_at_the_start             before_utc lies inside the quarter or after exported_utc, is null although first_seq
                                       is above 1, or is a time although first_seq is 1
  quarter_cut_at_the_end               after_utc lies inside the quarter or after exported_utc, is null although
                                       ledger_check.last_seq is above last_seq, or is a time although both are equal
  class_counts_do_not_sum              sum of classes is not last - first + 1
  considered_count_differs             classes.considered is not the number of rows
  delivery_listed_twice                one seq stands in two rows
  delivery_outside_the_range           a seq lies outside first_seq to last_seq
  delivery_outside_the_quarter         a delivered_utc lies outside the quarter
  unknown_draw_package                 rule or package not shipped with a v3 block, or rows without a package
  draw_rates_changed                   the packages in draw.packages differ in draw_rate or x5_rate
  deliveries_not_scanned               draw.scanned_to_seq is below ledger.last_seq, or classes.not_scanned is above 0
  draw_differs_from_the_rule           drawn of a row is not the result of drawing again
  draw_counts_differ                   draw.counts differ from the rows drawn again, or rows stand beside never_scanned
  reviews_do_not_match_the_draw        not one row for each X6
  deliveries_without_a_record          non_auditable.lost_records is above 0
  exported_too_early                   non_auditable.pending is above 0
  records_differ_from_their_tree       the computed tree of the folder is not --records-tree
  releases_do_not_match_the_records    releases does not name each record of the quarter exactly once, a release has no
                                       author or no approver, or stated_utc is before one of them
  person_listed_twice                  one key stands twice in people
  reviewer_not_shown                   the key of a round is the gap erased, or is not in people
  reviewer_not_independent             a reviewer has the kind model, or is an author or approver in releases
  reviewer_kind_not_admitted           a reviewer's kind is neither the admitted one nor model: synthetic in development,
                                       person elsewhere
  reviewer_role_missing                role is not reviewer
  one_reviewer_in_two_rounds           one key stands in two rounds of the same review
  review_time_impossible               adjudicated_utc before delivered_utc, before the round above it, or after exported_utc

Limits: two keys are not two people. A false export that agrees with itself stays unseen. The draw value is a
public hash of the response id, so whoever holds that id can find its row: keep real snapshots outside the repository and
delete them on the date set for them. Smoke and probe answers are among the considered deliveries and are not told apart.

Exit codes: 0 covered, or the sample is as its sources give it; 1 everything else that could be judged; 2 wrong
arguments, an unreadable input (`input: <part>.<field>`, never a value) or a closed output.
"""

import argparse
from collections import Counter
from datetime import UTC, datetime
import hashlib
import os
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from phase12_harness_db import prepare_or_exit
    prepare_or_exit()

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

if __package__:
    from . import phase12_packet as packet, rollback_by_digest
else:
    import phase12_packet as packet
    import rollback_by_digest

try:
    from app.core.config import Settings
    if __name__ == "__main__":
        # app.core.db builds the application's settings when it is imported. This tool needs none of them, so no variable
        # and no settings file may change or stop it. Only the database address stays, as prepare_or_exit left it.
        Settings.model_config["env_file"] = None
        for name in [name for name in os.environ if name.lower() in Settings.model_fields and name != "DATABASE_URL"]:
            del os.environ[name]
    from app.core import config_package
    from app.core.reviewer_access import REVIEWER_ROLE, reviewer_admitted
    from app.services.v3.rules import DRAW_RULE
except Exception:  # noqa: BLE001 - its text can hold a setting's value
    if __name__ != "__main__":
        raise
    Settings = None  # package_facts then says that the settings are unreadable

SAMPLE = REPO_ROOT / "docs" / "evaluation" / "phase12" / "x6_quarterly_audit_v1.json"
REPORT, SAMPLE_REPORT = "qcai-x6-quarterly-audit", "qcai-x6-audit-sample"
ENVIRONMENTS = ("development", "staging", "preview", "production")
QUARTER = re.compile(r"(20[0-9]{2})-Q([1-4])")
PERSON = re.compile(r"p-[0-9a-f]{32}")
AUTHOR = re.compile(r"agent|p-[0-9a-f]{32}")
DRAW_VALUE = re.compile(r"[0-9a-f]{16}")
PLAIN = re.compile(r"[ -~]{1,200}")
MAX_ROUNDS = 3  # of app.services.v3.rules; a constant here, so that a reader works when the application does not load
CLASSES = ("considered", "not_drawn_di190", "shadow", "not_scanned", "other_quarter")
NON_AUDITABLE = ("tutor_turns", "qa_before_ledger", "ledger_disabled", "lost_records", "pending")
NOT_DRAWN_TEXT = "delivered, not drawn (DI-190)"
X5_TEXT = "listed apart, not counted as X6; plan L2708 is open"
COVERAGE_TEXT = "The draw covers the considered deliveries only."
UNSTAFFED = "UNSTAFFED (D-18)"


def borders(quarter):
    year, number = (int(part) for part in QUARTER.fullmatch(quarter).groups())
    return datetime(year, 3 * number - 2, 1, tzinfo=UTC), datetime(year + number // 4, 3 * number % 12 + 1, 1, tzinfo=UTC)


# ---------------------------------------------------------------------------------------------------------- inputs


class Times(dict):
    """Each time of the inputs by its text, so that a later comparison reads it only once."""

    def read(self, value, place):
        self[packet.text(value, packet.SECOND, place)] = packet.moment(value, place)


def _heading(value, part, times, when):
    packet.word(value["environment"], ENVIRONMENTS, f"{part}.environment")
    packet.text(value["quarter"], QUARTER, f"{part}.quarter")
    times.read(value[when], f"{part}.{when}")


def _counts(value, names, place):
    packet.keys(value, names, place)
    for name in names:
        packet.count(value[name], f"{place}.{name}")


def _ledger(value, times):
    place = "snapshot.ledger"
    if packet.gap(value, ("no_records",), place):
        return
    packet.keys(value, ("first_seq", "last_seq", "before_utc", "after_utc"), place)
    first = packet.count(value["first_seq"], f"{place}.first_seq", minimum=1)
    packet.count(value["last_seq"], f"{place}.last_seq", minimum=first)
    for name in ("before_utc", "after_utc"):
        if value[name] is not None:
            times.read(value[name], f"{place}.{name}")


def _draw(value):
    place = "snapshot.draw"
    if packet.gap(value, ("never_scanned",), place):
        return
    packet.keys(value, ("rule", "packages", "scanned_to_seq", "counts"), place)
    packet.text(value["rule"], PLAIN, f"{place}.rule")
    names = [packet.text(name, packet.SHA256, f"{place}.packages") for name in packet.items(value["packages"], f"{place}.packages")]
    packet.need(len(set(names)) == len(names), f"{place}.packages")
    packet.count(value["scanned_to_seq"], f"{place}.scanned_to_seq")
    _counts(value["counts"], ("considered", "x6", "x5"), f"{place}.counts")


def _reviews(rows, times):
    place = "snapshot.reviews"
    for row in packet.items(rows, place):
        packet.keys(row, ("seq", "state", "rounds"), place)
        packet.count(row["seq"], f"{place}.seq", minimum=1)
        packet.word(row["state"], ("closed", "open", "not_reviewable"), f"{place}.state")
        # The queue counts its rounds from 1 without a gap. An erased reviewer leaves the round in place.
        for number, item in enumerate(packet.items(row["rounds"], f"{place}.rounds"), start=1):
            packet.keys(item, ("round", "reviewer", "adjudicated_utc"), f"{place}.rounds")
            packet.need(packet.count(item["round"], f"{place}.rounds.round") == number <= MAX_ROUNDS, f"{place}.rounds.round")
            if not packet.gap(item["reviewer"], ("erased",), f"{place}.rounds.reviewer"):
                packet.text(item["reviewer"], PERSON, f"{place}.rounds.reviewer")
            times.read(item["adjudicated_utc"], f"{place}.rounds.adjudicated_utc")


def read_snapshot(value, times):
    packet.envelope(value, "qcai-x6-audit-snapshot", (
        "environment", "quarter", "exported_utc", "ledger", "ledger_check", "draw", "classes", "non_auditable", "deliveries", "reviews"), "snapshot")
    _heading(value, "snapshot", times, "exported_utc")
    _ledger(value["ledger"], times)
    check, place = value["ledger_check"], "snapshot.ledger_check"
    packet.keys(check, ("status", "records", "first_seq", "last_seq", "head_hash"), place)
    packet.word(check["status"], ("ok", "broken"), f"{place}.status")
    for name in ("records", "first_seq", "last_seq"):
        packet.count(check[name], f"{place}.{name}", minimum=1)
    packet.text(check["head_hash"], packet.SHA256, f"{place}.head_hash")
    _draw(value["draw"])
    _counts(value["classes"], CLASSES, "snapshot.classes")
    _counts(value["non_auditable"], NON_AUDITABLE, "snapshot.non_auditable")
    place = "snapshot.deliveries"
    for row in packet.items(value["deliveries"], place):
        packet.keys(row, ("seq", "delivered_utc", "draw_value", "x5_active", "drawn", "decision"), place)
        packet.count(row["seq"], f"{place}.seq", minimum=1)
        times.read(row["delivered_utc"], f"{place}.delivered_utc")
        packet.text(row["draw_value"], DRAW_VALUE, f"{place}.draw_value")
        packet.flag(row["x5_active"], f"{place}.x5_active")
        if row["drawn"] is not None:
            packet.word(row["drawn"], ("X5", "X6"), f"{place}.drawn")
        packet.word(row["decision"], ("answer", "abstain"), f"{place}.decision")
    _reviews(value["reviews"], times)
    return value


def read_statement(value, times):
    packet.envelope(value, "qcai-x6-audit-statement", ("environment", "quarter", "stated_utc", "people", "releases"), "statement")
    _heading(value, "statement", times, "stated_utc")
    place = "statement.people"
    for row in packet.items(value["people"], place):
        packet.keys(row, ("person", "role", "kind"), place)
        packet.text(row["person"], PERSON, f"{place}.person")
        packet.text(row["role"], PLAIN, f"{place}.role")
        packet.word(row["kind"], ("synthetic", "person", "model"), f"{place}.kind")
    place = "statement.releases"
    for row in packet.items(value["releases"], place):
        packet.keys(row, ("record", "authors", "approvers"), place)
        packet.text(row["record"], PLAIN, f"{place}.record")
        for name, pattern in (("authors", AUTHOR), ("approvers", PERSON)):
            for key in packet.items(row[name], f"{place}.{name}"):
                packet.text(key, pattern, f"{place}.{name}")
    return value


def record_folder(folder):
    """The bytes of each file of the records folder. It is flat, so a folder or a link inside it is refused."""
    try:
        paths = list(folder.iterdir())
        packet.need(not any(path.is_symlink() for path in paths), "records")
    except OSError:
        raise packet.Unreadable("records") from None
    return {path.name: packet.read_file(path, "records") for path in paths}


def records_tree(files):
    """The Git tree id of a flat folder, with the LF line ends that Git stores."""
    def object_id(kind, data):
        return hashlib.sha1(kind + b" %d\0" % len(data) + data, usedforsecurity=False)

    names = sorted((name.encode("utf-8"), data) for name, data in files.items())
    return object_id(b"tree", b"".join(
        b"100644 " + name + b"\0" + object_id(b"blob", data.replace(b"\r\n", b"\n")).digest() for name, data in names)).hexdigest()


def releases_of(files, times):
    """The recorded time of each deployment record, splits included. A refused attempt released nothing, and a freeze
    clearance is no deployment record."""
    found = {}
    for name, data in files.items():
        if not name.endswith(".json"):
            continue
        record = packet.decode(data, "records")
        packet.need(isinstance(record, dict), "records")
        try:
            kind = rollback_by_digest.record_kind(name, record)
        except rollback_by_digest.RollbackRefused:
            raise packet.Unreadable("records.kind") from None
        times.read(record.get("recorded_utc"), "records.recorded_utc")
        if kind == "deployment":
            found[name] = times[record["recorded_utc"]]
    return found


def package_facts(environment):
    """What the checkout says: its package's v3 block, whether a reviewer is admitted, and the v3 block of each shipped
    package. No environment variable can choose another package."""
    packet.need(Settings is not None, "settings")
    try:
        settings = Settings(_env_file=None, environment=environment, config_package_path=None, enforce_corpus_governance=True)
        folder = config_package.DEFAULT_PACKAGE_PATH.parent
        packages = [config_package.load_config_package(path, governed=True) for path in sorted(folder.glob("v*.json"))]
        shipped = {package.sha256: package.v3 for package in packages if package.v3 is not None}
        return config_package.get_config_package(settings).v3, reviewer_admitted(settings), shipped
    except (ValueError, config_package.ConfigPackageError):
        raise packet.Unreadable("settings") from None


# ------------------------------------------------------------------------------------------------------- judgement


class Problems(list):
    def check(self, holds, code):
        if not holds:
            self.append(code)
        return bool(holds)


def draw_again(row, base, elevated):
    """The rule of app/services/v3/draw.py, from the exported draw value instead of the response id."""
    value = int(row["draw_value"], 16)
    if value * base.denominator < base.numerator * 2**64:
        return "X6"
    if row["x5_active"] and value * elevated.denominator < elevated.numerator * 2**64:
        return "X5"
    return None


def _check_ledger(problems, snapshot, inside, times):
    ledger, check, classes, rows = (snapshot[name] for name in ("ledger", "ledger_check", "classes", "deliveries"))
    seqs = [row["seq"] for row in rows]
    empty = "not_measured" in ledger
    first, last = (None, 0) if empty else (ledger["first_seq"], ledger["last_seq"])
    exported = times[snapshot["exported_utc"]]
    problems.check(check["status"] == "ok" and check["first_seq"] == 1 and check["records"] == check["last_seq"], "ledger_check_failed")
    problems.check(check["last_seq"] >= max(last, snapshot["draw"].get("scanned_to_seq", 0)), "ledger_check_too_short")
    problems.check(not empty or not (any(classes.values()) or rows), "empty_quarter_with_records")
    if not empty:
        before, after = ledger["before_utc"], ledger["after_utc"]
        problems.check(first == 1 if before is None else first > 1 and not inside(times[before]) and times[before] <= exported,
                       "quarter_cut_at_the_start")
        problems.check(check["last_seq"] <= last if after is None
                       else check["last_seq"] != last and not inside(times[after]) and times[after] <= exported,
                       "quarter_cut_at_the_end")
        problems.check(sum(classes.values()) == last - first + 1, "class_counts_do_not_sum")
    problems.check(classes["considered"] == len(rows), "considered_count_differs")
    problems.check(len(set(seqs)) == len(seqs), "delivery_listed_twice")
    problems.check(empty or all(first <= seq <= last for seq in seqs), "delivery_outside_the_range")
    problems.check(all(inside(times[row["delivered_utc"]]) for row in rows), "delivery_outside_the_quarter")


def _check_draw(problems, snapshot, own, shipped):
    """The two rates, and the X6 and X5 rows as drawn again."""
    ledger, draw, classes, rows = (snapshot[name] for name in ("ledger", "draw", "classes", "deliveries"))
    scanned = "not_measured" not in draw
    rates = {(own.draw_rate, own.x5_rate)}
    if scanned:
        known = {(shipped[name].draw_rate, shipped[name].x5_rate) for name in draw["packages"] if name in shipped}
        problems.check(draw["rule"] == DRAW_RULE and set(draw["packages"]) <= set(shipped) and (draw["packages"] or not rows), "unknown_draw_package")
        problems.check(len(known) < 2, "draw_rates_changed")
        rates = known or rates
        problems.check(draw["scanned_to_seq"] >= ledger.get("last_seq", 0) and classes["not_scanned"] == 0, "deliveries_not_scanned")
    rates = min(rates)
    drawn = [draw_again(row, *rates) for row in rows]
    x6, x5 = ([row for row, name in zip(rows, drawn, strict=True) if name == wanted] for wanted in ("X6", "X5"))
    problems.check(all(row["drawn"] == name for row, name in zip(rows, drawn, strict=True)), "draw_differs_from_the_rule")
    problems.check(draw["counts"] == {"considered": len(rows), "x6": len(x6), "x5": len(x5)} if scanned else not rows, "draw_counts_differ")
    reviewed = Counter(row["seq"] for row in snapshot["reviews"])
    problems.check(reviewed == Counter({row["seq"] for row in x6}), "reviews_do_not_match_the_draw")
    return rates[0], x6, x5


def _check_reviewers(problems, snapshot, statement, times, *, wanted_kind, releases_shown):
    """The three words that the report says about the reviewers."""
    people, releases = statement["people"], statement["releases"]
    rows_of = {}
    for row in people:
        rows_of.setdefault(row["person"], []).append(row)
    rounds = [(review["seq"], item) for review in snapshot["reviews"] for item in review["rounds"]]
    keys = {item["reviewer"] if isinstance(item["reviewer"], str) else None for _, item in rounds}
    reviewers = [row for key in keys for row in rows_of.get(key, ())]
    involved = {key for row in releases for key in (*row["authors"], *row["approvers"])}
    delivered = {row["seq"]: times[row["delivered_utc"]] for row in snapshot["deliveries"]}
    exported = times[snapshot["exported_utc"]]

    problems.check(len(rows_of) == len(people), "person_listed_twice")
    shown = problems.check(keys <= set(rows_of), "reviewer_not_shown") and bool(keys)
    independent = problems.check(not keys & involved and all(row["kind"] != "model" for row in reviewers), "reviewer_not_independent")
    kind = problems.check(all(row["kind"] in (wanted_kind, "model") for row in reviewers), "reviewer_kind_not_admitted")
    role = problems.check(all(row["role"] == REVIEWER_ROLE for row in reviewers), "reviewer_role_missing")
    given = [[item["reviewer"] for item in review["rounds"] if isinstance(item["reviewer"], str)] for review in snapshot["reviews"]]
    once = problems.check(all(len(set(keys_of)) == len(keys_of) for keys_of in given), "one_reviewer_in_two_rounds")
    judged = [(delivered.get(seq), times[item["adjudicated_utc"]]) for seq, item in rounds]
    orders = [[times[item["adjudicated_utc"]] for item in review["rounds"]] for review in snapshot["reviews"]]
    problems.check(all(when <= exported and (start is None or start <= when) for start, when in judged)
                   and all(order == sorted(order) for order in orders), "review_time_impossible")
    # Without the whole list of releases nobody knows that a reviewer is not among their authors and approvers.
    proven = shown and releases_shown
    return {"auditor_role": REVIEWER_ROLE if shown and role else None,
            "independence": "NOT INDEPENDENT" if not independent else "INDEPENDENT" if proven else "NOT SHOWN",
            "passed": proven and independent and kind and role and once}


def audit(snapshot, statement, files, tree, *, environment, quarter, now):
    """The exit code and the report over inputs as read from JSON; an unreadable part raises packet.Unreadable."""
    times = Times()
    read_snapshot(snapshot, times)
    read_statement(statement, times)
    recorded = releases_of(files, times)
    own, admitted, shipped = package_facts(environment)
    start, end = borders(quarter)

    def inside(when):
        return start <= when < end

    head = {"report": REPORT, "format_version": 1, "environment": environment, "quarter": quarter}
    problems = Problems()
    problems.check(all((part["environment"], part["quarter"]) == (environment, quarter) for part in (snapshot, statement)), "other_environment_or_quarter")
    problems.check(admitted, "reviewer_pool_unstaffed")
    if not admitted or any(part["environment"] != environment for part in (snapshot, statement)):
        return 1, {**head, "state": "refused", "problems": problems}

    problems.check(all(when <= now for when in times.values()), "time_in_the_future")
    problems.check(times[snapshot["exported_utc"]] >= end, "quarter_not_over")
    _check_ledger(problems, snapshot, inside, times)
    rate, x6, x5 = _check_draw(problems, snapshot, own, shipped)
    lost = snapshot["non_auditable"]
    problems.check(lost["lost_records"] == 0, "deliveries_without_a_record")
    problems.check(lost["pending"] == 0, "exported_too_early")
    same_tree = problems.check(records_tree(files) == tree, "records_differ_from_their_tree")
    releases = statement["releases"]
    released = {name: when for name, when in recorded.items() if inside(when)}
    named = (Counter(row["record"] for row in releases) == Counter(list(released))
             and all(when <= times[statement["stated_utc"]] for when in released.values()))
    named = problems.check(named and all(row["authors"] and row["approvers"] for row in releases), "releases_do_not_match_the_records")
    kind = "synthetic" if environment == "development" else "person"
    words = _check_reviewers(problems, snapshot, statement, times, wanted_kind=kind, releases_shown=same_tree and named)

    closed = sum(row["state"] == "closed" and bool(row["rounds"]) for row in snapshot["reviews"])
    blocked = sum(row["state"] == "not_reviewable" for row in snapshot["reviews"])
    draw, classes, count = snapshot["draw"], snapshot["classes"], len(snapshot["deliveries"])
    unscanned = "not_measured" in draw
    state = ("failed" if problems else "no_draw" if unscanned else "nothing_drawn" if not x6
             else "open" if closed < len(x6) else "covered")
    x6_part = {"rate": f"{rate.numerator}/{rate.denominator}", "drawn": len(x6), "share": f"{len(x6)}/{count}",
               "decisions": {name: sum(row["decision"] == name for row in x6) for name in ("answer", "abstain")},
               "closed": closed, "open": len(snapshot["reviews"]) - closed - blocked, "not_reviewable": blocked,
               "seqs": [row["seq"] for row in x6]}
    x5_part = {"drawn": len(x5), "seqs": [row["seq"] for row in x5], "text": X5_TEXT}
    if unscanned:  # a draw that never ran drew nothing; it did not draw zero
        x6_part = x5_part = draw
    return int(state != "covered"), {
        **head, "from_utc": packet.stamp(start), "until_utc": packet.stamp(end),
        "snapshot_sha256": config_package.canonical_sha256(snapshot), "statement_sha256": config_package.canonical_sha256(statement),
        "packages": [] if unscanned else draw["packages"], "evidence": "synthetic" if environment == "development" else environment,
        "state": state, "problems": problems, "auditor_role": words["auditor_role"],
        "independence": UNSTAFFED if own.reviewer_pool == "unstaffed" else words["independence"],
        "reviewer_check": {"kind": kind, "passed": words["passed"]}, "considered": classes["considered"],
        "not_drawn": {"count": classes["not_drawn_di190"], "text": NOT_DRAWN_TEXT},
        "not_deliveries": {"shadow": classes["shadow"], "other_quarter": classes["other_quarter"]}, "non_auditable": lost,
        "x6": x6_part, "x5": x5_part,
        "text": COVERAGE_TEXT, "promotion_authorized": False}


# ------------------------------------------------------------------------------------------------ committed sample


def sample_bytes(value):
    """The sample file made from its own clock and inputs."""
    packet.envelope(value, SAMPLE_REPORT, ("now_utc", "inputs"), "sample")
    now, inputs = packet.moment(value["now_utc"], "sample.now_utc"), value["inputs"]
    packet.keys(inputs, ("snapshot", "statement", "records", "records_tree"), "sample.inputs")
    records = inputs["records"]
    packet.need(isinstance(records, dict) and all(isinstance(text, str) for text in records.values()), "sample.inputs.records")
    packet.text(inputs["records_tree"], packet.COMMIT, "sample.inputs.records_tree")
    snapshot = read_snapshot(inputs["snapshot"], Times())
    _, expected = audit(snapshot, inputs["statement"], {name: text.encode("utf-8") for name, text in records.items()}, inputs["records_tree"],
                        environment=snapshot["environment"], quarter=snapshot["quarter"], now=now)
    return packet.dump({**value, "expected": expected})


def check_sample():
    value = packet.decode(packet.read_file(SAMPLE, "sample"), "sample")
    packet.envelope(value, SAMPLE_REPORT, ("now_utc", "inputs", "expected"), "sample")
    packet.check_file(SAMPLE, sample_bytes({name: part for name, part in value.items() if name != "expected"}))


def write_sample():
    packet.write_file(SAMPLE, sample_bytes(packet.decode(packet.read_stdin("sample"), "sample")))


# --------------------------------------------------------------------------------------------------------- command


def _form(pattern, meaning):
    def read(value):
        if not pattern.fullmatch(value):
            raise argparse.ArgumentTypeError(f"expected {meaning}")
        return value
    return read


def arguments(argv):
    parser = packet.Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="make the committed sample again and compare it")
    parser.add_argument("--write", action="store_true", help="write the committed sample from its inputs on standard input")
    options = [
        parser.add_argument("--environment", type=_form(re.compile("|".join(ENVIRONMENTS)), "one of " + ", ".join(ENVIRONMENTS)),
                            help="the environment of the snapshot; it has no default"),
        parser.add_argument("--quarter", type=_form(QUARTER, "YYYY-Q1 to YYYY-Q4"), help="a UTC calendar quarter, for example 2027-Q1"),
        parser.add_argument("--statement", type=Path, help="the owner's statement of people and releases"),
        parser.add_argument("--records", type=Path, help="a copy of the folder deploy/records"),
        parser.add_argument("--records-tree", type=_form(packet.COMMIT, "a Git tree id"), help="the trusted Git tree id of that folder")]
    valued = [option.option_strings[0] for option in options]
    args = parser.parse_args(argv)
    given = [getattr(args, option.dest) is not None for option in options]
    if args.check + args.write + any(given) != 1 or (any(given) and not all(given)):
        parser.wrong("give --check, --write, or all of " + ", ".join(valued))
    return args


def main(argv=None):
    args = arguments(argv)
    if args.check or args.write:
        head = {"report": SAMPLE_REPORT, "format_version": 1}

        def work():
            try:
                (check_sample if args.check else write_sample)()
            except packet.Refused as refused:
                return 1, {**head, "state": "refused", "problems": [str(refused)]}
            return 0, {**head, "problems": []}
    else:
        head = {"report": REPORT, "format_version": 1, "environment": args.environment, "quarter": args.quarter}

        def work():
            statement = packet.decode(packet.read_file(args.statement, "statement"), "statement")
            snapshot = packet.decode(packet.read_stdin("snapshot"), "snapshot")
            return audit(snapshot, statement, record_folder(args.records), args.records_tree,
                         environment=args.environment, quarter=args.quarter, now=packet.now())
    return packet.finish(work, head={**head, "state": "refused"}, unreadable=2)


if __name__ == "__main__":
    raise SystemExit(main())
