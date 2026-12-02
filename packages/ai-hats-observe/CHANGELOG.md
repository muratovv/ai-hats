# Changelog

All notable changes to `ai-hats-observe` are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project adheres
to [Semantic Versioning](https://semver.org/).

## [0.25.1]

Standalone observe sessions using a flat `.agent/sessions/` layout remain discoverable without `ai-hats.yaml`.

### Fixed

- `_default_layout` falls back to a `.git/`-bounded walk-up for `.agent/sessions/` when full ai-hats onboarding markers are absent.

## [0.25.0]

Terms stripped by a later negation or override are visible in the audit, not only in raw `metrics.json`.

### Added

- `CompositionNames.removed`: `(name, brought_by, removed_by)` tuples extracted from `trace` entries with `removed_by is not None` (`rules::` and `skills::` prefixes stripped to match the active buckets).
- `Session._render_composition_md` (used by `init_audit` and `AuditWriter.build`): renders `- **Removed**: <name> (brought by <by>, removed by <rem>)` when `names.removed` is non-empty; omitted otherwise.

## [0.24.1]

A session that learned its provider id after launch still resolves that transcript.

### Fixed

- `Session.transcripts` uses the one recorded id when the caller passes none.
  An empty launch id was dropping it and discovering another record.

## [0.24.0]

A record can be followed from where an earlier run left it.

### Added

- `ClaudeTranscriptReader(path, offset=N)` starts at byte `N`. A resumed
  conversation's record already holds earlier runs, and a reader that read
  through them would still hold the last answer open and end it in the new
  run's log.

## [0.23.1]

A character cut between two terminal reads reaches the trace whole.

### Fixed

- `SidecarTracer`: `make_master_read` and `make_stdin_read` decode their
  stream incrementally, so a multibyte character split by a read boundary no
  longer becomes U+FFFD in `[RES]` / `[REQ]`. On EOF `master_read` flushes
  the decoder: a character cut off by the end still shows as U+FFFD.

## [0.23.0]

Who must act is said in the audit's words outside the audit too.

### Added

- `audit.obligation_phrase(signal)`: who must act and how, for a blocking
  signal, e.g. "a person must authorize" or "the harness must wait, not before
  <utc>". The audit's run-blocked line is built on it.

## [0.22.0]

A refused answer names the call it answered.

### Added

- `Notice.call_id` (`call_id` on every notice's `signal` line): the tool call
  the notice is about, `null` when it is about none. A headless holder sets it
  on the `command_rejected` of an `answer`.
- `Rejected.call_id`: the call an `answer` line named as a non-empty string,
  whatever else that line got wrong.

## [0.21.0]

A claude run refused because the account may not use it now says a person must
authorize, not that the harness must abort.

### Added

- `PersonMustAct.AUTHORIZE` (`authorize`): the person is logged in but not
  allowed. An admin enables access, the person switches to an API key, appeals
  a hold or verifies the organization. Logging in again does not help.
- `claude_events.API_ERRORS` and `claude_events.api_error_signals`: claude's
  top-level `error` values by who must act, and the signals one value gives.
  Every reader of claude reads an api error through them.

### Changed

- The claude reader knows 12 of the 13 `error` values claude 2.1.283 can send,
  up from 6. `oauth_org_not_allowed`, `account_on_hold` and
  `verification_required` read as `authorize`, `cloud_credential_error` as
  `reauthenticate`, `overloaded` as `retry` and `model_not_found` as `abort`.
- A value it does not know still reads as `abort`, and a
  `Notice(unsupported_record)` with `raw_code` `error/<value>` follows it, so
  the drift is on the log. `max_output_tokens` takes that path: claude does not
  block on it.

## [0.20.0]

A headless session's log carries what a chat's status line shows: the model,
the mode and how full the context is.

### Added

- `SessionConfigured` (`session_configured`): `model`, `planning`,
  `permission_mode`, `commands`, `skills`. The claude reader, fed the wire,
  writes it from `system/init` when the configuration differs from the last one
  it wrote, and from a `system/status` that names a new `permissionMode` at once.
- `ContextUsage` (`context_usage`): `used_tokens`, `max_tokens`. The claude
  reader, fed the wire, writes one per turn the model answered, before that
  turn's `TurnEnded`: the last answer's input with its cache reads and writes,
  against the `contextWindow` the `result`'s `modelUsage` gives that model.

### Changed

- `system/init` and a `system/status` that names a mode are no longer silent on
  the wire.

## [0.19.0]

A headless session survives claude's `/clear`, and the log tells it apart.

### Added

- `WorthRecording.CONTEXT_CLEARED`. The claude reader, fed the wire, reads the
  `conversation_reset` line of `/clear` as `Notice(context_cleared)` with
  `raw_code: conversation_reset` and the trigger as `detail`, no longer as
  `unsupported_record`.
- `Session.provider_session_ids()`, `Session.record_provider_session_moved(id)`
  and `Session.transcripts(resolver, cwd, provider_session_id)`. After `/clear`
  claude goes on under a new session id and transcript; the session keeps every
  id, the launch's first, and writes them as `claude_session_ids` in
  `metrics.json` once there is a second. `transcripts` resolves each id of the
  chain in order, or the one id as before when the surface never moved.
- `session backfill` reads every transcript of a moved session.

### Changed

- `parse_session_usage` and `ClaudeParser.parse_usage` read every transcript
  they are given, in order, as one session. `parse_usage` used to read only the
  first.
- The reader treats `system/vcs_state_changed` (claude after a commit or a push)
  as silent bookkeeping, not as drift.

## [0.18.0]

A headless client answers the session's questions and stops its turns. The
`commands/v1` version is not bumped: both commands were in the format already,
refused until now.

### Added

- `Answer(call_id, decision, message, answers)` and `Interrupt()` in
  `ai_hats_observe.commands`, with `DECISIONS` and the `Command` union.
  `COMMANDS` is now `prompt`, `answer`, `interrupt`. Reading is as strict as for
  `prompt`: `decision` is `allow` or `deny`, `message` goes with a deny only, and
  `answers` must be an object of strings.

### Changed

- The claude reader, fed the wire, no longer reads a person's refusal prose as
  `GateVerdict(deny, person)`. On the wire a person refuses through the holder
  in its own words, and claude writes that prose there only when an interrupt
  cuts a tool. Read from the transcript, the prose is still a person's verdict.

## [0.17.0]

Each fact a session records has one producer, in every mode, and the session
browser tells a live session from a dead one. `Host` gains a required field, so a
host built with the four it had before no longer constructs.

### Added

- `Host.liveness(session_id)` — whether a session still runs, by its liveness
  anchor; `None` when it cannot say, which is all the standalone host says.
- `SessionState` and `session_state(session_id, metrics)` — `ended`, `live`,
  `dead` or `unknown`. `ended` once `metrics.json` is finalized, or carries no
  `finalized` at all (written before its stub existed); otherwise the host's
  liveness decides.
- `session list` shows the state (a `State` column, `state` in `--json`).
- `approaching_limit(info)` — the quota's `rate_limit_info` as a
  `Notice(approaching_limit)` when its status is `allowed_warning`, else `None`.
- `ClaudeTranscriptReader.feed` reads `rate_limit_event`: `allowed_warning` is a
  `Notice(approaching_limit)`, and a refused turn's `wait` takes its reset from
  the quota as last reported, when that says `rejected`. The wall's one producer
  stays that turn's API error, whose wire line carries no quota of its own.

### Changed

- `session backfill` collects a session whose owner is dead instead of refusing
  every unfinalized one. It leaves `events.jsonl` as the run left it and
  `finalized: false`; a live or unknown session it still leaves alone.

### Fixed

- A fork's record no longer replays its parent's spawning call as the fork's own
  response and result, and its task is a `PromptReceived` instead of being
  dropped beside that result.
- `attachment/credential_org` and `attachment/mcp_instructions_delta` are read as
  silent, not reported as drift.
- `system/permission_denied` on the wire is silent: the refused call's `is_error`
  result says it, as the record does.

## [0.16.0]

A headless session's main agent is read off the wire, and a prompt is known by
its id from the command to the end of its turn. `events/v1` is not bumped: both
new fields are additive, and a `turn_ended` line without `prompt_ids` reads as
answering none.

### Added

- `PromptId`, `PromptReceived.prompt_id` and `TurnEnded.prompt_ids` — the prompts
  a turn answered: several when the surface folded one into the running turn,
  none for a turn the surface started itself. The claude reader takes the id
  from the prompt record's `uuid`, in both inputs.
- `ai_hats_observe.commands` — the `commands/v1` vocabulary beside the events:
  `Prompt(text, id)`, `Rejected`, `encode_command`, `decode_command`, `COMMANDS`.
  `decode_command` refuses an `id` that is not a UUID in canonical form.
- `ClaudeTranscriptReader.feed(line)` — one line of claude's stream-json stdout
  read as the main agent's record, with `WIRE_SOURCE` (`claude/wire`) on what it
  says. `message_delta` ends a response with its final usage, `result` ends the
  turn, `hook_response` is read as the record reads hooks, and a sub-agent's line
  is skipped. A reader built with `path=None` reads only what it is fed.
- `EventLogWriter.emit(events)` — append events a producer other than the
  followed records hands in.

### Changed

- `EventLogWriter.close()` closes the writer: after `run_ended` an `emit` or a
  late `tick` writes nothing, and the dropped events are reported.

### Removed

- `EventLogWriter.end_turn`, `TurnAwareReader` and
  `ClaudeTranscriptReader.end_responses`: the wire ends a response and a turn
  itself, so nothing is left for a holder to tell the writer.

## [0.15.0]

Additive to `events/v1`: one more event kind and one more signal reason.

### Added

- `TurnEnded` (`turn_ended`) — the surface finished a turn: `ok`, `raw_code`,
  `detail`, `ts`, shaped like `RunEnded`. What a headless client waits on before
  its next prompt, since a turn that failed before the model answered has no
  `ResponseEnded`.
- `EventLogWriter.end_turn(ended)` — drain the record, end the main agent's
  response a live reader still holds open, then append `ended`.
- `TurnAwareReader` — the protocol a live reader implements to be told its turn
  is over; `ClaudeTranscriptReader.end_responses()` implements it.
- `WorthRecording.COMMAND_REJECTED` — a headless holder could not read or
  execute a command on its stdin.

## [0.14.1]

### Removed

- `session show` no longer renders the `🧹 Wrap Up` line: the integrator stopped
  computing the wrap-up nudge. A `diagnostics.json` that still carries
  `retro_reminder.wrap_up` renders as before, minus that line.

## [0.14.0]

### Added

- `Session.startup_diagnostics` — what the injected recovery reported at
  `create_session`, as `ai_hats_core.diagnostics.Diagnostic` values; `()` under
  the no-op default. The runner decides the channel. Requires `ai-hats-core`
  0.14.0.

## [0.13.0]

Additive to `events/v1`: new `raw_code` values and one more producer of an
existing kind.

### Added

- The Claude transcript reader reads `attachment` records: a hook that exited
  non-zero (`hook_non_blocking_error`) or timed out (`hook_cancelled`) is a
  `Notice(surface_warning)` naming the hook, the command and the exit code or
  timeout — a gate that ran and delivered no verdict, recorded nowhere before.
  The other 29 measured subtypes are named silent with their reason; an
  unmeasured one is `Notice(unsupported_record, raw_code: attachment/<subtype>)`
  instead of the silence `attachment` as a whole used to get.
- A `fallback` content block — the API rerouting one call — is
  `Notice(model_switched)` naming the model that took over, no longer drift.

### Changed

- The top-level record types the reader keeps silent are a named set with the
  reason per group (`_SILENT_RECORD_TYPES`); `KNOWN_RECORD_TYPES` is unchanged
  as a name and as a set.
- `APPROACHING_LIMIT` no longer claims a live stream is its only producer: a
  surface's own status line reports it too (claude, HITL, in `ai-hats`).

### Fixed

- A record carrying a raw U+2028 inside a string was cut in two: the reader
  split on `str.splitlines`, which breaks on it, and reported both halves as
  `malformed-json` — 94 notices for zero malformed records over the measured
  corpus, and the six records' content lost. Only a newline ends a record.

## [0.12.0]

### Added

- `composition_names(record)` / `CompositionNames`: the one reader of a
  session's composition record (`metrics.json["composition"]`,
  `role_materialization.json`) — traits off the trace's remaining terms, rules
  off the prompt members named `rules::`, skills off the record's skills, each
  name paired with what brought it (a composite, `overrides::global`,
  `overrides::project`, or `expression` for a member the trace does not
  attribute). `audit.md`'s `## Composition` section renders through it, and so
  does the integrator's session-reviewer prompt: two consumers, one shape.
- `snapshot_names(snapshot)`: the reader of the older snapshot (`traits` /
  `rules` / `skills` lists with a `provenance` layer map) that sessions before
  2026-09-16 hold on disk, kept apart from the record's reader.
  `stored_composition_names(composition)` picks the reader by shape, for what
  comes back off disk — an audit rebuild (`session backfill`), a review of an
  archived session.

### Changed

- `init_audit(composition=…)` takes the plan's record only; a live session has
  not written the snapshot since 2026-09-16. The snapshot is read, never
  written: `AuditWriter` re-emits an archived session's section through
  `stored_composition_names`.

## [0.11.0]

Everything here is additive to `events/v1`: new kinds and new optional fields
with `None` defaults, which an older decoder skips or ignores by contract.

### Added

- `RunStarted` / `RunEnded`: the first and last lines of `events.jsonl`, said
  by `EventLogWriter` itself at `start()` and `close(exit_code=…)` — the one
  thing a file that stopped growing cannot tell a follower. The ending is
  written after a fault too, carrying it in `detail`.
- `PersonAsked` (`kind`: `question` | `permission`): the run is waiting on a
  person. Opened by the Claude transcript reader on a question tool
  (`AskUserQuestion`), by `ai_hats.surfaces.gate_log` beside a `GateVerdict`
  whose decision is `ask`, and by the Claude channel when the surface shows
  its own permission prompt. No closing twin: the wait is open while the call
  it names has no `ToolResultReceived`.
- `PromptReceived.origin` (`person` | `harness`), from the transcript's own
  provenance fields; absent when the surface did not say.
- `agent` on every event: the sub-agent that produced it, absent for the main
  agent. `EventSource(path, agent)` for the writer's `locate`, which stamps
  events per source; `Surface.event_sources()` names a session's records,
  and Claude's adds `<sid>/subagents/agent-*.jsonl`.
- `WorthRecording.INTERRUPTED`: a person stopped the turn. Both Claude readers
  emit it for the harness's `[Request interrupted by user…]` marker, which is
  no longer a `PromptReceived`; the response it cut ends `CANCELLED` unless
  the model had already reported a stop.
- `GateVerdict(before_tool, deny)` from the Claude transcript when the auto-mode
  classifier or the person refused a tool: `hook` names the decider, `source`
  is `claude/jsonl`.
- `canonical.now()`: this instant in the form every surface's stamps take.

### Changed

- `EventLogWriter.close()` takes `exit_code`; `events_written` counts the two
  lifecycle lines; the file exists from `start()` (before: only once a source
  had produced an event).
- `parsers.claude_events.INTERRUPT_MARKERS` is public, shared with the SDK
  reader.

## [0.10.0]

### Added

- `EventLogWriter` (`ai_hats_observe.event_log_writer`): the session-time writer
  of `events.jsonl`. Follows a surface's record through its `EventReader` on a
  thread and appends each event as it appears; `close()` adopts a source that
  appeared late, tells every reader the run is over and drains what a live
  reader held back. The `EventReader` protocol gains `close()` for that.
- `GateVerdict` in the canonical events, with `GatePoint` and `GateDecision`:
  what a gate said about a call or a stop, named after the moment rather than
  any surface's hook vocabulary. Additive to `events/v1` — an older decoder
  skips the line.
- `event_log.append_event`: one event onto the end of a file, the call a
  producer outside the session's own writer makes.
- `ClaudeTranscriptReader` reads `system/stop_hook_summary` as a `GateVerdict`
  at the stop, plus a `SURFACE_WARNING` per hook that failed; it was silenced
  as bookkeeping.

### Changed

- `write_events` writes each line with one `write(2)` on an `O_APPEND`
  descriptor and creates the file private (`0o600`), so two producers appending
  at once never interleave and the artifact is never world-readable, even
  briefly. `SESSION_FILE_MODE` and the private opener moved to
  `ai_hats_observe.artifacts` (still importable from `session`).

## [0.9.0]

A session is read as a stream of canonical events, and the usage report is built
on it. `ai_hats_observe.canonical` carries two axes: content (a `Response`
identified by the call, its items, and how it completed) and run health
(`PersonActionRequired` / `HarnessActionRequired` / `Notice`, named after who
must act rather than after a provider's error vocabulary). Surface adapters
implement `EventReader`; `ClaudeTranscriptReader` is the first.

### Fixed

- A call's token cost is counted once however many transcript records carried
  it. The previous reader summed a per-record `usage` that repeats byte-identical
  across the fragments of one API call, inflating every total — measured 2.48x
  over the 40 largest real transcripts. This moves the numbers in `usage.json`,
  `metrics.json` and the audit header; existing reports are not migrated.
- Every text fragment of a turn reaches the audit. The previous reader
  overwrote, keeping only the last, which discarded intermediate reasoning in
  45.3% of turns.
- A tool's outcome reaches the audit, success or failure. Tool results were
  dropped wholesale, so a failed tool call was invisible.
- An API-error notice can no longer be rendered as the agent's answer.
- Thinking is retained as text instead of `len(text) // 200` reported as
  seconds.

### Added

- `ai_hats_observe.parsers.claude.ClaudeParser.from_events` — the parsed shape
  from any stream of canonical events, so a replayed event log produces the same
  audit as the transcript it came from (identical over 300 real transcripts).
- `usage/v2`: `api_calls` (inference calls, which is what cost is proportional
  to) and `signals` (the run-health axis). `flags` keeps its meaning — parse
  quality only. A `usage/v1` report on disk still renders.
- `ai_hats_observe.event_log` — a session's events as one JSON object per line,
  written append-first so a reader tolerates a file still being written.
- `ParsedTranscript.responses` and `.signals`, both defaulting empty, so a
  surface adopts them when its own parser is ready.

- New session directories use mode `0700`, and sensitive session artifacts use
  mode `0600` across creation, append, copy, and atomic-replacement paths. The
  invariant is provider-neutral and does not rewrite existing sessions.
  (HATS-1688)

## [0.6.0]

`session_env(session_id, trace_path)` — the session-scoped environment variables
without a live `Session`. `Session.get_env()` now returns it, so the keys have one
spelling; `--dry-run` reports the child's environment before a session exists and
must not carry a second copy of them (HATS-1548).

Minor, not patch: a new public function, additive for every existing caller.

Note: no `[0.5.0]` section exists — that release shipped without a changelog
entry, and this one does not invent its contents in hindsight.

## [0.4.0]

Cross-process unique session ids. Until now the id was a UTC second plus a
per-process counter, so two runs starting in the same second keyed the same
session dir and silently merged — the defect behind the plugin-dir shredding
patched surgically in HATS-604.

### Fixed

- `SessionManager.create_session` mints ids unique across processes. The id was
  a UTC second plus a per-process counter, so two runs starting in the same
  second produced the same id and silently shared one session dir — interleaved
  `trace.log`, last-writer-wins `metrics.json` / `audit.md`. The id now carries
  the pid, and the counter is process-wide so several managers in one process
  cannot collide either. Shape: `<YYYYMMDD-HHMMSS>-<counter>-<pid>`; consumers
  parsing the timestamp prefix are unaffected. (HATS-1248)
- `session list --json` emits `started_at`. It was gated on a
  `YYYYMMDDTHHMMSSZ_` id shape this package has never minted, so the field was
  absent for every real session. (HATS-1248)

### Added

- `ai_hats_observe.artifacts.session_start_dt` — the one parse of a session id's
  timestamp prefix, so the uniqueness suffix stays free to change. (HATS-1248)

## [0.3.0]

`usage/v1` behind the transcript-parser adapter (ADR-0014 Phase 1, T15/0.3.0).
The context-cost usage report is folded into the package as a parser output, so
a surface's parser produces its own report rather than the writer/step hardcoding
Claude JSONL — the last Claude-JSONL assumption living outside the parsers.

### Added

- `ai_hats_observe.usage` — the pure `parse_session_usage` producer of the
  `usage/v1` report (measured always-on, ordered timeline, aggregates, sidechain
  linkage), plus `empty_usage_report` / `SCHEMA_VERSION`. Runnable standalone as
  `python -m ai_hats_observe.usage <transcript.jsonl>`.
- `TranscriptParser.parse_usage(jsonl_path, trace_path)` — a second parse method
  on the adapter: `ClaudeParser` builds the measured report from JSONL (else the
  trace fallback); `TraceParser` returns a well-formed empty report (the trace
  surface carries no token telemetry). Standalone drive proven on a bare tmp dir
  (`test_usage_standalone.py`).

## [0.2.0]

Standalone session-browse CLI (ADR-0014 Phase 1, T15/0.2.0). The `ai-hats session`
browse commands are lifted out of the integrator into the package, so a third
party can browse recorded sessions with only `ai-hats-observe` installed.

### Added

- `ai_hats_observe.cli` — the `session` Click group with `list` / `show` /
  `audit`, plus a `_seam` of injectable resolvers (`_PROJECT_DIR`, `_RUNS_DIR`,
  `_TAG_FILTER_PARSER`, `_CONSOLE`) defaulting to worktree-free, project-local
  values (`<project>/.agent/sessions/runs`). `_PROJECT_DIR` delegates to the
  shared `ai_hats_core.paths.default_project_dir` (same primitive the tracker CLI
  uses). Standalone drive proven on a bare tmp dir
  (`test_session_cli_standalone.py`). `click` / `rich` join the deps.
- The ai-hats integrator overrides the `_seam` resolvers with its
  AI_HATS_DIR/yaml-aware versions at mount and re-attaches the retro subcommands
  (`retro` / `retro-validate`, downstream consumers that stay integrator-side).

## [0.1.0]

Observe core (ADR-0014 Phase 1, T15). The session/trace/audit domain is extracted
from the `ai-hats` integrator into a standalone, core-only package: session
lifecycle + writer, a versioned trace/audit schema with a migration seam, and a
surface-agnostic `AuditWriter` fed by a pluggable `TranscriptParser` adapter.

### Added

- `ai_hats_observe` — `SessionManager`, `Session`, `SidecarTracer`, `AuditWriter`,
  `TraceEntry`, `Turn`, re-exported from `__init__`. Standalone drive proven on a
  bare tmp dir with `recovery=None` (`test_observe_standalone.py`).
- `ai_hats_observe.parsers` — the `TranscriptParser` protocol + `ParsedTranscript`
  result, and the built-in `ClaudeParser` (structured JSONL + trace-chrome
  fallback). `AuditWriter` is surface-agnostic: it holds no provider parsing.
- A `schema_version` on the trace/audit metrics schema (first versioned surface)
  and an initially-empty migration seam (`OBSERVE_MIGRATIONS`).

### Changed

- Session logging no longer eager-imports environment recovery: `SessionManager`
  defaults to `recovery=None` (a pure no-op); the ai-hats integrator injects
  `EnvironmentRecovery` at the compose/CLI seam.
