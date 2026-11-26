---
name: library-editing
description: >-
  Put a component where this project reads it, and wire it into a
  composition. Use before adding or removing a composite, prompt, hook,
  skill, or override, and when a component you wrote is not reaching the
  agent.
license: MIT
ai_hats:
  schema_version: 1
  type: skill
---

# Library Editing

Put a component where this project reads it, and wire it into the composition
that needs it.

## When to Use

Two neighbours own the steps on either side of this one. **Writing** a skill —
its structure, its description, its validation scenario — is `skill-template`,
and deciding that prose is the right mechanism at all is `prompt-authoring`.
**Proving** the wiring worked is `composition-verification`; this skill stops
at "the edit is made", it does not certify it arrived.

## Procedure

### 1. Put the component in a root this project reads

Your own roots are **flat** — no layer directory under them:

```
<project>/libraries/          # project-local (tracked in git)
~/.ai-hats/library/           # user-wide
```

Any further root listed under `library.paths` in `~/.ai-hats/config.yaml` or
`<project>/ai-hats.yaml` has the same flat shape.
`~/.ai-hats/library/core/rules/foo.md` resolves to nothing — the `core/` /
`usage/` / `ai-hats-dev/` split exists only inside the shipped library. Roots
layer last-wins by full entity name, so a file at the same path in a higher
root overrides a shipped one.

**Three rules define the layout:** folder = namespace (`::`), filename without
extension = name, entity = any file declaring `schema_version: 1` and `type`:

| `type`      | File convention                       | Role in composition                                 |
| ----------- | ------------------------------------- | --------------------------------------------------- |
| `composite` | `<name>.yaml`                         | Named `expr` + optional `tags` (`role`, `hitl`)     |
| `prompt`    | `<name>/prompt.md`, `rules/<name>.md` | Markdown with `block: body\|PRIORITIES\|RULES\|…`   |
| `hook`      | `hooks/<skill>/<name>.yaml`           | `kind: git\|runtime\|workflow\|worktree\|consent`   |
| `operation` | `operations/<name>.yaml`              | Consent-guarded operation (`surface`, `reader`)     |
| `skill`     | `skills/<name>/SKILL.md`              | Procedure loaded on trigger (`ai_hats.type: skill`) |
| `override`  | `overrides/<name>.yaml`               | `apply` regex on tags/name + `expr` to append       |

**Start a new component from a shipped one, not from memory.** `ai-hats list
roles` (and `list traits` / `list rules` / `list skills` / `list overrides`)
names the shipped ones — copy the closest and edit it, so the keys are right
before the content is. `ai-hats config status` shows what resolved and where
each term came from.

### 2. Wire it — persistently, or for one session

Persistent, as a `type: override` file under `<project>/libraries/overrides/`
(project-local) or `~/.ai-hats/library/overrides/` (user-wide):

```yaml
# libraries/overrides/add-authoring.yaml
schema_version: 1
type: override
apply: "^dev-python$"          # regex matched against composite name and tags
expr: "+ skill-engineer - dev::shell"
```

Name overrides after their **effect**, never the target composite's own bare
name (`overrides/dev-python.yaml` makes bare `dev-python` ambiguous). Use
`override` when you do not own the composite; redefine `<name>.yaml` directly
(with `expr: <name> + ...` and its `tags`) only when you want full ownership of
that name.

Ephemeral, for one launch only — a CLI expression, nothing written to disk:

```bash
ai-hats -r "dev-python + skill-engineer"
ai-hats -r "dev-python - dev::shell + skill-engineer"
```

Reach for `-r` when testing whether a component changes behaviour at all.
Persist it as an `override` once the answer is yes — an expression nobody
committed is a result nobody can reproduce.

### 3. The `+` / `-` grammar

One grammar everywhere (`composite`, `override`, CLI `-r`):

- **Operators are space-separated tokens.** `trait-base` is one name;
  `- trait-base` subtracts it. A hyphenated name never splits.
- **Order between `+` and `-` is preserved** and repeats are legal (`A + B - A`
  folds in written order; later terms win inside each prompt block).
- **Any term kind works** (`composite`, `prompt`, `hook`, `skill`). Only
  `operation` and `override` are non-terms.
- **Subtracting a composite removes every member it brought**, including hooks
  and skills. To drop one member alone, subtract that member's name instead.
- **Suffix resolution:** a bare term matches any full name ending in `::<term>`
  or equal to `<term>`; zero matches or >1 match fails loudly with candidates.

**Composition comments point down.** A comment in a `composite` or `override`
`.yaml` follows `dev_rule_comment_discipline` plus reference direction:

```yaml
# ✅ a role composite saying why it takes a mixin — points DOWN
# dev-python.yaml
expr: >-
  dev-python::prompt + dev::shell  # this role ships install scripts

# ❌ a mixin composite naming its consumer — points UP (rots when dropped)
# release-gates.yaml
expr: >-
  deploy-gate  # the release role installs its pre-push hook
```

Who composes a component belongs to the composition graph, not to the child
component's comments.

### 4. Know when the edit takes effect

There is no sync command. Compositions are built fresh at every launch, so an
edit to a file in `<project>/libraries/` or `~/.ai-hats/library/` is live for
the **next** session. `ai-hats self init` validates the config and refreshes
the project scaffold; it is not how a composition change lands.

One exception: a `kind: git` hook is resolved at commit time from the composed
plan, but the `.githooks/<event>` dispatcher stub is written only by
`ai-hats init` / `self init` / `self update` / the first interactive launch. A
hook on an event with no stub yet is inert until you run `ai-hats self init`
once.

Never hand-copy component files into a provider's own directory. Those trees
are materialized per session from the resolved library; a hand-made copy drifts
from the source and never composes.

### 5. Then prove it arrived

An edit that flat processing never resolved leaves the file looking perfect.
Go to **composition-verification** before reporting the change landed.

## Completion

- The component sits in a flat root this project actually reads, with valid
  `schema_version: 1` and `type`.
- It is wired either persistently (`override` or composite `expr`) or by an
  explicit `-r` expression for an ephemeral test.
- The next launch is understood to be when it takes effect.
- Arrival is confirmed through `composition-verification`, not assumed.

**Validation scenario (RED).** An agent asked to give a working role the
authoring craft writes a file into `~/.ai-hats/library/core/skill-engineer.yaml`,
mirroring the shipped library's layer layout, or runs the removed `config
customize` command. Either the path fails to override the shipped name or the
command does not exist — while the file on disk looks plausible. Step 1–2
prevent it; step 5 catches it if skipped.

## Anti-Patterns

- Mirroring the shipped `core/` / `usage/` layers inside your own root.
- Naming an override file identically to the target composite (`overrides/maintainer.yaml` makes bare `maintainer` ambiguous).
- Editing the shipped library to test a local tweak instead of putting a file in `<project>/libraries/` or `~/.ai-hats/library/`.
- Writing `- trait-base` as `-trait-base` without a space.
- Copying skill files into the provider's directory by hand.
