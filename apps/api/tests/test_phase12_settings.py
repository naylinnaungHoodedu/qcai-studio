"""Phase 12 configuration admission and protective settings (PD-250, PD-253, PD-259)."""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core import config_package
from app.core.config import Settings


ACTIVE = {
    "rollout_controller": "plan",
    "rollout_cohort": "on",
    "rollout_smoke": "on",
    "rollout_audit": "on",
    "rollout_refresh": "on",
}
ENVIRONMENTS = ("development", "test", "staging", "research", "production")


@pytest.mark.parametrize("environment", ENVIRONMENTS)
def test_phase12_defaults_and_explicit_off_do_not_require_a_phase12_exit(environment):
    settings = Settings(_env_file=None, environment=environment)
    expected = {name: "off" for name in ACTIVE}
    if environment == "development":
        expected["rollout_controller"] = "plan"
    assert {name: getattr(settings, name) for name in ACTIVE} == expected
    assert settings.retrieval_kill_switch == "none"
    explicit = Settings(_env_file=None, environment=environment, **dict.fromkeys(ACTIVE, "off"))
    assert all(getattr(explicit, name) == "off" for name in ACTIVE)


@pytest.mark.parametrize("name,value", ACTIVE.items())
@pytest.mark.parametrize("environment", ENVIRONMENTS)
def test_phase12_active_flags_respect_environment_and_invalid_values(name, value, environment):
    if environment == "development":
        assert getattr(Settings(_env_file=None, environment=environment, **{name: value}), name) == value
    else:
        with pytest.raises(ValidationError, match=rf"{name.upper()}={value}.*phase12_exit_passed is false"):
            Settings(_env_file=None, environment=environment, **{name: value})
    with pytest.raises(ValidationError):
        Settings(_env_file=None, environment=environment, **{name: "invalid"})


@pytest.mark.parametrize("environment", ENVIRONMENTS)
def test_phase12_safe_retrieval_switch_is_independent_of_rollout_and_package(monkeypatch, environment):
    def unexpected_read(*args, **kwargs):
        pytest.fail("A protective switch or an inactive rollout flag read the package")

    monkeypatch.setattr(config_package, "get_config_package", unexpected_read)
    for value in ("none", "abstain_only"):
        settings = Settings(_env_file=None, environment=environment, retrieval_kill_switch=value)
        assert settings.retrieval_kill_switch == value
    with pytest.raises(ValidationError):
        Settings(_env_file=None, environment=environment, retrieval_kill_switch="deliver")


@pytest.mark.parametrize(
    "policy,shipped,verified,expected",
    [
        (None, True, True, "phase12_exit_passed is false"),
        ({}, True, True, "phase12_exit_passed is false"),
        ({"phase12_exit_passed": 1}, True, True, "phase12_exit_passed is false"),
        ({"phase12_exit_passed": "true"}, True, True, "phase12_exit_passed is false"),
        ({"phase12_exit_passed": True}, False, True, "shipped, hash-verified"),
        ({"phase12_exit_passed": True}, True, False, "shipped, hash-verified"),
    ],
)
def test_phase12_exit_requires_the_exact_boolean_and_shipped_verified_package(monkeypatch, policy, shipped, verified, expected):
    package = SimpleNamespace(raw={"flag_policy": policy}, is_default_path=shipped, hash_verified=verified)
    monkeypatch.setattr(config_package, "get_config_package", lambda settings: package)
    with pytest.raises(ValidationError, match=expected):
        Settings(_env_file=None, environment="staging", rollout_controller="plan")


def test_phase12_invalid_package_refuses_startup(monkeypatch):
    def broken(settings):
        raise config_package.ConfigPackageError("fixture package rejected")

    monkeypatch.setattr(config_package, "get_config_package", broken)
    with pytest.raises(ValidationError, match="ROLLOUT_CONTROLLER=plan needs a valid Phase 12 configuration package"):
        Settings(_env_file=None, environment="production", rollout_controller="plan")


def test_phase12_verified_exit_admits_planning_but_preserves_cohort_and_v1_holds(monkeypatch):
    package = SimpleNamespace(raw={"flag_policy": {"phase12_exit_passed": True}}, is_default_path=True, hash_verified=True)
    monkeypatch.setattr(config_package, "get_config_package", lambda settings: package)
    settings = Settings(_env_file=None, environment="production", rollout_controller="plan")
    assert settings.rollout_controller == "plan"
    with pytest.raises(ValidationError, match="H10.*D-27"):
        Settings(_env_file=None, environment="production", rollout_cohort="on")
    with pytest.raises(ValidationError, match="V1_PIPELINE"):
        Settings(_env_file=None, environment="production", rollout_controller="plan", v1_pipeline="off")


def test_phase12_inventory_separates_protective_switches_from_the_release_flags():
    from app.core.phase12_settings import KILL_SWITCHES, PHASE12_FLAGS

    assert set(PHASE12_FLAGS) == set(ACTIVE)
    assert set(KILL_SWITCHES) == {
        "RETRIEVAL_KILL_SWITCH", "MODEL_GATEWAY_KILL_SWITCH", "MODEL_GATEWAY_DISABLED_ADAPTERS",
        "MODEL_EGRESS_PROVIDERS", "TUTOR_CLAUDE_MODE",
    }
    assert tuple(KILL_SWITCHES["RETRIEVAL_KILL_SWITCH"].safe_values) == ("abstain_only",)
    assert set(KILL_SWITCHES["MODEL_GATEWAY_KILL_SWITCH"].safe_values) == {"abstain_only", "pre_verified_only"}
    assert KILL_SWITCHES["TUTOR_CLAUDE_MODE"].safe_values == ("off",)
    assert all(switch.surfaces and switch.safe_values for switch in KILL_SWITCHES.values())


def test_phase12_settings_load_the_normal_environment_keys(monkeypatch):
    monkeypatch.setenv("ROLLOUT_CONTROLLER", "off")
    monkeypatch.setenv("RETRIEVAL_KILL_SWITCH", "abstain_only")
    settings = Settings(_env_file=None, environment="development")
    assert settings.rollout_controller == "off" and settings.retrieval_kill_switch == "abstain_only"


def test_ac_12_3_production_records_the_engaged_retrieval_switch(monkeypatch):
    from test_configuration_overrides import PRODUCTION, _override_details

    safe = Settings(_env_file=None, **PRODUCTION, retrieval_kill_switch="abstain_only")
    assert _override_details(monkeypatch, safe) == {"retrieval_kill_switch_abstain_only": True}


@pytest.mark.parametrize("environment", ENVIRONMENTS)
def test_ac_12_3_protective_values_survive_settings_resolution_in_every_environment(environment):
    from itertools import product
    from app.core.claude_tutor_settings import ClaudeTutorSettings
    from app.core.phase12_settings import KILL_SWITCHES, PHASE12_FLAGS

    switches = {
        "retrieval_kill_switch": ("none", "abstain_only"),
        "model_gateway_kill_switch": ("none", "abstain_only", "pre_verified_only"),
        "model_gateway_disabled_adapters": ([], ["claude-tutor", "fixture-adapter"]),
        "model_egress_providers": ([], ["fixture-provider"]),
    }
    assert {name.upper() for name in switches} | {"TUTOR_CLAUDE_MODE"} == set(KILL_SWITCHES)
    assert ClaudeTutorSettings(_env_file=None, mode="off").mode == "off"
    for values in product(*switches.values()):
        chosen = dict(zip(switches, values, strict=True))
        settings = Settings(_env_file=None, environment=environment, **chosen)
        assert {name: getattr(settings, name) for name in switches} == chosen
        for name, (_, default) in PHASE12_FLAGS.items():
            assert getattr(settings, name) == (default if environment == "development" else "off")
        if environment != "development":
            assert settings.v1_pipeline == "shadow"
            with pytest.raises(ValidationError, match="V1_PIPELINE=off is refused"):
                Settings(_env_file=None, environment=environment, v1_pipeline="off", **chosen)


@pytest.mark.parametrize("environment", ENVIRONMENTS)
def test_ac_12_3_rollout_combinations_cannot_reopen_disabled_access_before_exit(environment):
    from itertools import product
    from app.core.phase12_settings import PHASE12_FLAGS

    guard = dict(retrieval_kill_switch="abstain_only", model_gateway_kill_switch="pre_verified_only",
                 model_gateway_disabled_adapters=["claude-tutor"], model_egress_providers=[])
    for values in product(*(options for options, _ in PHASE12_FLAGS.values())):
        flags = dict(zip(PHASE12_FLAGS, values, strict=True))
        if environment != "development":
            with pytest.raises(ValidationError, match="V1_PIPELINE=off is refused"):
                Settings(_env_file=None, environment=environment, v1_pipeline="off", **flags, **guard)
            if any(value != "off" for value in values):
                with pytest.raises(ValidationError, match="phase12_exit_passed is false"):
                    Settings(_env_file=None, environment=environment, **flags, **guard)
                continue
        settings = Settings(_env_file=None, environment=environment, **flags, **guard)
        assert {name: getattr(settings, name) for name in guard} == guard
        assert {name: getattr(settings, name) for name in flags} == flags
