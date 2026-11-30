---
name: tool-call-hygiene
description: >-
  Use before running shell commands for file search/read/edit
  (`grep`/`rg`/`find`/`cat`/`sed`), issuing multiple sequential reads or edits
  to one file, reading large files, restoring session context, or exploring a
  codebase — guides dedicated-tool choice, read-size scoping, and batching.
ai_hats:
  schema_version: 1
  type: skill
license: MIT
---

# Tool-Call Hygiene

Use the narrowest dedicated tool the current harness provides; scope reads to what you need; batch and parallelize independent calls.

## When to Use

- Not for deciding which CLI tools to put *inside* shell scripts you author (that is `dev::shell`).
- Reach here when tempted to run shell commands for file read/edit/search, before reading a large file or log, when planning >3 exploration calls, when noticing 5+ similar sequential calls, or before 3+ Edits to one file.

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

### Read-size scoping

Avoid dumping whole large files, logs, or generated artifacts into context:

- **Search first, then slice:** for files >300 lines (or unknown size like logs, transcripts, lockfiles, minified bundles), locate target symbols/headings first (`rg -n` or native search), then read only the needed line window (`StartLine`/`EndLine` or `offset`/`limit`, typically ≤200–300 lines per slice).
- **Check size before reading artifacts:** for generated outputs or unfamiliar data files, inspect line/byte size or header first rather than opening the whole file blindly.
- **Keep shell output bounded:** pipe noisy commands through `head`/`tail` or narrow flags (`--max-count`, `-q`) when full output isn't needed for a verdict.

### Batching, parallelism, and edit efficiency

- **Parallel by default:** issue independent reads/lookups in a single parallel turn, never sequentially.
- **Combine independent shell checks** when appropriate, respecting the harness's auto-approve rules.
- **5-call threshold:** 5+ similar sequential calls → STOP and batch or delegate a broad survey to a research subagent.
- **Discovery budget:** keep initial exploration to ≤3–5 calls before forming a plan or delegating.
- **Edit efficiency:** use Write for a new file or when making 3+ Edits across scattered regions of one file; use Edit for targeted surgical changes.

For worked examples → `references/examples.md`.

## Completion

- Every file read/edit/search used the narrowest tool available in the current harness, large reads were scoped by line range, independent calls were batched in parallel, and shell fallbacks were scoped tightly.
- **Validation scenario (RED → GREEN):** RED — agent runs 6 sequential `cat`/`rg` shell calls or reads a 1,500-line file whole just to check one function. GREEN — agent searches for the function line first, reads a scoped 80-line slice with native read, and batches independent reads in parallel.

## Anti-Patterns

- Using `cat`/`sed -i` via shell when native read/edit tools exist.
- Reading entire large files, logs, or generated artifacts without scoping line ranges.
- Sequential reads when targets are independent.
- Hardcoding one harness's tool names when operating in another harness.
