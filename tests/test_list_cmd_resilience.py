"""Tests for `ai-hats list` on flat library rules and fail-loud YAML errors (HATS-1510)."""

from __future__ import annotations

from click.testing import CliRunner

from ai_hats.cli import main
from ai_hats.paths import PROJECT_CONFIG


def test_list_rules_ignores_a_leftover_sidecar(tmp_path, monkeypatch):
    """Flat rules live as single ``rules/<name>.md`` files with no sidecar."""
    project = tmp_path / "project"
    project.mkdir()
    user_home = tmp_path / "user_home"
    user_home.mkdir()

    rules_dir = user_home / ".ai-hats" / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / "leftover_rule.md").write_text(
        "---\nschema_version: 1\ntype: prompt\nblock: RULES\nheading: leftover_rule\n---\n# Leftover Rule\n"
    )

    monkeypatch.chdir(project)
    monkeypatch.setenv("AI_HATS_USER_HOME", str(user_home))

    (project / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nprovider: claude\nactive_role: assistant\ndefault_role: ''\nlibrary_paths: []\n"
    )

    result = CliRunner().invoke(main, ["list", "rules"])

    assert result.exit_code == 0, f"list rules failed with {result.exit_code}: {result.output}"
    assert "leftover_rule" in result.output


def test_list_roles_refuses_broken_yaml(tmp_path, monkeypatch):
    """Flat library parsing fails loud on invalid YAML rather than hiding the error."""
    project = tmp_path / "project"
    project.mkdir()
    user_home = tmp_path / "user_home"
    user_home.mkdir()

    broken_role = user_home / ".ai-hats" / "broken_role.yaml"
    broken_role.parent.mkdir(parents=True)
    broken_role.write_text("description: unquoted: colon string\n")

    monkeypatch.chdir(project)
    monkeypatch.setenv("AI_HATS_USER_HOME", str(user_home))

    (project / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nprovider: claude\nactive_role: assistant\ndefault_role: ''\nlibrary_paths: []\n"
    )

    result = CliRunner().invoke(main, ["list", "roles"])

    assert result.exit_code != 0
    assert "invalid YAML" in result.output
