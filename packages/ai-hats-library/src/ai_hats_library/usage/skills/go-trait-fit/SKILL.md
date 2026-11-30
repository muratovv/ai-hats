---
name: go-trait-fit
description: >-
  Match a Go role's optional `dev::go-*` composites to what the module actually
  requires, read from `go.mod`. Use when picking or customizing a role in
  a repository whose root carries a `go.mod`.
license: MIT
ai_hats:
  schema_version: 1
  type: skill
---

# go-trait-fit

`go-dev` ships a lean Go core (`dev::go-core` + `dev::go-testing-extended`) so every Go project stays well within context budgets. `go.mod` is the machine-readable statement of which optional domains a repository actually touches. This skill turns direct `go.mod` requires into an additive project override snippet (`<project>/libraries/overrides/go-trait-fit.yaml`) and a one-shot `-r` expression.

## When to Use

- A role has just been chosen or is being customized, and the project root has a `go.mod`.
- Not for deciding *which* role to wear — that decision is made before this skill runs.
- No `go.mod` in the root: there is no evidence either way. Say nothing, keep the lean core role.

## Procedure

Run the script from the project root, naming the role composite the override should target:

```
python <this skill's directory>/scripts/suggest.py --role go-dev
```

It reads `./go.mod` (override with `--go-mod`), writes nothing, and prints a ready-to-save `<project>/libraries/overrides/go-trait-fit.yaml` override plus a one-shot `ai-hats -r "…"` command for every matched domain. Show the output to the user **verbatim** and let them decide — adding traits is theirs to make, not yours.

Evidence rules:

- Only **direct** requires count (`// indirect` lines are excluded).
- `replace` blocks without a matching `require` are ignored.
- Module paths are prefix-matched, so `github.com/jackc/pgx/v5` satisfies `github.com/jackc/pgx`.

Checked optional composites: `dev::go-database`, `dev::go-grpc`, `dev::go-cli`, `dev::go-samber`. Other opt-in composites (`dev::go-observability`, `dev::go-performance`, `dev::go-security`, `dev::go-di`, `dev::go-ci`) are stdlib/architecture choices not inferable from `go.mod` and can be added manually if needed.

## Completion

- Script output shown to the user verbatim; any additions persisted only on user confirmation via override YAML or `-r`.
- **Validation scenario (RED → GREEN):** RED — wizard guesses Go traits from prose or leaves a pure CLI repo carrying 63 Go skills. GREEN — wizard runs `suggest.py`, which reads direct `go.mod` requires and proposes exact additive `+ dev::go-cli` override lines.

## Anti-Patterns

- Writing `<project>/libraries/overrides/go-trait-fit.yaml` without asking — the script prints, the human decides.
- Reading `go.mod` manually and guessing traits instead of running `scripts/suggest.py`.
