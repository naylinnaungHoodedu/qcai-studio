"""Set the disposable SQLite targets before a standalone Phase 12 program imports the app."""

import os
from pathlib import Path, PureWindowsPath
import sys
import tempfile


MEMORY = "sqlite:///:memory:"
CHECKOUT = Path(__file__).resolve().parents[1]


class HarnessDatabaseError(ValueError):
    """Diagnostic messages never include the supplied URL."""


def _in_repository(path: Path) -> bool:
    if path.is_relative_to(CHECKOUT):
        return True
    for directory in (path, *path.parents):
        marker = directory / ".git"
        if marker.exists() or marker.is_symlink():
            return True
        if (directory / "HEAD").is_file() and (directory / "objects").is_dir() and (directory / "refs").is_dir():
            return True
    return False


def _safe_url(url, scratch_root):
    if isinstance(url, str) and url.startswith("sqlite+pysqlite:"):
        url = "sqlite:" + url.removeprefix("sqlite+pysqlite:")
    if url == MEMORY:
        return MEMORY
    if not isinstance(url, str) or not url.startswith("sqlite:///"):
        raise HarnessDatabaseError("expected in-memory SQLite or an absolute scratch SQLite file")
    filename = url.removeprefix("sqlite:///")
    if not filename or any(ch in filename for ch in ("?", "#", "%", "\x00")):
        raise HarnessDatabaseError("SQLite URI options and ambiguous paths are refused")
    path = Path(filename)
    win_path = PureWindowsPath(filename)
    if not path.is_absolute() or win_path.drive.startswith("\\\\") or ":" in filename[len(path.drive):]:
        raise HarnessDatabaseError("expected an absolute local scratch file")
    try:
        resolved = path.resolve()
        if _in_repository(path) or _in_repository(resolved):
            raise HarnessDatabaseError("repository database paths are refused")
        root = Path(scratch_root if scratch_root is not None else tempfile.gettempdir()).resolve()
        if resolved == root or not resolved.is_relative_to(root) or any(ch in resolved.as_posix() for ch in ("?", "#", "%")):
            raise HarnessDatabaseError("database file is outside the permitted scratch directory or has an ambiguous path")
        if resolved.exists() and (not resolved.is_file() or resolved.stat().st_nlink != 1):
            raise HarnessDatabaseError("database must be a regular scratch file with one link")
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = resolved.with_name(resolved.name + suffix)
            if sidecar.is_symlink() or (sidecar.exists() and (not sidecar.is_file() or sidecar.stat().st_nlink != 1)):
                raise HarnessDatabaseError("linked or nonfile SQLite sidecar refused")
    except (OSError, RuntimeError) as error:
        raise HarnessDatabaseError("cannot establish a disposable database path") from error
    return "sqlite:///" + resolved.as_posix()


def safe_database_urls(environment, *, scratch_root=None):
    """Validate both incoming URLs before changing either. A missing variable inherits the validated peer."""
    url = environment.get("DATABASE_URL", environment.get("TEST_DATABASE_URL", MEMORY))
    test_url = environment.get("TEST_DATABASE_URL", url)
    return _safe_url(url, scratch_root), _safe_url(test_url, scratch_root)


def in_memory_child_environment(environment):
    """Isolate a new child even on a PostgreSQL pytest leg, without concealing an unsafe SQLite target."""
    for name in ("DATABASE_URL", "TEST_DATABASE_URL"):
        url = environment.get(name)
        if url is not None and url.partition(":")[0] not in ("postgresql", "postgresql+psycopg", "postgresql+pg8000"):
            _safe_url(url, None)
    return {**environment, "DATABASE_URL": MEMORY, "TEST_DATABASE_URL": MEMORY}


def prepare_harness_database(*, scratch_root=None) -> None:
    if any(name == "app" or name.startswith("app.") for name in tuple(sys.modules)):
        raise HarnessDatabaseError("select the harness database before importing the application")
    url, test_url = safe_database_urls(os.environ, scratch_root=scratch_root)
    os.environ["DATABASE_URL"] = url
    os.environ["TEST_DATABASE_URL"] = test_url


def prepare_or_exit(*, scratch_root=None):
    try:
        prepare_harness_database(scratch_root=scratch_root)
    except HarnessDatabaseError as error:
        print(f"Phase 12 harness refused: {error}", file=sys.stderr)
        raise SystemExit(2) from None


def isolate_settings(settings_class):
    """Keep only the validated database address before the CLI imports app.core.db."""
    settings_class.model_config["env_file"] = None
    for name in tuple(os.environ):
        if name.lower() in settings_class.model_fields and name != "DATABASE_URL":
            del os.environ[name]


if __name__ == "__main__":
    prepare_or_exit()
