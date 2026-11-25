---
name: verify-authored-claims
description: >-
  Verify checkable claims in authored prose before committing. Use when
  writing or editing docs, README, prompt blocks, or SKILL.md.
license: MIT
ai_hats:
  schema_version: 1
  type: skill
---

# Verify Authored Claims

Unroll every checkable claim in authored prose before committing so no reader
acts on a drifted path, glob, quantifier, or count.

## When to Use

Applies to prose a reader acts on that no automated test checks — `docs/`,
`README`, `CONTRIBUTING`, prompt blocks, and `SKILL.md`. Code comments live
under `dev_rule_comment_discipline` (which forbids stale-able counts outright
rather than asking you to verify them).

## Procedure

Before committing authored prose, scan every sentence with one litmus test:
**would any automated test go red if this line rotted?** If not, unroll every
checkable claim it makes — or delete the claim.

| Claim kind     | Example                                         | How to unroll it                                            |
| -------------- | ----------------------------------------------- | ----------------------------------------------------------- |
| **Name/path**  | CLI flag, file path, symbol, or skill name      | verify it resolves on disk or via `--help` right now        |
| **Glob**       | `` `auth-*-handler` ``, `scripts/*.sh`          | expand it and read the exact match list                     |
| **Quantifier** | "every handler retries", "always auto-persists" | hunt the branch that breaks it; one counterexample kills it |
| **Count**      | "3 stages", "~600 chars", "the only caller"     | count it from current source, or drop the number            |

### Foils to cut

```text
❌ `auth-*-handler` — written for 3 files, matches 2 because `auth-handler` has no second hyphen
❌ "every handler auto-retries" — false on the validation-error branch
❌ a renamed directory or flag copied from an older doc without checking the tree
❌ a count recalled from memory instead of counted
```

Fix any discrepancy before committing, narrow the quantifier to match reality,
or remove the unneeded number.

## Completion

- Every path, symbol, glob, quantifier, and count introduced or touched in the
  diff was unrolled against the current tree.
- Any unverified count or overbroad quantifier was corrected or removed.
- **Validation scenario (RED → GREEN).** RED: an agent documenting a refactor
  writes `"all 4 workers match worker-*-job"` from memory; only 3 match because
  one is named `worker-job`, and one worker skips the retry path. GREEN: the
  agent expands the glob, checks the branch, and writes the exact set and
  condition before committing.

## Anti-Patterns

- Checking only file paths while leaving globs, "always"/"every" claims, and
  counts unverified.
- Quoting counts or character sizes from memory instead of measuring or
  omitting them.
- Copying an older doc's paths or flag names into new prose without verifying
  they still exist.
