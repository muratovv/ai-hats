---
name: ai-hats-ops
description: >-
  Initialize, update, and configure consuming ai-hats projects and roles.
  Use when setting up ai-hats in a repo, upgrading the package, or updating
  project role overrides.
license: MIT
ai_hats:
  schema_version: 1
  type: skill
---

# ai-hats Project Operations

Manage consuming repositories that use ai-hats: bootstrap a new project,
upgrade the installed package, and inspect or update role compositions.

## When to Use

Applies when working on a consuming repository (or dotfiles) to initialize
ai-hats, upgrade the installed ai-hats version, or adjust its default role
and overrides. Editing the shipped library itself is **library-editing**.

## Procedures

### 1. Initialize a consuming project

```bash
ai-hats self init                                  # interactive wizard
ai-hats self init -p claude -r dev-python --no-wizard
```

### 2. Update ai-hats in a consuming project

Run the built-in updater in the target repository:

```bash
ai-hats self update
```

For projects using an isolated venv without a `bin/ai-hats` console script,
invoke the module through that venv's interpreter:

```bash
~/<project>/.venv/bin/python -m ai_hats self update
```

### 3. Inspect or update roles and overrides

- Inspect active config and available components: `ai-hats config status`,
  `ai-hats list roles`, `ai-hats list skills`, `ai-hats list tokens <role>`.
- Change the project's default role expression:
  `ai-hats config set -r "<role-expr>"`.
- Persist role tweaks via flat overrides under `<project>/libraries/overrides/*.yaml`
  (project-local) or `~/.ai-hats/library/overrides/*.yaml` (user-global).
- Render the resulting prompt to verify: `ai-hats config show-prompt --role <role>`.

## Completion

- Project command exited `0` and `ai-hats config status` / `show-prompt` reflects the intended version and role.

**Validation scenario (RED → GREEN).** RED: asked to upgrade ai-hats in a consuming repo with an isolated `.venv`, the agent runs raw `pip install` or follows `self update` with an unnecessary `self init`. GREEN: it runs `~/<project>/.venv/bin/python -m ai_hats self update` and verifies status cleanly.

## Anti-Patterns

- Editing `ai-hats.yaml` by hand when `ai-hats config set` / `self init` owns the schema.
- Running `ai-hats self init` after `ai-hats self update` when composition has not changed.
