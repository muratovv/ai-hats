---
name: skill-optimization
description: >-
  Audit and refactor library components to eliminate redundancy and
  staleness. Use during periodic library maintenance, after adding
  multiple new skills or rules, when a role's token budget is too high, or
  after retrospectives identify component issues.
license: MIT
ai_hats:
  schema_version: 1
  type: skill
---

# Skill Optimization

Audit and refactor library components (composites, prompts, hooks, skills) to eliminate redundancy, verbosity, and stale instructions.

## When to Use

Cross-component *audit* — dedup, staleness, and token-budget trimming across the
whole library. Authoring or validating a *single* skill's structure is
**skill-template**, not this. And the upstream act of turning a retro finding
into a new framework component is **retro-to-framework**; this skill optimises
what already exists.

## Procedure

1. **Audit:** Review `<ai_hats_dir>/sessions/retros/` for recurring issues.
   List all active prompts, hooks, and skills in the current composition
   (`ai-hats list tokens <role> --approx`, `ai-hats config status`).

2. **Identify Debt:**
   - Redundancy: two components covering the same behavior
   - Stale instructions: references to removed tools, obsolete workflows
   - Verbosity: prompts or rules that can be condensed without losing meaning
   - Misplaced content: a `RULES` prompt that should be a skill (has a procedure),
     or a skill that should be a prompt/hook (is just a constraint or automatable invariant)
   - Prohibition-led wording, and unowned silences — both are debt here, and
     `skill-template`'s validation checklist is where they are stated as
     authoring rules; audit against it, so the two do not drift apart

3. **Refactor:**
   - Merge fragmented prompts into existing composites or skills
   - Condense verbose content into declarative checklists
   - Delete deprecated items
   - Move misplaced content to the right component type

4. **Validate:**
   - Run `ai-hats config show-prompt --role <role>` and `ai-hats --dry-run` for affected roles — 0 errors, 0 warnings
   - Run test suite — all green
   - Spot-check assembled prompt — no regressions

## Completion

- Audit report produced with identified debt
- Refactoring applied and validated (0 errors, tests green)
- Token impact measured before/after (`ai-hats list tokens <role> --approx`)

## Anti-Patterns

- Refactoring without measuring token impact — optimization must be quantified
- Deleting components without checking wiring — verify every composite/override still resolves
- Cosmetic changes disguised as optimization — focus on real redundancy and staleness
