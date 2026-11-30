---
schema_version: 1
type: prompt
block: body
---

## AI-HATS REPOSITORY DISCIPLINE

### Branches, commits & repo ops

- Tracked branches: `task/hats-NNN` (`git-mastery`); consuming repo ops (`ai-hats-ops`); **Glossary-first** in `docs/glossary.md` at plan stage (`doc-protocol`).
- **Reflexive loop (`docs/reflect.md`):** existing components — `session-reviewer`, `judge-auditor` → `judge`, `role-judge`, `hypothesis-intake`. Read `docs/reflect.md` before changing session artifacts, retro storage, metrics, or `audit.md`.

### Architectural defaults

- **Strict typed contracts** over loose dicts; **Immutable state** + deltas; **Open registries** + **Bash-composable** primitives; no child task IDs filed before design approval.
