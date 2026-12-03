# Surfaces — what works where

Seven harnesses ship in-tree. They are not equally capable, and the gaps are not
failures: each agent CLI exposes a different amount of itself, and ai-hats can
only use what is exposed. This page says which is which, so a choice of harness
is made with the trade-off visible rather than discovered three weeks in.

Naming: **harness** is the pitch word, **provider** is what you type
(`-p/--provider`, the `ai-hats.yaml` key), **Surface** is the code name. All
three are the same thing — see [1]. The `harness:` block in `ai-hats.yaml` is a
different thing entirely: it pins the install channel.

## The matrix

| Harness    | Hook verdicts beyond a plain refusal | Session log → audit | Sub-agents        | Consent wrappers | Readiness probe |
| ---------- | ------------------------------------ | ------------------- | ----------------- | ---------------- | --------------- |
| `claude`   | ask · cancel-after · nudge           | parsed              | native SDK engine | yes              | auth            |
| `agy`      | ask                                  | parsed              | subprocess        | yes              | **none**        |
| `cline`    | nudge only                           | parsed              | subprocess        | yes              | **none**        |
| `codex`    | cancel-after · nudge                 | **trace-log only**  | subprocess        | yes              | CLI             |
| `grok`     | ask · nudge                          | parsed              | subprocess        | yes              | auth · CLI      |
| `kimi`     | ask                                  | parsed              | subprocess        | yes              | auth · CLI      |
| `opencode` | nudge only                           | **trace-log only**  | subprocess        | yes              | **none**        |

Every harness receives the composed role — that column would read `yes` seven
times and is left out. *How* it is delivered differs per harness (a system-prompt
flag, a rules directory, a config dir); that map is [2] §Materialization.

## What each column means

**Hook verdicts beyond a plain refusal.** Any harness can refuse a tool call
before it runs. What differs is everything else a gate might want to say, and
each value below is a field of that harness's `Dialect` (`hook_channel.py`,
rows in `surfaces/profiles.py`):

- **ask** — put a question to the human and wait (`can_ask`). Where it is
  absent, a gate that wanted to ask is downgraded once, centrally, rather than
  each surface inventing its own fallback.
- **cancel-after** — cancel a call that already ran, on `PostToolUse`
  (`can_deny_after`).
- **nudge** — carry advisory text onward (`can_carry_nudges`). Where it lands
  differs — usually the model's own context. On `kimi` a non-blockable hook
  event's stdout never reaches the model at all, so the row carries no nudge:
  composed nudge hooks log a plan-time warning instead of pretending to deliver.

Read the rows as sentences: on `cline` and `opencode` a gate can only advise —
it never puts a question to you and cannot take a call back. On `codex` it can
undo a call after the fact, but it still cannot ask first. On `kimi` a gate can
ask before the call, while `PostToolUse` is observation-only: what a gate says
about a call that already ran reaches the gate log, not the model. On `grok` a
gate can ask and can nudge, including about a call that already ran, and cannot
cancel that call: a late refusal is said as a nudge. On `agy` a gate can ask
with `force_ask` (bypassing cached allow-rules) and rewrite inputs before the
call, while `PostToolUse` accepts `{}` only and `PreToolUse` `allow` does not
forward `reason` to the model. Session hooks and skills travel via
`--add-dir <cache>/rules` (`.agents/hooks.json`, no user-global settings
escape); because `agy` sorts `workspacePaths` lexicographically and picks the
first entry as its default shell cwd, `<cache>/rules` precedes the checkout on
bare commands (Automate prompts carry `# WORKING_DIRECTORY`, and the hook
adapter restores the real workspace `cwd` for guards).

**Session log → audit.** `parsed` means the harness writes a structured session
log and ships a `TranscriptParser` for it, so `audit.md` and `usage.json` are
derived from what actually happened (`transcript_parser` + `resolve_transcript`).
`trace-log only` means it overrides neither, and audit falls back to ai-hats'
own trace log — non-empty, but coarser: no per-turn tool detail, no token usage.

**Sub-agents.** `ai-hats agent <role>` runs everywhere. On `claude` it is a
native SDK engine, multi-turn in-process (`supports_sdk_engine`), and
`setting_sources: []` keeps the project's own CLAUDE.md out of the child.
Elsewhere it is a real subprocess whose stdout is captured — on `kimi` the
engine parses the `stream-json` stream for the answer text and the harness's
own session id (the `session.resume_hint` meta line), since kimi mints its ids
itself — see [3]. That subprocess starts in the session's worktree, and kimi
loads the AGENTS.md chain from git root down to its cwd with no off-switch —
so a `kimi` automate sub-agent carries the worktree's AGENTS.md on top of the
inlined role prompt, a context the other surfaces' sub-agents do not see. On
`grok` the engine parses `streaming-messages-json` and passes `--session-id`
(a fresh UUID only; a resume flag already names the session). A HITL positional (`ai-hats -p grok "prompt"`) is that session's first turn,
and `-p` on the grok argv is the automate single-turn flag. The session home
writes `config.toml` seeded from the person's file, then forces the compat cells
off, so `~/.claude` and `~/.cursor`
skills, rules, agents, MCP and hooks are disabled, and `[skills] ignore` keeps
the person's strings and hides
the project's `.grok/skills` and `.grok/commands` at the checkout and the cwd,
plus `$GROK_HOME/bundled/skills` (platform skills unpacked by `grok`) by default,
while keeping the session skill mirror `$GROK_HOME/skills` active.
To opt into Grok's bundled platform skills for a role, override, or one-shot launch,
add the built-in capability term via the flat DSL (`+ surfaces::grok::bundled-skills`
or the umbrella composite `+ surfaces::grok`, which currently carries
`surfaces::grok::bundled-skills`; subtract with `- surfaces::grok::bundled-skills`
to re-hide). Run `ai-hats list capabilities` to inspect declared surface capabilities
and `--dry-run` / `--dry-run-json` to see which capabilities survived folding.
Capabilities targeting another surface are a silent no-op on unrelated surfaces,
whereas an unknown capability key targeting the active surface is refused before
launch (`UnknownCapability`).
No file, or one that does not parse or cannot be read, writes the allowlist instead.
`grok inspect` keeps a disabled compat file in the listing and marks it
disabled. Grok still loads project `AGENTS.md` (and the other instruction
filenames) and `<dir>/.grok/rules/` — there is no key that stops that walk.
An Always allow grant is written in the session home, so the next ai-hats
launch asks again; inside that session grok still swallows a repeat of the
same prefix. The transcript directory is created under `~/.grok/sessions` and
linked into the session home. `logs/` stays write-through.

**Readiness probe.** What refuses an unattended `ai-hats agent` before it
takes a worktree (`readiness_findings`): `auth` — the surface is not logged in;
`CLI` — the binary is missing or broken. The refusal says why in the session's
`events.jsonl`; a HITL session warns and launches. Codex's login check only
warns: `codex login status` cannot see `CODEX_API_KEY`, which `codex exec`
honours. `none` means an unattended run on that harness fails after launch
instead — see [5] §Readiness probe. Kimi's probe reads the credentials
directory under `$KIMI_CODE_HOME` (default `~/.kimi-code`); international
(kimi.ai) accounts log in with `KIMI_OAUTH_HOST=https://auth.kimi.ai`. Grok's
probe accepts `~/.grok/auth.json` or `XAI_API_KEY`; a missing `grok` binary is
the install refusal.

**Consent wrappers.** Whether a HITL child inherits an authoritative session
`PATH`, which is what session-local command wrappers ride on
(`supports_session_command_wrappers`). Where it is `no`, a role that declares
`apps.consent_gate` fails **before the agent starts**, rather than running with
an unwrapped command — a loud refusal, not a silent hole.

In a Kimi HITL session the command wrapper remains the final gate for protected
commands. A role with ticketed command consent also gets session-local native
`ask` rules. The inherited permission mode, including `yolo`, stays unchanged;
the global config is not changed. In `manual` mode the native approval issues a
one-shot ticket for the original command: both **Approve once** and **Approve
for this session** confirm only the current protected call. In `yolo` Kimi can
auto-approve before that ticket exists, so the person's `consent <type>
<minutes>` timed grant authorizes the call instead; without a grant the wrapper
refuses it. Headless Kimi does not acquire a native approval channel.

**First-turn prompt.** `ai-hats "prompt"` hands the bare positional to the
harness's own argv on `claude` and `codex`, which accept one. `kimi`'s CLI has
no positional prompt — `kimi "prompt"` exits with `unknown command` — so the
wrap layer peels the token out of argv
(`Surface.split_initial_prompt`) and types it into the TUI over the PTY master
instead: once the boot redraw goes quiet, a bracketed-paste blob (multi-line
safe), then a deferred Enter. If the TUI never goes idle, the session still
starts and a post-session notice says the prompt was not delivered.

## MCP

A skill declares the MCP servers it needs once, in a neutral form, and the
declaration is compiled to each wired harness's native channel — `.mcp.json`,
`cline_mcp_settings.json`, `gemini-extension.json`. `codex` takes its servers as
CLI arguments instead (`mcp_form_cli_args`). `kimi`'s `mcp.json` channel is not
wired yet — a composed `requires.mcp` binding has no target there. `grok`'s
launch takes no MCP form either. The model is the Skill↔tool dependency entry
in [1]; the frontmatter field you actually write is in [4].

## Keeping this page honest

The values above were read out of the classes themselves — which method a
surface overrides, what its profile row says — not recalled. They are still
maintained by hand, and a new harness will not add its own row: that is what
happened to the per-surface table in [2], which sat at three rows of five for
several releases. Automating this page is filed as its own task.

Ask your own installation rather than trusting a page: `ai-hats list providers`.

## References

**[1]** — [`docs/glossary.md`](glossary.md) — Provider / Surface / harness, and the unrelated `harness:` config block.

**[2]** — [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) — the materialization map: where each surface receives context, skills and hooks.

**[3]** — [`docs/how-to-orchestration.md`](how-to-orchestration.md) — sub-agent orchestration, session tags, JSON output.

**[4]** — [`docs/how-to-extend.md`](how-to-extend.md) — skill frontmatter, including the `requires` block a skill declares its CLI and MCP dependencies in.

**[5]** — [`docs/session-start-notices.md`](session-start-notices.md) — the readiness probe as a HITL warn producer, and the seam it shares with the Automate refusal.
