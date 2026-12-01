# How to extend ai-hats with your own components

Add your own roles, traits, rules, skills, and pipelines to ai-hats — without forking the package. For `ai-hats.yaml` overlay tweaks (add a skill to an existing role, change provider, etc.) see [1]. For implementing a custom pipeline step in Python, see [2] §1.

## The shipped library: two layers

When you install ai-hats, two layers ship as built-in content:

- **`core/`** — engine fundament. System roles (`initial-wizard`, `session-reviewer`, `judge-auditor`, `judge`, `role-judge`, `hypothesis-intake`, `test-agent`), base traits (`trait-base`, `trait-agent`, `base-judge`, `base-auditor`, `trait-reflect-mode`), global rules, foundational skills (`hatrack`, `git-mastery`, `context-*`, `review-*`, etc.), and all reflect-pipeline YAML. Without these, `ai-hats init` / `ai-hats self init` / reflect pipelines do not work.
- **`usage/`** — curated content catalog. Opinionated roles (`assistant`, `dev-python`, `dev-web`, `behaviorist`, `architect`, `sre`, `go-dev`, `tech-writer`), domain traits (`trait-se-mindset`, `dev::python`, `dev::web`, `dev::shell`, `dev::go-*`, `env::proxmox`, …), and the optional skills (golang, terraform, ansible, observability, system-design, component authoring, …).

Both layers load at runtime, `core` → `usage`, and a later layer wins a name it shares with an earlier one. Project-specific roles, traits, and gates sit above them in `<project>/libraries/` — see this repository's own `libraries/` (`maintainer`, `ai-hats-dev`, `ai-hats-quality-gate`) as a working reference.

Deciding which layer a *new* component belongs to is `CONTRIBUTING.md` § "Library structure: the layers"; in this repo it is `behaviorist`'s call.

## Override points (last-wins precedence)

When resolving a component by name, ai-hats walks these paths in order; **later paths win** over earlier ones:

| # | Path                                                    | Owner               |
| - | ------------------------------------------------------- | ------------------- |
| 1 | `<pkg>/ai_hats_library/core/`                           | built-in (shipped)  |
| 2 | `<pkg>/ai_hats_library/usage/`                          | built-in (shipped)  |
| 3 | `ai_hats.skills` entry-point packages                   | out-of-tree plugins |
| 4 | `~/.ai-hats/library/`                                   | user-global         |
| 5 | each path in `~/.ai-hats/config.yaml` (`library.paths`) | user-global config  |
| 6 | each path in `ai-hats.yaml` (`library.paths`)           | project-config      |
| 7 | `<project>/libraries/`                                  | project-local       |
| 8 | CLI `--library` extras (rarely used)                    | session-scoped      |

So `~/.ai-hats/library/my-role.yaml` is visible to every project on your machine; `<project>/libraries/my-role.yaml` is visible only to that project; both override anything with the same full entity name in the shipped layers.

> **Redefinition vs `type: override`.** The table above is the root order for
> **entity definitions** (composites, prompts, hooks, operations, skills) and
> for **override files** (`overrides/*.yaml`). Put a same-named file in a higher
> root only when you want to **redefine** (own) that entity completely —
> including its `tags`. When you only want to add or subtract terms on a shipped
> role without forking it, add a `type: override` file under
> `<project>/libraries/overrides/` or `~/.ai-hats/library/overrides/` (see [1]).

## Worked example: add your own role

Every library root follows three flat rules (ADR-0034): a folder is a namespace
(`::`), a filename without extension is the entity name, and every entity
declares `schema_version: 1` and `type:`. A "role" is any `type: composite`
tagged `role`.

Add `code-reviewer` to one project:

```bash
mkdir -p libraries/code-reviewer
cat > libraries/code-reviewer/prompt.md <<'MD'
---
schema_version: 1
type: prompt
block: body
---
# ROLE: CODE REVIEWER

You review code for correctness, security, and clarity. Quote exact
lines with file:line refs. Lead with the finding, not the methodology.

## Guardrails
- Do not rewrite the author's code — propose; the author applies.
- Flag, don't fix: a review that silently edits is not a review.
MD

cat > libraries/code-reviewer/priorities.md <<'MD'
---
schema_version: 1
type: prompt
block: PRIORITIES
---
1. Specificity
2. Constructive-tone
3. Brevity
MD

cat > libraries/code-reviewer.yaml <<'YAML'
schema_version: 1
type: composite
tags: [role, hitl]
summary: code reviewer focusing on correctness, security, and clarity
expr: >-
  code-reviewer::prompt + code-reviewer::priorities
  + trait-base + trait-agent + trait-se-mindset
  + systematic-debugging
YAML

ai-hats config set -r code-reviewer
ai-hats config status
```

`ai-hats list roles` will now show `code-reviewer` alongside the built-in roles.

To make the role visible to **every** project on the machine, put the same files under `~/.ai-hats/library/code-reviewer.yaml` and `~/.ai-hats/library/code-reviewer/` instead.

### The `## Guardrails` convention

A role prompt MAY carry a `## Guardrails` section: role-specific constraints —
what this role must NOT do and where it is weak (`Do not… / Never… / Delegate… /
Weak at…`).

- **Role-level, not shared composite/skill.** Guardrails live in the role's own
  `prompt.md`. They express the boundaries of *this role*, not behavior shared
  via helper composites or skills.
- **Place it early** — right after the identity paragraph, before `## Workflow`.
  LLMs attend most strongly to the start and end of the context and recall
  middle content measurably worse — the "lost-in-the-middle" / U-shaped attention
  effect (Liu et al. 2023, *Lost in the Middle: How Language Models Use Long
  Contexts*, TACL; arXiv:2307.03172). Guardrails sit early so they frame
  everything below instead of being buried mid-prompt where recall degrades.
- **Role-specific only.** Do not restate global rules (destructive-action,
  shared-state) or paraphrase the role's own `## Workflow`. If a constraint is already
  enforced by a rule or skill, it does not belong here.
- **Minimal.** A handful of imperative bullets, not prose. A role with nothing
  role-specific to add omits the section entirely.

## Adding your own reusable composite (trait)

A reusable composite bundles prompts, hooks, skills, and other composites
(nesting is unlimited; cycles fail loud). Same `type: composite` format, without
the `role` tag:

```bash
mkdir -p libraries/my-domain
cat > libraries/my-domain/prompt.md <<'MD'
---
schema_version: 1
type: prompt
block: body
---
## MY-DOMAIN BEHAVIOR

<text injected into the prompt when this composite is included>
MD

cat > libraries/my-domain.yaml <<'YAML'
schema_version: 1
type: composite
expr: my-domain::prompt + my-skill
YAML
```

Reference it in any composite's `expr:` or an `override`:

```yaml
expr: trait-base + my-domain
```

Namespaced composites use folders: `dev::go-grpc` maps to `dev/go-grpc.yaml` on
disk.

## Adding your own rule

Before you do: a rule is the most expensive mechanism available. Its body sits in
the prompt on every turn of every role that composes it, while a skill keeps only
its description resident and a hook costs nothing at all. If the invariant can be
checked by a machine — a PreToolUse hook, a git hook, a CLI gate — write that
instead. Re-derive the numbers for your own library with `ai-hats list tokens <role> --approx`.

Making that choice — and proving it reached the prompt afterwards — is what the
`behaviorist` role is for: `ai-hats -r behaviorist`. It carries the authoring
craft, the verification procedure, and the shell and Python gear a hook needs,
because the first answer to a misbehaving agent is automation and only the
second is prose. To stay in the role you are already wearing, run
`ai-hats -r "<role> + skill-engineer"` (or add a `type: override` under
`<project>/libraries/overrides/`) — knowing it brings the craft without the gear.

In the flat model, a rule is a `type: prompt` file with `block: RULES` and an
optional `heading:`:

```bash
mkdir -p libraries/rules
cat > libraries/rules/my-rule.md <<'MD'
---
schema_version: 1
type: prompt
block: RULES
heading: my-rule
---
# Rule: My Rule

Use this rule when you need to constrain X. Do not do Y unless Z holds.
MD
```

Attach it by adding `+ my-rule` to a composite or `override` expression.

## Adding your own skill

A skill is a procedure or checklist (something with decision logic or steps).
It is the one folder-shaped entity (owned by the Agent Skills spec):

```
libraries/skills/my-skill/
└── SKILL.md          # frontmatter (name, description, license, ai_hats) + procedure body
```

```bash
mkdir -p libraries/skills/my-skill
cat > libraries/skills/my-skill/SKILL.md <<'MD'
---
name: my-skill
description: >-
  Short capability statement. Use when <trigger>.
license: MIT
ai_hats:
  schema_version: 1
  type: skill
---
# Skill: My Skill

## When to Use
- ...

## Procedure
1. ...
2. ...
MD
```

Attach it by adding `+ my-skill` to a composite or `override` expression.

## Declaring hooks

Every hook kind in the flat model uses one entity type — `type: hook` YAML files
under `hooks/<skill>/<name>.yaml` (the script payload lives beside its skill and
is referenced via a relative `run:` path inside the same root):

- **`kind: git`** — gate script run on a git event (`at: pre-commit`,
  `pre-push`, `post-commit`, …). Never copied: `ai-hats self init` installs a
  `.githooks/<event>` dispatcher that resolves the composed plan's hooks at
  commit time and runs each script in place.
- **`kind: runtime`** — provider runtime hook (`at: PreToolUse | PostToolUse`,
  `matcher: <Claude tool regex>`, `run: <script>`).
- **`kind: workflow`** — FSM edge / app hook (`app: rack | wt`, `object:`,
  `at: '->done' | pre-merge`, `run: <script>`, `on_error: refuse | warn`).
- **`kind: worktree`** — worktree lifecycle hook (`at: wt_in | wt_out`, optional
  `"on": [merge, discard, cleanup]` for `wt_out`, `run: <script>`). Full
  contract in [Worktree lifecycle hooks](#worktree-lifecycle-hooks) below.
- **`kind: consent`** — consent guard on a declared `type: operation`
  (`operation: rack.transition`, `at: '->done'`).

```yaml
# libraries/hooks/my-skill/guard.yaml
schema_version: 1
type: hook
kind: runtime
at: PreToolUse
matcher: Bash                              # Claude tool name or regex (e.g. Edit|Write)
run: ../../skills/my-skill/hooks/guard.sh  # relative path inside the same root
```

Wire both the skill and its hook(s) in a composite or override:

```yaml
expr: "+ my-skill + hooks::my-skill::guard"
```

(Or bare `+ guard` when unique across the library.)

**Several hooks may share a matcher.** Create one `type: hook` YAML per binding;
each script should have a distinct filename so materialized runtime hook names
never collide. **Every matched runtime hook runs**: a hook is not skipped
because an earlier one objected, so each one's side effects — journal writes
included — happen either way. Order decides only the **verdict**, which is the
first objector's.

**Name the tool in Claude's vocabulary, always.** `matcher: Bash`,
`matcher: Edit|Write|MultiEdit` — even for a project that runs on another
surface. Each surface knows its own names and translates at spawn: agy calls the
terminal tool `run_command` and spells its argument `CommandLine`, Codex calls
the editor `apply_patch`, and `<surface>/claude_hook_adapter.py` maps both the
name and the payload before your script ever runs. Enumerating other surfaces'
names in your `matcher` is not needed and does not help — a row that says
`Bash|run_command` guards exactly what `Bash` already guarded.

Your script therefore reads ONE dialect: `tool_input.command`,
`tool_input.file_path`, `tool_name`. Do not add a second reading for
`toolCall.args` or `CommandLine`.

## What every hook is told about the call

Every hook **ai-hats itself spawns** — a bound check on an FSM edge, a worktree
lifecycle hook, a startup check — receives `AI_HATS_HOOK_CALL`: one JSON object
describing *this* run, beside the plain scalars (`AI_HATS_TASK_ID`,
`AI_HATS_WORKTREE_PATH`, …) that shell keeps reading directly. Git hooks are the
exception: git spawns them, possibly with no ai-hats process alive, so their
per-call shape is git's.

```json
{"v":1,"selector":"->done","event":"review->done","from":"review","to":"done",
 "task_id":"HATS-1724","actor":"human:fedor","force":false,
 "worktree":"/tmp/wt-…","tasks_dir":"/…/backlog/tasks","project_dir":"/…"}
```

| field                 | what it answers                                                             |
| --------------------- | --------------------------------------------------------------------------- |
| `v`                   | contract version — bumped only when a field is removed, retyped or re-meant |
| `selector`            | which declaration called (`->done` — the row's own spelling)                |
| `event` / `from`/`to` | which road was actually taken (`review->done`); `null` off the FSM channel  |
| `actor`               | who moved the card — see below                                              |
| `force`               | whether the transition was forced                                           |
| the paths             | the tree, the backlog and the project this call is about; `null` when none  |

**A field that does not apply is `null`, never a missing key.** That is the one
thing the envelope gives you that a scalar cannot: an absent scalar is
indistinguishable from a legitimately empty one, so a gate reading an absent
`AI_HATS_WORKTREE_PATH` as "no commits here, nothing to gate" waves the
transition through. An absent *envelope* means "no contract" — refuse on that.

**Reading it.** No parser is shipped, and none is needed — `jq` when you have
it, `python3` otherwise:

```bash
# hook-call-reader — pinned verbatim by tests/test_doc_hook_call_reader.py
hook_call_field() {
    if command -v jq >/dev/null 2>&1; then
        jq -r --arg f "$1" '.[$f] // empty' <<<"${AI_HATS_HOOK_CALL:-}"
    elif command -v python3 >/dev/null 2>&1; then
        python3 -c 'import json,os,sys; print(json.loads(os.environ.get("AI_HATS_HOOK_CALL") or "{}").get(sys.argv[1]) or "")' "$1"
    fi
}
```

**Telling automation from a person.** `rack:` is the framework's reserved space
— `rack:epic-automation`, `rack:hyp-autoclose`, `rack:reflect`,
`rack:session-reviewer`. Nothing a person or an agent runs can mint it: the CLI
spells `session:<id>` inside a session and `human:<login>` outside one. So the
predicate is a prefix test, and it matters most on a wide selector, where your
row also fires on moves the framework makes itself:

```bash
# a gate that only judges human moves
case "$(hook_call_field actor)" in
    rack:*) exit 0 ;;   # the framework moved this card, not a person
esac
```

Do **not** compare against `"user"` — no road ever produces that value.

**What is deliberately not in the envelope.** Whether the card is an epic: it is
a scan of the card's children, and a script that needs it can run that scan
itself against `tasks_dir`. Whether a human or an agent is driving: that is a
property of the *session*, and `AI_HATS_SESSION_IDENTITY` already carries it.

Every session also inherits `AI_HATS_LIBRARY_DIR`: the session catalog, raw
files of the entities that survived the fold, at the paths they have in the
library. The hook chooses which of those files it reads; the host does not
filter them (ADR-0040).

## Declaring tool dependencies from a skill (`requires`)

If your skill *drives an external tool* (a CLI, or an MCP server), declare that
need in the same `ai_hats:` block rather than assuming the tool is present. The
skill stays portable; the tool is *provided* separately (ADR-0016):

```yaml
# libraries/skills/my-skill/SKILL.md frontmatter
---
name: my-skill
description: When to invoke and what it does.
ai_hats:
  requires:
    cli:
      - name: ai-hats-rack
        check: "rack --help"                 # presence probe
        hint: "pip install ai-hats-rack"     # shown if the probe fails
    mcp: []
---
```

ai-hats verifies `requires` at compose/session time and **warns** with the
`hint` if a tool is missing — it never auto-installs (every provider surface
gates tool installation behind explicit consent). The shipped `hatrack`
skill is the live example: it declares `requires.cli: ai-hats-rack` and drives
the `rack` CLI, but lives in the library content layer — it is *not*
bundled inside the `ai-hats-rack` engine package.

On session creation, the assembler mirrors skill-owned scripts under the
surface's skill tree, standalone hook bundles under
`<cache>/sessions/<sid>/hooks/<bundle>/`, and shared hook helpers under
`<cache>/sessions/<sid>/hooks/_lib/`. A hook-only bundle keeps its payload
beside its declaration and needs no `SKILL.md`. `hook_exec.py` injects
`AI_HATS_HOOK_HOME`, `AI_HATS_HOOK_LIB` (pointing at the frozen `_lib` copy in
session, or the live library helpers outside a session), `PYTHONPATH`, and
`AI_HATS_BYPASS_JOURNAL` into every hook child so hooks share helpers without
relative symlinks. `ClaudeSurface` wires managed entries into the session's
`settings.json` pointing directly to either copy.

Two behaviours worth knowing:

- **Fail-loud validation.** `type: hook` files with `kind: runtime` are
  validated at parse/join time and reject (naming the offending hook file) an
  unknown event (`PreToolUse` / `PostToolUse` only), a missing `matcher` or
  `run` path, a payload escaping its library root, or colliding hook basenames.
- **Surface wiring.** Every surface with a runtime-hook channel (`claude`,
  `agy`, `codex`, `cline`, `grok`, `kimi`, `opencode`) translates the plan's
  runtime hooks into its native session hook wiring.

Events recognised today are `PreToolUse` and `PostToolUse` (the set is open).
Materialized scripts run on tool use — treat them as a security surface (see
`SECURITY.md`). The shipped shared-state guard is the canonical example
of a wired `PreToolUse` hook; `tool-call-hygiene` pairs a non-blocking
`PreToolUse` Bash nudge with its skill; `py-security-lint` is a hook-only
`PostToolUse` `.py` ruff security check.

> **Write-path discipline — never derive a WRITE path from `__file__` depth.**
> Since 2026-08-08 the session mirror copies the *whole* skill directory, so
> `__file__` does sit beside its siblings — but it sits inside a per-session tree
> that dies with the session, and inside the skill's own source tree when the
> hook is run directly. A hook that builds a WRITE target by walking up from
> `__file__` (e.g. `Path(__file__).parent.parent/…`) therefore writes relative to
> *whichever root it happens to be running from* — and when it is invoked from a
> non-materialized location (the skill's dev repo, a smoke test) that
> path can land **inside the committed source tree** (the secret-guard wrote a
> telemetry `.log` into `skills/…/user-hooks/`). Instead, take the
> writable anchor from **`$AI_HATS_DIR`** — the engine exports it into the
> hook's environment (`ClaudeSurface.get_env`), resolving to `<ai_hats_dir>`.
> It MAY be absent under a direct `claude` launch (no `ai-hats` wrap), so a hook
> must **self-protect**: refuse any candidate path under a source tree
> (`*/skills/*`, `*/library/*`) and fall back to an XDG state dir (`$XDG_STATE_HOME`)
> or `/tmp`. `__file__` stays fine for *reading* script-adjacent data — the rule
> is about writes.

### Git hooks: coexistence with the repo's own hook manager

Git honours exactly one `core.hooksPath`, so installing the `.githooks/`
dispatchers could shadow a hook manager the repo already uses
(simple-git-hooks, husky, lefthook, pre-commit). ai-hats therefore chains
instead of shadowing:

- **`core.hooksPath` unset** — it is pointed at `.githooks`; after the
  `.d/` chain each dispatcher also invokes `.git/hooks/<event>` (git's
  default location, where e.g. simple-git-hooks materializes its hooks)
  when present and executable.
- **`core.hooksPath` pre-set elsewhere** (husky's `.husky`, etc.) — ai-hats
  takes it over LOUDLY: the displaced dir is recorded in the local git
  config key `ai-hats.previousHooksPath`, the dispatcher chains to
  `<previous>/<event>`, and the notice carries the revert command
  (`git config core.hooksPath <previous>`).

Chaining is live — no snapshot — so a manager regenerating its hooks (e.g.
simple-git-hooks on `npm install`) keeps working without re-running ai-hats.
ai-hats hooks run first; a non-zero chained hook blocks the event like any
native hook, and stdin-protocol events (`pre-push`, …) replay the protocol
to the chained hook. A script you drop into `.githooks/<event>.d/` runs after
the resolved gates and is never swept — ai-hats writes nothing there at all
(create the directory yourself), so there is nothing for it to mistake for its
own.

### Worktree lifecycle hooks

`ai-hats wt` gives a task or sub-agent its own branch + filesystem checkout. By
construction that checkout carries **only the base branch's tracked git state** —
anything gitignored (`.venv`, `.env`, build caches, review sidecars) is absent when
the worktree is born and destroyed when it is torn down. **Worktree lifecycle
hooks** are the escape hatch: component-declared scripts that run at the two ends of
that lifecycle, so a skill can seed gitignored data *in* at create and drain it *out*
before teardown (ADR-0012).

Declare them as `type: hook` files with `kind: worktree`:

```yaml
# libraries/hooks/my-skill/seed-env.yaml
schema_version: 1
type: hook
kind: worktree
at: wt_in
run: ../../skills/my-skill/hooks/seed-env.sh
```

```yaml
# libraries/hooks/my-skill/drain.yaml
schema_version: 1
type: hook
kind: worktree
at: wt_out
"on": [merge, discard, cleanup]          # quote "on" in YAML 1.1; omit = all
run: ../../skills/my-skill/hooks/drain.sh
```

**Whose hooks.** The set is collected once, at create, from the composition of the
role the **session** runs under (the identity in `AI_HATS_SESSION_IDENTITY`), or
the project's configured role outside a session — never from a card's `role`
field, which names who should do the task, not who is entering the tree. Both
roads (`rack transition … execute` and `ai-hats wt create`) resolve it the same
way, and the execute edge's work-log line names the role it provisioned for.

**Who fires where.** The two events sit at opposite ends of the worktree lifecycle
and have deliberately different failure postures:

| Hook     | Fires                                                                                                                              | On failure                                                                                                                             | Escape         |
| -------- | ---------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- | -------------- |
| `wt_in`  | once, **after** `git worktree add` (the checkout exists; gitignored seeds don't collide with tracked files)                        | **warn-and-continue** — a missing seed is friction, not data loss                                                                      | —              |
| `wt_out` | **before** the worktree dir is removed, on every teardown route: `ai-hats wt merge`, `wt discard`, `wt cleanup` (+ already-merged) | **fail-closed** — a non-zero exit, timeout, or missing script **aborts the teardown**; worktree + branch are preserved, error surfaced | `--skip-hooks` |

The asymmetry is the point: a failed seed-in just means the agent re-fetches a dep,
but a failed drain-out could **destroy** gitignored data the supervisor cares about
(the motivating incident: review notes left in a worktree sidecar, lost on
`wt merge`). So `wt_out` defaults to refusing the teardown rather than losing data;
`--skip-hooks` is the conscious "force it, I accept the loss" escape. `on:` narrows a
`wt_out` hook to specific routes (a subset of `merge` / `discard` / `cleanup`); omit it
for all three. `wt_in` ignores `on:` — it fires once, at create.

**Execution contract.** Each hook runs as a subprocess with:

- **Env:** `AI_HATS_WORKTREE_PATH` (the new checkout), `AI_HATS_PROJECT_DIR` (the main
  repo — read your sources from here), `AI_HATS_BRANCH_NAME`, `AI_HATS_EVENT`
  (`wt_in` | `merge` | `discard` | `cleanup`).
- **`cwd` = the project dir**, **`stdin` closed** (an interactive `read` fails fast
  instead of hanging), stdout/stderr streamed to a managed log under `.agent/`.
- **A bounded timeout** (default 45 s, override `AI_HATS_WT_HOOK_TIMEOUT_S`). Both
  are a *request*: the lock held while your hook runs caps it, so a hung hook can't
  starve peer `wt` ops and several hooks share one ceiling rather than each getting
  the full budget.

**Worked example — seed `.env` into the worktree.** The common case: your agent needs
the project's gitignored `.env` (or a `.venv`, a local config) that `git worktree add`
won't bring. A `wt_in` hook copies it in:

```bash
#!/usr/bin/env bash
# hooks/seed-env.sh — copy the gitignored .env into a fresh worktree
set -euo pipefail
src="$AI_HATS_PROJECT_DIR/.env"
dst="$AI_HATS_WORKTREE_PATH/.env"
[[ -f "$src" ]] || { echo "no .env to seed — skipping"; exit 0; }  # absent = friction, not error
cp "$src" "$dst"
echo "seeded .env into $AI_HATS_WORKTREE_PATH"
```

It is just bash — the same hook can filter keys, redact values, or inject
placeholders instead of a blind copy, which is the recommended shape when `.env`
carries **secrets** you don't want duplicated verbatim.

> **Secrets: copy *in* freely, never harvest *out*.** A worktree runs as the same OS
> user as the main checkout, so copying a secret *into* it adds no exfiltration
> surface the agent doesn't already have. The leak to avoid is the opposite direction
> — a secret flowing *out* into a persistent backup that outlives the worktree.
> ai-hats **never** backs a credential path up by construction; a concrete
> secret-handling hook is **yours to own downstream** — ai-hats ships the mechanism
> and this pattern, not a secret-handling skill. Ambient OS creds (`~/.aws`, `~/.ssh`,
> the OS keychain) live outside the repo, are never seeded, and are used in place. See
> ADR-0012 D5 [4] for the full creds boundary.

**Validation.** Like runtime hooks, malformed `kind: worktree` hooks **fail loud**
at parse/join time (a silently dropped `wt_out` hook is the exact data-loss hole
this mechanism closes), naming the offending hook file: an `"on"` value outside
`merge` / `discard` / `cleanup`, a missing `run` target, or a payload escaping
its library root.

> **Path-list sugar is shelved.** ADR-0012 also designs a declarative
> `seed_in:` / `harvest_out:` path-list form (sugar over a built-in `capture` hook).
> It is **not built** — shelved for want of a confirmed consumer (cancelled 2026-06-25);
> use the `wt_in` / `wt_out` **hook form** above. This section documents only what ships.

## Custom pipelines (advanced)

Pipelines are YAML graphs of steps that wire together composition, prompt
resolution, provider launch, logging, and reflect-specific glue. The built-in
pipelines (`execute`, `human`, `reflect-{session,role,all,issue}`) live in
`packages/ai-hats-library/src/ai_hats_library/core/pipelines/` and are invoked by the CLI behind the scenes.

You can drop your own pipeline YAML under any library path:

```yaml
# libraries/pipelines/smoke.yaml
name: smoke
steps:
  - id: compose_role
  - id: resolve_prompt
    params: {default_text: "ping"}
  - id: provider
```

Available step IDs match the registry under `src/ai_hats/pipeline/steps/`.
The post-spawn lifecycle (`make_audit` + `run_session_end`) is invoked by
the runner from its `finally` block via the `finalize-hitl` /
`finalize-subagent` sub-pipelines — do NOT add those steps to
your top-level pipeline. `launch_provider` survives as a deprecated
alias for `provider`, but new pipelines should use the canonical name.

**Two steps producing the same key.** Listing `provider` twice (or `provider`
plus its `launch_provider` alias) is allowed, but each launch's output must be
consumed **before** the next launch overwrites it. Interleave the post-steps:

```yaml
steps:
  - id: provider          # writes session_id, transcript_path, session_dir, exit_code
  - id: extract_marker    # reads transcript_path — the first launch's
    params: {start: BEGIN, end: END, out_key: first}
  - id: provider          # now free to overwrite those keys
  - id: extract_marker    # reads transcript_path — the second launch's
    params: {start: BEGIN, end: END, out_key: second}
```

Put both `provider` steps first and the build is **refused**:

```
provider: overwrites ['exit_code', 'session_dir', 'session_id',
'transcript_path'] produced by 'provider' — nothing in between reads those
keys, so the values would be lost silently. Put a consumer between the two
producers, or drop one of them.
```

That refusal is the point: with both launches up front, every post-step reads
the second session and the first is simply gone — including its `exit_code`, so
a failed first launch would be reported as success.

Two limits worth knowing. The check is per producer **step**, not per key:
reading any one of a launch's outputs (above, `extract_marker` reads only
`transcript_path`) marks that whole launch consumed, so its `exit_code` can
still be overwritten unread — read it explicitly if you care. And nothing
numbers or preserves overwritten values: once a launch is consumed, its keys are
replaced, so a post-step placed after both launches always sees the second.
See ADR-0001 [6].

Since 2026-07-04 pipelines never compose: the launcher composes ONCE via the
integrator seam and seeds the result under the `composition` initial key —
`compose_role`, `materialize_system_prompt`, and `provider` all read that
seeded value (launching without it fails the `provider` step's `requires`
validation upfront):

```python
from ai_hats.composition_seam import build_composition_payload

payload = build_composition_payload(project_dir)
PipelineHarness("smoke", project_dir).run({"composition": payload})
```

> **Limitation today**: there is no public CLI flag to invoke an arbitrary
> custom pipeline by name. Custom pipelines can only be launched from Python
> via `PipelineHarness` as above. A public `ai-hats pipeline run <name>`
> command is planned. Until it lands, custom pipelines are
> useful mainly as scaffolding for future engine work, not as a day-to-day
> extension point.

For the step contract (inputs, outputs, failure policy) see [3].

## Custom verbs via shell aliases

If your command fits the stock `execute` pipeline — *agent loads state via its
own tools, makes decisions, calls tools to act* — you do not need a custom
pipeline YAML, a custom step, or any change to ai-hats. Ship a **role** and an
**initial-injection prompt** under any library path; wrap `ai-hats execute` in
a shell function.

This is the recommended path for plugin-style verbs while the
[generic `ai-hats run <pipeline>` command](#custom-pipelines-advanced)
is in flight.

### Worked example: `rebalance long` for a finance plugin

**1. Plugin layout** (project-local, `~/.ai-hats/library/` works the same):

```
libraries/
  fin_consult.yaml                 # composite: expr, tags: [role, hitl]
  fin_consult/
    prompt.md                      # role prompt (block: body)
  initial_injections/
    rebalance-long.md              # startup checklist for long-strategy rebalance
    rebalance-short.md             # ditto for short
```

The `--prompt <name>` flag resolves `initial_injections/<name>.md` across the
**full library root chain** (`core` → `usage` → entry-point packages → `~/.ai-hats/library/` → `~/.ai-hats/config.yaml` `library.paths` → project `library.paths` → `<project>/libraries/`), last-wins. So your plugin's
prompts are discoverable by short name without any package fork.

**2. Shell wrapper** (in `~/.zshrc` or `~/.bashrc`):

```bash
rebalance() {
  local strategy="${1:?usage: rebalance <long|short>}"
  case "$strategy" in
    long|short) ;;
    *) echo "rebalance: unknown strategy '$strategy'" >&2; return 2 ;;
  esac
  ai-hats execute --role fin_consult --prompt "rebalance-$strategy" "${@:2}"
}
```

Now `rebalance long` runs the `fin_consult` role with the
`rebalance-long.md` prompt as the first user-visible message. Shell handles
argument validation (`case`) and verb dispatch — no conflict possible with
built-in `ai-hats` subcommands because the alias is expanded *before*
`ai-hats` runs.

### Role of `fin_consult` vs prompt of `rebalance-long.md`

| Layer                                       | Carries                                                                                                                       | Stable across runs?                              |
| ------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------ |
| **Role** (`fin_consult`)                    | Identity, tools, rules, behaviour ("you are a financial consultant; here are your tools and constraints")                     | Yes — same role for every `rebalance` invocation |
| **Initial injection** (`rebalance-long.md`) | Per-run startup checklist ("read portfolio.yaml, compare to long-strategy targets, propose trades, confirm before executing") | Per-verb, swapped via `--prompt`                 |

This is the cleanest separation when the run is a single agent session with
no pre/post processing outside the agent itself.

### When to graduate to a custom pipeline

The shell-alias path fits when:

- One agent session per invocation.
- Domain state (`portfolio.yaml`, market data, …) is read by the agent
  through its own tools (Read, MCP, bash).
- Output is consumed by a human, not by a downstream pipeline step.

You need a [custom pipeline](#custom-pipelines-advanced) and step plugins
when:

- State must be **fetched in Python** before the agent runs
  (`load_portfolio`, `fetch_market_snapshot`, `persist_run_record`, …).
- Output must be **parsed and validated** (schema-checked trade plan,
  written to a typed store).
- Multiple agent sessions chain together with structured handoff.

## Replacing a system role (e.g. your own auditor)

Some built-in roles are reached by name: `session-reviewer` from engine code and `role-judge` from `ai-hats reflect role`. Their **content** is overrideable — drop a file with the same name in any later-precedence root:

```bash
# 1. Inspect the default (read-only — don't edit the installed file)
python -c "from importlib.resources import files; print(files('ai_hats_library') / 'core' / 'session-reviewer.yaml')"

# 2. Copy the composite (or its prompt) as a starting point
mkdir -p libraries/session-reviewer
cp "$(python -c 'from importlib.resources import files; print(files("ai_hats_library") / "core" / "session-reviewer" / "prompt.md")')" \
   libraries/session-reviewer/prompt.md

# 3. Edit the prompt (or add libraries/overrides/session-reviewer-extra.yaml)
$EDITOR libraries/session-reviewer/prompt.md

# 4. Verify
ai-hats config show-prompt --role session-reviewer
```

The next time a reflect pipeline invokes `session-reviewer` (by name), flat processing picks your file (last-wins by full entity name) and uses it.

### Limitations

- **You cannot rename a system role.** The engine looks up `session-reviewer`, `role-judge`, `hypothesis-intake`, etc. by literal string. Override the content, not the name.
- **You cannot run a parallel auditor.** If you want a second auditor alongside the default, file a feature request — the engine currently invokes one role per pipeline step.
- **Verify after editing.** Some pipelines pass structured marker contracts (e.g. `BEGIN_REFLECT` / `END_REFLECT`). If your override breaks the contract, the parser downstream will fail. Keep the marker block consistent with the default unless you know what you're doing.

## Pointing ai-hats at extra library paths

If you keep a shared flat library outside the project (e.g. on a team-wide volume or another git repo), add it under `library.paths` in `ai-hats.yaml` (or `~/.ai-hats/config.yaml` for user-wide):

```yaml
schema_version: 5
provider: claude
library:
  default: assistant
  paths:
    - /opt/team-shared/ai-hats-lib
    - ~/work/ai-hats-private/library
```

Paths are expanded (`~` → `$HOME`) and walked in order. Each path is treated as a flat library root (any entity file declaring `schema_version: 1` and `type:`).

## Inspecting what's resolved

Composition happens fresh at every launch. Inspect what a launch will deliver without starting a session:

- `ai-hats list roles` / `list traits` / `list rules` / `list skills` / `list overrides` / `list operations` — catalog of everything visible across roots.
- `ai-hats list hooks "<expr>"` — runtime and external hooks armed by an expression.
- `ai-hats list tokens "<expr>" --approx` — per-member always-on vs on-demand token breakdown by flat entity kind (`prompt`, `skill`).
- `ai-hats config status` / `ai-hats config show-prompt --role "<expr>"` / `ai-hats --dry-run` — resolved composition, rendered prompt, and full materialization plan.

## Cookbook entries

- **Add a project-specific rule that bans `git push --force`** — write `<project>/libraries/rules/no-force-push.md` (`type: prompt`, `block: RULES`, `heading: no-force-push`) and add `<project>/libraries/overrides/no-force-push.yaml` (`apply: ".*"`, `expr: "+ no-force-push"`).
- **Tweak the prompt of a built-in composite** — copy `packages/ai-hats-library/src/ai_hats_library/core/trait-base/prompt.md` into `<project>/libraries/trait-base/prompt.md` and edit it. Same last-wins rule applies to every entity.
- **Share a private skill across projects** — put it under `~/.ai-hats/library/skills/<name>/SKILL.md` and attach it from `~/.ai-hats/library/overrides/<effect>.yaml`. Every project on your machine sees it automatically.

## Migrating from a removed built-in component

Sometimes ai-hats removes a component that previous releases shipped (for example, `personal-workflow`). You can re-instate it in your user library in two steps whenever a `BREAKING` release note points at a component you relied on.

**1. Re-create the component in your user library (`~/.ai-hats/library/`).** Read the deleted files from the git history of `ai-hats` at the previous tag and place them under `~/.ai-hats/library/` (e.g. `~/.ai-hats/library/personal-workflow.yaml` + `~/.ai-hats/library/personal-workflow/prompt.md`).

**2. Re-attach via a user-wide `override`** so every interactive role loads it:

```yaml
# ~/.ai-hats/library/overrides/personal.yaml
schema_version: 1
type: override
apply: "^hitl$"
expr: "+ personal-workflow"
```

Verify with `ai-hats config status` and `ai-hats list overrides` — no fork of any shipped role required.

## Engine internals, for verifying a composition

Written for the `maintainer` / `behaviorist` roles; kept out of always-on prompt injections so it costs zero resident tokens until needed.

### The objects

- `src/ai_hats/processing/` — the flat pipeline (`parse.py` for the six entity
  types `composite`, `prompt`, `hook`, `operation`, `skill`, `override`;
  `roots.py` for walking flat roots; `names.py` for last-wins merge and suffix
  resolution; `fold.py` for expression expansion and override application;
  `prompt.py` / `hooks.py` / `emit.py` for assembling the plan).
- `class CompositionPlan` in `src/ai_hats/surfaces/plan.py` — what flat
  processing returns from `compose()`. Carries `prompt` (ordered `PromptBlock`
  entries rendered as `plan.prompt.text`), `skills`, `hooks` (runtime +
  external), and `trace`. `RULES` prompts render into the `RULES` prompt block,
  while skill bodies stay on disk for harness discovery.
- `builtin_library_root` / `builtin_library_layers` in
  `src/ai_hats/paths/library.py` (`paths` is a package, not `paths.py`).
  Precedence: `AI_HATS_LIBRARY_ROOT` → cwd source-checkout **only under
  `prefer_cwd`, which read-only composition passes and writers never do** →
  `project_dir` → `importlib.resources`. Full root order (lowest → highest):
  `core`, `usage`, entry-point packages, `~/.ai-hats/library/`,
  `~/.ai-hats/config.yaml` `library.paths`, project `ai-hats.yaml`
  `library.paths`, `<project>/libraries/`, and `--library` extras. Resolution is
  **last-wins** by full entity name throughout.

### Verifying a composition from a worktree

A **read-only** command run from inside a worktree composes THAT worktree's
library, so your edit is what you see. That is the whole read-only family:
`config show-prompt`, `--dry-run`, every `list` subcommand that reads the
library (`list providers` reads none), and `config status`'s role tree.

Two things inside that output still answer about the PROJECT, by design.
`config status`'s **Health** block (version, venv, materialized
`system_prompt`) reports what is installed here, and its `Library:` line comes
from `importlib`, not from the resolver — so it can disagree with the tree the
command just composed from, and is not the line to read when diagnosing which
library answered.

A command that **writes** — init, anything materializing into `.agent/` —
deliberately still keys off the project, which for a linked worktree is the MAIN
checkout (`_project_dir` hops there so tracker ops reach the one live backlog).
Composing one checkout's library into another project's `.agent` is
a separate question; do not expect a worktree edit to reach a materialized artifact.

To force either way explicitly:

```bash
export AI_HATS_LIBRARY_ROOT=<wt>/packages/ai-hats-library/src/ai_hats_library
```

In-process, call `build_preview_payload` with the worktree path:

```python
from pathlib import Path
from ai_hats.composition_seam import build_preview_payload

wt = Path(".").resolve()   # run this FROM inside the worktree
payload = build_preview_payload(wt, role="behaviorist")
assert payload.plan is not None
assert not payload.diagnostics
```

Passing `wt` explicitly is what makes the worktree's library win here.

### Positive control, always

When verifying that a NEW rule or skill is present, assert in the same run that
an EXISTING one from the same composite still composes. Both "MISSING" means the
verification method is broken; only the new one missing means the change is.
Without the control the two are indistinguishable. The general technique is the
**positive-control** skill.

## References

**[1]** — [`docs/how-to.md`](how-to.md) — flat-library override recipes (add a skill, change provider, switch role, project-local libraries).

**[2]** — [`docs/how-to-advanced.md`](how-to-advanced.md) — advanced flows: custom pipeline steps (§1), worktree workflow (§2).

**[3]** — [`docs/adr/0002-pipeline-subsystem-cli.md`](adr/0002-pipeline-subsystem-cli.md) — ADR-0002, step contract: inputs, outputs, failure policy.

**[4]** — [`docs/adr/0012-worktree-data-transfer.md`](adr/0012-worktree-data-transfer.md) — ADR-0012, worktree data-transfer: the `wt_in` / `wt_out` hook contract (D2/D7) and the never-harvest-secrets creds boundary (D5).

**[5]** — [`docs/wt/`](wt/README.md) — Worktree (wt) documentation hub, architecture overview, and L1–L4 concurrency lock model.

**[6]** — [`docs/adr/0001-pipelines-as-typed-dataflow.md`](adr/0001-pipelines-as-typed-dataflow.md) — ADR-0001, update: producer binding when several steps produce the same state key.
