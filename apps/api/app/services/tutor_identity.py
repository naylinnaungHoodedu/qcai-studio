"""Public DI-419 identity. Pure wire types shared by the API and the offline comparison."""

from dataclasses import dataclass
import re


FIELD = "claude_tutor_identity"
MODELS = ("claude-opus-5-5", "claude-opus-5", "claude-opus-4-8")
HASHES = ("lesson_prompt_sha256", "reading_prompt_sha256", "output_schema_sha256")
MEMBERS = ("configured_model", *HASHES)


@dataclass(frozen=True)
class TutorIdentity:
    configured_model: str
    lesson_prompt_sha256: str
    reading_prompt_sha256: str
    output_schema_sha256: str

    @classmethod
    def from_ready(cls, ready: object) -> "TutorIdentity | None":
        """Treat malformed or unknown input as absent. No free text reaches the operator report."""
        value = ready.get(FIELD) if isinstance(ready, dict) else None
        if not isinstance(value, dict) or set(value) != set(MEMBERS):
            return None
        if value["configured_model"] not in MODELS:
            return None
        if not all(isinstance(value[k], str) and re.fullmatch(r"[0-9a-f]{64}", value[k]) for k in HASHES):
            return None
        return cls(**value)
