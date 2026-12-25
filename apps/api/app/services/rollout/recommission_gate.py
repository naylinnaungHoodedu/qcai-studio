"""Offline change detection and evidence requirements for PD-262.

The inputs are the operator's measured pair and verified packages. No field of a
submitted recommission report is used to decide whether a change occurred.
"""

from dataclasses import dataclass
import re
from types import SimpleNamespace

from app.core.config_package import canonical_sha256
from app.gateway.registry import registry_for
from app.services.ranking.models import candidates
from app.services.v2_panel.panel import Panel


ROWS = ("F-1", "F-2", "V-1", "V-3")
MODEL_STEPS = ("pin_behind_flag", "panel_without_generator")
STEPS = (*MODEL_STEPS, "corpus_release", *ROWS)
SHORT_SET = "refused: DI-409"
TUTOR_WARNING = "warning: the Claude tutor's models and prompts are outside this gate (DI-419)"


@dataclass(frozen=True)
class Model:
    adapter_id: str
    kind: str
    provider: str
    model_id: str
    version: str


@dataclass(frozen=True)
class Change(Model):
    from_version: str
    can_pass: bool


@dataclass(frozen=True)
class Requirements:
    changes: tuple[str, ...]
    models: tuple[Change, ...]
    steps: frozenset[str]
    shortfall: bool

    @property
    def needs_golden(self):
        return bool(self.changes)


def generators(package, environment):
    if package.ranking is None:
        return ()
    return tuple(candidates(package, SimpleNamespace(environment=environment)))


class AmbiguousIdentity(ValueError):
    """A report cannot distinguish two models under the same adapter."""


def identities(package, environment):
    """A registry generator is listed twice. A static generator never comes from the registry."""
    named = {}

    def add(adapter, kind, provider, model_id, version):
        if model_id in (None, "none"):
            return
        if adapter in named:
            raise AmbiguousIdentity("ambiguous model identity")
        named[adapter] = Model(adapter, kind, provider, model_id, version or "none")

    registry_generators = {}
    for model in generators(package, environment):
        add(model.adapter_id, "generator", model.provider, model.model_id, model.model_version)
        if model.adapter_id not in package.ranking.static_models:
            registry_generators[model.adapter_id] = (model.provider, model.model_id, model.model_version)
    registry = registry_for(package, SimpleNamespace(environment=environment))
    for member in registry.members:
        if ("generate" in member.capabilities and registry_generators.pop(member.adapter_id, None)
                == (member.provider, member.model_id, member.model_version)):
            continue
        add(member.adapter_id, "registry", member.provider, member.model_id, member.model_version)
    embedding = package.gateway.embeddings if package.gateway else None
    if embedding:
        add("embeddings", "embeddings", embedding.provider, embedding.model_id, embedding.model_version)
    if package.v1:
        add("v1-checker", "v1-checker", "none", package.v1.checker_model_id, None)
    return named


def changed_models(incumbent, candidate, environment):
    """A removed adapter cannot supply evidence. A reused version cannot prove a new model ID."""
    old = identities(incumbent, environment)
    changes = []
    for key, model in sorted(identities(candidate, environment).items()):
        previous = old.get(key)
        # Adding the generator role creates a new ranking candidate even for an existing verifier.
        if model.kind == "generator" and previous and previous.kind != "generator":
            previous = None
        if previous and (previous.model_id, previous.version) == (model.model_id, model.version):
            continue
        # After a version change the event names no model ID.
        provable = model.kind == "generator" and (not previous or model.version != previous.version)
        changes.append(Change(key, model.kind, model.provider, model.model_id, model.version,
                              previous.version if previous else "none", provable))
    return tuple(changes)


def requirements(incumbent, candidate, environment, *, corpus_changed, gate_changed):
    models = changed_models(incumbent, candidate, environment)
    changes = tuple(name for name, changed in (
        ("package", incumbent.sha256 != candidate.sha256), ("model", models),
        ("corpus", corpus_changed), ("gate", gate_changed)) if changed)
    steps = set(ROWS) if changes else set()
    if corpus_changed:
        steps.add("corpus_release")
    shortfall = False
    if models:
        steps.update(MODEL_STEPS)
        golden = candidate.ranking.block["recommission"]["golden_set"] if candidate.ranking else None
        shortfall = not golden or golden["items"] < golden["target_items"]
    return Requirements(changes, models, frozenset(steps), shortfall)


ROW_FILES = {
    "F-1": ("scripts/run_v2_fixtures.py", "apps/api/tests/test_phase5_acceptance.py"),
    "F-2": ("apps/api/tests/test_phase3_acceptance.py",),
    "V-1": ("scripts/run_golden_set.py", "apps/api/tests/test_phase2_acceptance.py"),
    "V-3": ("scripts/run_v3_residual_report.py", "apps/api/tests/test_phase6_acceptance.py"),
}
ROW_TESTS = {
    "F-1": ("test_plan_p_f_1_every_fixture_response_carries_ledger_verdicts",),
    "F-2": ("test_ac_3_1_the_retrieval_request_and_evidential_envelope_hold_only_allowlisted_fields",
            "test_ac_3_1_the_evidential_pass_takes_no_learner_input_and_imports_no_learner_module",
            "test_ac_3_1_what_the_evidential_pass_receives_holds_zero_learner_state_under_three_learner_contexts",
            "test_ac_3_1_post_tutor_turns_refuses_learner_state_fields"),
    "V-1": ("test_ac_2_3_every_returned_citation_resolves", "test_ac_2_3_every_stored_citation_resolves"),
    "V-3": ("test_plan_i_v3_slis_report_the_escalation_share_queue_age_draws_agreement_and_residual",),
}
SECTION_15 = ("F-1", "F-2", "F-3", "V-1", "V-2", "V-3", "V-4", "HR-1", "HR-2", "HR-3",
              "LQ-1", "LQ-2", "LQ-3", "UE-1", "UE-2", "UE-3", "MR-1", "MR-2", "MR-3")


@dataclass(frozen=True)
class Files:
    """Independent (corpus version, manifest hash) observations and hashes from the candidate checkout."""
    incumbent: tuple[str, str] | None
    candidate: tuple[str, str] | None
    rows: dict[str, dict[str, str]]
    golden_gate: str | None


@dataclass(frozen=True)
class Binding:
    required: Requirements | None
    hashes: dict[str, str]
    golden_gate: str | None
    items: int | None
    golden_set_sha256: str | None
    missing: str | None = None


def step_hashes(package, environment, policy, commit, files, *, ci_passed, gateway):
    """Only independently reproducible steps. The refresh record remains operator evidence."""
    found = {}
    if ci_passed and policy.needs_golden:
        for row, names in ROW_FILES.items():
            if row in files and set(files[row]) == set(names):
                found[row] = canonical_sha256({"row": row, "commit": commit, "files": files[row]})
    if not policy.models:
        return found
    if gateway in ("off", "shadow"):
        found["pin_behind_flag"] = canonical_sha256({
            "models": [[m.adapter_id, m.model_id, m.version] for m in policy.models],
            "model_gateway": gateway,
        })
    if package.v2:
        registry = registry_for(package, SimpleNamespace(environment=environment))
        found["panel_without_generator"] = canonical_sha256({
            model.adapter_id: list(Panel.build(registry.members, generator_family=model.family,
                                               max_members=package.v2.max_members).families())
            for model in generators(package, environment)})
    return found


def bind(*, candidate, incumbent, package, previous, environment, gateway, ci_passed, files):
    """Derive requirements even if a missing manifest independently prevents admission."""
    for side, observed, pinned in (("candidate", candidate, package), ("incumbent", incumbent, previous)):
        if not observed:
            return Binding(None, {}, None, None, None, side)
        if not pinned or pinned.sha256 != observed[3]:
            return Binding(None, {}, None, None, None, side + ".config_package_sha256")
    files = files or Files(None, None, {}, None)
    manifests_ok = all(proof and proof[0] == side[4] and isinstance(proof[1], str)
                       and re.fullmatch("[0-9a-f]{64}", proof[1])
                       for proof, side in ((files.candidate, candidate), (files.incumbent, incumbent)))
    try:
        policy = requirements(previous, package, environment,
                              corpus_changed=(candidate[4] != incumbent[4] or
                                              (manifests_ok and files.candidate[1] != files.incumbent[1])),
                              gate_changed=candidate[5:] != incumbent[5:])
    except AmbiguousIdentity:
        return Binding(None, {}, None, None, None, "models")
    hashes = step_hashes(package, environment, policy, candidate[1], files.rows,
                         ci_passed=ci_passed, gateway=gateway)
    ranking = package.ranking
    return Binding(policy, hashes, files.golden_gate, ranking.golden_set_items if ranking else None,
                   ranking.golden_set_sha256 if ranking else None, None if manifests_ok else "corpus_version")
