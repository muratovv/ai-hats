"""HATS-1268 — the shared-state guard reaches every tool-using role, still.

It used to be wired unconditionally from a hardcoded provider entry, so role
composition could not affect it. Declaring it on ``safety-guard`` made the
wiring composition-gated, which is a silent coverage cut unless every role
with shell access composes a trait that carries the skill — the HATS-514 /
HYP-014 class.

Attachment points are ``trait-base``, ``trait-analyst-base`` (judge,
judge-auditor, role-judge), and ``safety-block`` directly (session-reviewer).
``hypothesis-intake`` is a tool-less single-pass Haiku classifier and carries
no runtime hooks.

Fail-under-revert: drop ``safety-guard`` from either trait and the roles behind
it show up in the assertion message.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LIBRARY = REPO_ROOT / "packages" / "ai-hats-library" / "src" / "ai_hats_library"
GUARD_BASENAME = "pre_bash_shared_state_guard.sh"
_NO_TOOLS_ROLES = frozenset({"hypothesis-intake"})


def _builtin_roles() -> list[str]:
    import yaml

    names = []
    for path in LIBRARY.glob("*/*.yaml"):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if (
            isinstance(data, dict)
            and data.get("type") == "composite"
            and "role" in (data.get("tags") or [])
        ):
            names.append(path.stem)
    return sorted(names)


def _guard_wired(role: str) -> bool:
    from ai_hats.composition_seam import build_preview_payload

    payload = build_preview_payload(REPO_ROOT, role=role)
    return any(
        hook.run is not None and hook.run.path.name == GUARD_BASENAME
        for hook in payload.plan.hooks.runtime
    )


def test_the_role_catalog_is_not_empty() -> None:
    """Positive control: an empty catalog makes the next test vacuously true."""
    roles = _builtin_roles()
    assert len(roles) >= 15, f"role catalog looks wrong: {roles}"


def test_every_builtin_role_still_gets_the_shared_state_guard() -> None:
    uncovered = [
        role for role in _builtin_roles() if role not in _NO_TOOLS_ROLES and not _guard_wired(role)
    ]
    assert not uncovered, (
        f"roles that lost the shared-state guard: {uncovered}. "
        "Wiring is composition-gated since HATS-1268 — a role reaches the guard "
        "only through a trait carrying the safety-guard skill."
    )


def test_tool_less_classifiers_carry_no_runtime_hooks() -> None:
    from ai_hats.composition_seam import build_preview_payload

    for role in sorted(_NO_TOOLS_ROLES):
        payload = build_preview_payload(REPO_ROOT, role=role)
        assert payload.plan is not None
        assert payload.plan.hooks.runtime == (), role
