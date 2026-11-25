# How-To: configure ai-hats in a project

End-to-end walkthrough for wiring ai-hats into a project: provider, role, overrides, feedback policy, venv. Start here after installing the bash launcher and running `ai-hats self init` (or `uvx ai-hats self init`) on the project.

> Core terms (role, composite, override, provider, session, …) are defined in [1]. This doc is the practical narrative — pair it with [2] for the cookbook of override snippets and with [3] when you need to ship your own components.

---

## 1. What's in `ai-hats.yaml`

The project config file at the repo root (schema version 5), written by `ai-hats self init` and edited via `ai-hats config …`. It holds shared project settings and library root paths — **not** composition overlays (those live as `type: override` files under `<project>/libraries/overrides/`). Machine-local selections (`active` expression and custom `venv`) live in gitignored `<ai_hats_dir>/local.yaml`.

```yaml
schema_version: 5
provider: claude               # claude | agy | cline | codex | grok | kimi | opencode
task_prefix: ACME              # task ids → ACME-001, ACME-002, …

library:
  default: assistant           # fallback expression when local active and -r are unset
  paths:                       # extra flat library roots (last wins)
    - .agent/library

feedback:
  session_retro:
    policy: smart              # off | hint | smart | always
    background: true
    threshold:
      turns: 5
      tool_calls: 10
```

| Field              | Meaning                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| ------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `schema_version`   | Config schema version (`5` for flat library). Set by init; do not edit.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `migration_step`   | Counter for one-shot migrations replayed at bump time. Set by init / advanced automatically by `ai-hats self update`; do not edit.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `provider`         | Target LLM CLI — see [1].                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `library.default`  | Default role composite or expression when `<ai_hats_dir>/local.yaml` `active` and `-r` are omitted.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `library.paths`    | Extra flat library directories ai-hats walks for components — see [3] for full precedence.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `task_prefix`      | Prefix for `rack create` IDs.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `ai_hats_dir`      | Framework state directory (tracker, sessions, `local.yaml`, `STATE.md`). Default `.agent/ai-hats`. To relocate post-init: `ai-hats config set --ai-hats-dir <PATH>` — do **not** hand-edit (it leaves orphaned files).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `feedback`         | Session-retro policy and threshold — see §5.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `manage_gitignore` | When `true` (default) ai-hats adds `<ai_hats_dir>/` to `.gitignore` once at init. Toggle via `ai-hats config set --no-manage-gitignore`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `harness`          | Install-source channel `ai-hats self update` pulls from: `channel: local` (editable working tree, `path:`), `edge` (own repo HEAD, `repo:`), or `stable` (latest PyPI release — the default; omitted from yaml when unset). Set via `ai-hats config set --channel {local\|edge\|stable} [--repo URL] [--path DIR]` — do **not** hand-edit. On a dev host whose ai-hats is an editable clone, `ai-hats self init` auto-seeds `channel: local` (override with `self init --channel …`). A `local` block with no `path` resolves to the editable install `self update` runs from, else the project root; a source that is not the ai-hats checkout (its `pyproject.toml` must name `ai-hats` — installable is not enough) shows `BROKEN harness` in the triage and names `config set --channel local --path <checkout>` as the fix: a non-editable install is healed from edge for that run, an editable one is refused rather than overwritten. An edge `repo` given as a path is judged the same way. `AI_HATS_REPO_URL` overrides the edge repo. See [1]. |
| `worktree`         | Base ≠ merge-target for the worktree FSM (fork/dogfood workflows). Optional; unset ⇒ default `master`/`main` behavior. See [The `worktree` block](#1a-the-worktree-block--fork-workflows-base--merge-target) below.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |

Machine-local overrides sit in `<ai_hats_dir>/local.yaml` (`active` for your current role expression, `venv` for a custom venv path — managed via `ai-hats config set -r` / `--venv`).

---

## 1a. The `worktree` block — fork workflows (base ≠ merge target)

For a fork/dogfood repo whose dev trunk is **not** the upstream default branch — e.g. `main` is a pristine mirror of upstream and `fork-main` is the local integration trunk — point the worktree FSM at the split:

```yaml
worktree:
  base_branch: main        # task worktrees are cut FROM this (clean upstream base)
  merge_target: fork-main  # `wt merge` / `rack transition <id> done` land HERE
```

- **`base_branch`** — the `git worktree add` start-point. Unset ⇒ cut from the main-repo HEAD.
- **`merge_target`** — where `wt merge` lands, and the branch the create-time HEAD guard requires. Unset ⇒ falls back to `base_branch`, else the `master`/`main` set-membership.
- **Operating rule.** Stay on `merge_target` (`fork-main`) for the whole task lifecycle — both the create-time and merge-time guards require HEAD there. `base_branch` (`main`) is only read as a start-point; you never check it out for dev, so it stays a clean mirror.
- **Contract.** Both keys optional; **both unset ⇒ behavior byte-identical to the historical hardcoded `("master","main")`**. A configured branch that does not exist in the repo fails loud.

---

## 2. Two paths: wizard vs scripted

There are two ways to drop a config into a fresh project. Pick the wizard for human-driven first-time setup; pick scripted for CI or repeatable provisioning.

### Wizard (`ai-hats self init`) — recommended

```bash
cd ~/dev/my-project
ai-hats self init
```

The CLI asks for the provider, writes a minimal `ai-hats.yaml` (provider, `ai_hats_dir`, `schema_version`, `task_prefix=TASK`), runs `ai-hats self update` to provision the venv, then hands off to the `initial-wizard` LLM session for seven steps:

| Step | What the wizard does                                                                                                                                                                                                                                                                                                                                                                                            |
| ---- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1    | **Language.** Asks English / Russian / other; mirrors that for the rest of the session.                                                                                                                                                                                                                                                                                                                         |
| 2    | **Workspace setup (optional).** Single y/N gate; on `y` walks through `ai_hats_dir`, `venv`, `manage_gitignore`, and harness source with trade-off explanations and applies via `ai-hats config set …`. Most users skip.                                                                                                                                                                                        |
| 3    | **Stack detection + role recommendation.** Reads `go.mod`, `pyproject.toml`, `setup.py`, `package.json`, `Cargo.toml`, `Makefile`. Mapping: `go.mod` → `go-dev`, `pyproject.toml`/`setup.py` → `dev-python` (clean Python baseline), others → `assistant` (safe default).                                                                                                                                       |
| 4    | **Customization (optional).** Shows the role's composition (`ai-hats config status`). When Step 3 detected a stack, follows the stack-fit skill for it — for Go that is `go-trait-fit`, whose script reads `go.mod` and prints a ready `<project>/libraries/overrides/go-trait-fit.yaml` snippet plus a one-shot `-r` expression. Offers to add or remove components via project/user `override` files or `-r`. |
| 5    | **Task-id prefix.** Asks for 3–6 uppercase letters (e.g. `ACME`). Default is `TASK`.                                                                                                                                                                                                                                                                                                                            |
| 6    | **Feedback policy.** Walks the four policies (`off` / `hint` / `smart` / `always`) — see §5. Recommends `smart`.                                                                                                                                                                                                                                                                                                |
| 7    | **Finalize.** Runs `ai-hats config status` and summarizes what is configured.                                                                                                                                                                                                                                                                                                                                   |

> Authoritative source for the steps above is [7]. If the wizard drifts from this doc, the wizard is right — open a PR to sync the doc.

### Scripted (`--no-wizard`) — for CI

```bash
ai-hats self init -p claude -r assistant --no-wizard --task-prefix ACME
```

Either `--no-wizard` or non-TTY stdin disables the LLM step; the CLI writes the yaml directly with the provided flags. Combine with the bootstrap-time flags that are tedious to change later:

```bash
ai-hats self init -p claude -r go-dev --no-wizard \
  --ai-hats-dir .ai \                  # framework directory (default: .agent/ai-hats)
  --venv ~/.venvs/myproj \             # point at an existing venv (§6)
  --no-manage-gitignore                # don't auto-add ai-hats entries to .gitignore
```

### Re-running

Wizard is one-shot — to change provider / role / prefix later use `ai-hats config set`, and to tweak composition edit or add a `type: override` file under `<project>/libraries/overrides/` or `~/.ai-hats/library/overrides/`. To restart cleanly: `rm ai-hats.yaml` and rerun `ai-hats self init`.

---

## 3. Pick a role

In the flat library model, a **role** is any composite tagged `role` (or any expression that yields a valid plan) — definition in [1]. The shipped library is layered:

| Layer                                                 | Roles                                                                                                                           | When to pick                                       |
| ----------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------- |
| `packages/ai-hats-library/src/ai_hats_library/usage/` | `assistant`, `dev-python`, `dev-web`, `behaviorist`, `architect`, `sre`, `go-dev`, `tech-writer`, `designer`                    | Curated user-facing — pick one.                    |
| `packages/ai-hats-library/src/ai_hats_library/core/`  | `initial-wizard`, `session-reviewer`, `judge-auditor`, `judge`, `role-judge`, `role-auditor`, `hypothesis-intake`, `test-agent` | Engine-internal — do **not** pick as your primary. |

Bring-your-own composites go under `~/.ai-hats/library/<name>.yaml` or `<project>/libraries/<name>.yaml`. Override precedence and full library layout — see [3].

```bash
ai-hats config set -r assistant       # set active role expression
ai-hats list roles                    # see all composites tagged role
ai-hats config status                 # show resolved composition and health
```

---

## 4. Customize a role

You customize a shipped role **without forking it** by writing a `type: override` file (persistent) or passing an expression to `-r` (one session). Both use the same `+` / `-` expression grammar.

**Scenario.** Project uses `sre`, wants an extra `kubernetes-ops` skill, wants to drop `network-documentation`, and wants project-specific infra notes appended to the prompt.

Create two tracked files under `<project>/libraries/`:

```markdown
<!-- <project>/libraries/project-notes.md -->
---
schema_version: 1
type: prompt
block: body
---

## PROJECT NOTES

- All infra changes go through ArgoCD PRs.
```

```yaml
# <project>/libraries/overrides/sre-project.yaml
schema_version: 1
type: override
apply: "^sre$"
expr: "+ kubernetes-ops - network-documentation + project-notes"
```

Verify the merged plan immediately (no sync command needed):

```bash
ai-hats config status
ai-hats config show-prompt --role sre
ai-hats list overrides
```

> Name override files after their **effect** (`sre-project.yaml`), never the target composite's bare name (`overrides/sre.yaml` makes bare `sre` ambiguous). If an override's `apply:` regex selects no composite in the tree, ai-hats emits a startup warning rather than staying silent.

### Two persistent layers: user and project

- **User-wide (`~/.ai-hats/library/overrides/<slug>.yaml`)** — applies to **every** project you open (e.g. adding your personal workflow composite to every `hitl`-tagged role with `apply: "^hitl$"`).
- **Project-local (`<project>/libraries/overrides/<slug>.yaml`)** — tracked in git with the repository, so every contributor and worktree gets the same gates and notes.

**Fold order:** built-in layers (`core` → `usage` → `ai-hats-dev`) → entry-point packages → user roots (`~/.ai-hats/library/`, `~/.ai-hats/config.yaml` `library.paths`) → project roots (`ai-hats.yaml` `library.paths`, `<project>/libraries/`, `--library`) → CLI `-r`. Composite definitions resolve first; overrides apply afterwards in `(layer, path)` order, so later layers win:

| user override | project override | result                             |
| ------------- | ---------------- | ---------------------------------- |
| `+ X`         | `- X`            | no `X`                             |
| `- X`         | `+ X`            | `X` re-added at the later position |
| `+ X`         | `+ X`            | `X` (idempotent)                   |

### Ephemeral runtime composition (`-r "<expr>"`)

When testing an ad-hoc hypothesis or temporary tweak, pass an expression directly in `-r` without writing any file:

```bash
ai-hats -r "maintainer + leader"
ai-hats -r "maintainer - trait-base + custom-base"
```

- **Ephemeral:** never written to `ai-hats.yaml` or `<ai_hats_dir>/local.yaml`.
- **Syntax:** `[op] term (op term)*`. Operators `+` and `-` are space-separated tokens (`trait-base` is one name; `- trait-base` subtracts it). Order between `+` and `-` is preserved and repeats are legal (`A + B - A` folds left to right). Any composite, prompt, hook, or skill works as a term; a leading `+` or `-` appends to the configured default/active expression.
- **Prompt order & subtractions:** later terms win inside each prompt block; subtracting a composite removes every member it brought, while subtracting a single rule/skill/hook removes only that term.

#### Paired sessions: `leader` + `worker`

The two composites shipped for this are `leader` and `worker` — the same base role, split into two live sessions that hand a card back and forth through its state and `work_log`, sleeping on `ai-hats wait` in between:

```bash
# window 1 — worker (cheaper model); start this one FIRST, it goes to sleep
ai-hats -p agy -r "maintainer + worker"

# window 2 — leader; takes `plan -> execute` and the merge, and answers in chat
ai-hats -r "maintainer + leader" --model opus
```

**No ack is exported there, on purpose.** The leader window is the one with a human in it, so every operation armed by `kind: consent` hooks in the composition — `plan → execute`, every road into `done`, and a direct `ai-hats wt merge` — is raised in that window as a question in chat. A session-local wrapper checks the answer before launching the original command; the click on `review → done` also covers its nested merge. Details in [how-to-hatrack.md](how-to-hatrack.md#a-create-a-task-and-walk-it-to-done).

The leader owns the plan and the review and writes no code; the worker owns every mechanical step and hands work back with the artifacts that settle each claim (commit SHAs, the runner's own exit code, a separate one for the linter). The human enters twice: approving the plan, and the final review. Both composites live in `usage/` and mix onto whatever base role already has the working gear.

Sub-agents accept the same expression (`ai-hats agent "maintainer + worker" --task "..."`), but that is a different primitive: a batch sub-agent has no wake channel. See [how-to-orchestration.md](how-to-orchestration.md).

For more override recipes (add/remove skills, project prompts, user-wide tag selectors, local library paths, minimal config) — see [2].

---

## 5. Feedback policy

After each session ai-hats can run a structured retrospective that feeds hypotheses and proposals back into the framework. Configure it per project:

```bash
ai-hats config feedback session-retro smart
ai-hats config feedback show
```

| Policy   | Behaviour                                                                                                                                              | Cost                                                         |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------ |
| `off`    | No retro.                                                                                                                                              | Zero overhead. You contribute nothing back to the framework. |
| `hint`   | At session end you get a one-line nudge (`run \`ai-hats reflect\``). You decide whether to actually run it.                                            | Lowest friction; nothing runs behind your back.              |
| `smart`  | A small LLM judge (default `claude-sonnet-4-6`) decides if the session was substantive enough to warrant a retro. Runs in background. **Recommended.** | One small LLM call per session-end; useful retros only.      |
| `always` | Retro after every session, regardless of triviality.                                                                                                   | Highest signal volume — and highest noise.                   |

Tune the smart threshold or toggle background mode:

```bash
ai-hats config feedback session-retro smart \
  --threshold "turns=5,tool_calls=10" \
  --background
```

Pipeline architecture, what the retro emits, and how `reflect hypothesis` consumes it — see [4].

---

## 6. Venv ownership

ai-hats is a **host tool driven by the launcher** (`~/.local/bin/ai-hats`) and `python -m ai_hats` — not a dependency of your project's application venv. The launcher resolves a per-project **managed venv** and exec's `<venv>/bin/python -m ai_hats`. There is **no `<venv>/bin/ai-hats` console script** (removed on 2026-06-19); the only `bin/ai-hats` is the host launcher itself. A stale `ai-hats` once `pip install`ed into a project app-venv is a *stray shadow* — if it runs ahead of the launcher, ai-hats refuses-and-instructs (the self-location guard, exit 3) instead of running mis-resolved. Recovery for a shadowed / unrunnable install — see [8].

By default ai-hats lives in a **dedicated** venv at `<ai_hats_dir>/.venv/` (default `.agent/ai-hats/.venv/`). The venv is created automatically by `ai-hats self update` or `bash bootstrap.sh`. The launcher (`~/.local/bin/ai-hats`) resolves the venv by precedence:

1. `AI_HATS_VENV` env var (absolute path, for tests / sandbox).
2. `venv:` field in `<ai_hats_dir>/local.yaml` (relative or absolute; set via `ai-hats config set --venv`).
3. Default `<ai_hats_dir>/.venv`.

To set or change the venv path post-init:

```bash
ai-hats config set --venv ~/.venvs/myproj   # point at a custom venv
ai-hats config set --no-venv                # reset to managed default
```

The wizard's Step 2 (workspace setup) drives the same commands interactively.

### Use case A: shared system venv

```yaml
# .agent/ai-hats/local.yaml
venv: /opt/shared/ai-hats-venv
```

```bash
# One-time setup — user-owned
uv venv /opt/shared/ai-hats-venv
uv pip install --python /opt/shared/ai-hats-venv/bin/python "ai-hats @ git+https://github.com/muratovv/ai-hats.git"

# After that the launcher resolves the override automatically
cd ~/dev/my-project
ai-hats config status
```

### Use case B: re-use the project's own venv

```yaml
# .agent/ai-hats/local.yaml
venv: .venv          # an existing project venv at the repo root
```

⚠️ ai-hats and your project's dependencies live in the same venv — version conflicts are possible. Conscious trade-off (override = user-owned).

### Ownership invariant

- **Default venv** (`<ai_hats_dir>/.venv/`) — framework-managed. `ai-hats self update` may recreate it wholesale (for example after a system Python upgrade).
- **Override venv** (`venv:` set) — user-owned. ai-hats never deletes or recreates it automatically; it only does `uv pip install -U` into it.

---

## 7. Verify & apply

Composition runs fresh at every session launch — edits to `ai-hats.yaml`, `<project>/libraries/`, or `~/.ai-hats/library/` take effect on the **next** session automatically (see [9]). Check what a launch will deliver without starting a session:

```bash
ai-hats config status                    # confirm provider, role, composition, health
ai-hats config show-prompt --role <role> # inspect the rendered system prompt
ai-hats --dry-run                        # inspect the full materialization plan
```

Run `ai-hats self init` when you want to re-validate config, refresh the project scaffold, or install `.githooks/<event>` dispatchers for a newly added git hook event — or after `ai-hats self update`.

---

## 8. Common pitfalls

- **Ambiguous bare name.** Naming an override file identically to a composite (`overrides/maintainer.yaml`) makes bare `maintainer` ambiguous across `maintainer` and `overrides::maintainer`. Name overrides by effect (`overrides/maintainer-notes.yaml`).
- **Unselected override warning.** An `override` whose `apply:` regex matches no composite emits a startup warning. Check composite names and tags with `ai-hats list roles` / `ai-hats list traits`.
- **Payload warning on `.yaml` / `.md` inside a library root.** Every entity file must declare `schema_version: 1` and `type:`. Keep non-entity docs (`README.md`, `ai-hats.yaml`) outside your library root (e.g. put user libraries under `~/.ai-hats/library/`, not directly in `~/.ai-hats/`).
- **`library.paths` precedence.** Later roots win; `<project>/libraries/` overrides user and shipped libraries by full entity name. Full precedence table — see [3].
- **Override venv updates.** Once `venv:` is set in `<ai_hats_dir>/local.yaml`, ai-hats only does `uv pip install -U` into that venv — never recreates it. If it breaks (e.g. corrupted site-packages), you fix it manually.
- **Wizard re-run.** Wizard is one-shot — there is no replay flag. To rerun from scratch: `rm ai-hats.yaml && ai-hats self init`. To tweak individual fields without restarting: `ai-hats config set …`, or edit files under `<project>/libraries/overrides/`.
- **Override vs editing built-ins.** Don't edit `packages/ai-hats-library/src/ai_hats_library/usage/assistant.yaml` directly — the change is lost on `ai-hats self update`. Add a `type: override` file under `<project>/libraries/overrides/` (§4).
- **Broken venv / launcher.** For symptom-to-command recovery (`command not found`, `venv missing`, corrupted site-packages, override venv broken, a stray shadow, or an unrunnable install needing `bootstrap.sh --repair`) — see [2] §10.
- **`WARN: ... dropping unknown field` on load.** A NEWER ai-hats wrote a field this (older) binary doesn't know. It is **preserved, not lost** — the field round-trips through `save()` so a save from the older binary won't delete it; the WARN just flags that the typed model ignored it. Run `ai-hats self update` to use the field properly. By contrast, `schema_version N is newer than this ai-hats` **fails loud** (not a warning): the on-disk format is too new to read safely — update before editing.

---

## 9. Remote PTY File Descriptors

`ai-hats` supports driving and observing interactive HITL sessions via file descriptors passed through environment variables. This allows an outer daemon or wrapper (e.g. a remote PTY relay) to spawn `ai-hats` with connected pipes or sockets:

| Environment Variable | Description                                                                                                                |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| `AI_HATS_PTY_IN_FD`  | File descriptor from which `ai-hats` reads incoming input (length-prefixed `T_RAW` keystrokes and `T_CTRL` resize frames). |
| `AI_HATS_PTY_OUT_FD` | File descriptor to which `ai-hats` writes copies of session output (length-prefixed `T_RAW` frames).                       |

If only one of `AI_HATS_PTY_IN_FD` or `AI_HATS_PTY_OUT_FD` is set, `ai-hats` uses that single file descriptor for both input and output (for example, a single socketpair descriptor). If neither is set, PTY redirection remains disabled.

---

## References

**[1]** — [`docs/glossary.md`](glossary.md) — core terms (flat library model, composite, override, provider, session, backlog, …).

**[2]** — [`docs/how-to.md`](how-to.md) — override cookbook: full recipes for §4, plus the recovery table referenced from §8.

**[3]** — [`docs/how-to-extend.md`](how-to-extend.md) — flat library layout (`core/` / `usage/` / `ai-hats-dev/`), override precedence, recipes for adding your own composites, prompts, hooks, skills, and overrides.

**[4]** — [`docs/how-to-feedback-loop.md`](how-to-feedback-loop.md) — reflect-session and reflect-hypothesis in practice; policy threshold tuning; what the retro emits.

**[5]** — [`docs/ARCHITECTURE.md#component-model`](ARCHITECTURE.md#component-model) — formal composition rules.

**[6]** — [`docs/reflect.md`](reflect.md) — retrospective pipeline architecture and schema dispatch.

**[7]** — [`ai_hats_library/core/initial-wizard/prompt.md`](../packages/ai-hats-library/src/ai_hats_library/core/initial-wizard/prompt.md) — wizard source. If §2 drifts from this file, this file is the ground truth.

**[8]** — [`docs/how-to.md#10-recovery-scenarios`](how-to.md#10-recovery-scenarios) — symptom→command recovery table, including the `bootstrap.sh --repair` out-of-band hatch and the stray-shadow case.

**[9]** — [`docs/ARCHITECTURE.md#materialization`](ARCHITECTURE.md#materialization) — what `self init` writes vs what each session composes, and where every surface receives it.
