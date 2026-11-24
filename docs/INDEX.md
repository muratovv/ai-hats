# Documentation index

Single source of truth for the project's documentation surface. The
[initial-wizard](../packages/ai-hats-library/src/ai_hats_library/core/roles/initial-wizard/config.yaml) role
reads this file at session start; maintainers keep it in sync when
adding, removing, or renaming files under `docs/` (enforced by the
`pre-commit-docs-index.sh` hook from the `git-mastery` skill).

## Wizard companion docs (per step)

Primary references the [initial-wizard](../packages/ai-hats-library/src/ai_hats_library/core/roles/initial-wizard/config.yaml)
role opens during each step of first-time configuration:

- **Step 1 — language**: (no docs).
- **Step 2 — workspace**: [how-to-configure.md §1](how-to-configure.md#1-whats-in-ai-hatsyaml) (fields, incl. the `harness` source channel),
  [§6](how-to-configure.md#6-venv-ownership) (venv).
- **Step 3 — stack + role**: [glossary.md](glossary.md) (Role definition),
  [how-to-extend.md](how-to-extend.md) (layered library, custom roles).
- **Step 4 — customization**: [how-to.md](how-to.md) (overlay recipes 1–7),
  [how-to-configure.md §4](how-to-configure.md#4-customize-a-role).
- **Step 5 — task-prefix**: [how-to-configure.md §1](how-to-configure.md#1-whats-in-ai-hatsyaml) (fields table).
- **Step 6 — feedback policy**: [how-to-feedback-loop.md](how-to-feedback-loop.md),
  [how-to-configure.md §5](how-to-configure.md#5-feedback-policy).
- **Step 7 — finalize**: [how-to-configure.md §7](how-to-configure.md#7-verify--apply).

## Companion docs catalog

Full list of documentation files maintained in this repo. Open via Read
tool when a question goes beyond built-in instructions.

| File                                                     | Topic                                                                                                                                        | When to read                      |
| -------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------- |
| [how-to-configure.md](how-to-configure.md)               | Full configuration walkthrough — fields, paths, customization, feedback, verification                                                        | Steps 2, 4, 5, 6, 7               |
| [reference-env.md](reference-env.md)                     | Every environment variable you may set — type, default, one line each (generated)                                                            | Any env-var question; new knob    |
| [how-to-extend.md](how-to-extend.md)                     | Bring-your-own roles / traits / skills / rules; layered library precedence; skill-declared git/runtime hooks; custom verbs via shell aliases | Step 3, 4; custom-component work  |
| [how-to.md](how-to.md)                                   | Overlay cookbook — 7 recipes for adjusting a role on the fly                                                                                 | Step 4                            |
| [how-to-feedback-loop.md](how-to-feedback-loop.md)       | Feedback policies (off / hint / smart / always) + reflection internals                                                                       | Step 6                            |
| [glossary.md](glossary.md)                               | Core terminology — role, provider, session, trait, skill, rule                                                                               | Any step where a term is unclear  |
| [surfaces.md](surfaces.md)                               | Which harness supports what — hook verdicts, audit source, sub-agents, consent wrappers                                                      | Picking or switching a harness    |
| [ARCHITECTURE.md](ARCHITECTURE.md)                       | Composition model, session lifecycle, reflection loop, backlog FSMs                                                                          | Curious; debugging composition    |
| [how-to-orchestration.md](how-to-orchestration.md)       | Multi-role orchestration via sub-agents                                                                                                      | Advanced                          |
| [how-to-acp.md](how-to-acp.md)                           | `ai-hats acp`: one process, JSON-RPC on stdout, the journal path in `session/new`                                                            | Driving a role from an ACP client |
| [how-to-cli-integrations.md](how-to-cli-integrations.md) | Integrating external CLIs (gcloud, gh, gWorkspace) into a role                                                                               | Advanced                          |
| [how-to-experiments.md](how-to-experiments.md)           | Behavior A/B experiments — prove a component edit changes subagent behavior                                                                  | Maintainers; library curation     |
| [how-to-advanced.md](how-to-advanced.md)                 | Edge cases, power-user knobs, escape hatches — incl. update banner (§7) and trash-based recovery (§8)                                        | Advanced                          |
| [how-to-hatrack.md](how-to-hatrack.md)                   | Task / hypothesis / proposal lifecycle on the `rack` CLI                                                                                     | Advanced                          |
| [reflect.md](reflect.md)                                 | Reflection-mode internals — hypothesis/proposal triage flow                                                                                  | Advanced                          |
| [wt/README.md](wt/README.md)                             | Worktree (wt) documentation hub & reading guide                                                                                              | Advanced / Worktree maintenance   |
| [wt/overview.md](wt/overview.md)                         | Worktree architecture, L1-L4 locks, state layout, and lifecycle hooks                                                                        | Advanced / Worktree maintenance   |
| [wt/glossary.md](wt/glossary.md)                         | Dedicated glossary for worktree engine terms                                                                                                 | Advanced / Worktree maintenance   |
| [session-start-notices.md](session-start-notices.md)     | Startup-notice model, read-hold policy, provider settings lint                                                                               | Advanced                          |
| [RELEASING.md](RELEASING.md)                             | Release process — SemVer bump, CHANGELOG roll-up, tag                                                                                        | Maintainers                       |
| [migration-v0.8.0.md](migration-v0.8.0.md)               | Upgrade guide v0.7→v0.8 — `plan-sync` / `self bump` removal                                                                                  | Upgrading across a MAJOR bump     |
| [migration-v0.9.0.md](migration-v0.9.0.md)               | Upgrade guide v0.8→v0.9 — uv prerequisite, channel model, PyPI `stable`                                                                      | Upgrading across a MAJOR bump     |
| [migration-v0.10.0.md](migration-v0.10.0.md)             | Upgrade guide v0.9→v0.10 — console-script removal, self-location guard, forward-safe config                                                  | Upgrading across a MAJOR bump     |
| [migration-v0.14.0.md](migration-v0.14.0.md)             | Upgrade guide v0.13→v0.14 — `ai-hats task` CLI unmounted, `ai-hats-tracker` deleted, retired-dist prune                                      | Upgrading across a MAJOR bump     |
| [migration-v0.15.0.md](migration-v0.15.0.md)             | Upgrade guide v0.14→v0.15 — Python 3.13 pin, role renames, rack arrow selectors, surfaces folded in                                          | Upgrading across a MAJOR bump     |
| [migration-flat-library.md](migration-flat-library.md)   | Flat library: `-re` removed, old `roles/` / `traits/` catalogs replaced, migrator command                                                    | Upgrading to the flat library     |

## Other docs

- [`adr/`](adr/) — architecture decision records (one file per decision).
- [Codex file credential reconciliation](adr/0032-codex-file-credential-reconciliation.md) — logout, concurrent updates, and session-end synchronization limits.
- [Flat library model](adr/0033-named-expressions-replace-roles-and-traits.md) — a series of four: overview and stages (0033), the DSL today vs under `-re` (0034), processing rules (0035), the materialization plan as the harness interface (0036).
- [Canonical events are named by what the consumer does](adr/0037-canonical-events-are-named-by-what-the-consumer-does.md) — how a surface's own fact enters the shared `events.jsonl` vocabulary, and the three questions that decide whether a private type merges into a common one.
- [Headless session is a filter over the binary](adr/0038-headless-session-is-a-holder-and-one-log.md) — `ai-hats headless`: commands on stdin, header and log on stdout, the holder's exit as the end; one writer, several writers sit on top; the two axes that separate it from `ai-hats agent`.
- [The consent gate asks for critical-path removals](adr/0039-the-consent-gate-asks-for-critical-path-removals.md) — `fs.remove`: why the harness's timed `rm` prompt is switched off only where the gate stands, and why the operation is hook-only and ungrantable.
- [The session catalog is a clone](adr/0040-the-session-catalog-is-a-clone.md) — a `-re` session publishes the folded leaves under `AI_HATS_LIBRARY_DIR`; the bytes are a clone, and the host does not filter them.
- [`adr/attachments/`](adr/attachments/) — material an ADR leans on that is neither the
  decision nor user documentation: working context, measured baselines, corpora
  ([README](adr/attachments/README.md)).
- [`integrations/`](integrations/) — provider-specific notes (e.g. Google Workspace CLI setup).
- [`assets/`](assets/) — diagrams, logo, demo gif (referenced from README and ARCHITECTURE).

## Maintenance

When adding, removing, or renaming a file under `docs/`:

1. Update the **Companion docs catalog** table — add row with topic / when-to-read, or remove the obsolete row.
2. If the file is relevant to a specific wizard step, update the **Wizard companion docs** section too.
3. Stage `docs/INDEX.md` alongside the doc change — the
   [`pre-commit-docs-index.sh`](../packages/ai-hats-library/src/ai_hats_library/core/skills/git-mastery/git_hooks/pre-commit-docs-index.sh)
   hook blocks the commit otherwise.

See also: [doc-protocol](../packages/ai-hats-library/src/ai_hats_library/ai-hats-dev/skills/doc-protocol/SKILL.md) skill
for the full pre-commit verification checklist for doc tasks.
