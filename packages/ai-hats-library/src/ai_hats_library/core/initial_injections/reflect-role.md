# Role coherence audit — {target_role}

Apply **role-coherence-protocol** end-to-end. You are `role-judge`,
so deliver the report via the Write tool at session exit (see your
role injection for the path) — do NOT emit `BEGIN_REFLECT` /
`END_REFLECT` markers. The supervisor may interact mid-session; see
**judge-role-protocol** for the dialogue contract.

## Inputs (read via Read / Glob tools)

All inputs are files on disk — read them as you need, in any order;
do not ask the user for the content.

- **Target role composition** — the composition the user's session
  runs (built-in composite + the user's overrides), broken down at:
  `{composed_dir}/`
  - `manifest.yaml` — name, identity, priorities, the lists of bundled
    `prompts` / `rules` / `skills`, and `trace`: who brought each term —
    a composite or an override (`overrides::<name>`) (start here to get
    the structure).
  - `prompts/<stem>.md` — each non-rule prompt block (`body` and any
    custom blocks), listed in `composition.prompts`.
  - `rules/<name>.md` — bundled `RULES` prompt bodies.
  - `skills/<name>.md` — bundled skill bodies.

- **Project CLAUDE.md** — user-owned root prompt:
  `{project_dir}/CLAUDE.md` (may not exist on fresh projects).

- **Legacy user rules overlay (if present)** —
  `{project_dir}/.agent/ai-hats/user-rules/*.md` (absent in migrated
  projects, where project rules live under `<project>/libraries/`).

Begin by reading the manifest, then walk the components and the user
context per the protocol.
