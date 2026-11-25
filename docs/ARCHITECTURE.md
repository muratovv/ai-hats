# Architecture

Internal model of ai-hats: components, composition rules, project layout, library structure.

## Component model

Every library root is a flat tree governed by three rules (ADR-0033 / ADR-0034): a folder is a namespace (`::`), a filename without extension is the entity name, and an entity is any file declaring `schema_version: 1` and `type:`:

| Type          | Description                                                           | File convention                                               |
| ------------- | --------------------------------------------------------------------- | ------------------------------------------------------------- |
| **Composite** | Named `+`/`-` expression over entities and composites                 | `<name>.yaml` (`tags: [role, hitl]` for catalog)              |
| **Prompt**    | Markdown delivered into a declared prompt `block`                     | `<name>/prompt.md`, `<name>/priorities.md`, `rules/<name>.md` |
| **Hook**      | Machine binding (`git`, `runtime`, `workflow`, `worktree`, `consent`) | `hooks/<skill>/<name>.yaml`                                   |
| **Operation** | Consent-guarded CLI surface (`surface`, `reader`)                     | `operations/<name>.yaml`                                      |
| **Skill**     | On-demand procedure (`ai_hats.type: skill`) + payload                 | `skills/<name>/SKILL.md` (+ `scripts/`, `references/`)        |
| **Override**  | Regex selector (`apply`) + `expr` appended to composites              | `overrides/<name>.yaml`                                       |

"Role" is not a separate file type: any composite that yields a valid plan is launchable, and the `role` tag marks composites listed in the catalog (`ai-hats list roles`).

### Role customization

You can add or remove composites, prompts, hooks, and skills from a shipped role without forking it by adding a `type: override` file under `<project>/libraries/overrides/` (tracked per project) or `~/.ai-hats/library/overrides/` (user-wide), or by passing an expression on the command line with `-r`.

> A collection of common scenarios with ready-to-use override snippets — see [1].

```yaml
# <project>/libraries/overrides/sre-project.yaml
schema_version: 1
type: override
apply: "^sre$"
expr: "+ dev::python - network-documentation + sre-notes"
```

```bash
# Ephemeral one-session composition (nothing written to disk)
ai-hats -r "sre + dev::python - network-documentation"

# Inspect resolved composition and active hooks
ai-hats config status
ai-hats list overrides
ai-hats list hooks sre
```

Overrides survive `ai-hats self update` and apply on every launch, `config show-prompt`, `list tokens`, and `--dry-run`. If an override's `apply:` regex matches no composite in the library, a startup warning is emitted.

### Composition

- **Four layers (ADR-0033):** `DSL` (library files + config roots + CLI expression) → `processing` (`src/ai_hats/processing/`) → `Plan` (pure, `==`-comparable value) → `Harness` (surface materialization + launch).
- **Non-commutative & order-preserving:** `+` and `-` fold left to right; later terms win inside each prompt block, while the first occurrence of a shared term keeps its position.
- **Unlimited nesting:** composites may include other composites (cycles fail loud); subtracting a composite removes every member it brought.
- **Flat namespace:** folder segments join with `::` (`dev/python.yaml` → `dev::python`); a bare term resolves as a segment suffix and fails loud on zero or ambiguous matches.
- **Last-wins across roots:** a same-named file in a higher root replaces the lower one; `N = N + X` in a higher root extends the lower binding of `N`.

#### Composition flow

From flat DSL to materialized session — one processing pipeline producing a pure `CompositionPlan`, projected into `show-prompt`, `dry-run`, `list tokens`, or a live surface launch:

<p align="center">
  <img src="assets/diagrams/composition-flow.svg" alt="Composition flow diagram" width="520">
</p>

<!-- Source: docs/assets/diagrams/composition-flow.d2 — render: docs/assets/diagrams/render.sh -->

Root order (lowest → highest): shipped `core` → `usage` → `ai-hats-dev` → `ai_hats.skills` entry-point packages → `~/.ai-hats/library/` → `~/.ai-hats/config.yaml` (`library.paths`) → project `ai-hats.yaml` (`library.paths`) → `<project>/libraries/` → `--library`. Composite definitions merge first; `override` files apply afterwards in `(layer, path)` order, followed by the configured expression (`library.default` / `local.yaml` `active`) and any CLI `-r` expression.

<a id="materialization"></a>

### Materialization — where the composition actually goes

Two different moments, and conflating them is the usual source of confusion:

**1. Config → artifact, at `ai-hats self init` / `ai-hats config set`.** Validates
and delta-writes `ai-hats.yaml`, runs migrations, creates the `<ai_hats_dir>`
scaffold, manages `.gitignore`, and installs git hooks. It writes a project-root
prompt file for **agy only** — the AI-HATS-managed block in `./GEMINI.md`, which
the Antigravity CLI reads natively. Claude and cline write nothing to the project
root (ADR-0018).

**2. Session launch.** The role is composed **in memory, per session** — framework
rules and skills are never materialized into the canonical tree — and the
artifacts are written to a per-session dir **outside the project**:
`<cache_root>/sessions/<sid>/`, then handed to the surface by flag (`<cache>` in
the table below is that dir):

| Surface    | Context                                       | Skills                          | Hooks                                                     |
| ---------- | --------------------------------------------- | ------------------------------- | --------------------------------------------------------- |
| **claude** | `--system-prompt-file <cache>/prompt.md`      | `--plugin-dir <cache>/plugin`   | `--settings <cache>/settings.json` (additive)             |
| **agy**    | `--add-dir <cache>/rules` (`rules/GEMINI.md`) | `<cache>/rules/.agents/skills/` | `<cache>/hooks.json` + `<cache>/rules/.agents/hooks.json` |
| **cline**  | `--config <cache>`                            | `<cache>/skills`                | `<cache>`                                                 |
| **kimi**   | `<cache>/kimi-home/AGENTS.md`                 | `--skills-dir <cache>/skills`   | `<cache>/kimi-home/config.toml` (`[[hooks]]`)             |

**The cache is not in the workspace**. `<cache_root>` resolves to
`$AI_HATS_CACHE_HOME` → `$XDG_CACHE_HOME/ai-hats` → `~/.cache/ai-hats`, plus a
per-project subdir keyed `<dirname>-<sha256(abs path)[:8]>` — so two checkouts
sharing a basename never collide. It also holds the update-check probe mirror
and `update-check.json`. Everything under it is machine-only, regenerable and
never versioned; keeping it out of the project spares the watchers, `git status`
runs, greps and indexers that a project tree pays for. Resolvers: `cache_home()`
/ `project_key()` and the `cache` view of `ProjectLayout` in
`packages/ai-hats-core/src/ai_hats_core/layout.py`.

**What this means in practice.** Nothing about a composition change needs a
command. `ai-hats.yaml` and the library roots are re-read at every launch, so
editing a `SKILL.md` body, swapping a role, or adding an override file all land
on the next session by themselves. `self init` is for step 1 above — validating
the config and refreshing the project scaffold — not for making composition
changes take effect — except for a git hook on an event with no
`.githooks/<event>` dispatcher yet, whose stub only `init` / `self init` /
`self update` / the first interactive launch writes. There is no permanent
skill mirror at `.claude/skills/` (retired) and none at
`<ai_hats_dir>/library/skills/` — that directory is the landing spot for a
legacy `.agent/skills/`, not a root the resolver reads. Components **you**
author live in `<project>/libraries/` or `~/.ai-hats/library/`.

Design record: [ADR-0018](adr/0018-unified-artifact-builder.md). The consolidated surface-materialization map — storage roots, write points, hooks integration, cache, cleanup — lives in [ADR-0021](adr/0021-surface-materialization.md).

Switching providers: `ai-hats config set -p claude`.

## Session lifecycle

When a user runs `ai-hats agent <role>`, the runtime opens an interactive provider-CLI session, writes an incremental trace of every request/response, and closes it via a finalizer. The key idea — **a session implicitly ends with a retrospective** (if auto-retro is enabled and the threshold is met): that's the bridge to the judge cycle described in [Reflection loop](#reflection-loop).

<p align="center">
  <img src="assets/diagrams/session-lifecycle.svg" alt="Session lifecycle diagram" width="420">
</p>

<!-- Source: docs/assets/diagrams/session-lifecycle.d2 — render: d2 --sketch --theme=200 -->

The `Bridge` node — entry into auto reflect-session (see the next section). When `policy=off` or the threshold is not met, the session ends without an LLM call.

**Sample artifacts** (synthetic, realistic shape): the per-session disk layout after `session_end` — audit log [2], metrics [3], and transcript [4]. Field reference — [5].

## Backlog state machines

The framework's backlog lives in three parallel state machines: tasks (`HATS-NNN`), hypotheses (`HYP-NNN`), and proposals (`PROP-NNN`). All three are managed through the `rack` CLI and serialized as YAML under `.agent/`.

<p align="center">
  <img src="assets/diagrams/backlog-task-fsm.svg" alt="Task state machine" width="640">
  <br><sub><b>Task (HATS-NNN)</b></sub>
</p>

<p align="center">
  <img src="assets/diagrams/backlog-hyp-fsm.svg" alt="Hypothesis state machine" width="380">
  <br><sub><b>Hypothesis (HYP-NNN)</b></sub>
</p>

<p align="center">
  <img src="assets/diagrams/backlog-prop-fsm.svg" alt="Proposal state machine" width="380">
  <br><sub><b>Proposal (PROP-NNN)</b></sub>
</p>

<!-- Sources: docs/assets/diagrams/backlog-{task,hyp,prop}-fsm.d2 -->

- **Task (`HATS-NNN`)** — a unit of planned work. Happy path — the fixed pipeline `brainstorm → plan → execute → document → review → done` without skipping states. Side routes: `blocked` (returnable to `plan` or `execute`), `failed` (recoverable via `brainstorm`), `cancelled` (administrative close from any non-terminal state), from `review` a rework path back to `execute` for addressing review comments (no worktree merge, unlike `review → done`), and from `done` a reopen path to `execute` is available for finishing epic scope. Shortcut: `rack transition <id> --state done --force --reason "..."` fast-closes a `brainstorm`/`plan` task straight to `done` when the work shipped on master (no worktree theatre). `--force` relaxes the FSM arrow **only**, requires a reason, and journals it; it does not relax the `->done` gate, which covers every road into `done`. Cross-references between cards are typed links — `parent_task`, `depends_on`, `related`, `see_also`, `folded_into`, and the derived `children` and `blocks` — managed via `rack transition <id> --link <kind>:<id>`. On the transition to `plan` a `plan.md` scaffold is created. Consent is not part of rack: a HITL session compiles its composition's `kind: consent` hooks and `type: operation` declarations into session-local wrappers for the canonical `rack` and `ai-hats` commands (ADR-0030, ADR-0034). The runtime guard asks the user and blocks self-grant; the wrapper consumes a grant, legacy launch acknowledgement or one-shot ticket before spawning the original executable. One wrapper decision covers the complete top-level command, including nested worktree effects, and records its use in the bypass journal. `--force` cannot evade this external match. Unsupported provider surfaces fail before the agent starts rather than exposing an unwrapped command.
- **Hypothesis (`HYP-NNN`)** — a claim about system or process behavior. Stays `active` while sessions accumulate verdicts in `validation_log`; closes into `confirmed`, `refuted`, or `stalled` per `exit_criteria`.
- **Proposal (`PROP-NNN`)** — an improvement suggestion: either from reflect-session on self-problem, or filed by hand. Stays `open` until triaged in `reflect hypothesis` → `accepted` / `rejected` / `deferred` / `duplicate`.

### Searching tasks

Finding cards and explaining one are different verbs. `rack ls` filters a flat scan; `rack ls <ID> --deep N` walks the link graph out from a card; `rack context <ID>` returns the full package for one.

Reach for an exact filter first — `--tag`, `--state`, `--parent` match a field outright. `--grep` is the fallback for when all you have is a word, and it is the least precise of the set.

```bash
rack ls --tag epic                    # all epics (by tag)
rack ls --state execute               # exact state match
rack ls --parent HATS-092             # direct children of an epic
rack ls --grep docs                   # case-insensitive SUBSTRING over title + description
rack ls --grep id:HATS-092            # …or over ONE field: id, title, description
rack ls --state done --all            # terminal cards too, without the 30-row cap
rack ls HATS-092 --deep 1             # epic + children + cards depending on it
rack ls HATS-092 --deep 1 --link parent_task   # follow one edge kind only
```

`--grep` is a literal substring, not a regex. Bare, it searches title + description — so an id-shaped needle finds the cards that *mention* an id, not the ones that *have* it; `id:` picks the haystack instead. An unknown prefix stays literal, so a `path.py:42` needle still works. Filters are read-tolerant: a card lacking the field is excluded rather than erroring.

## Reflection loop

Every session becomes a structured retrospective: a pure-Python factual layer (metrics, files, commits, closed tasks) plus an LLM narrative with verdicts on active HYPs and votes on PROPs. Auto-retro is triggered by the `session_end` hook per the `off | always | smart | hint` policy.

The cycle has two parts: **auto reflect-session** (per session) feeds the HYP log and PROP inbox; **manual reflect hypothesis** (user-initiated, two-phase) triages the accumulated backlog.

**Sample artifacts** (synthetic, realistic shape): one `hats-session-review/v1` markdown [6], one hypothesis with an append-only `validation_log` [7], and one proposal with co-sign `votes[]` [8]. Field reference for both fixture trees — [9].

### Auto reflect-session (per session)

Triggered after `session_end` when `policy ∈ {always, smart}` and the threshold is met. One LLM call in the session-reviewer role; the output is verdicts on every active HYP and an optional self-problem PROP. The persistent artifacts — HYP `validation_log` and PROP inbox — become inputs to manual triage.

<p align="center">
  <img src="assets/diagrams/auto-reflect-session.svg" alt="Auto reflect-session diagram" width="520">
</p>

<!-- Source: docs/assets/diagrams/auto-reflect-session.d2 -->

### Manual reflect hypothesis (triage)

When HYPs and PROPs have piled up — the user runs `ai-hats reflect hypothesis`. Triage runs in two phases (ADR-0007): Phase 1 (`judge-auditor`, read-only audit) produces a draft report with proposed verdicts and mutations, and Phase 2 (`judge`, HITL) discusses the draft with the supervisor, ack's mutations, and bulk-commits status updates.

<p align="center">
  <img src="assets/diagrams/manual-reflect-all.svg" alt="Manual reflect-all diagram" width="520">
</p>

<!-- Source: docs/assets/diagrams/manual-reflect-all.d2 -->

Full guide (policies, session-reviewer, manual triage, hypothesis workflow) — see [10].

## Project structure

```
.agent/                                # Active components (generated)
  rules/                               # Physical copies of rules from the role
  skills/                              # Physical copies of skills
  hooks/                               # Hook scripts
  backlog/
    tasks/<ID>/                        # Task card + plan.md + retrospective.md
    proposals/PROP-NNN.yaml            # Improvement proposals (see `rack proposal`)
  STATE.md                             # Tabular index + current task state
  hypotheses/HYP-NNN.yaml              # Hypothesis backlog (see `rack hyp`)
  retrospectives/
    sessions/<id>.md                   # SessionReviewV1 (facts + narrative + HYP verdicts + PROP actions)
<ai_hats_dir>/sessions/runs/
  session_<ID>/                        # trace.log, audit.md, metrics.json, transcript.txt, meta_prompt.txt
ai-hats.yaml                           # Project config + role + feedback
GEMINI.md                              # agy only — managed block; see Materialization
```

## Library layout

The shipped library is split into three layers inside the installed `ai_hats_library` package (sourced from `packages/ai-hats-library/src/ai_hats_library/`):

```
ai_hats_library/
  core/                              # engine fundament — required at runtime
    <name>.yaml + <name>/prompt.md   # composites: initial-wizard, session-reviewer, judge-auditor, judge, role-judge, role-auditor, hypothesis-intake, test-agent, trait-base, trait-agent, trait-analyst-base, base-judge, base-auditor, ...
    rules/<name>.md                  # RULES prompts: global_rule_*, rule_backlog_discipline, dev_rule_comment_discipline, dev_rule_tool_call_hygiene
    hooks/<skill>/<name>.yaml        # runtime, git, workflow, worktree, and consent hook entities
    operations/<name>.yaml           # consent-guarded operations: rack.transition, wt.merge, wt.discard, fs.remove
    skills/<name>/SKILL.md           # hatrack, backlog-create, context-*, review-*, judge-*, role-coherence-protocol, request-supervisor, ...
    pipelines/                       # execute, human, reflect-{session,role,all,hypothesis-phase1,hypothesis-phase2,issue}
    initial_injections/              # initial-wizard, reflect-all, reflect-role, reflect-hypothesis, reflect-hypothesis-interactive
    templates/githooks/              # dispatcher + managed hook scripts
  usage/                             # curated content catalog — opt-in
    <name>.yaml + <name>/prompt.md   # composites: assistant, dev-python, dev-web, behaviorist, architect, sre, go-dev, tech-writer, designer, trait-se-mindset, skill-engineer, dev/<lang>, env/<env>, leader, worker
    rules/<name>.md                  # dev_rule_secure_coding, env_rule_proxmox_infra
    hooks/<skill>/<name>.yaml        # usage-layer runtime/git/worktree hook bindings
    skills/<name>/SKILL.md           # 55+ skills (golang-*, terraform, ansible, observability, system-design, ...)
  ai-hats-dev/                       # this repository's own maintainer/curator layer
    <name>.yaml + <name>/prompt.md   # maintainer, role-curator, ai-hats-dev, ai-hats-gates
    rules/<name>.md                  # rule_composition_value_contract
    hooks/<skill>/<name>.yaml        # card gates, pre-push, skill-lint, rule-delivery, ticket-id, worktree-venv
    skills/<name>/SKILL.md           # quality-gate, doc-protocol, d2-diagrams, red-attribution, ...
```

All three layers load in order `core` → `usage` → `ai-hats-dev`. User and project roots layer on top via `~/.ai-hats/library/`, `~/.ai-hats/config.yaml` (`library.paths`), project `ai-hats.yaml` (`library.paths`), `<project>/libraries/`, and `--library` — see [11].

Vendored `golang-*` skills carry the upstream commit SHA, LICENSE, and attribution in `metadata.yaml.upstream.*`.

### Skill template

Every skill follows the canonical format (see `skill-template`):

```markdown
# Skill Name

One-line purpose.

## When to Use ← activation triggers

## <Main Section> ← Procedure | Checklist | Workflow | Conventions

## Completion ← completion criteria

## Anti-Patterns ← common mistakes
```

Patterns: `protocol`, `checklist`, `orchestrator`, `reference`, `template`.
Frontmatter declares `name`, `description: >-`, `license`, and `ai_hats: {schema_version: 1, type: skill}` (single-file `SKILL.md`, no `metadata.yaml` sidecar for native skills).

Hook bindings live as standalone `type: hook` YAML files (`hooks/<skill>/<name>.yaml`) pointing at scripts inside the skill directory via relative `run:`:

```yaml
# hooks/my-skill/pre-commit-check.yaml
schema_version: 1
type: hook
kind: git
at: pre-commit
run: ../../skills/my-skill/git_hooks/check.sh
```

`ai-hats init` generates a dispatcher at `.githooks/<event>` and sets
`core.hooksPath` to that directory's **absolute** path, idempotently — a
relative value would be resolved against whichever working tree git runs in,
leaving every linked worktree ungated. Nothing is copied: the dispatcher asks
the composition for the event's gates at commit time and runs them in place
(ADR-0020 D3), so a `self update` needs no re-materialization step. If the user
has already configured a `core.hooksPath` or has their own dispatcher without
our marker — those are not touched; a warning with instructions is printed.

### Skill ↔ tool dependencies (`requires`, ADR-0016)

A skill is portable content that *uses* a tool, so the dependency arrow points
from the skill to the tool — never the reverse. A skill declares the tools it
needs in the same `ai_hats:` frontmatter block, provider-neutral:

```yaml
# <skill>/SKILL.md frontmatter
ai_hats:
  requires:
    cli:
      - name: ai-hats-rack
        check: "rack --help"                 # presence probe
        hint: "pip install ai-hats-rack"     # actionable install guidance
    mcp: []                                   # neutral command/args/env/transport
```

ai-hats verifies `requires` at compose/session time and **warns** with the
`hint` — it never auto-installs. The engine that satisfies a `requires.cli` is a
*provided tool*, installed on `PATH` as an ordinary console entry (e.g.
`ai-hats-rack` exposes a `rack` `[project.scripts]` entry). Engine-owned skills bind
to their engine via `requires`, **not** by physical co-location inside the engine
package: `hatrack` stays in the library content layer and declares
`requires.cli: ai-hats-rack`; `ai-hats-rack` ships no skill. The
`ai_hats.skills` entry-point registry remains the discovery seam for out-of-tree
skill sources (third-party skill packages).

### Shared-state guard

Some operations write shared state. The framework asks before they run:

1. **`pre_bash_shared_state_guard.sh`** asks before the command runs.
   Wired into the session by `ClaudeSurface.plan` — a runtime-hook row of the plan (ADR-0036 D2).
   `irreversible` (`gh pr merge`, `git push --force` and the other force spellings),
   `gated` (an ordinary `git push`) and `shared` (`gh pr create` / `close`,
   `gh issue comment`, `gh release create`) all take that ask. `shared` says the
   write is reversible. The always-on rule that used to restate this is gone:
   the refusal is the policy.

2. **`pre-push-shared-state.sh`**
   (`packages/ai-hats-library/src/ai_hats_library/core/skills/git-mastery/git_hooks/pre-push-shared-state.sh`)
   is the git backstop for a non-fast-forward push that never went through the
   PreToolUse hook. Branch creations and deletions short-circuit.

   `AI_HATS_SHARED_STATE_ACK=1` overrides both, but it does NOT reach them the
   same way. The git hook runs inside the `git push` process, so a per-command
   prefix works: `AI_HATS_SHARED_STATE_ACK=1 git push ...`. The PreToolUse hook
   runs *before* the command it judges is a process, so a prefix never reaches
   it — it reads the ack from its own environment, set where the
   agent is launched, which pre-approves the whole session. That export stops at
   the session it was given in: a sub-agent is a different session and the launch
   blanks the flag for it (`constants.BYPASS_FLAGS_NOT_INHERITED`).

**Surface asymmetry.** The guard is a runtime hook, so it reaches every
surface with a hook channel — claude, agy, codex, cline, grok, kimi and opencode
each wire the composition's runtime-hook rows into their session tree from the
plan (`Surface.plan`). On agy, `<cache>/rules/.agents/hooks.json` (exposed via
`--add-dir <cache>/rules`) invokes the session dispatcher against
`<cache>/hooks.json` on `PreToolUse` and `PostToolUse`. On kimi the rows land in a per-session `KIMI_CODE_HOME`
(`<cache>/kimi-home/config.toml`), because kimi reads hooks from its global
config only — the session home snapshots that config, symlinks credentials
back, and also carries the session's `AGENTS.md` (kimi injects
`$KIMI_CODE_HOME/AGENTS.md` into every prompt, which is how the HITL role
reaches the agent without touching the project tree).

**Runtime hook entities.** Beyond the built-in guard, any `type: hook` file
with `kind: runtime` (`at: PreToolUse | PostToolUse`, `matcher:`, `run:`) enters
the composition plan when named by a composite or override and rides the same
session wiring. See [how-to-extend.md](how-to-extend.md).

### Worktree lifecycle hooks

Worktree hooks (`kind: worktree`, `at: wt_in | wt_out`) run at the boundary of
an `ai-hats wt` worktree rather than on git events or tool use (ADR-0012,
ADR-0034). `wt_in` seeds gitignored data *into* a fresh worktree
(warn-and-continue); `wt_out` drains it *out* before any teardown route and is
**fail-closed** — a failing drain aborts the teardown so gitignored data is
never silently destroyed, with `--skip-hooks` as the conscious escape.
Credentials are copied *in* freely (same-user co-location) but **never harvested
out** into a persistent backup by construction (creds boundary: ADR-0012 D5).
Author-facing contract: [how-to-extend.md](how-to-extend.md#worktree-lifecycle-hooks).
Engine architecture & overview: [docs/wt/](wt/README.md).

```mermaid
flowchart TD
    compose["compose plan<br/>(collect wt_in / wt_out hooks)"]
    create["ai-hats wt create"]
    wt["worktree<br/>(tracked git state only)"]
    work["agent works"]
    teardown["wt merge / discard / cleanup"]
    drained{"wt_out hook ok?"}
    done["torn down<br/>(nothing lost)"]
    abort["ABORT teardown<br/>worktree + branch preserved"]

    compose -->|"plan hooks"| create
    create -->|"run wt_in (warn-continue)<br/>e.g. seed .env"| wt
    wt --> work --> teardown
    teardown -->|"run wt_out BEFORE removal"| drained
    drained -->|yes| done
    drained -->|"no — fail-closed"| abort
    drained -->|"--skip-hooks (force)"| done
```

### Sample role composite

```yaml
# assistant.yaml
schema_version: 1
type: composite
tags: [role, hitl]
summary: general-purpose development assistant
expr: >-
  assistant::prompt + assistant::priorities
  + trait-base + trait-agent + trait-se-mindset
  + dev::python + dev::shell
```

```markdown
<!-- assistant/prompt.md -->
---
schema_version: 1
type: prompt
block: body
---

# ROLE: PRIMARY AUTOMATION ASSISTANT

...
```

## References

**[1]** — [`docs/how-to.md`](how-to.md) — flat-library override recipes (add a skill, change provider, project notes).

**[2]** — [`tests/fixtures/real_session/audit.md`](../tests/fixtures/real_session/audit.md) — synthetic per-session audit log.

**[3]** — [`tests/fixtures/real_session/metrics.json`](../tests/fixtures/real_session/metrics.json) — synthetic per-session metrics file.

**[4]** — [`tests/fixtures/real_session/transcript.txt`](../tests/fixtures/real_session/transcript.txt) — synthetic per-session transcript.

**[5]** — [`tests/fixtures/real_session/README.md`](../tests/fixtures/real_session/README.md) — field reference for the per-session fixture tree.

**[6]** — [`tests/fixtures/real_session/session-review.md`](../tests/fixtures/real_session/session-review.md) — synthetic `hats-session-review/v1` artifact (`hypothesis_verdicts[]`, `proposal_actions[]`, `self_problems[]`).

**[7]** — [`tests/fixtures/real_backlog/HYP-001-sample.yaml`](../tests/fixtures/real_backlog/HYP-001-sample.yaml) — synthetic hypothesis with `validation_log`.

**[8]** — [`tests/fixtures/real_backlog/PROP-001-sample.yaml`](../tests/fixtures/real_backlog/PROP-001-sample.yaml) — synthetic proposal with co-sign `votes[]`.

**[9]** — [`tests/fixtures/real_backlog/README.md`](../tests/fixtures/real_backlog/README.md) — field reference for the backlog fixture tree.

**[10]** — [`docs/how-to-feedback-loop.md`](how-to-feedback-loop.md) — policies, session-reviewer, manual triage, hypothesis workflow.

**[11]** — [`docs/how-to-extend.md`](how-to-extend.md) — library layout, override precedence, recipes for your own roles / traits / rules / skills.
