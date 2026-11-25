---
name: composition-verification
description: >-
  Prove a composite, prompt, hook, skill, or override edit reached the
  composed plan and prompt. Use after editing any library component,
  before reporting a composition change landed, and when a prompt, hook,
  or skill looks absent from a role that should carry it.
license: MIT
ai_hats:
  schema_version: 1
  type: skill
---

# Composition Verification

Prove the edit arrived — by reading the render and plan, not the file you just
edited.

## When to Use

Not for judging whether the change is *good*: auditing a composed role for
contradictions is `role-coherence-protocol`, run by `ai-hats reflect role <name>`.
This skill answers the narrower question that must come first — did the change
reach the composed plan at all?

It is the last of three steps, and owns only its own. Deciding that prose is
the right mechanism and writing it is `prompt-authoring`; placing the component
in a root this project reads and wiring it is `library-editing`. Arrive here
once the edit is made.

The general discipline of proving your verification path is not itself broken
is **positive-control**; this skill is that discipline applied to composition,
and step 3 is where the two meet.

## Procedure

### 1. Read the render, not the source

```bash
ai-hats config show-prompt --role "<expr>"  # the prompt the agent would see
ai-hats config show-prompt --stats          # the same, as structured JSON
ai-hats config status                       # role, resolved components, health
ai-hats --dry-run                           # full materialization plan
ai-hats list hooks "<expr>"                 # runtime and external hooks armed
ai-hats list overrides                      # overrides visible in this project
```

`--role` is an option, not a positional: `show-prompt <role>` fails with
`Got unexpected extra argument`. With no `--role` it renders the project's
active role, which is the wrong answer given quietly.

A file on disk can look perfect while flat processing never resolved it: a
missing `type` or `schema_version` header (logged as a payload warning), an
unmatched `override` regex (logged as an unselected-override warning), or a
file placed in a root this project does not read. None of those change the file
you are re-reading.

### 2. Know what does and does not enter the prompt

| Component                      | In the prompt?                                                    |
| ------------------------------ | ----------------------------------------------------------------- |
| `prompt` (`block: body`)       | yes — rendered in expression order without a block heading        |
| `prompt` (`block: PRIORITIES`) | yes — rendered under `## PRIORITIES`                              |
| `prompt` (`block: RULES`)      | yes — rendered under `## RULES` with `### <heading>`              |
| `prompt` (other `block`)       | yes — rendered under `## <BLOCK>`                                 |
| `skill` bodies & descriptions  | **no** — harness indexes descriptions and loads bodies on trigger |
| `hook` entities                | **no** — wired into runtime / git / workflow / worktree / consent |

So grepping `show-prompt` for a skill name or hook proves nothing about whether
it is attached. For skills, inspect `ai-hats config status` or
`ai-hats list tokens "<expr>"`; for hooks, run `ai-hats list hooks "<expr>"`.
Later terms win inside a prompt block; the first occurrence of a shared term
keeps its position.

### 3. Every zero needs a positive control

A grep that finds nothing has two explanations: the thing is absent, or the
search is broken. Before reporting absence, run a pattern over the **same
render and the same scope** that must hit — a section heading you know is
there. No control, no verdict.

For a removal, invert it: the thing you moved must still be found where it
now lives.

### 4. Compare before and after with one interpreter

Materialize the pre-edit tree (`git archive <ref>`), compose both through the
same flat processing path (`build_preview_payload`), and diff the prompt
members, skills, hooks, and diagnostics on each side. A before-figure recalled
from an earlier session is not a measurement.

### 5. Price it, do not predict it

```bash
ai-hats list tokens "<expr>" --approx
```

It prices the exact `CompositionPlan` that `show-prompt` renders — overrides
from `~/.ai-hats/library/` and `<project>/libraries/` included. Categories map
to the flat model (`prompt (body)`, `prompt (PRIORITIES)`, `prompt (RULES)`,
`prompt (<BLOCK>)`, `skill`). The `Tokens` total sums skill bodies too, and
those are **not** resident: the figure to quote is the `Always-on` footer
(all prompt blocks plus each skill's name + description). Quote the number this
run produced.

Confirm you priced the tree you meant: the table should list a component that
exists only there. Pricing the wrong library returns a plausible number with no
error, which is the one failure this step cannot detect on its own.

### 6. When you need the object graph, compose in-process

Only when the CLI's output is not enough — you want structured `diagnostics`,
the resolved `CompositionPlan` (`prompt.blocks`, `skills`, `hooks`, `trace`),
or to compose a library root other than the one cwd implies. A ready script
sits next to this skill: `examples/compose-in-process.md`. Copy it, set `EXPR`,
and run it with the interpreter of the checkout you mean.

To pin the built-in library root explicitly:

```bash
export AI_HATS_LIBRARY_ROOT=<path to a library root>
```

### 7. From a worktree, read-only and writing commands disagree

Run the read-only command from inside the worktree you edited: `config
show-prompt`, `--dry-run`, `config status`'s role tree, or a `list` subcommand
that reads the library (`list providers` reads none). It composes from that
worktree when the root you edited is one of:

- the built-in layers — the worktree is an ai-hats source checkout;
- the project's `libraries/`;
- a user-global or configured root (`~/.ai-hats/library/`, an entry of
  `~/.ai-hats/config.yaml` `library.paths`, or of `ai-hats.yaml`
  `library.paths`) whose MAIN checkout the worktree belongs to.

Any other root is read where it is listed.

Two things in that output still answer about the PROJECT, and are not bugs:
`config status`'s **Health** block (version, venv, materialized prompt) reports
what is installed here, and its `Library:` line comes from `importlib` rather
than the resolver — so it can disagree with the tree the same command just
composed from.

A command that **writes** — `self init`, anything materializing into the agent
directory — targets the project, which for a linked worktree is the MAIN
checkout, so tracker operations reach the one live backlog. What it composes
follows the list above for `libraries/` and same-repo roots; only the built-in
layers differ — a writer takes them from the project's own source checkout
(cwd only when the project names none). So `self init` run inside a worktree
ships the branch's `libraries/` and same-repo roots into MAIN's shared
artifacts: run it from MAIN unless that is what you want.

To force either side: `AI_HATS_LIBRARY_ROOT` pins the built-in root, and an
explicit `extra_libraries` list passed to `build_preview_payload` appends a
root directly; neither consults cwd for the pinned layer.

### 8. Know when the edit takes effect

Composition happens at launch and there is no sync command — `library-editing`
§4 has it. What matters here: that is why verification is a read-only command
and never "restart and see".

## Completion

- The claim "the change reached the prompt" is backed by the render/plan, not
  the source file.
- Every reported absence carries its positive control.
- Any cost figure comes from this run's output.

**Validation scenario (RED).** An agent adds a skill to a composite's `expr`,
re-reads the `.yaml` file, sees its own term, and reports the role now carries
it — while a typo or unselected override left the plan unchanged. The same
agent then greps `show-prompt` for the skill's body text, finds nothing, and
concludes the composition is broken — when skill bodies never enter the prompt
at all. Both halves are prevented by steps 1–2.

## Anti-Patterns

- Verifying by re-reading the file you just edited.
- Grepping `show-prompt` for a skill body or hook and reading the zero as a defect.
- Reporting an absence with no positive control on the search.
- Quoting a token figure from memory instead of this run's output.
- Ignoring stderr diagnostics (unselected overrides, payload warnings) when checking a plan.
