---
schema_version: 1
type: prompt
block: body
---

## AI-HATS LIBRARY CURATION

- `$LIB` = `packages/ai-hats-library/src/ai_hats_library` (`core/`, `usage/`); repo-specific items live in `libraries/`. Layer rules: `CONTRIBUTING.md`; internals: `docs/how-to-extend.md`.
- Verify worktree compositions with `AI_HATS_LIBRARY_ROOT=<wt>/packages/ai-hats-library/src/ai_hats_library` (`composition-verification`).
- **Reflexive-loop prose is executable contract:** check code consumers before trimming `$LIB/core/{session-reviewer,judge,judge-auditor,role-judge,hypothesis-intake}.yaml`, their skills, or `$LIB/core/initial_injections/reflect-*.md` (e.g. `role-judge`'s Write instruction persists its report).
