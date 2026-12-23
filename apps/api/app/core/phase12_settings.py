"""Phase 12 rollout admission and the inventory of learner-protection settings."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.core.exception_text import SettingRefused

if TYPE_CHECKING:
    from app.core.config import Settings


# Allowed values and the development default. Outside development every rollout flag defaults to off.
PHASE12_FLAGS = {
    "rollout_controller": (("off", "plan"), "plan"),
    "rollout_cohort": (("off", "on"), "off"),
    "rollout_smoke": (("off", "on"), "off"),
    "rollout_audit": (("off", "on"), "off"),
    "rollout_refresh": (("off", "on"), "off"),
}


@dataclass(frozen=True)
class ProtectiveSwitch:
    safe_values: tuple[str, ...]
    surfaces: tuple[str, ...]


# The two list settings are protective by membership: exclude an adapter or empty the egress allowlist.
KILL_SWITCHES: Mapping[str, ProtectiveSwitch] = {
    "MODEL_GATEWAY_KILL_SWITCH": ProtectiveSwitch(("abstain_only", "pre_verified_only"), ("shadow gateway", "grounded tutor")),
    "MODEL_GATEWAY_DISABLED_ADAPTERS": ProtectiveSwitch(("disabled adapter id",), ("shadow gateway", "grounded tutor")),
    "MODEL_EGRESS_PROVIDERS": ProtectiveSwitch(("empty allowlist",), ("gateway egress", "grounded tutor")),
    "TUTOR_CLAUDE_MODE": ProtectiveSwitch(("off",), ("grounded tutor",)),
    "RETRIEVAL_KILL_SWITCH": ProtectiveSwitch(("abstain_only",), ("contained search and answers", "grounded tutor")),
}


def _require_shipped_phase12_exit(settings: "Settings", active: Mapping[str, str]) -> None:
    from app.core.config_package import ConfigPackageError, get_config_package

    names = ", ".join(f"{name.upper()}={value}" for name, value in active.items())
    try:
        package = get_config_package(settings)
    except ConfigPackageError as exc:
        raise SettingRefused(f"{names} needs a valid Phase 12 configuration package. Use off.") from exc
    policy = package.raw.get("flag_policy")
    if not isinstance(policy, Mapping) or policy.get("phase12_exit_passed") is not True:
        raise SettingRefused(
            f"{names} is refused outside development before the Phase 12 exit "
            "(configuration package flag_policy.phase12_exit_passed is false; plan Phase 12 L, P). Use off."
        )
    if not (package.is_default_path and package.hash_verified):
        raise SettingRefused(f"{names} outside development needs the shipped, hash-verified configuration package. Use off.")


def resolve_phase12_settings(settings: "Settings") -> None:
    development = settings.environment.lower() == "development"
    active = {}
    for name, (_, development_default) in PHASE12_FLAGS.items():
        value = getattr(settings, name)
        if value is None:
            value = development_default if development else "off"
            setattr(settings, name, value)
        if value != "off":
            active[name] = value
    if active and not development:
        _require_shipped_phase12_exit(settings, active)
        if "rollout_cohort" in active:
            raise SettingRefused("ROLLOUT_COHORT=on is development-only under H10 and D-27. Use off.")
