"""PD-264 requires an unbroken, unchanged incumbent history and additive upgrades in the window."""

from pathlib import Path

import pytest


def _revision(revision, parent, upgrade="pass", downgrade="pass"):
    return (
        "from alembic import op\nimport sqlalchemy as sa\n"
        f"revision = {revision!r}\ndown_revision = {parent!r}\nbranch_labels = None\ndepends_on = None\n"
        f"def upgrade():\n    {upgrade}\ndef downgrade():\n    {downgrade}\n"
    )


def _check(steps, *, old=None, files=None, incumbent="a", candidate=None):
    from app.services.rollout.schema_window import check_schema_window, history_fingerprint

    old = old if old is not None else {"a.py": _revision("a", None)}
    tree = dict(old)
    parent = incumbent
    for name, operation in steps:
        tree[name + ".py"] = _revision(name, parent, operation, 'op.drop_table("new_table")')
        parent = name
    if files:
        tree.update(files)
    return check_schema_window(tree, incumbent=incumbent, incumbent_fingerprint=history_fingerprint(old)["sha256"],
                               candidate=candidate or parent)


def test_phase12_schema_checks_every_upgrade_in_order_and_ignores_downgrades():
    result = _check([("b", 'op.create_table("new_table", sa.Column("id", sa.Integer(), primary_key=True))'),
                     ("c", 'op.add_column("existing", sa.Column("extra", sa.String(32), nullable=True))'),
                     ("d", 'op.create_index("ix_extra", "existing", ["extra"], unique=False)')])
    assert result["problems"] == [] and result["checked_revisions"] == ["b", "c", "d"]
    assert result["promotion_authorized"] is False


@pytest.mark.parametrize("column", [
    'sa.Column("n", sa.Integer)', 'sa.Column("n", sa.Integer, nullable=False, server_default="0")',
    'sa.Column("n", sa.Integer(), nullable=False, server_default=sa.text("0"))',
])
def test_phase12_nullable_additions_and_nonnull_with_a_literal_server_default_are_expand_only(column):
    assert not _check([("b", f'op.add_column("existing", {column})')])["problems"]


@pytest.mark.parametrize("operation", [
    'op.drop_table("old")', 'op.drop_column("old", "x")', 'op.rename_table("old", "new")',
    'op.alter_column("old", "x", new_column_name="y")', 'op.alter_column("old", "s", type_=sa.String(4))',
    'op.add_column("old", sa.Column("x", sa.Integer, nullable=False))',
    'op.add_column("old", sa.Column("x", sa.Integer, nullable=False, default=0))',
    'op.add_column("old", sa.Column("x", sa.Integer, nullable=False, server_default=None))',
    'op.add_column("old", sa.Column("x", sa.Integer, nullable=False, server_default=sa.text("NULL")))',
    'op.add_column("old", sa.Column("x", sa.SmallInteger, nullable=False, server_default="32768"))',
    'op.add_column("old", sa.Column("x", sa.Integer, nullable=False, server_default="not-a-number"))',
    'op.add_column("old", sa.Column("x", sa.String(2), nullable=False, server_default="long"))',
    'op.add_column("old", sa.Column("x", sa.Integer, unique=True))',
    'op.create_index("unique_x", "old", ["x"], unique=True)', 'op.execute("SELECT 1")',
    'prepare_schema()', 'if False:\n        op.drop_table("old")',
])
def test_phase12_a_contraction_or_unclassified_statement_anywhere_in_the_window_refuses_canary(operation):
    result = _check([("b", operation), ("c", "pass")])
    assert result["problems"] and "b" in result["problems"][0]
    assert not result["promotion_authorized"]


@pytest.mark.parametrize("files,candidate", [
    ({"other.py": _revision("a", None)}, "a"), ({"b.py": _revision("b", "absent")}, "b"),
    ({"b.py": _revision("b", "c"), "c.py": _revision("c", "b")}, "c"),
    ({"b.py": _revision("b", "a"), "c.py": _revision("c", "a")}, "c"),
    ({"b.py": _revision("b", ("a", "x"))}, "b"),
    ({"b.py": _revision("b","a").replace("depends_on = None","depends_on = 'x'")}, "b"),
    ({"b.py": _revision("b","a") + "revision = 'c'\n"}, "c"),
    ({"b.py": _revision("b","a")}, "a"), ({}, "unknown"),
])
def test_phase12_incomplete_or_ambiguous_migration_history_refuses(files, candidate):
    assert _check([], files=files, candidate=candidate)["problems"]


def test_phase12_even_an_empty_window_requires_the_incumbent_script_bytes():
    old = {"a.py": _revision("a", None, 'op.drop_table("historic")')}
    assert _check([], old=old)["problems"] == []
    assert _check([], old=old, files={"a.py": old["a.py"].replace("historic", "different")})["problems"]
    assert not _check([], old=old, files={"a.py": old["a.py"].replace("\n", "\r\n")})["problems"]


def test_phase12_an_unclassified_module_body_or_rebound_import_refuses():
    source = _revision("b", "a", 'op.create_table("t", sa.Column("n", sa.Integer()))')
    for addition in ("prepare_schema()", "op = other", "from another_module import op"):
        assert _check([], candidate="b", files={"b.py": source + addition + "\n"})["problems"]


@pytest.mark.parametrize("declaration", ["from alembic import op", "import sqlalchemy as sa"])
def test_additive_migration_requires_the_imports_used_by_its_upgrade(declaration):
    source = _revision("b", "a", 'op.create_table("t", sa.Column("n", sa.Integer()))')
    assert not _check([], candidate="b", files={"b.py": source})["problems"]
    assert _check([], candidate="b", files={"b.py": source.replace(declaration + "\n", "")})["problems"]


def test_phase12_schema_cli_reads_the_real_graph_and_refuses_an_unpinned_incumbent(capsys):
    import json
    from scripts import check_schema_window as checker
    from app.services.ledger import SCHEMA_REVISION
    from test_cloud_write_gate import imported_process_uses

    assert checker.main(["fingerprint"]) == 0
    pin = json.loads(capsys.readouterr().out)
    assert pin["head"] == SCHEMA_REVISION
    args = ["check", "--incumbent-head", pin["head"], "--candidate-head", pin["head"], "--incumbent-fingerprint"]
    assert checker.main([*args, pin["sha256"]]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["checked_revisions"] == [] and not result["problems"]
    assert checker.main([*args, "0" * 64]) == 1
    assert json.loads(capsys.readouterr().out)["problems"]
    path = Path(checker.__file__)
    assert imported_process_uses(path.name, path.read_text(encoding="utf-8"), path=path) == []


@pytest.mark.parametrize("case", ["expand", "contract-in-middle", "bad-candidate-pin", "wrong-incumbent-pin", "bad-build"])
def test_phase12_canary_stage_checks_release_fingerprints_and_recomputes_the_interval(case, monkeypatch, capsys):
    from io import StringIO
    import json
    import sys
    from app.services.rollout.schema_window import history_fingerprint
    from scripts import rollout_stage
    from test_phase12_stage_build import _packet, phase11

    old = {"a.py": _revision("a", None)}
    step = 'op.create_index("ix_n", "old", ["n"])' if case != "contract-in-middle" else 'op.drop_column("old", "n")'
    new = {**old, "b.py": _revision("b", "a", step), "c.py": _revision("c", "b")}
    old_pin = "0"*64 if case == "wrong-incumbent-pin" else history_fingerprint(old)["sha256"]
    new_pin = "0"*64 if case == "bad-candidate-pin" else history_fingerprint(new)["sha256"]
    packet = _packet("qcai-api")
    packet["schema_window"] = {"compatible": True}  # A supplied summary does not prove a migration.
    if case == "bad-build":
        packet["run"]["conclusion"] = "failure"
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(packet)))
    monkeypatch.setattr(rollout_stage, "read_migrations", lambda directory: new)
    status = rollout_stage.main(["--check-canary-schema", "--service", "qcai-api", "--revision", "qcai-api-00001-new",
        "--digest", phase11.DIGEST, "--commit", phase11.COMMIT, "--repository", phase11.REPOSITORY,
        "--incumbent-head", "a", "--incumbent-fingerprint", old_pin, "--candidate-head", "c", "--candidate-fingerprint", new_pin])
    result = json.loads(capsys.readouterr().out)
    assert result["conditions"][-1] == "schema_window" and not result["promotion_authorized"]
    if case == "expand":
        assert status == 0 and result["checked_revisions"] == ["b", "c"] and not result["problems"]
    else:
        assert status == 1 and result["problems"]


@pytest.fixture
def receipt_window(tmp_path):
    from hashlib import sha256
    from shutil import copyfile
    from app.services.rollout import schema_window as window
    from scripts.check_schema_window import API_ROOT, migration_sources

    versions = tmp_path / "alembic" / "versions"
    versions.mkdir(parents=True)
    revision = "20261226_project_submission"
    sources = migration_sources()
    # Keep this exact interval even after a later release adds a migration.
    chain = window._chain(sources)
    end = [step.name for step in chain].index(revision)
    prefix = {step.digest for step in chain[:end + 1]}
    for name, source in sources.items():
        if sha256(source.encode()).hexdigest() in prefix:
            (versions / name).write_text(source, encoding="utf-8")
    assert len(list(versions.iterdir())) == len(prefix)
    for path in ("app/core/project_submission_schema_v1.py", "app/services/rollout/project_submission_expansion_v1.json"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        copyfile(API_ROOT / path, tmp_path / path)
    return versions


def _receipt_pins(versions):
    from app.services.rollout.schema_window import history_fingerprint, read_migrations

    new = read_migrations(versions)
    previous = history_fingerprint({k: v for k, v in new.items() if k != "20261226_project_submission.py"})
    pin = history_fingerprint(new)
    return dict(incumbent=previous["head"], incumbent_fingerprint=previous["sha256"],
                candidate=pin["head"], candidate_fingerprint=pin["sha256"])


@pytest.mark.parametrize("change", ["revision", "safe-body", "parent", "prefix", "extra", "earlier", "wrong-pin"])
def test_receipt_expansion_requires_the_one_reviewed_transition(receipt_window, change):
    from app.services.rollout.schema_window import check_schema_window, history_fingerprint, read_migrations

    pins = _receipt_pins(receipt_window)
    old, new = pins["incumbent"], pins["candidate"]
    files = read_migrations(receipt_window)
    name = new + ".py"
    if change == "revision":
        files[name] += "\n# changed\n"
    elif change == "safe-body":
        files[name] = _revision(new, old)
    elif change == "parent":
        files[name] = files[name].replace(old, "other")
        files[old + ".py"] = files[old + ".py"].replace(old, "other")
    elif change == "prefix":
        files[old + ".py"] += "\n# changed\n"
    elif change == "extra":
        files["extra.py"] = _revision("extra", new)
    elif change == "wrong-pin":
        pins["candidate_fingerprint"] = "f" * 64
    if change != "wrong-pin":
        # Supply genuine recomputed pins for the changed history. The pair itself is still wrong.
        previous = history_fingerprint({k: v for k, v in files.items()
                                        if k not in {name, "extra.py"} and not (change == "earlier" and k == old + ".py")})
        pin = history_fingerprint(files)
        pins.update(incumbent=previous["head"], incumbent_fingerprint=previous["sha256"],
                    candidate=pin["head"], candidate_fingerprint=pin["sha256"])
    assert check_schema_window(files, **pins)["problems"]


@pytest.mark.parametrize("case", ["exact", "missing-record", "helper", "self-authorized", "package", "extension"])
def test_receipt_window_agrees_in_cli_admission_and_stage(receipt_window, case, monkeypatch, capsys):
    from hashlib import sha256
    from io import StringIO
    import json
    import sys
    from types import SimpleNamespace

    from app.services.rollout.schema_window import check_schema_window, history_fingerprint, read_migrations
    from scripts import check_schema_window as checker, rollout_plan, rollout_stage
    from test_phase12_admission import _admit, _pair
    from test_phase12_stage_build import _packet, phase11

    root = receipt_window.parents[1]
    record = root / "app/services/rollout/project_submission_expansion_v1.json"
    helper = root / "app/core/project_submission_schema_v1.py"
    pins = _receipt_pins(receipt_window)
    if case == "package":
        package = helper.with_suffix("")
        package.mkdir()
        (package / "__init__.py").write_text("# shadows the source module", encoding="utf-8")
    if case == "extension":
        helper.with_suffix(".abi3.so").touch()
    if case == "missing-record":
        record.rename(record.with_suffix(".absent"))
    if case in {"helper", "self-authorized"}:
        changed = helper.read_text(encoding="utf-8") + "\n# changed\n"
        helper.write_text(changed, encoding="utf-8")
        if case == "self-authorized":
            data = json.loads(record.read_text(encoding="utf-8"))
            data["helper_sha256"] = sha256(changed.encode()).hexdigest()
            record.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    approved = case == "exact"
    for module in (checker, rollout_plan, rollout_stage):
        monkeypatch.setattr(module, "API_ROOT", root)
    args = ["--incumbent-head", pins["incumbent"], "--incumbent-fingerprint", pins["incumbent_fingerprint"],
            "--candidate-head", pins["candidate"]]
    assert checker.main(["check", *args]) == int(not approved)
    cli = json.loads(capsys.readouterr().out)
    assert cli["problems"] == ([] if approved else [
        "20261226_project_submission line 5: unclassified module declaration. "
        "The DI-434 record or its helper app/core/project_submission_schema_v1.py is missing, ambiguous or differs."
    ])
    assert not cli["promotion_authorized"]

    schema = rollout_plan._schema_evidence(SimpleNamespace(incumbent_head=pins["incumbent"], candidate_head=pins["candidate"],
        incumbent_fingerprint=pins["incumbent_fingerprint"], candidate_fingerprint=pins["candidate_fingerprint"]))
    data, scope = _pair()
    answer = _admit(data, scope, schema=schema)
    assert answer.failed_conditions == ([] if approved else ["schema_window"])

    packet = _packet("qcai-api")
    packet["schema_window"] = {"compatible": True}
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(packet)))
    status = rollout_stage.main(["--check-canary-schema", "--service", "qcai-api", "--revision", "qcai-api-00001-new",
        "--digest", phase11.DIGEST, "--commit", phase11.COMMIT, "--repository", phase11.REPOSITORY,
        *args, "--candidate-fingerprint", pins["candidate_fingerprint"]])
    stage = json.loads(capsys.readouterr().out)
    assert status == int(not approved) and stage["problems"] == cli["problems"]
    assert stage["checked_revisions"] == cli["checked_revisions"] == ([pins["candidate"]] if approved else [])
    assert not stage["promotion_authorized"]

    # After promotion, a matching Alembic history must still cover the out-of-line helper.
    pins.update(incumbent=pins["candidate"], incumbent_fingerprint=pins["candidate_fingerprint"])
    assert bool(check_schema_window(read_migrations(receipt_window), **pins)["problems"]) != approved

    # Adding a later revision still uses the normal rule. Its empty window must retain this helper pin.
    files = read_migrations(receipt_window)
    files["later.py"] = _revision("later", pins["candidate"])
    later = history_fingerprint(files)["sha256"]
    pins.update(candidate="later", candidate_fingerprint=later)
    assert bool(check_schema_window(files, **pins)["problems"]) != approved
    pins.update(incumbent="later", incumbent_fingerprint=later)
    assert bool(check_schema_window(files, **pins)["problems"]) != approved
