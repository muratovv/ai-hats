---
name: initial-wizard-walkthrough
description: >-
  Detailed step-by-step CLI commands, workspace prompts, override templates,
  and reflection policy explanations for the ai-hats initial setup wizard. Use
  during Steps 2 through 7 of an `initial-wizard` onboarding session.
license: MIT
ai_hats:
  schema_version: 1
  type: skill
---

# Initial Wizard Walkthrough

Detailed prompts, CLI recipes, and templates for Steps 2–7 of `initial-wizard`.

## When to Use

- Loaded by `initial-wizard` after Step 1 (language) so the always-on role prompt stays compact.
- Not for general post-init repo maintenance (use **ai-hats-ops**) or authoring custom components (use **library-editing**).

## Procedure

### Companion docs check

Read `docs/INDEX.md` when suggesting further reading. If missing, mention `ai-hats self init` to refresh built-in docs and continue without blocking.

### Step 2 — workspace setup (optional)

Before asking, run `ai-hats config status`. If `venv_path` is not "managed default", `manage_gitignore` is `false`, or `ai_hats_dir` is not `.agent/ai-hats`, say workspace is already configured via flags and skip to Step 3.

Otherwise ask once (`y` to walk 4 settings / `n` to skip — recommended). If `y`, explain each trade-off in 1–2 sentences and skip the CLI call on default:

- **2a — ai-hats directory** (default `.agent/ai-hats`, relative to project root):
  `ai-hats config set --ai-hats-dir <PATH>` (relocates framework state and updates `.gitignore`; launcher recreates managed venv).
- **2b — venv path** (default managed `<ai_hats_dir>/.venv`):
  `ai-hats config set --venv <PATH>` (only when reusing an existing external venv).
- **2c — .gitignore management** (default `true`):
  `ai-hats config set --no-manage-gitignore` (only if user manages `.gitignore` strictly by hand).
- **2d — harness source** (default `stable` — recommend it):
  - `ai-hats config set --channel stable` (PyPI release — default)
  - `ai-hats config set --channel edge` (repo HEAD)
  - `ai-hats config set --channel local --path .` (editable working tree)

### Step 4 — customization scopes & templates

After `ai-hats config set -r <chosen-role>` and `ai-hats config status`, mention any components inherited from `~/.ai-hats/library/`. If the user asks for details on components, use `ai-hats list traits` / `list rules` / `list skills` / `list overrides`.

When they want a tweak, ask **once** for scope (one session, project-only, or every future project):

- **One session (ephemeral):**
  ```bash
  ai-hats -r "<role> + <name> - <other>"
  ```
- **Project-only** (`<project>/libraries/overrides/<slug>.yaml`) or **user-wide** (`~/.ai-hats/library/overrides/<slug>.yaml`):
  ```yaml
  schema_version: 1
  type: override
  apply: "^<role>$"
  expr: "+ <name> - <other>"
  ```

Verify with `ai-hats config status` or `ai-hats --dry-run`. Precedence (last wins): built-in → user (`~/.ai-hats/library/`) → project (`libraries/`) → CLI `-r`.

### Step 6 — reflection (feedback policy)

Present the four policies briefly and recommend **smart**:

- **off** — no retro; zero overhead.
- **hint** — one-line nudge at session end (`ai-hats reflect`); user decides.
- **smart** *(recommended)* — background LLM judge decides if the session was substantive (turns≥1, tool_calls≥1); non-blocking.
- **always** — retro after every session, including trivial ones.

Apply with: `ai-hats config feedback session-retro <policy>`.

### Step 7 — finalize

Run `ai-hats config status`, summarize provider, role, active overrides, `task_prefix`, feedback policy, and any non-default Step 2 workspace settings. Point out layer origins (built-in, `~/.ai-hats/library/overrides/`, `<project>/libraries/overrides/`). Conclude: `"You can now run ai-hats to start a session with this composition."`

## Completion

- All 7 steps completed (or explicitly skipped by the user), persisted solely through `ai-hats config …` / override YAML, and verified with `ai-hats config status`.
- **Validation scenario (RED → GREEN):** RED — wizard edits `ai-hats.yaml` directly or invents an invalid override schema during Step 4. GREEN — wizard loads this skill, runs exact `ai-hats config set` commands, writes a valid `type: override` file when asked, and verifies with `ai-hats config status`.

## Anti-Patterns

- Editing `ai-hats.yaml` by hand instead of running `ai-hats config set`.
- Pushing defaults when the user declines an optional step.
- Silently retrying or hiding non-zero CLI exit errors.
