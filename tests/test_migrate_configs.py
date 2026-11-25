"""Part 3 of the migration: customizations become override files, and a
``- <composite>`` names the member someone else also brings."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from ai_hats_core.layout import ProjectLayout

from ai_hats.processing import Root, compose

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "migrate_experimental.py"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=60
    )


def test_a_subtracted_composite_names_the_shared_member(tmp_path: Path):
    root = tmp_path / "flat"
    root.mkdir()
    (root / "A.yaml").write_text("schema_version: 1\ntype: composite\nexpr: f1 + f2 + f3\n")
    (root / "B.yaml").write_text("schema_version: 1\ntype: composite\nexpr: f2 + f3 + f4\n")
    (root / "use.yaml").write_text("schema_version: 1\ntype: composite\nexpr: A + B - A\n")
    result = _run("--carried-away", str(root))
    assert result.returncode == 0, result.stderr
    assert "carried away: f2" in result.stdout
    assert "carried away: f3" in result.stdout


def _carried(stdout: str) -> set[str]:
    return {
        line.removeprefix("carried away: ")
        for line in stdout.splitlines()
        if line.startswith("carried away: ")
    }


def test_a_subtracted_composite_does_not_report_its_own_members(tmp_path: Path):
    """``f1`` is brought only by the composite being subtracted."""
    root = tmp_path / "flat"
    root.mkdir()
    (root / "A.yaml").write_text("schema_version: 1\ntype: composite\nexpr: f1 + f2 + f3\n")
    (root / "B.yaml").write_text("schema_version: 1\ntype: composite\nexpr: f2 + f3 + f4\n")
    (root / "use.yaml").write_text("schema_version: 1\ntype: composite\nexpr: A + B - A\n")
    result = _run("--carried-away", str(root))
    assert result.returncode == 0, result.stderr
    assert _carried(result.stdout) == {"f2", "f3"}


def test_a_nested_composite_counts_the_member_it_brings(tmp_path: Path):
    """``A`` brings ``f2`` through ``C``; subtracting ``A`` still carries ``f2`` away."""
    root = tmp_path / "flat"
    root.mkdir()
    (root / "C.yaml").write_text("schema_version: 1\ntype: composite\nexpr: f2\n")
    (root / "A.yaml").write_text("schema_version: 1\ntype: composite\nexpr: C + f1\n")
    (root / "B.yaml").write_text("schema_version: 1\ntype: composite\nexpr: f2\n")
    (root / "use.yaml").write_text("schema_version: 1\ntype: composite\nexpr: A + B - A\n")
    result = _run("--carried-away", str(root))
    assert result.returncode == 0, result.stderr
    assert _carried(result.stdout) == {"f2"}


def test_a_subtraction_across_layers_names_the_shared_member(tmp_path: Path):
    """Each layer is its own root, so ``trait-agent`` is not ``core::trait-agent``."""
    root = tmp_path / "experimental"
    core = root / "core"
    dev = root / "ai-hats-dev"
    core.mkdir(parents=True)
    dev.mkdir(parents=True)
    (core / "trait-agent.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: safety-guard + agent-only\n"
    )
    (core / "holder.yaml").write_text("schema_version: 1\ntype: composite\nexpr: safety-guard\n")
    (dev / "maintainer.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: trait-agent + holder - trait-agent\n"
    )
    result = _run("--carried-away", str(root))
    assert result.returncode == 0, result.stderr
    assert _carried(result.stdout) == {"safety-guard"}


def test_a_short_suffix_reaches_a_composite_nested_in_its_layer(tmp_path: Path):
    """``trait-agent`` names ``nested::trait-agent`` when that suffix is unique."""
    root = tmp_path / "experimental"
    (root / "core" / "nested").mkdir(parents=True)
    (root / "usage").mkdir()
    (root / "core" / "nested" / "trait-agent.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: safety-guard\n"
    )
    (root / "usage" / "holder.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: safety-guard\n"
    )
    (root / "usage" / "use.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: trait-agent + holder - trait-agent\n"
    )
    result = _run("--carried-away", str(root))
    assert result.returncode == 0, result.stderr
    assert _carried(result.stdout) == {"safety-guard"}


def test_a_customization_removes_before_it_adds(tmp_path: Path):
    """Remove-then-add moves the name to the end; add-then-remove deletes it."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "customizations.yaml").write_text(
        "customizations:\n"
        "  maintainer:\n"
        "    add:\n"
        "      traits: [focus]\n"
        "    remove:\n"
        "      traits: [focus]\n"
    )
    out = tmp_path / "out"
    result = _run("--home", str(home), "--out", str(out))
    assert result.returncode == 0, result.stderr
    text = (out / "overrides" / "customize-maintainer.yaml").read_text()
    expr = text.split('expr: "', 1)[1].split('"', 1)[0]
    assert expr.index("- focus") < expr.index("+ focus")


def test_injection_append_becomes_a_prompt_on_the_override(tmp_path: Path):
    """Prose that was only an append is a prompt the override adds."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "customizations.yaml").write_text(
        "customizations:\n  maintainer:\n    injection_append: Remember the timer.\n"
    )
    out = tmp_path / "out"
    result = _run("--home", str(home), "--out", str(out))
    assert result.returncode == 0, result.stderr
    prompts = list(out.rglob("*.md"))
    assert prompts, result.stdout
    assert "Remember the timer." in prompts[0].read_text()
    text = (out / "overrides" / "customize-maintainer.yaml").read_text()
    assert "+ " in text


def test_an_empty_customization_is_printed(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "customizations.yaml").write_text("customizations:\n  maintainer: {}\n")
    out = tmp_path / "out"
    result = _run("--home", str(home), "--out", str(out))
    assert result.returncode == 0, result.stderr
    assert "customization produced nothing: maintainer" in result.stdout
    assert not (out / "overrides").exists()


def test_a_project_customization_and_its_user_rules_are_translated(tmp_path: Path):
    """The project overlay lives in ``ai-hats.yaml``; its rules live under ``ai_hats_dir``."""
    home = tmp_path / "proj"
    rules = home / ".agent" / "ai-hats" / "user-rules"
    rules.mkdir(parents=True)
    (rules / "no-force-push.md").write_text("Do not force-push.\n")
    (home / "ai-hats.yaml").write_text(
        "ai_hats_dir: .agent/ai-hats\n"
        "default_role: assistant\n"
        "customizations:\n"
        "  maintainer:\n"
        "    add:\n"
        "      traits: [personal-workflow]\n"
    )
    out = tmp_path / "out"
    result = _run("--home", str(home), "--out", str(out))
    assert result.returncode == 0, result.stderr
    assert "personal-workflow" in (out / "overrides" / "customize-maintainer.yaml").read_text()
    assert "no-force-push" in (out / "rules" / "no-force-push.md").read_text()
    assert "default: assistant" in (home / "ai-hats.yaml").read_text()
    assert not (out / "ai-hats.yaml").exists()


def test_an_empty_rule_directory_and_customization_are_printed(tmp_path: Path):
    home = tmp_path / "proj"
    (home / ".agent" / "ai-hats" / "user-rules").mkdir(parents=True)
    (home / "ai-hats.yaml").write_text("ai_hats_dir: .agent/ai-hats\ncustomizations: {}\n")
    out = tmp_path / "out"
    result = _run("--home", str(home), "--out", str(out))
    assert result.returncode == 0, result.stderr
    assert "customization produced nothing" in result.stdout
    assert "user-rules produced nothing" in result.stdout


def test_dropins_keep_each_event_and_the_executable_bit(tmp_path: Path):
    home = tmp_path / "home"
    for event, body in (("pre-commit", "commit\n"), ("pre-push", "push\n")):
        script = home / ".githooks" / f"{event}.d" / "check.sh"
        script.parent.mkdir(parents=True)
        script.write_text(f"#!/bin/sh\n{body}")
        script.chmod(0o755)
    out = tmp_path / "out"
    result = _run("--home", str(home), "--out", str(out))
    assert result.returncode == 0, result.stderr
    commit = out / "hooks" / "dropin" / "pre-commit-check.sh"
    push = out / "hooks" / "dropin" / "pre-push-check.sh"
    assert commit.read_text() == "#!/bin/sh\ncommit\n"
    assert push.read_text() == "#!/bin/sh\npush\n"
    assert commit.stat().st_mode & 0o111
    assert push.stat().st_mode & 0o111
    assert "at: pre-commit" in (out / "hooks" / "dropin" / "pre-commit-check.yaml").read_text()
    assert (
        "run: pre-commit-check.sh"
        in (out / "hooks" / "dropin" / "pre-commit-check.yaml").read_text()
    )
    assert "at: pre-push" in (out / "hooks" / "dropin" / "pre-push-check.yaml").read_text()
    assert (
        "run: pre-push-check.sh" in (out / "hooks" / "dropin" / "pre-push-check.yaml").read_text()
    )
    expr = (out / "overrides" / "dropins.yaml").read_text()
    assert "+ hooks::dropin::pre-commit-check" in expr
    assert "+ hooks::dropin::pre-push-check" in expr


def test_a_rule_whose_stem_is_a_composite_does_not_make_re_ambiguous(tmp_path: Path):
    """The override names ``rules::worker``, so a composite ``worker`` stays one name."""
    home = tmp_path / "home"
    (home / "user-rules").mkdir(parents=True)
    (home / "user-rules" / "worker.md").write_text("Do not skip the review.\n")
    script = home / ".githooks" / "pre-commit.d" / "check.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\nexit 0\n")
    out = tmp_path / "lib"
    result = _run("--home", str(home), "--out", str(out))
    assert result.returncode == 0, result.stderr
    assert 'expr: "+ rules::worker"' in (out / "overrides" / "user-rules.yaml").read_text()
    assert (
        'expr: "+ hooks::dropin::pre-commit-check"'
        in (out / "overrides" / "dropins.yaml").read_text()
    )
    (out / "role.yaml").write_text("schema_version: 1\ntype: composite\nexpr: base\n")
    (out / "worker.yaml").write_text("schema_version: 1\ntype: composite\nexpr: base\n")
    (out / "base.md").write_text("---\nschema_version: 1\ntype: prompt\nblock: body\n---\nBASE\n")
    project = tmp_path / "proj"
    (project / ".agent" / "ai-hats").mkdir(parents=True)
    layout = ProjectLayout(root=project, base=project / ".agent" / "ai-hats")
    plan = compose("role", [Root(out)], layout=layout, diagnostics=[])
    assert "BASE" in plan.prompt.text
    assert "Do not skip the review." in plan.prompt.text
    own = compose("worker", [Root(out)], layout=layout, diagnostics=[])
    assert "BASE" in own.prompt.text


def test_customizations_become_overrides_and_an_unknown_role_is_named(tmp_path: Path):
    home = tmp_path / "home"
    (home / "user-rules").mkdir(parents=True)
    (home / ".githooks" / "pre-commit.d").mkdir(parents=True)
    (home / "customizations.yaml").write_text(
        "customizations:\n"
        "  maintainer:\n"
        "    add:\n"
        "      traits: [personal-workflow]\n"
        "  go-dev-full:\n"
        "    add:\n"
        "      traits: [personal-workflow]\n"
    )
    (home / "user-rules" / "no-force-push.md").write_text("Do not force-push.\n")
    (home / "library_paths.yaml").write_text("paths:\n  - ~/dev/ai-hats-custom\n")
    (home / "ai-hats.yaml").write_text("default_role: assistant\nactive_role: maintainer\n")
    (home / ".githooks" / "pre-commit.d" / "check.sh").write_text("#!/bin/sh\nexit 0\n")
    known = tmp_path / "known"
    known.mkdir()
    (known / "maintainer.yaml").write_text("schema_version: 1\ntype: composite\nexpr: base\n")
    out = tmp_path / "out"
    result = _run("--home", str(home), "--out", str(out), "--known", str(known))
    assert result.returncode == 0, result.stderr
    assert "unknown role: go-dev-full" in result.stdout
    text = (out / "overrides" / "customize-maintainer.yaml").read_text()
    assert 'apply: "^maintainer$"' in text
    assert "personal-workflow" in text
    assert "no-force-push" in (out / "rules" / "no-force-push.md").read_text()
    assert 'apply: ".*"' in (out / "overrides" / "user-rules.yaml").read_text()
    assert "~/dev/ai-hats-custom" in (home / "config.yaml").read_text()
    assert not (out / "config.yaml").exists()
    assert "default: assistant" in (home / "ai-hats.yaml").read_text()
    assert "active: maintainer" in (home / ".agent" / "ai-hats" / "local.yaml").read_text()
    assert not (out / "ai-hats.yaml").exists()
    assert not (out / "local.yaml").exists()
    assert "at: pre-commit" in (out / "hooks" / "dropin" / "pre-commit-check.yaml").read_text()
    first = {
        path.relative_to(out).as_posix(): path.read_bytes()
        for path in out.rglob("*")
        if path.is_file()
    }
    again = _run("--home", str(home), "--out", str(out), "--known", str(known))
    assert again.returncode == 0
    second = {
        path.relative_to(out).as_posix(): path.read_bytes()
        for path in out.rglob("*")
        if path.is_file()
    }
    assert first == second


def test_home_cutover_rewrites_the_project_config_to_schema_5(tmp_path: Path) -> None:
    """``--home <dir> --out <dir>/libraries`` migrates the config, not a copy under libraries/."""
    import yaml

    from ai_hats.models import ProjectConfig
    from ai_hats.paths import ProjectConfigError

    home = tmp_path / "proj"
    (home / ".agent" / "ai-hats").mkdir(parents=True)
    source = home / "ai-hats.yaml"
    source.write_text(
        "schema_version: 4\n"
        "provider: grok\n"
        "ai_hats_dir: .agent/ai-hats\n"
        "default_role: assistant\n"
        "active_role: maintainer\n"
        "library_paths: []\n"
        "venv_path: .venv\n"
        "task_prefix: HATS\n"
        "migration_step: 10\n"
        "library:\n"
        "  default: assistant\n"
        "customizations:\n"
        "  behaviorist:\n"
        "    add:\n"
        "      traits: [ai-hats-gates]\n"
        "feedback:\n"
        "  session_retro:\n"
        "    background: true\n"
        "    policy: smart\n"
        "harness:\n"
        "  channel: local\n"
        "  path: .\n"
    )
    untouched = tmp_path / "still-4.yaml"
    untouched.write_text(source.read_text())
    before = untouched.read_bytes()
    ProjectConfig.from_yaml(untouched)
    assert untouched.read_bytes() == before

    out = home / "libraries"
    result = _run("--home", str(home), "--out", str(out))
    assert result.returncode == 0, result.stderr
    assert not (out / "ai-hats.yaml").exists()
    assert not (out / "local.yaml").exists()
    assert "ai-hats-gates" in (out / "overrides" / "customize-behaviorist.yaml").read_text()

    loaded = yaml.safe_load(source.read_text())
    assert loaded["schema_version"] == 5
    assert loaded["provider"] == "grok"
    assert loaded["task_prefix"] == "HATS"
    assert loaded["migration_step"] == 10
    assert loaded["harness"]["channel"] == "local"
    assert loaded["harness"]["path"] == "."
    assert loaded["feedback"]["session_retro"]["policy"] == "smart"
    assert loaded["library"]["default"] == "assistant"
    for key in ("default_role", "active_role", "library_paths", "customizations", "venv_path"):
        assert key not in loaded

    local = yaml.safe_load((home / ".agent" / "ai-hats" / "local.yaml").read_text())
    assert local["active"] == "maintainer"
    assert local["venv"] == ".venv"

    cfg = ProjectConfig.from_yaml(source)
    assert cfg.schema_version == 5
    assert cfg.provider == "grok"
    assert cfg.harness.channel.value == "local" or cfg.harness.channel == "local"

    again = _run("--home", str(home), "--out", str(out))
    assert again.returncode == 0, again.stderr
    assert yaml.safe_load(source.read_text())["schema_version"] == 5

    stale = tmp_path / "stale.yaml"
    stale.write_text(
        "schema_version: 5\nai_hats_dir: .agent/ai-hats\nprovider: grok\ndefault_role: assistant\n"
    )
    with pytest.raises(ProjectConfigError, match="migrate_experimental.py"):
        ProjectConfig.from_yaml(stale)


def test_home_refuses_a_different_file_before_the_first_write(tmp_path: Path) -> None:
    """A hand-written output stops the run, and nothing else is written."""
    home = tmp_path / "home"
    (home / "user-rules").mkdir(parents=True)
    (home / "user-rules" / "no-force-push.md").write_text("Do not force-push.\n")
    (home / "customizations.yaml").write_text(
        "customizations:\n  maintainer:\n    add:\n      traits: [personal-workflow]\n"
    )
    out = tmp_path / "out"
    target = out / "overrides" / "customize-maintainer.yaml"
    target.parent.mkdir(parents=True)
    target.write_text("HAND-WRITTEN\n")

    result = _run("--home", str(home), "--out", str(out))

    assert result.returncode == 1
    assert str(target) in result.stderr
    assert target.read_text() == "HAND-WRITTEN\n"
    assert not (out / "rules").exists()


def test_home_migrates_user_catalogs_alongside_customizations(tmp_path: Path) -> None:
    """``--home ~/.ai-hats --out ~/.ai-hats/library`` translates traits/rules/skills too."""
    home = tmp_path / ".ai-hats"
    (home / "traits" / "personal-workflow").mkdir(parents=True)
    (home / "traits" / "personal-workflow" / "config.yaml").write_text(
        "name: personal-workflow\n"
        "injection: |\n  PERSONAL WORKFLOW\n"
        "composition:\n"
        "  rules: [personal-rule]\n"
        "  skills: [personal-skill]\n"
    )
    (home / "rules" / "personal-rule").mkdir(parents=True)
    (home / "rules" / "personal-rule" / "rule.md").write_text("Check twice.\n")
    (home / "skills" / "personal-skill").mkdir(parents=True)
    (home / "skills" / "personal-skill" / "SKILL.md").write_text(
        "---\nname: personal-skill\ndescription: d\n---\n# Personal Skill\n"
    )
    (home / "customizations.yaml").write_text(
        "customizations:\n  maintainer:\n    add:\n      traits: [personal-workflow]\n"
    )
    (home / "library_paths.yaml").write_text("paths:\n  - /tmp/custom-lib\n")

    out = home / "library"
    first = _run("--home", str(home), "--out", str(out))
    assert first.returncode == 0, first.stderr
    assert "personal-workflow" in (out / "overrides" / "customize-maintainer.yaml").read_text()
    assert "personal-rule" in (out / "personal-workflow.yaml").read_text()
    assert "PERSONAL WORKFLOW" in (out / "personal-workflow" / "prompt.md").read_text()
    assert "Check twice." in (out / "rules" / "personal-rule.md").read_text()
    assert "type: skill" in (out / "skills" / "personal-skill" / "SKILL.md").read_text()
    assert "/tmp/custom-lib" in (home / "config.yaml").read_text()
    assert not (out / "config.yaml").exists()
    assert not (out / "core").exists()

    snap = {
        path.relative_to(out).as_posix(): path.read_bytes()
        for path in out.rglob("*")
        if path.is_file()
    }
    second = _run("--home", str(home), "--out", str(out))
    assert second.returncode == 0, second.stderr
    assert {
        path.relative_to(out).as_posix(): path.read_bytes()
        for path in out.rglob("*")
        if path.is_file()
    } == snap


def test_customization_escapes_regex_metacharacters_in_role_name(tmp_path: Path) -> None:
    """Role names with regex metacharacters ('.') or hyphens ('-') must produce valid YAML and exact regex."""
    import re
    from ai_hats.processing.parse import parse_yaml

    home = tmp_path / "home"
    home.mkdir()
    (home / "customizations.yaml").write_text(
        "customizations:\n"
        "  dev.py:\n"
        "    add:\n"
        "      traits: [focus]\n"
        "  tech-writer:\n"
        "    add:\n"
        "      skills: [doc-protocol]\n"
    )
    out = tmp_path / "out"
    res = _run("--home", str(home), "--out", str(out))
    assert res.returncode == 0, res.stderr

    dot_entity = parse_yaml(
        out / "overrides" / "customize-dev.py.yaml", "overrides::customize-dev.py"
    )
    assert dot_entity is not None
    assert re.search(dot_entity.apply, "dev.py")
    assert not re.search(dot_entity.apply, "devXpy")

    hyphen_entity = parse_yaml(
        out / "overrides" / "customize-tech-writer.yaml", "overrides::customize-tech-writer"
    )
    assert hyphen_entity is not None
    assert re.search(hyphen_entity.apply, "tech-writer")
    assert not re.search(hyphen_entity.apply, "tech-writer-2")
