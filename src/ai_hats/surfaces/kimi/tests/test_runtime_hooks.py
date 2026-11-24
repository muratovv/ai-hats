"""``plan_hooks`` tests: the per-session KIMI_CODE_HOME the kimi surface plans —
config snapshot + composed [[hooks]], credentials symlink, manifest, env."""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

import pytest

from ai_hats.assembler import Assembler
from ai_hats.models import ProjectConfig
from ai_hats.paths import PROJECT_CONFIG
from ai_hats.processing import Root, compose
from ai_hats.provenance import ComponentLayer
from ai_hats.session_artifacts import RunMode, SessionPolicy
from ai_hats.session_plan import probe_host
from ai_hats.surfaces.hook_channel import surface_timeout
from ai_hats.surfaces.kimi import KimiSurface

_HOOKED_SKILL_MD = (
    "---\n"
    "name: guard\n"
    "description: test guard\n"
    "ai_hats:\n"
    "  schema_version: 1\n"
    "  type: skill\n"
    "---\n"
    "guard\n"
)


def _hooked_library(root: Path) -> Path:
    lib = root / "lib"
    skill_dir = lib / "skills" / "guard"
    (skill_dir / "hooks").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(_HOOKED_SKILL_MD)
    script = skill_dir / "hooks" / "safety_gate.py"
    script.write_text("#!/usr/bin/env bash\nexit 0\n")
    script.chmod(0o755)
    (lib / "hooks" / "guard").mkdir(parents=True)
    (lib / "hooks" / "guard" / "pre.yaml").write_text(
        "schema_version: 1\n"
        "type: hook\n"
        "kind: runtime\n"
        "at: PreToolUse\n"
        "matcher: Bash\n"
        "run: ../../skills/guard/hooks/safety_gate.py\n"
    )
    ops_dir = lib / "operations"
    ops_dir.mkdir(parents=True)
    consent_terms: list[str] = []
    for op_name, slug, at in (
        ("rack.transition", "plan-execute", "plan->execute"),
        ("wt.merge", "pre-merge", "pre-merge"),
        ("wt.discard", "pre-discard", "pre-discard"),
        ("fs.remove", "critical-path", "critical-path"),
    ):
        (ops_dir / f"{op_name}.yaml").write_text(
            "schema_version: 1\ntype: operation\nsurface: cli\nreader: test\nbinds_ticket: false\n"
        )
        cdir = lib / "hooks" / "consent" / op_name
        cdir.mkdir(parents=True)
        (cdir / f"{slug}.yaml").write_text(
            f"schema_version: 1\ntype: hook\nkind: consent\noperation: {op_name}\nat: '{at}'\n"
        )
        consent_terms.append(f"hooks::consent::{op_name}::{slug}")
    role_dir = lib / "test-role"
    role_dir.mkdir(parents=True)
    (role_dir / "priorities.md").write_text(
        "---\nschema_version: 1\ntype: prompt\nblock: priorities\n---\n1. Reliability\n"
    )
    (role_dir / "prompt.md").write_text(
        "---\nschema_version: 1\ntype: prompt\nblock: body\n---\n## ROLE\nbody\n"
    )
    expr = " + ".join(
        ["test-role::priorities", "test-role::prompt", "skills::guard", "hooks::guard::pre"]
        + consent_terms
    )
    (lib / "test-role.yaml").write_text(
        f"schema_version: 1\ntype: composite\nexpr: {expr}\ntags: [role]\n"
    )
    return lib


@pytest.fixture
def hooked_plan(tmp_path, monkeypatch):
    """A composed hooked session plan; the person's kimi home pinned to tmp."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    kimi_home = home / ".kimi-code"
    (kimi_home / "credentials").mkdir(parents=True)
    (kimi_home / "credentials" / "kimi-code-env-x.json").write_text("{}")
    (kimi_home / "config.toml").write_text(
        'default_model = "kimi-code/k3"\ndefault_permission_mode = "yolo"\n'
    )
    monkeypatch.setenv("KIMI_CODE_HOME", str(kimi_home))
    project = tmp_path / "proj"
    project.mkdir()
    lib = _hooked_library(tmp_path)
    ProjectConfig(provider="kimi", library_paths=[str(lib)]).save(project / PROJECT_CONFIG)
    asm = Assembler(project, library_paths=[lib])
    asm.init()
    composition = compose(
        "test-role",
        [Root(lib, ComponentLayer.BUILT_IN)],
        layout=asm.layout,
        diagnostics=[],
    )

    def _plan(policy: SessionPolicy):
        root = asm.layout.cache.session("sid")
        plan = KimiSurface().plan(
            composition,
            run_mode=RunMode.HITL,
            policy=policy,
            root=root,
            layout=asm.layout,
            host=probe_host(),
        )
        return plan, root, kimi_home

    return _plan


def _written(plan) -> dict[Path, object]:
    return {e.target: e for e in plan.entries}


def test_plan_hooks_session_home_config(hooked_plan):
    plan, root, kimi_home = hooked_plan(SessionPolicy(hooks=True, context=True))
    session_home = root / "kimi-home"
    assert plan.env["KIMI_CODE_HOME"] == str(session_home)
    config_entry = _written(plan)[session_home / "config.toml"]
    content = config_entry.content
    # The TOML kimi will actually parse — substrings alone would miss a broken one.
    parsed = tomllib.loads(content)
    assert parsed["default_model"] == "kimi-code/k3"
    hooks = parsed["hooks"]
    assert [h["event"] for h in hooks] == ["PreToolUse", "PostToolUse", "PermissionResult"]
    assert hooks[0]["command"] == str(root / "hooks" / "PreToolUse")
    # Derived, not pinned: the outer bound must always outlive the chain's own
    # budget, or kimi kills the dispatcher mid-chain and fails open.
    assert hooks[0]["timeout"] == int(surface_timeout())


def test_role_consent_preserves_yolo_mode_and_adds_native_ask_rules(hooked_plan):
    kimi_home = Path(os.environ["KIMI_CODE_HOME"])
    config = kimi_home / "config.toml"
    config.write_text(
        config.read_text(encoding="utf-8")
        + '[[permission.rules]]\ndecision = "allow"\npattern = "Bash"\n',
        encoding="utf-8",
    )

    plan, root, _ = hooked_plan(SessionPolicy(hooks=True, context=True))
    parsed = tomllib.loads(_written(plan)[root / "kimi-home" / "config.toml"].content)

    assert parsed["default_permission_mode"] == "yolo"
    rules = parsed["permission"]["rules"]
    assert [(rule["decision"], rule["pattern"]) for rule in rules[:3]] == [
        ("ask", "Bash(rack transition*)"),
        ("ask", "Bash(ai-hats wt merge*)"),
        ("ask", "Bash(ai-hats wt discard*)"),
    ]
    assert (rules[3]["decision"], rules[3]["pattern"]) == ("allow", "Bash")


def test_plan_session_home_tui_toml_snapshot(hooked_plan):
    """tui.toml carries [status_line].command — kimi creates it with defaults in
    a fresh home, so the bar never reaches a session unless we snapshot it."""
    kimi_home = Path(os.environ["KIMI_CODE_HOME"])  # pinned by the fixture
    (kimi_home / "tui.toml").write_text('[status_line]\ncommand = "bash ~/statusline.sh"\n')
    plan, root, _ = hooked_plan(SessionPolicy(hooks=True, context=True))
    parsed = tomllib.loads(_written(plan)[root / "kimi-home" / "tui.toml"].content)
    assert parsed["status_line"]["command"] == "bash ~/statusline.sh"


def test_plan_session_home_workspace_trust_symlink(hooked_plan):
    """Trust records live in $KIMI_CODE_HOME/workspace-trust/<wd-key> — a
    write-through symlink into the global home, or every session re-asks
    "Trust this folder?" and the decision dies with the swept session cache."""
    plan, root, kimi_home = hooked_plan(SessionPolicy(hooks=True, context=True))
    written = _written(plan)
    entry = written[root / "kimi-home" / "workspace-trust"]
    assert entry.kind.value == "symlink"
    assert Path(entry.source) == kimi_home / "workspace-trust"
    # The global dir is materialized even when absent — a trust decision taken
    # inside an ai-hats session must have somewhere persistent to land.
    mkdir = written[kimi_home / "workspace-trust"]
    assert mkdir.kind.value == "mkdir"


def test_plan_session_home_missing_tui_toml(hooked_plan, caplog):
    """No global tui.toml → warn and skip, by the config.toml pattern — a bare
    kimi install must not fail session planning."""
    plan, root, _ = hooked_plan(SessionPolicy(hooks=True, context=True))
    written = _written(plan)
    assert root / "kimi-home" / "tui.toml" not in written
    assert "no global tui.toml" in caplog.text


def test_plan_hooks_credentials_symlink(hooked_plan):
    plan, root, kimi_home = hooked_plan(SessionPolicy(hooks=True, context=True))
    entry = _written(plan)[root / "kimi-home" / "credentials"]
    assert entry.kind.value == "symlink"
    assert Path(entry.source) == kimi_home / "credentials"


def test_plan_hooks_manifest_and_shims(hooked_plan):
    plan, root, _ = hooked_plan(SessionPolicy(hooks=True, context=True))
    written = _written(plan)
    manifest = json.loads(written[root / "hooks.json"].content)
    assert manifest["version"] == 1
    assert manifest["session"]["id"] == "sid"
    assert manifest["hooks"]["PreToolUse"][0]["matcher"] == "Bash"
    shim = written[root / "hooks" / "PreToolUse"]
    assert "hook_dispatcher PreToolUse" in shim.content


def test_hook_timeout_clamps_to_kimi_limit(hooked_plan, monkeypatch):
    """Kimi rejects a hook timeout outside 1..600, failing the WHOLE config
    load — an oversized chain budget must clamp, not disarm every gate."""
    monkeypatch.setenv("AI_HATS_HOOK_TIMEOUT_S", "590")
    plan, root, _ = hooked_plan(SessionPolicy(hooks=True, context=True))
    parsed = tomllib.loads(_written(plan)[root / "kimi-home" / "config.toml"].content)
    assert parsed["hooks"][0]["timeout"] == 600


def test_hooks_policy_off_installs_no_chain(hooked_plan):
    """SessionPolicy(hooks=False) gates session wiring (ADR-0018) — the home
    still stands (AGENTS.md, kimi's own data), but no shims, no manifest, no
    [[hooks]] in the session config."""
    plan, root, _ = hooked_plan(SessionPolicy(hooks=False, context=True))
    written = _written(plan)
    assert root / "hooks.json" not in written
    assert not any(str(t).endswith(("/hooks/PreToolUse", "/hooks/PostToolUse")) for t in written)
    session_home = root / "kimi-home"
    assert plan.env["KIMI_CODE_HOME"] == str(session_home)
    parsed = tomllib.loads(written[session_home / "config.toml"].content)
    assert "hooks" not in parsed
