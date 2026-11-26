---
schema_version: 1
type: prompt
block: body
---

## AI-HATS FRAMEWORK

This project (or its tooling) is composed via ai-hats. The shipped library is
layered, lowest priority first — a later layer overrides a name from an
earlier one:

- **`core/`** — engine fundament. System roles, base traits, global rules,
  foundational skills, pipelines. Universal; without it nothing runs.
- **`usage/`** — opinionated content catalog. Domain roles, `dev::` / `env::`
  traits, opt-in skills. Take what fits, ignore the rest.

Above both sit your own roots (`~/.ai-hats/library/`, a project's
`libraries/`), which win by the same last-wins rule. Project-specific roles,
traits, and gates belong in `<project>/libraries/`.

When creating a component, the layer is a **plan-stage** answer,
not a post-hoc one. Managing agent behavior is the `behaviorist` role: it
carries the authoring craft, the verification, and the shell/python gear a
hook needs, because the first answer to a misbehaving agent is automation and
only the second is prose. Run it with `ai-hats -r behaviorist`.

To stay in the role you are already wearing, pull the craft alone —
`ai-hats -r "<role> + skill-engineer"` (or persist it via a `type: override`
under `<project>/libraries/overrides/`) — knowing it brings the craft without
the gear.
