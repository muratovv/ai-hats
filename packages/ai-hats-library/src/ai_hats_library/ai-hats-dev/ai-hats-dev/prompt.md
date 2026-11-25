---
schema_version: 1
type: prompt
block: body
---

## AI-HATS REPOSITORY DISCIPLINE

Repo-specific rules beyond the generic agent baseline for every role editing this checkout.

### Branches and commits

- Branches: `task/hats-NNN` (tracked), `fix/<slug>` / `feat/<slug>` (ad-hoc), `docs/<slug>` (docs-only).
- Conventional Commits `<type>(<scope>): <subject>` (`feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `security`); one logical change per commit. **No `Co-Authored-By` trailers.**

### Canonical CLI

- Update consuming projects with `ai-hats self update` (not raw `pip install --force-reinstall`), then `ai-hats self init` if composition changed. For isolated venvs (no `bin/ai-hats` script): `~/<project>/.venv/bin/python -m ai_hats self update`.

### What NOT to commit

Never commit real Claude/Gemini JSONL recordings, `/cost` or quota dumps, username-bearing absolute paths (`/Users/<name>/...`, `/home/<name>/...`), personal `ai-hats.yaml` exports, or binary fixtures > ~5 KB under `tests/fixtures/` (secrets are gated by `pre-commit-privacy`).

### Documentation discipline (`doc-protocol`)

- **Glossary-first**: add new named visual blocks, roles, skills, or user-facing concepts to `docs/glossary.md` at plan stage, BEFORE code.

### Reflexive loop (map: `docs/reflect.md`)

The framework audits its own sessions. These components EXIST — name them, do not invent a replacement when reasoning about "an LLM auditor":

- `session-reviewer` — per-session LLM auditor (`ai-hats reflect session`); writes `sessions/retros/sessions/<id>.md`. Non-`n/a` verdicts land in each HYP's `validation_log`.
- `judge-auditor` -> `judge` — two-phase bulk triage of HYP + PROP (`ai-hats reflect hypothesis`, ADR-0007).
- `role-judge` — role-coherence audit (`ai-hats reflect role`).
- `hypothesis-intake` — observation intake (`ai-hats reflect issue`).

Anything touched under session artifacts, retro storage, metrics, or a task's `audit.md` feeds these — trimming `audit.md` silently blinds the reviewer. Read `docs/reflect.md` before changing the contour; setup + policies: `docs/how-to-feedback-loop.md`.

### Architectural defaults

- **Strict typed contracts** over loose dicts (explicit `requires/optional/produces` in steps, explicit schema fields).
- **Immutable state + deltas** over mutable envelopes — steps return deltas; runtime composes.
- **Open registries** over closed central schemas; **Bash-composable primitives** over YAML pipeline DSLs.
- **No child tasks before design approval** — file child task IDs when the phase design stabilizes.
