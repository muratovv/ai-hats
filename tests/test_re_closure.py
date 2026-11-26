"""The candidate maintainer arms the same hooks as the shipped role, overlays off."""

from __future__ import annotations

from pathlib import Path

from ai_hats.composition_seam import build_preview_payload
from ai_hats.consent_wrapper import policy_of
from ai_hats.models import ProjectConfig
from ai_hats.paths import PROJECT_CONFIG


def _run_key(path: Path) -> str:
    parts = path.parts
    if "skills" in parts:
        index = max(i for i, part in enumerate(parts) if part == "skills")
        return "/".join(parts[index + 1 :])
    return path.name


def _ident(hook) -> tuple:
    if hook.__class__.__name__ == "RuntimeHook":
        return ("runtime", hook.at.value, hook.matcher, _run_key(hook.run.path))
    run = None if hook.run is None else _run_key(hook.run.path)
    return (hook.app, hook.object, hook.at, run)


_REPO_ROOT = Path(__file__).resolve().parent.parent


def test_repo_local_maintainer_arms_expected_hooks_without_global_overlay(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AI_HATS_USER_HOME", str(tmp_path / "home"))
    project = tmp_path / "proj"
    project.mkdir()
    ProjectConfig(provider="claude", library_paths=[str(_REPO_ROOT / "libraries")]).save(
        project / PROJECT_CONFIG
    )

    candidate = build_preview_payload(project, role="maintainer").plan
    assert candidate is not None
    got = {_ident(hook) for hook in (*candidate.hooks.runtime, *candidate.hooks.external)}
    assert got, "the shipped role arms hooks"
    assert ("git", None, "pre-push", "not-a-real-script") not in got
    assert any(item[0] == "rack" and item[2] == "->done" for item in got)
    assert any(item[0] == "wt" and item[2] == "pre-merge" for item in got)

    policy = policy_of(candidate.hooks.external)
    assert "->done" in policy["rack.transition"]
    assert "plan->execute" in policy["rack.transition"]
    assert "critical-path" in policy["fs.remove"]
    assert any(
        item[:3] == ("git", None, "pre-push") and str(item[3]).endswith("pre-push-e2e-master.sh")
        for item in got
    )
