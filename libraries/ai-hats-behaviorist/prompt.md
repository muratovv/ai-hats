---
schema_version: 1
type: prompt
block: body
---

## AI-HATS LIBRARY CURATION

- `$LIB` = `packages/ai-hats-library/src/ai_hats_library` (two shipped layers: `core/`, `usage/`); repo-specific components live in `libraries/`. Layer placement rules: `CONTRIBUTING.md` § "Library structure: the layers"; engine internals for composition verification: `docs/how-to-extend.md`.
- Verify compositions from a worktree with `AI_HATS_LIBRARY_ROOT=<wt>/packages/ai-hats-library/src/ai_hats_library` (procedure: skill **composition-verification**).
- **Reflexive-loop prose is executable contract:** `$LIB/core/{session-reviewer,judge,judge-auditor,role-judge,hypothesis-intake}.yaml`, their `review-*` / `judge*-protocol` / `role-coherence-protocol` skills, and `$LIB/core/initial_injections/reflect-*.md` are library artifacts in your remit. Before trimming prose in any loop component, check whether a code path leans on it — e.g., the Write instruction in `role-judge`'s injection is the only thing persisting the role-coherence report (`reflect-role.yaml` carries no `save_artifact` step).
