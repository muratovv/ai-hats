"""What agy is, as data — see :class:`SurfaceProfile`."""

from __future__ import annotations

from ..hook_channel import BINDABLE_EVENTS, FILE_MUTATION_NAMES, Dialect, SurfaceProfile

PROFILE = SurfaceProfile(
    label="agy",
    tool_names={
        "run_command": ("Bash",),
        "execute": ("Bash",),
        "Create": FILE_MUTATION_NAMES,
        "write_to_file": FILE_MUTATION_NAMES,
        "replace_file_content": FILE_MUTATION_NAMES,
        "multi_replace_file_content": FILE_MUTATION_NAMES,
        "write_file": FILE_MUTATION_NAMES,
        "edit_file": FILE_MUTATION_NAMES,
        "read_file": ("Read",),
    },
    native_events=BINDABLE_EVENTS,
    arg_names={
        "CommandLine": "command",
        "TargetFile": "file_path",
        "AbsolutePath": "file_path",
        "target_file": "file_path",
        "Path": "file_path",
        "Content": "content",
        "Target": "old_string",
        "Replacement": "new_string",
    },
    manifest_subpath=(),
    skills_subpath=("rules", ".agents", "skills"),
    # Measured on agy 1.5.13: PostToolHookResult accepts only {} (rejecting
    # decision/reason) and PreToolUse allow does not forward reason to the model.
    # Non-zero exit discards stdout JSON, so refusals travel as exit 0 + JSON.
    speaks=Dialect(
        can_ask=True, can_ask_with_ticket=True, can_deny_after=False, can_carry_nudges=False
    ),
    imposed_status=0,
    forwards_hook_status=False,
)

__all__ = ["PROFILE"]
