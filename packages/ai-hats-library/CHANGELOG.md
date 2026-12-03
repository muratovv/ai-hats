# Changelog — ai-hats-library

All notable changes to this package are documented here. Versioning is semantic,
on the library **format schema** (see README § Versioning).

## 0.11.8

- **Unified POSIX newline and heredoc command parser in `shell_walk.py`** (HATS-1952). Replaces duplicated `shlex(whitespace_split=True)` command splitters across `safety_gate.py`, `ack_prefix_guard.py`, and `pre_bash_task_merge_guard.sh` with a single stdlib POSIX lexer (and fixes newline boundaries in `task_merge_classifier.sh`). Unquoted `\n`/`\r\n` now separates commands identically to `;`/`&&`, heredoc bodies are parsed as raw data unless piped into a shell (`sh`/`bash`/`zsh`), leading control keywords are peeled before command matching, and `cd` inside `(...)` subshells stays isolated.

## 0.11.7

- **Hook scripts decoupled from symlinks via `AI_HATS_HOOK_LIB`** (HATS-2182, HATS-2208). All 16 hook scripts resolve shared helpers through the session-mirrored `AI_HATS_HOOK_LIB` directory instead of relative symlinks; the 16 symlinks and `[tool.hatch.build.targets.sdist.force-include]` are removed.

## 0.11.6

- **`merge_order_check` ported to Python with cross-project lookup** (HATS-2201). Replaces `merge_order_check.sh` with `merge_order_check.py` and resolves task cards across registered rack roots.

## 0.11.5

- **Standalone hook bundles ship without skill stubs** (HATS-2199). `safety-guard`, `command-lifetime`, `py-security-lint`, `comment-length-lint`, and `silent-fallback-gate` keep their payloads and declarations under `hooks/`; their `SKILL.md` entries and composition terms are gone. Genuine skills and skill-owned hooks are unchanged.

## 0.11.4

- **Native Kimi approvals consume consent tickets** (HATS-2139). The ticket lifecycle binds the native session and tool call to the exact argv and approves one execution; foreign-session candidates stay silent.
- **The whole shipped library is in the candidate copy** (HATS-2012). `experimental/` now carries every role and trait, plus the pipelines and initial injections. 0.11.3 was already on PyPI without those files, so the same version would have served the wheel that lacks them.
- **A gated stop points at consent-policy** (HATS-2141). The refusal names this skill and no grant command. A chat reply is not the window. The candidate copy is regenerated from the stable text, so `-re` carries the same skill.

## 0.11.3

- **The candidate maintainer closure ships in the package** (HATS-1969). `experimental/` now carries that role's hooks, gates and consent points. 0.11.2 was already on PyPI without those files, so the same version would have served the wheel that lacks them.

## 0.11.2

- **The candidate library copy ships in the package** (HATS-2009). `experimental/` holds the flat-form closure of `hypothesis-intake` and `worker` — prompts and skills. 0.11.1 was already on PyPI without those files, so the same version would have served the wheel that lacks them.

## 0.11.1

- **The engineering prompt pins a test to something the caller can see** (HATS-2119). An abstraction waits until a second production implementation exists. One owner writes each piece of shared state. A test that would still pass if the code returned nothing and stored nothing is not a test of that code. `systematic-debugging` names swallowing the failure and returning a default as not the fix.
- **Consent refusals no longer name the ack flag** (HATS-2120). `hatrack`, the shared-state ask, and the pre-push recovery tell the agent to stop. A flag already in the launching environment still opens the command. The inline-grant denial no longer says to export one.

## 0.11.0

- **Role `designer`** (HATS-2095). `trait-base`, `trait-agent`, and the skills `logo-design`, `design-direction`, `design-system`, `ui-ux-review`. The mark scripts live under `logo-design/scripts/`, from `kaankiziltug/logo-design-skill`. `assets/library/svg` is not included, so `--refs-industry` exits.

## 0.10.2

- **`py-security-lint` passes `--color never`** (HATS-2091). Ruff 0.16.2 colors a piped concise report even when `NO_COLOR` is set, so the hook matched an escape sequence instead of the colon before the `S` code and the nudge stayed empty. A rule the project excludes is still unreported.

## 0.10.1

- **Every trait that carries `safety-guard` declares `fs.remove`** (HATS-2054).
  `trait-base` and `trait-analyst-base` join `trait-agent`, so every role with
  the gate asks about a critical-path `rm`, not only the `trait-agent` ones. See
  ADR-0039.

## 0.10.0

- **`fs.remove` joins the consent operations** (HATS-2044). `apps.consent_gate`
  accepts `fs.remove` at the point `critical-path`, and `trait-agent` declares
  it. `safety-guard` asks about an `rm` / `rmdir` of the working directory, an
  ancestor, a top-level directory or an operand holding `$` or a backtick. The
  question carries no ticket, and no grant or ack silences it. `consent` refuses
  the type by name and leaves it out of `all`. `OperationSpec` gains `binaries`
  (a hook-only operation reads only its own binaries) and `grantable`, and
  `Reading` gains `operands`. See ADR-0039.

## 0.9.1

- **`safety-guard` no longer says an `ask` blocks in headless** (HATS-2021). It
  blocks under `claude -p`; `ai-hats headless` puts it to its stdin owner. The
  comments beside `AI_HATS_CONSENT_ACK` and the shared-state guard's refusal
  say so. No behaviour changes.

## 0.4.1

- **`hatrack` stops hand-maintaining the named edges** (HATS-1257). The rendered
  `{{backlog_fsm_edges}}` table now annotates an edge that carries a `name:`,
  so the prose under it no longer re-lists `reclaim` and `reopen` — it states
  the mechanism instead: a parenthesised name is typeable in place of the target
  state (`rack transition <ID> reclaim`). The third mention, a back-reference
  under the per-edge policy table, is gone. Any named edge a backlog declares
  now reaches the prompt on its own, including ones added after this release.

## 0.4.0

- **`safety-guard` matches paths and subcommands, not bare tokens** (HATS-1253).
  `check_git` denied any command whose tokens contained `push`, duplicating a
  concern `pre_bash_shared_state_guard.sh` already owned. A deny is binary, so
  the coarser gate won and the documented ack handshake could never complete:
  supervisor-approved pushes were refused, as were `git stash push`,
  `--dry-run`, and read-only searches whose *arguments* named the word. The
  duplicate is gone; the shared-state guard owns the policy alone and gates a
  regular push behind `AI_HATS_SHARED_STATE_ACK=1`.
- **`rm` is path-based** (HATS-1253). The old check matched the binary name, so
  `rm -rf /tmp/scratch` and `rm -rf /` were indistinguishable — it denied the
  cleanup `global_rule_resource_hygiene` mandates while being no stricter on a
  production database. Now: scratch paths pass, the paths
  `global_rule_destructive_actions` names take `AI_HATS_DESTRUCTIVE_ACK=1`, and
  the filesystem root / `$HOME` are refused outright. `chown` and `truncate`
  leave the blocked list; `mkfs.*` is caught (bare `mkfs` never matched a real
  invocation) and `dd` only when writing to a device.
- **Every denial names the flag that opens it**, or says none does.
- **Command splitting is quote-aware** (HATS-1253). The regex split on
  `;`/`&&`/`||`/`|` ignored quoting, so a quoted argument synthesised a phantom
  command and the guard denied commands that were never issued.

## 0.3.0

- **Default backlog manager flipped to rack (hatrack)** (HATS-1054). `trait-agent`
  now composes the `hatrack` skill instead of `backlog-manager`, so every agent
  role drives the whole backlog through the `rack` CLI. `hatrack-trait` is
  retained as the explicit-selection / rollback anchor until the classic manager
  is retired; the `review → execute` rework consumers flipped now the edge is
  live (HATS-1052).
- **Added `hatrack` skill + `hatrack-trait`** (HATS-1046) — lifecycle / reads /
  documents / links / field-edits / hypotheses / proposals over `rack <verb>`,
  with an FSM token + per-edge policy and two-section restructure (HATS-1051)
  and advance-per-phase lifecycle cadence (HATS-1050).
- **Added `rack-advanced` skill** (HATS-1081) — authoring custom backlogs plus
  cross-project registry / search.
- Parent **"Work Policy"** section delivered to child cards via a declared
  `work_policy` field (HATS-1064 / HATS-1067).
- **Harness-reminder hygiene**: forbid the harness task tools in ai-hats
  projects (HATS-1071); stop narrating ignored harness reminders (HATS-1069).
- Authoring checklists gain negation / negative-space lenses; `task-slicing`
  trimmed to its non-prior core.

## 0.2.1

- **`worktree-isolation`**: the Finish step is now the supervised close
  (HATS-1019) — `wt merge` / `transition done` are refused without
  `AI_HATS_MERGE_ACK=1`; agents stop at `review`, the supervisor merges.
  **`rule_pause_before_shared_state_write`**: `ai-hats wt merge` /
  `task transition done` join the shared-state table; `AI_HATS_MERGE_ACK`
  joins the never-self-set overrides.

## 0.2.0

- The shipped **`backlog-manager`** skill now declares its tool dependency in
  `SKILL.md` frontmatter: `ai_hats.requires.cli: ai-hats-tracker` (with a
  `check`/`hint`), per ADR-0016 / HATS-991. The skill stays portable content in
  the library content layer; it is **not** co-located inside `ai-hats-tracker`.
  Declaration only — the verify-and-warn verifier lands separately (HATS-992).
  Coupled with `ai-hats-tracker>=0.6.0`, which exposes the `ai-hats-tracker`
  console entry the `requires.cli.check` probes. Format `schema_version` is
  unchanged (`1`) — content-level change, not a schema change.

## 0.1.0

- Initial extraction from the `ai-hats` integrator into a standalone, data-only
  workspace package (ADR-0014 §3–6; HATS-876 / T18). The `core/` + `usage/` +
  `hooks/` content is unchanged; the move makes it independently
  `pip install`-able and `git clone`-droppable. The integrator now resolves its
  built-in library layer from `importlib.resources.files("ai_hats_library")`
  through a single `as_file` seam (review P1 #14).
