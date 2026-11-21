"""The agy→claude bridge, in the shape codex already proved.

Three translations, and the third is where agy goes past codex's precedent: a
verdict may REWRITE the tool's input (the consent ticket), so the
answer has to leave in the key the surface spoke in.
"""

from __future__ import annotations

from ai_hats.surfaces.agy.claude_hook_adapter import (
    agy_tool_name,
    from_claude_decision,
    matches_claude_hook,
    to_claude_payload,
)

AGY_BASH = {
    "hook_event_name": "PreToolUse",
    "toolCall": {"name": "run_command", "args": {"CommandLine": "git push --force"}},
}
CLAUDE_BASH = {
    "hook_event_name": "PreToolUse",
    "tool_name": "Bash",
    "tool_input": {"command": "git push --force"},
}


class TestToolNames:
    def test_the_terminal_tool_answers_to_the_claude_matcher(self):
        """The measured miss: every shipped Bash row said `Bash`, agy calls it
        `run_command`, and the dispatcher compared the two literally."""
        assert matches_claude_hook("Bash", "run_command")

    def test_the_file_mutation_class_answers_too(self):
        """The names AGY_FILE_MUTATION_MATCHER enumerated in the provider plus
        agy 1.5.13 file tools (`write_file`, `edit_file`)."""
        for tool in ("Create", "write_to_file", "replace_file_content", "write_file", "edit_file"):
            assert matches_claude_hook("Edit|Write|MultiEdit", tool), tool

    def test_read_file_answers_to_read_matcher(self):
        assert matches_claude_hook("Read", "read_file")
        assert not matches_claude_hook("Edit|Write|MultiEdit", "read_file")

    def test_a_row_for_another_class_still_does_not_match(self):
        assert not matches_claude_hook("Bash", "write_to_file")
        assert not matches_claude_hook("Edit|Write|MultiEdit", "run_command")

    def test_a_claude_name_matches_itself(self):
        """The same dispatcher serves payloads already in claude vocabulary."""
        assert matches_claude_hook("Bash", "Bash")

    def test_match_all_matches(self):
        assert matches_claude_hook("*", "run_command")
        assert matches_claude_hook("", "run_command")


class TestToolNameFromPayload:
    def test_the_name_is_read_from_the_payload_not_from_argv(self):
        """argv is a contract nothing guarantees: agy may pass the name, and when
        it does not, the dispatcher's matcher filter silently switched OFF and
        every hook ran on every call. The payload always carries it."""
        assert agy_tool_name(AGY_BASH) == "run_command"
        assert agy_tool_name(CLAUDE_BASH) == "Bash"

    def test_a_payload_naming_nothing_answers_empty(self):
        assert agy_tool_name({}) == ""


class TestRequestDirection:
    def test_the_agy_dialect_arrives_as_the_claude_one(self):
        adapted = to_claude_payload(AGY_BASH)

        assert adapted["tool_input"] == {"command": "git push --force"}
        assert adapted["tool_name"] == "Bash"

    def test_a_claude_payload_passes_through_unharmed(self):
        assert to_claude_payload(CLAUDE_BASH)["tool_input"] == {"command": "git push --force"}

    def test_the_path_spellings_collapse_onto_the_claude_one(self):
        """`backlog_write_gate` and `wt_gate` each fan out over five spellings of
        one path today. One name reaches them now."""
        for spoken in ("TargetFile", "AbsolutePath", "target_file", "Path"):
            adapted = to_claude_payload({"toolCall": {"name": "Create", "args": {spoken: "/x.py"}}})
            assert adapted["tool_input"]["file_path"] == "/x.py", spoken

    def test_agy_15_file_arg_names_translate_to_claude_vocabulary(self):
        adapted = to_claude_payload(
            {
                "hookEventName": "PreToolUse",
                "toolCall": {
                    "name": "edit_file",
                    "args": {
                        "Path": "/repo/app.py",
                        "Target": "old()",
                        "Replacement": "new()",
                        "Content": "body",
                    },
                },
            }
        )

        assert adapted["hook_event_name"] == "PreToolUse"
        assert adapted["tool_name"] == "Edit"
        assert adapted["tool_input"] == {
            "file_path": "/repo/app.py",
            "old_string": "old()",
            "new_string": "new()",
            "content": "body",
        }

    def test_quoted_string_args_pass_through_unmutated(self):
        """agy 1.5.13 sends plain strings on hook stdin; stripping outer JSON quotes
        would corrupt a quoted executable path or JSON-literal file content."""
        adapted = to_claude_payload(
            {
                "toolCall": {
                    "name": "run_command",
                    "args": {
                        "CommandLine": '"/path with spaces/bin"',
                        "Content": '"hello"',
                        "QuotedCmd": '"/bin/echo" "hi"',
                    },
                }
            }
        )

        assert adapted["tool_input"]["command"] == '"/path with spaces/bin"'
        assert adapted["tool_input"]["content"] == '"hello"'
        assert adapted["tool_input"]["QuotedCmd"] == '"/bin/echo" "hi"'

    def test_a_claude_key_already_present_is_never_overwritten(self):
        adapted = to_claude_payload(
            {"toolCall": {"name": "Create", "args": {"file_path": "/keep", "TargetFile": "/drop"}}}
        )

        assert adapted["tool_input"]["file_path"] == "/keep"

    def test_the_other_args_ride_along(self):
        """A guard may read more than the command — `cwd`, a path, a flag."""
        adapted = to_claude_payload(
            {"toolCall": {"name": "run_command", "args": {"CommandLine": "ls", "Cwd": "/tmp"}}}
        )

        assert adapted["tool_input"]["Cwd"] == "/tmp"

    def test_rules_dir_cwd_restores_real_workspace_from_workspace_paths(
        self, tmp_path, monkeypatch
    ):
        cache = tmp_path / ".cache" / "s1"
        rules = cache / "rules"
        worktree = tmp_path / "worktree"
        rules.mkdir(parents=True)
        worktree.mkdir()
        monkeypatch.setenv("AI_HATS_SESSION_CACHE_DIR", str(cache))
        monkeypatch.setenv("AI_HATS_PROJECT_DIR", str(tmp_path / "main"))

        adapted = to_claude_payload(
            {
                "hookEventName": "PreToolUse",
                "cwd": str(rules),
                "workspacePaths": [str(rules), str(worktree)],
                "toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}},
            }
        )

        assert adapted["cwd"] == str(worktree)

    def test_rules_dir_cwd_falls_back_to_project_dir_when_workspace_paths_absent(
        self, tmp_path, monkeypatch
    ):
        cache = tmp_path / ".cache" / "s1"
        rules = cache / "rules"
        project = tmp_path / "project"
        rules.mkdir(parents=True)
        project.mkdir()
        monkeypatch.setenv("AI_HATS_SESSION_CACHE_DIR", str(cache))
        monkeypatch.setenv("AI_HATS_PROJECT_DIR", str(project))

        adapted = to_claude_payload(
            {
                "hookEventName": "PreToolUse",
                "cwd": str(rules),
                "toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}},
            }
        )

        assert adapted["cwd"] == str(project)

    def test_real_workspace_cwd_is_preserved(self, tmp_path, monkeypatch):
        cache = tmp_path / ".cache" / "s1"
        worktree = tmp_path / "worktree"
        cache.mkdir(parents=True)
        worktree.mkdir()
        monkeypatch.setenv("AI_HATS_SESSION_CACHE_DIR", str(cache))

        adapted = to_claude_payload(
            {
                "hookEventName": "PreToolUse",
                "cwd": str(worktree),
                "workspacePaths": [str(cache / "rules"), str(worktree)],
                "toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}},
            }
        )

        assert adapted["cwd"] == str(worktree)


class TestDecisionDirection:
    def test_a_rewritten_input_leaves_in_the_key_the_surface_spoke(self):
        """The consent ticket leaves as agy 1.5.13 PreToolHookResult with ``overwrite``."""
        decision = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "ask",
                "permissionDecisionReason": "confirm force push",
                "updatedInput": {"command": "AI_HATS_CONSENT_TICKET=x git push"},
            }
        }

        out = from_claude_decision(decision, AGY_BASH)

        assert out == {
            "decision": "force_ask",
            "reason": "confirm force push",
            "overwrite": {"CommandLine": "AI_HATS_CONSENT_TICKET=x git push"},
        }

    def test_a_deny_decision_maps_to_pretool_result(self):
        decision = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": "blocked",
            }
        }

        assert from_claude_decision(decision, AGY_BASH) == {
            "decision": "deny",
            "reason": "blocked",
        }

    def test_reason_and_additional_context_join_with_newline(self):
        decision = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": "blocked",
                "additionalContext": "use worktree",
            }
        }

        assert from_claude_decision(decision, AGY_BASH) == {
            "decision": "deny",
            "reason": "blocked\nuse worktree",
        }

    def test_nudge_only_maps_to_allow_with_reason(self):
        decision = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "additionalContext": "prefer Read over cat",
            }
        }

        assert from_claude_decision(decision, AGY_BASH) == {
            "decision": "allow",
            "reason": "prefer Read over cat",
        }

    def test_post_tool_use_maps_to_empty_object(self):
        decision = {
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": "lint note",
            }
        }

        assert from_claude_decision(decision, AGY_BASH) == {}

    def test_empty_args_defaults_command_and_file_path_to_agy_native_keys(self):
        decision = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "ask",
                "updatedInput": {"command": "echo ok", "file_path": "/a.py"},
            }
        }

        out = from_claude_decision(decision, {"toolCall": {"name": "run_command", "args": {}}})

        assert out == {
            "decision": "force_ask",
            "overwrite": {"CommandLine": "echo ok", "Path": "/a.py"},
        }

    def test_a_claude_payload_keeps_the_claude_key(self):
        decision = {"hookSpecificOutput": {"updatedInput": {"command": "x"}}}

        out = from_claude_decision(decision, CLAUDE_BASH)

        assert out == {"decision": "allow", "overwrite": {"command": "x"}}

    def test_native_agy_decision_without_hook_specific_output_is_untouched(self):
        native = {"decision": "deny", "reason": "already agy"}

        assert from_claude_decision(native, AGY_BASH) is native
