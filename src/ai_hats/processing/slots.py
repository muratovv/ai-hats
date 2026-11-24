"""The three unnamed slots (ADR-0034 D4): ``library.default``, machine
``active``, and the paths a user config adds. Read only by the candidate."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

from ai_hats_core import atomic_write_text

from ..diagnostics import Diagnostic, Level
from ..paths._dirs import user_home
from .errors import ProcessingError

_LIBRARY_KEYS = frozenset({"paths", "default"})
_LOCAL_KEYS = frozenset({"active", "venv"})


@dataclass(frozen=True)
class Slots:
    default: str | None
    active: str | None
    #: Library roots from ``~/.ai-hats/config.yaml``, not yet ``experimental/``.
    user_paths: tuple[Path, ...]
    #: Library roots from the project's ``library.paths``, same shape.
    project_paths: tuple[Path, ...]


def read_slots(
    project_dir: Path,
    config: object,
    diagnostics: list[Diagnostic],
    *,
    active: str | None = None,
) -> Slots:
    """``active`` arrives parsed. ``library`` stays in ``_extra``, off ``default_role``."""
    extra = getattr(config, "_extra", {})
    raw_library = extra.get("library") if isinstance(extra, Mapping) else None
    default, project_paths = _library_block(raw_library, project_dir)
    if default is None and active is None:
        # Legacy names fill only when both new slots are empty — same order as -r.
        default = _configured_role(config, "default_role")
        active = _configured_role(config, "active_role")
    return Slots(
        default=default,
        active=active,
        user_paths=_user_paths(diagnostics),
        project_paths=project_paths,
    )


def _library_block(raw: object, project_dir: Path) -> tuple[str | None, tuple[Path, ...]]:
    if raw is None:
        return None, ()
    if not isinstance(raw, Mapping):
        raise ProcessingError("library: must be a mapping")
    unknown = set(raw) - _LIBRARY_KEYS
    if unknown:
        raise ProcessingError(f"library: unknown key {sorted(unknown)[0]!r}")
    default = raw.get("default")
    if default is not None and not isinstance(default, str):
        raise ProcessingError("library.default must be an expression")
    paths = raw.get("paths") or []
    if not isinstance(paths, list) or not all(isinstance(item, str) for item in paths):
        raise ProcessingError("library.paths must be a list of paths")
    return default or None, tuple(_resolve(project_dir, item) for item in paths)


def _configured_role(config: object, name: str) -> str | None:
    value = getattr(config, name, None)
    return value if isinstance(value, str) and value else None


def read_local_config(path: Path) -> dict[str, str]:
    """Read ``<ai_hats_dir>/local.yaml`` (closed schema: ``active``, ``venv``)."""
    if not isinstance(path, Path) or not path.is_file():
        return {}
    raw = yaml.safe_load(path.read_text()) or {}
    if not isinstance(raw, Mapping):
        raise ProcessingError(f"{path}: not a mapping")
    unknown = set(raw) - _LOCAL_KEYS
    if unknown:
        raise ProcessingError(f"{path}: unknown key {sorted(unknown)[0]!r}")
    out: dict[str, str] = {}
    for key in ("active", "venv"):
        val = raw.get(key)
        if val is None:
            continue
        if not isinstance(val, str):
            kind = "an expression" if key == "active" else "a path string"
            raise ProcessingError(f"{path}: {key} must be {kind}")
        if val:
            out[key] = val
    return out


def machine_active(path: Path) -> str | None:
    """``active`` from a machine config, or None when the file is absent."""
    return read_local_config(path).get("active")


def machine_venv(path: Path) -> str | None:
    """``venv`` from a machine config, or None when absent."""
    return read_local_config(path).get("venv")


def write_local_venv(path: Path, venv: str | None) -> None:
    """Persist or clear ``venv`` in ``local.yaml``, preserving ``active``."""
    data = read_local_config(path)
    if venv is None:
        data.pop("venv", None)
    else:
        data["venv"] = venv
    if not data:
        path.unlink(missing_ok=True)  # safe-delete: ok empty-local-config
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    atomic_write_text(path, text if text.endswith("\n") else f"{text}\n")


def _user_paths(diagnostics: list[Diagnostic]) -> tuple[Path, ...]:
    path = user_home() / ".ai-hats" / "config.yaml"
    if not path.is_file():
        return ()
    raw = yaml.safe_load(path.read_text()) or {}
    if not isinstance(raw, Mapping):
        raise ProcessingError(f"{path}: not a mapping")
    for key in sorted(set(raw) - {"library"}):
        diagnostics.append(
            Diagnostic(Level.WARN, f"unknown key {key!r}", where=path),
        )
    library = raw.get("library") or {}
    if not isinstance(library, Mapping):
        raise ProcessingError(f"{path}: library: must be a mapping")
    unknown = set(library) - {"paths"}
    if unknown:
        raise ProcessingError(f"{path}: library: unknown key {sorted(unknown)[0]!r}")
    paths = library.get("paths") or []
    if not isinstance(paths, list) or not all(isinstance(item, str) for item in paths):
        raise ProcessingError(f"{path}: library.paths must be a list of paths")
    return tuple(Path(item).expanduser() for item in paths)


def _resolve(project_dir: Path, text: str) -> Path:
    path = Path(text).expanduser()
    return path.resolve() if path.is_absolute() else (project_dir / path).resolve()
