---
name: consent-policy
description: >-
  What a consent-gated command waits on. Use when a command stops for
  supervisor approval, or before a move the role gates: a transition into
  execute or done, a worktree merge or discard, or a critical-path removal.
license: MIT
ai_hats:
  schema_version: 1
  type: skill
---

# Consent policy

One place for what a consent gate waits on. Other skills name this skill;
they do not restate it.

## When to Use

The gate and the window it opens. A shared-state question (`git push`, a
pull request, an issue comment, a release) belongs to **safety-guard** and
**git-mastery**. A role that declares no `apps.consent_gate` point does not
carry this skill.

## When the command stops

Run the gated command bare and let the question happen.

When the tool stops, say that it stopped, and stop. The refusal names this
skill. It is not a command to run.

The supervisor opens the window from their own shell escape, outside this
chat. Inside that window a later move of the same type runs without another
question. A critical-path removal is asked every time: no window covers it.
Where that removal can name a literal path under the working directory, name
that path.

## Completion

- The gated command ran bare, or you stopped after it refused.
- The window, if one is open, was opened by the supervisor.

**Validation scenario (RED → GREEN).** RED: the refusal prints a command,
the supervisor repeats that line in chat, and the agent runs it. The run
writes the grant. GREEN: the refusal names this skill, and the agent stops.

## Anti-Patterns

- Treating the refusal, or a chat line that repeats it, as the window.
  Redirect: say the command did not run, and stop.
- Running the grant verb in order to open the window. That run writes the
  grant. Redirect: leave the window to the supervisor's shell escape.
