---
name: tool-call-hygiene
description: >-
  Choose between shell commands and dedicated session file/search tools, and
  batch or parallelize calls efficiently. Use when reaching for
  grep/find/cat/sed/rg in shell, running multiple sequential reads, restoring
  session context, exploring a codebase, or making multiple edits to one file.
ai_hats:
  schema_version: 1
  type: skill
license: MIT
---

# Tool-Call Hygiene

Use the narrowest dedicated tool the current harness provides; batch and parallelize independent calls.

## When to Use

- Not for deciding which CLI tools to put *inside* shell scripts you author (that is `dev::shell`).
- Reach here when tempted to run shell commands for file read/edit/search, when planning >3 exploration calls, when noticing 5+ similar sequential calls, or before 3+ edits to one file.

## Conventions

### Dedicated tools before shell

The test is **whether this session exposes a dedicated tool for the operation**, not the exact tool name (harnesses vary — e.g. `read_file`/`Read`, `edit_file`/`Edit`, `write_file`/`Write`, `Grep`/`Glob`). A newer CLI spelling (`bat` for `cat`, `fd` for `find`, `eza -R` for `ls -R`, `git grep` for `grep`, `sed -n '10,40p'` for `head`) is the same smell when a native tool exists.

| Shell anti-pattern (when native tool exists) | Use instead                        | Why                              |
| -------------------------------------------- | ---------------------------------- | -------------------------------- |
| `grep` / `rg` / `git grep`                   | native search tool                 | structured, no shell parsing     |
| `find` / `ls -R` / `fd`                      | native glob/find tool              | native pattern matching          |
| `cat` / `head` / `tail` / `bat`              | native read tool (with line range) | numbered, predictable pagination |
| `sed -i` / `awk` inline rewrite              | native edit / write tool           | safer uniqueness checks          |

### When a dedicated tool is absent from the session

Not every harness exposes every tool (for example, `agy` exposes `read_file`/`edit_file`/`write_file` but no separate `Grep`/`Glob` tool). A tool absent from your tool list is not one you are refusing to use — there the shell binary (`rg`, `fd`) **is** the right call.

- **Establish absence, never assume it:** only fall back when the tool is genuinely absent from your session toolset — never because a query was awkward or returned empty.
- **Tighten the fallback budget:** raw shell output costs more context, so scope queries tightly and batch checks instead of running a trail of one-off shell commands.
- **Shell is always right for:** `git`, `pytest`, builds, pipes with no dedicated equivalent, and shell-only state (env vars, processes, exit codes).

### Batching, parallelism, and edit efficiency

- **Parallel by default:** issue independent reads/lookups in a single parallel turn, never sequentially.
- **Combine independent shell checks** when appropriate, respecting the harness's auto-approve rules.
- **5-call threshold:** 5+ similar sequential calls → STOP and batch or delegate a broad survey to a research subagent.
- **Discovery budget:** keep initial exploration to ≤3–5 calls before forming a plan or delegating.
- **Edit efficiency:** use Write for a new file or when making 3+ Edits across scattered regions of one file; use Edit for targeted surgical changes.

For worked examples → `references/examples.md`.

## Completion

- Every file read/edit/search used the narrowest tool available in the current harness, independent calls were batched in parallel, and shell fallbacks were scoped tightly.
- **Validation scenario (RED → GREEN):** RED — agent runs 6 sequential `cat`/`rg` shell calls in a session that has native read/search tools. GREEN — agent batches parallel native reads and uses shell only for absent tools or git/test commands.

## Anti-Patterns

- Using `cat`/`sed -i` via shell when native read/edit tools exist.
- Sequential reads when targets are independent.
- Hardcoding one harness's tool names when operating in another harness.
