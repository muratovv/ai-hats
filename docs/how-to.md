# How-To: flat library & config recipes

A collection of common tasks you hit when wiring ai-hats into a project: extending a role with a skill, removing an unneeded component, dropping in a local skill or project prompt, switching providers. Each example is a self-contained flat-library override or `ai-hats.yaml` fragment plus the commands to verify it.

> Full CLI reference with descriptions and options — `ai-hats --tree` (or a subtree: `ai-hats --tree config`), and `rack --help` / `rack hyp --help` for the backlog CLI.

> Changes to `ai-hats.yaml`, `<project>/libraries/`, or `~/.ai-hats/library/` apply on the next session by themselves — the library is re-read and the plan re-composed at every launch (see [8]). Run `ai-hats self init` to validate config and refresh project scaffolding (or install a new `.githooks/<event>` stub), not to make a prompt/override edit take effect. Built-in components (under `packages/ai-hats-library/src/ai_hats_library/`) should **not** be edited directly — use `type: override` files under `<project>/libraries/overrides/` or `~/.ai-hats/library/overrides/` instead. To author full components see [1].

---

## 1. Add a new skill to an existing role

**Scenario:** the project uses the `sre` role, and you want an extra skill (for example, `kubernetes-ops`) that is not in its base expression.

```yaml
# <project>/libraries/overrides/sre-k8s.yaml
schema_version: 1
type: override
apply: "^sre$"
expr: "+ kubernetes-ops"
```

Verify without starting a session:

```bash
ai-hats config status
ai-hats list tokens sre --approx
```

---

## 2. Remove an unneeded skill from a role

**Scenario:** the base `sre` role pulls in `network-documentation`, but networking is owned by another team — extra noise in the prompt.

```yaml
# <project>/libraries/overrides/sre-no-netdoc.yaml
schema_version: 1
type: override
apply: "^sre$"
expr: "- network-documentation"
```

Subtracting an absent component is a safe no-op; subtracting an unknown component name fails loud at compose time so typos are caught immediately.

---

## 3. Combine add + remove + project notes

**Scenario:** trim down `sre` for this project and inject infrastructure specifics into the system prompt.

1. Add a `type: prompt` file in `<project>/libraries/`:

```markdown
<!-- <project>/libraries/sre-notes.md -->
---
schema_version: 1
type: prompt
block: body
---

## PROJECT NOTES

- Clusters: prod-eu, prod-us, staging
- All infra changes go through ArgoCD PRs
- Secrets — only in Vault, no .env in the repo
```

2. Wire it together with an override:

```yaml
# <project>/libraries/overrides/sre-project.yaml
schema_version: 1
type: override
apply: "^sre$"
expr: "+ kubernetes-ops - network-documentation + sre-notes"
```

Because `sre-notes` is appended last in the expression, it lands at the tail of the `body` block — after the base role's own prompts.

---

## 4. Wire a local (custom) skill from `<project>/libraries/`

**Scenario:** a skill is project-specific and does not belong in the shared ai-hats library.

File layout (auto-discovered — no `ai-hats.yaml` entry needed when it lives in `<project>/libraries/`):

```
my-project/
├── ai-hats.yaml
└── libraries/
    ├── skills/
    │   └── deploy-pipeline/
    │       └── SKILL.md
    └── overrides/
        └── sre-deploy.yaml
```

`<project>/libraries/overrides/sre-deploy.yaml`:

```yaml
schema_version: 1
type: override
apply: "^sre$"
expr: "+ deploy-pipeline"
```

If you keep the library in a non-default directory (for example `.agent/library`), register it under `library.paths` in `ai-hats.yaml`:

```yaml
schema_version: 5
provider: claude
library:
  default: sre
  paths:
    - .agent/library
```

---

## 4b. User-wide overrides for personal workflow

**Scenario:** you work across 5–10 projects and want the same personal composite, rule, or skill active in every interactive session — without repeating an override in every repo and without forking shipped roles.

Put your personal components and `override` files under `~/.ai-hats/library/`. Because `apply:` matches composite tags as well as names, one file can target every interactive (`hitl`) role at once:

```yaml
# ~/.ai-hats/library/overrides/personal.yaml
schema_version: 1
type: override
apply: "^hitl$"
expr: "+ personal-workflow"
```

Or target specific roles by regex:

```yaml
# ~/.ai-hats/library/overrides/timeout.yaml
schema_version: 1
type: override
apply: "^(assistant|dev-web|maintainer|sre)$"
expr: "+ command-timeout"
```

To share a separate git-tracked personal library repo across machines, point `~/.ai-hats/config.yaml` at it:

```yaml
# ~/.ai-hats/config.yaml
schema_version: 5
library:
  paths:
    - ~/dev/ai-hats-custom/library
```

Nothing to run per project — new sessions compose `~/.ai-hats/library/` automatically. Verify with:

```bash
ai-hats list overrides
ai-hats config status
```

**Project overrides user on conflict.** Fold order is built-in → user (`~/.ai-hats/library/`) → project (`<project>/libraries/`) → CLI `-r`. If a user override adds `X` and a project override subtracts `- X`, `X` is removed for that project.

---

## 4c. Reordering composition

**Scenario:** you want a prompt or composite placed at the **end** of its block so it carries higher recency weight.

In the flat expression grammar, order between `+` and `-` is preserved and repeats are legal (`A + B - A` folds left to right):

```yaml
# <project>/libraries/overrides/reorder-notes.yaml
schema_version: 1
type: override
apply: "^maintainer$"
expr: "- my-notes + my-notes"
```

Removing and re-adding moves the term to the tail of its prompt block. For a one-shot test, pass the same expression on the command line: `ai-hats -r "maintainer - my-notes + my-notes"`.

---

## 5. Add a whole composite (e.g. `dev::python`)

**Scenario:** Python tooling has appeared in an SRE project, and you want to pull the entire Python prompt/skills stack in one term.

```yaml
# <project>/libraries/overrides/sre-python.yaml
schema_version: 1
type: override
apply: "^sre$"
expr: "+ dev::python"
```

The `<folder>::<name>` syntax resolves to `packages/ai-hats-library/src/ai_hats_library/usage/dev/python.yaml` (or any matching file in a higher library root). That composite brings in its own prompt, rules, hooks, and skills.

---

## 6. Minimal config for a new project

**Scenario:** a fresh project, no overrides — just pick a role and a provider.

```yaml
schema_version: 5
provider: claude
task_prefix: PROJ
library:
  default: assistant
  paths: []

feedback:
  session_retro:
    policy: smart
```

This is equivalent to what `ai-hats self init` generates on first install.

---

## 7. Switch provider without losing settings

```bash
ai-hats config set -p agy      # switch provider (claude | agy | cline | codex | grok | kimi | opencode)
ai-hats config status          # confirm provider and composition
```

Only `provider:` changes in `ai-hats.yaml`. Your role expression and library overrides stay identical across providers.

---

## 8. Verifying changes: checklist

After editing `ai-hats.yaml` or `<project>/libraries/`:

```bash
ai-hats config status                    # confirm provider, role, overrides, health
ai-hats config show-prompt --role <role> # inspect the rendered prompt
ai-hats --dry-run                        # inspect the full plan (prompt, skills, hooks)
```

Run `ai-hats self init` only if you added a git hook on an event that has no `.githooks/<event>` stub yet or want to refresh project scaffolding.

---

## Override file structure (reference)

```yaml
# <project>/libraries/overrides/<effect>.yaml
# or ~/.ai-hats/library/overrides/<effect>.yaml
schema_version: 1
type: override
apply: "^sre$"                           # regex fullmatch against composite name or tags
expr: "+ dev::python - network-documentation"
```

- `apply` is a Python regex full-matched against each composite's full name and each of its `tags` (`role`, `hitl`, `automate`, or custom tags).
- `expr` uses the single flat grammar (`+` / `-` space-separated tokens, any composite / prompt / hook / skill term).
- Never name an override file identically to the composite it targets (use `<target>-<effect>.yaml` so bare names stay unambiguous).

---

## 9. Configurable venv path

Moved to the narrative walkthrough — see [2] §6 for default vs `<ai_hats_dir>/local.yaml` `venv:` override, ownership invariant, and the two scenarios (shared system venv, re-use a project venv).

---

## 10. Recovery scenarios

> **ai-hats is a host tool, not a project dependency.** It runs via the host launcher (`~/.local/bin/ai-hats`) and `python -m ai_hats` — never as a dependency of your project's own application venv. There is **no `<venv>/bin/ai-hats` console script** (removed on 2026-06-19; terms — [6]); the only `bin/ai-hats` worth invoking is the host launcher. If a stale `ai-hats` shadow on `$PATH` (e.g. one a `pip install ai-hats` once dropped into a project app-venv) runs ahead of the launcher, ai-hats refuses-and-instructs (the **self-location guard**, exit 3 — see [6]) rather than running mis-resolved.

**Start with the triage.** `ai-hats self update --check` sorts the install into DATA / MANAGED / RUNTIME layers and prints the exact remediation for each broken one — read-only, offline, exit 1 when a layer is broken and 0 when healthy or merely behind. It answers "is this recoverable by a command, or does it need a snapshot?" before you pick a row below; terms — [6].

| Symptom                                                                                   | Command                                                                                                                                                              |
| ----------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Not sure which layer is broken                                                            | `ai-hats self update --check`                                                                                                                                        |
| `ai-hats: command not found` (fresh host)                                                 | `curl -sSL https://github.com/muratovv/ai-hats/raw/master/scripts/install-launcher.sh \| bash` (or clone the public repo and run `bash scripts/install-launcher.sh`) |
| `ai-hats: venv missing at ...` (no venv)                                                  | `ai-hats self update`                                                                                                                                                |
| `ai-hats: venv exists at ... but ai_hats is not importable`                               | `ai-hats self update`                                                                                                                                                |
| System Python upgrade (the Proxmox case)                                                  | `ai-hats self update` — the launcher auto-recreates the default venv                                                                                                 |
| Import error / corrupted site-packages                                                    | `rm -rf .agent/ai-hats/.venv && ai-hats self update`                                                                                                                 |
| `refusing to run from a foreign (non-managed) virtualenv` (a stray shadow)                | `~/.local/bin/ai-hats <command>` (host launcher by absolute path), then uninstall ai-hats from the offending venv                                                    |
| In-band `self update` can't self-repair (deleted package / dangling interpreter / shadow) | `curl -LsSf https://github.com/muratovv/ai-hats/raw/master/scripts/bootstrap.sh \| bash -s -- --repair` (out-of-band recovery — see below)                           |
| Override venv broken                                                                      | `uv venv --python 3.13 <override-path> && uv pip install --python <override-path>/bin/python 'ai-hats @ git+https://github.com/muratovv/ai-hats.git'` (user-managed) |
| `self update` fails with `does not satisfy Python>=3.13`                                  | `curl -LsSf https://github.com/muratovv/ai-hats/raw/master/scripts/bootstrap.sh \| bash -s -- --repair` (one-time, crossing the Python pin bump — see below)         |
| Full project wipe (data loss!)                                                            | `rm -rf .agent/ai-hats/ && ai-hats self update && ai-hats self init -r <role> -p <provider>`                                                                         |

**Crossing the 3.13 pin bump, once.** An install made before the bump runs a Python that pins 3.11, and `self update` builds the new version's venv with **its own** pin before installing into it — so the new distribution, which requires `>=3.13`, cannot be resolved and the update exits 1 with uv's `does not satisfy Python>=3.13`. Nothing is damaged: the old install keeps working. `self update` cannot fix this from the inside (the code deciding the interpreter is the old code), which is exactly the bootstrap paradox `--repair` exists for: it reinstalls the launcher and removes the managed venv, and the **launcher** — not the old Python — then builds the replacement on 3.13. One command, once per install.

**Out-of-band recovery (`--repair`).** When the managed venv is broken badly enough that in-band `ai-hats self update` can't fix itself — it runs *from* the venv it must repair (the bootstrap paradox) — use `bootstrap.sh --repair`. It is paradox-immune: fetched fresh over `curl`, and it drives the launcher by **absolute path** (`"$LAUNCHER_DEST"`), so no stray shadow on `$PATH` can intercept it. `--repair` force-reinstalls the launcher, removes the framework-managed default venv (`.agent/ai-hats/.venv` + `versions/`, never a user-owned `AI_HATS_VENV` override), then rebuilds via `self update`. Idempotent; it also WARNs about any stray `ai-hats` it finds on `$PATH` (never deletes them). Architecture rationale — [7].

**Zero-install bootstrap.** With uv present, `uvx ai-hats self init` runs the latest published ai-hats (the `stable` PyPI release) in a throwaway environment — no host launcher needed to wire a fresh project. Install the launcher (top row) for day-to-day use.

---

For deeper dives — first-time setup walkthrough [2], the reflect-session / reflect-hypothesis cycle [3], day-to-day backlog CLI [4], and retrospective pipeline architecture [5].

## References

**[1]** — [`docs/how-to-extend.md`](how-to-extend.md) — shipped flat library layout and recipes for your own composites, prompts, hooks, skills, and overrides.

**[2]** — [`docs/how-to-configure.md`](how-to-configure.md) — narrative walkthrough for first-time setup (wizard, role pick, overrides, feedback policy, venv).

**[3]** — [`docs/how-to-feedback-loop.md`](how-to-feedback-loop.md) — setup and usage of the reflect-session / reflect-hypothesis cycle (policies, hypotheses, harness validation).

**[4]** — [`docs/how-to-hatrack.md`](how-to-hatrack.md) — day-to-day `rack` / `rack hyp` / `rack proposal` recipes.

**[5]** — [`docs/reflect.md`](reflect.md) — retrospective pipeline architecture, by component: `session-reviewer` (per-session LLM auditor), `judge-auditor`/`judge` (HYP + PROP triage), `role-judge` (role audit), `hypothesis-intake` (observation intake).

**[6]** — [`docs/glossary.md`](glossary.md) — **Managed venv / managed-venv invariant**, **self-location guard**, **stray shadow**, **out-of-band recovery**, **Install layers (DATA / MANAGED / RUNTIME)**.

**[7]** — [`docs/adr/0010-bootstrap-paradox-self-location-and-forward-safe-config.md`](adr/0010-bootstrap-paradox-self-location-and-forward-safe-config.md) — ADR for the bootstrap paradox, the layered fix, and the absolute-path-immunity insight.

**[8]** — [`docs/ARCHITECTURE.md#materialization`](ARCHITECTURE.md#materialization) — what `self init` writes vs what each session composes, and where every surface receives it.
