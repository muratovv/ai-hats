# How-To: advanced flows (pipeline steps · worktrees · orchestration · CLI integrations)

Umbrella for advanced ai-hats workflows beyond first-time setup. Each section is self-contained — jump to the one you need.

| § | Topic                                                                                                          | Status         |
| - | -------------------------------------------------------------------------------------------------------------- | -------------- |
| 1 | **Custom pipeline steps** — drop a Python step into a project and reference it from a YAML pipeline            | live           |
| 2 | **Worktree workflow** — isolate task work in a linked worktree, parallel sub-agents, merge / discard / recover | live           |
| 3 | **Orchestration** — fan out sessions in parallel / CI, tag metadata, parse JSON, lean on exit codes            | TODO — see [4] |
| 4 | **CLI integrations** — wire external services (Google, GitHub, BQ) as a regular skill                          | TODO — see [5] |
| 5 | **Escape a wedged session** — force-exit an unresponsive interactive session with triple Ctrl-C                | live           |
| 6 | **Channel & install-source knobs** — pick local / edge / stable, point edge at a fork, override the repo       | live           |
| 7 | **Update notification** — the end-of-session banner when your install lags upstream, and how to silence it     | live           |
| 8 | **Recovery from accidental change** — the trash session every destructive op writes before touching disk       | live           |

> Full CLI reference — `ai-hats --tree`. First-time setup → [1]. Day-to-day backlog CLI → [2]. Pipeline contract reference (`Step` / `StepIO`) → [3].

---

## 1. Custom pipeline steps

Drop a Python file into `<ai_hats_dir>/pipeline_steps/` and reference it from your YAML pipeline. No `pip install`, no fork of ai-hats — works from a fresh checkout.

This guide walks through a minimal `echo` step end-to-end.

### 1.1 Write the step

Create `<ai_hats_dir>/pipeline_steps/echo.py`:

```python
from ai_hats.pipeline.registry import register
from ai_hats.pipeline.step import Step, StepIO


class EchoStep(Step):
    """Wraps the input ``text`` with a marker into ``echoed``."""

    failure_policy = "halt"  # or "continue" — see §1.4

    def __init__(self, params=None):
        # Pipelines instantiate steps with a ``params`` dict from YAML.
        # Even if your step takes no params, accept the argument to
        # match the loader contract.
        del params

    @property
    def io(self) -> StepIO:
        return StepIO(
            name="echo",  # YAML id
            requires=frozenset({"text"}),  # inputs (must be in state)
            optional=frozenset(),  # nice-to-have inputs
            produces=frozenset({"echoed"}),  # outputs (declared exactly)
        )

    def run(self, *, text, **_) -> dict:
        return {"echoed": f"[user-step] {text}"}


register("echo", EchoStep)
```

**StepIO fields** (the contract every step declares):

| Field      | Meaning                                                                                                                                                                                                                                                                                                                                                    |
| ---------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `name`     | YAML id used to reference the step (`- id: echo`).                                                                                                                                                                                                                                                                                                         |
| `requires` | Keys that **must** be in pipeline state when the step runs. Missing → `BuildError` at validation, before anything fires. This list is also what `run` is called with, so every parameter `run` has no default for must appear here — `build()` refuses a step whose signature demands a key it never declared, because the projection could never pass it. |
| `optional` | Keys the step may consume if present; missing ones are silently absent.                                                                                                                                                                                                                                                                                    |
| `produces` | Keys this step is allowed to emit. Returning anything outside this set raises `StepError` and aborts the pipeline. Declaring a key an earlier step also produces is legal only if something between them reads it — otherwise `build()` raises `BuildError`, because the overwrite would lose that value silently.                                         |

Full contract — [3].

### 1.2 Reference it from a YAML pipeline

Pipelines live in `<ai_hats_dir>/pipelines/<name>.yaml` (project-level) or are built-in. Either way the syntax is the same:

```yaml
name: echo-pipeline
steps:
  - id: echo
```

That's it — `id: echo` matches the string you passed to `register()`.

### 1.3 Run it

User-facing CLI for `pipeline run` is on the roadmap. Until it lands, drive the harness from Python directly via `run_yaml`:

```python
from pathlib import Path
from ai_hats.pipeline.harness import PipelineHarness

with PipelineHarness("echo-pipeline", Path(".")) as h:
    final = h.run_yaml(
        Path(".agent/ai-hats/pipelines/echo-pipeline.yaml"),
        {"text": "hello"},
    )

print(final["echoed"])
# → [user-step] hello
```

`PipelineHarness.__enter__` triggers user-step loading (calls `load_user_steps` before any YAML is parsed). `run_yaml` then loads the project-local YAML and threads trace wiring through the run.

### 1.4 Failure policy

`failure_policy` controls what happens when `run()` raises:

| Value        | Behaviour                                                                                           |
| ------------ | --------------------------------------------------------------------------------------------------- |
| `"halt"`     | Default. Exception re-raises after trace is emitted; the rest of the pipeline does NOT run.         |
| `"continue"` | Exception is captured into `state["errors"][step_name]`; the pipeline keeps going to the next step. |

Pick `continue` only when downstream steps can cope with the absence of your `produces`. Default to `halt`.

### 1.5 Debugging — trace mode

To see what every step received and produced, enable trace mode:

```bash
AI_HATS_PIPELINE_TRACE=1 python my_runner.py
```

This writes `<ai_hats_dir>/traces/<pipeline>-<timestamp>.jsonl` with one event per step. Inspect with `jq`:

```bash
cat .agent/ai-hats/traces/echo-pipeline-*.jsonl | jq '{step, requires_seen, produces, duration_ms, error}'
```

For full value reprs (truncated at 120 chars), add `AI_HATS_PIPELINE_TRACE_VALUES=1`. By default values are NOT in the trace, so prompt contents and secrets stay off disk.

### 1.6 Conflict with a built-in

If your `register("compose_role", ...)` collides with a built-in name, harness entry raises `StepRegistryError`:

```
ai_hats.pipeline.registry.StepRegistryError: "step already registered: 'compose_role' is a built-in,
advertised under 'ai_hats.steps' as ['ai_hats.pipeline.steps.compose:ComposeRole'].
Overriding a built-in is not supported — pick a different id."
```

**Pick a different name** — overriding built-ins is intentionally not supported (silent overrides are bad debugging surface).

The refusal does not depend on whether anything has used that built-in yet. Built-in ids are *declared* under the `ai_hats.steps` entry-point group and imported only when a pipeline names one, so `register` refuses against the declared ids, not just the imported ones.

To see all registered step ids:

```python
from ai_hats.pipeline.registry import names

print(names())
```

### 1.7 `AI_HATS_DIR` override — shared step library

By default the loader looks at `<ai_hats_dir>/pipeline_steps/`. To point ai-hats at a shared library elsewhere:

```bash
export AI_HATS_DIR=/team/shared-ai-hats
# loader reads /team/shared-ai-hats/pipeline_steps/
```

The override applies to every ai-hats artefact (traces, future pipelines). For backlog target resolution and sandbox isolation details, see [`docs/how-to-hatrack.md`](how-to-hatrack.md#which-backlog-am-i-writing-to).

### 1.7a `AI_HATS_USER_HOME` override — isolated user-global library & config

The user-global config and library (`~/.ai-hats/config.yaml`, `~/.ai-hats/library/`)
are resolved through `Path.home()` by default. To point that resolution
elsewhere — typically for e2e tests that need to seed a user-global override
without touching the developer's real files — set `AI_HATS_USER_HOME`:

```bash
export AI_HATS_USER_HOME=/tmp/sandbox-home
# resolves to /tmp/sandbox-home/.ai-hats/{config.yaml,library/}
```

The override is **surgical**: it intercepts only the ai-hats-managed
global slice. `HOME` itself stays intact, so claude-cli auth (macOS
Keychain) and any other home-resolved state are unaffected — the
difference that makes `AI_HATS_USER_HOME` useful where plain `HOME=`
overrides break the auth chain.

### 1.8 Conventions

- **Files starting with `_`** (e.g. `_helpers.py`) are skipped by the loader. Use them for shared helpers between user steps.
- **One step per file** is the convention (not enforced); makes it easy to delete or version a single step.
- **Module names are namespaced** under `_ai_hats_user_steps.<stem>` internally — so they don't collide with anything else on `sys.path`.
- **Loaded once per process.** Editing a step file does not hot-reload — restart your invocation to pick up changes.

### 1.9 Security

`<ai_hats_dir>/pipeline_steps/*.py` is **executed by ai-hats** every time a `PipelineHarness` is entered. Same threat model as `<ai_hats_dir>/hooks/` shell scripts: do not commit code from sources you do not trust, and review changes from external contributors as carefully as you would any other code.

### 1.10 See also

- [3] — `Step` / `StepIO` / `Pipeline` contract (ADR-0001).
- [6] — pipeline subsystem CLI design (ADR-0002).
- [7] — e2e test fixture this guide is based on (kept in sync with the snippets above).

---

## 2. Worktree workflow

Git worktrees give each task its own working copy: separate branch, separate filesystem path, master stays clean. ai-hats wraps `git worktree` with five commands that fit the task lifecycle.

### 2.1 When to use a worktree

| Situation                                        | Use a worktree                                                                            |
| ------------------------------------------------ | ----------------------------------------------------------------------------------------- |
| Non-trivial change you want isolated from master | yes — `ai-hats wt create` (or just `rack transition <id> execute`, which does it for you) |
| Parallel sub-agents on independent tasks         | yes — each agent gets its own worktree via `ai-hats agent --isolation`                    |
| Risky refactor you might abandon                 | yes — `wt discard` cleans the branch + dir in one shot                                    |
| One-line typo / README fix                       | no — commit on master                                                                     |
| Hotfix that must ship from master                | no — direct commit; the worktree adds bookkeeping that hurts here                         |

### 2.2 Lifecycle

```bash
# Create (or — typically — let `rack transition <id> execute` create it for you)
ai-hats wt create feat/HATS-NNN
cd $(git worktree list --porcelain | awk '/^worktree/ {print $2; exit}' | tail -n1)
# (real path is printed by `wt create`; copy it from there)

# Work — commit freely. Master tree is untouched.
git commit -am "..."

# Finish — merge back. Default is --no-ff (preserves history). Use --squash for single-commit history.
cd <project-dir>
ai-hats wt merge feat/HATS-NNN
ai-hats wt merge feat/HATS-NNN --squash      # alternative

# Abandon — drop the branch and the dir.
ai-hats wt discard feat/HATS-NNN
```

Run `wt merge` / `wt discard` from the **main repo**, passing the branch explicitly (as above). Invoking them from inside the worktree is refused: the teardown runs `git worktree remove`, which would delete the cwd you are standing in and desync the tracker. To act on a worktree without leaving the main repo, use `ai-hats wt exec` / `ai-hats wt env`.

### 2.3 Running commands inside the worktree

Use `ai-hats wt exec` instead of hand-rolled `WT=...; PYTHONPATH=$WT/src` boilerplate — it sets cwd and the workspace `PYTHONPATH` for you and skips a permission round-trip on every new worktree:

```bash
ai-hats wt exec -- ruff check src/
ai-hats wt exec -- python -c 'import ai_hats; print(ai_hats.__file__)'
```

**It swaps the import path, not the interpreter.** `wt exec … -- python -c 'import sys; print(sys.executable)'` prints the **main** checkout's `.venv/bin/python`; only `PYTHONPATH` points into the worktree. That covers in-process imports, and nothing else: a subprocess that does not inherit `PYTHONPATH`, or an `ai-hats` binary resolved from `PATH`, reads the main checkout. So run pytest — and anything that spawns subprocesses — with the worktree's **own** interpreter, which `wt create` provisions:

```bash
cd <worktree> && ./.venv/bin/python -m pytest tests/test_foo.py -xvs
```

It is an environment wrapper, not a teleporter: the command runs **where you stand** when your cwd is inside the worktree, and at the worktree root otherwise. `PYTHONPATH` follows the project that *owns* that directory — the nearest ancestor carrying a `pyproject.toml`, bounded by the worktree root — so a subproject with its own venv gets its own `src` instead of the outer repo's packages, while a plain subdirectory keeps the worktree-root workspace.

To reach a subproject without leaving the main checkout, name it with `-C` (worktree-relative) rather than `cd`-ing to an absolute worktree path:

```bash
ai-hats wt exec task/hats-1193 -C packages/ai-hats-observe -- ruff check .
```

`-C` moves the cwd, not the interpreter — so to run that subproject's *tests*,
stand in the worktree and use its own `./.venv/bin/python -m pytest`.

A leading token that names an **active branch** is a worktree selector, and it always beats cwd — so the reach-in form works from anywhere, including from inside a *different* worktree. A first token that names no active worktree is just the command:

```bash
# from inside task/hats-1205 — still runs in 1193:
ai-hats wt exec task/hats-1193 -- git rev-parse --abbrev-ref HEAD
```

Pass `--` before any command carrying its own `-C` (e.g. `make -C`).

For an interactive shell session inside a worktree — bare for your cwd's (or the sole active) worktree, or named to reach another:

```bash
eval "$(ai-hats wt env)"                  # exports $WT and PYTHONPATH
eval "$(ai-hats wt env task/hats-1193)"   # reach into another worktree
cd $WT
```

### 2.4 Parallel sub-agents

`rack transition <id> execute` opens a worktree for the task and the agent works there. To delegate a sub-task to a separate agent in its own isolated worktree:

```bash
ai-hats agent sre --task "investigate alert XYZ" --isolation
```

Each agent has its own worktree, branch, and trace dir. Use this when the parent agent needs to keep working on the main task while a side investigation runs in parallel.

Branch naming convention: `<type>/<TICKET-ID>` (e.g. `feat/HATS-NNN`, `fix/HATS-NNN`). The `rack transition <id> execute` flow picks the branch name automatically from the task ID.

### 2.5 Pitfalls

- **Uncommitted work in a worktree is NOT protected.** A worktree is a filesystem directory; parallel sessions, cleanup hooks, or `git worktree remove --force` can destroy it without warning, and there is **no recovery** for uncommitted changes. Commit at every meaningful checkpoint (every passing test run, every completed sub-task).
- **Don't `cp` skill files manually.** At runtime ai-hats materializes the role's skills into the per-session cache (`<cache_root>/sessions/<sid>/`, outside the project — default `~/.cache/ai-hats/`) and hands them to the surface by flag — the exact subpath is provider-specific, see [`docs/ARCHITECTURE.md#materialization`](ARCHITECTURE.md#materialization). Edits take effect on the next session without running any command. There is no permanent skill-mirror to maintain at `.claude/skills/` (retired) or `<ai_hats_dir>/library/skills/` (the landing spot for a legacy `.agent/skills/`; the resolver never reads it — your own components live in `<project>/libraries/` or `~/.ai-hats/`). **Never** `cp -r .claude/skills/ ~/.claude/skills/`: ai-hats does not manage user-level Claude skill catalogs, the copy will drift from source-of-truth, and `self init` will print a WARN about the orphan `.ai-hats-managed` marker on every run.
- **Don't create a worktree from inside a worktree.** `ai-hats wt create` from a linked worktree is blocked. Always `cd` back to the main repo first.
- **Pre-existing `task/<id>` branches are handled, with one caveat.** Three cases: (1) you ran `git branch task/hats-NNN` ahead of time and the branch isn't checked out anywhere — `rack transition <id> execute` attaches the existing branch to a fresh linked worktree, no error; (2) a linked worktree for that branch already exists but its ai-hats state JSON was lost — the transition adopts the existing path and re-persists state; (3) you're **currently on** `task/hats-NNN` (or any non-base branch) in the main repo — the transition refuses, because adopting the main worktree would silently disable auto-merge on `transition done`. Case 3 is intercepted earlier by the canonical-base guard (`WorktreeBaseBranchError`); recovery is `git checkout master` in the main repo, then retry — or `rack transition <id> --state done --force --reason "shipped on main"` if the work already landed.
- **Don't let the main-repo HEAD wander between `wt create` and `wt merge`.** The merge target is captured at create-time as `_original_branch`, and `wt merge` / `rack transition <id> done` invoke `git merge` from the main-repo cwd. If anything moves the main-repo HEAD off `_original_branch` in the window between create and merge — manual `git checkout` to look at another task, an IDE branch-switch, a peer agent that commits directly in the main repo without using a linked worktree — the merge would otherwise land on the **current** branch, not on the merge target. The merge-time guard (`WorktreeBaseBranchMismatchError`) refuses before any mutation; the CLI emits a copy-pasteable recipe (`cd <main-repo>; git checkout <expected>; ai-hats wt merge` — or `… rack transition <id> done` on the transition surface). The worktree branch is preserved across the refusal; no work lost, no commits dropped. `--force` (dirty-worktree consent) and `--accept-drift` (stale-baseline consent) do **not** bypass this guard — they address different safety contracts. Symmetric peer of the create-time guard, which closes the same wrong-branch class.
- **Run `wt merge` / `wt discard` / `rack transition <id> done` from the main repo, never from inside the worktree** — the teardown runs `git worktree remove` on the cwd you are standing in, orphaning your shell so every later `ai-hats` mis-resolves the tracker. The CLI refuses the in-worktree invocation; `cd` back to the project dir and pass the branch explicitly, or use `ai-hats wt exec` / `wt env` to act on a worktree without leaving it.

### 2.6 Recovery from a stray worktree

```bash
git worktree list                         # audit what's tracked
git worktree remove <path>                # remove a stray linked worktree
git worktree prune                        # clean stale metadata
rm <ai_hats_dir>/sessions/worktree.json   # if ai-hats state is stale
```

Rule of thumb: one task, one worktree, one `<ai_hats_dir>/sessions/worktree.json` (in the main repo).

### 2.7 Concurrency model

ai-hats hardens the worktree subsystem against four classes of race that show up once two agents (or one agent + an IDE / manual `git`) operate on the same repo. What's guaranteed:

| Scenario                                                                        | Outcome                                                                                                                                                                     |
| ------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Parallel `wt merge X` and `wt discard X` on the **same** branch                 | Serialized; one wins, the other no-ops with `INFO: Worktree '<branch>' already torn down by a peer`. **No half-merged commit, no branch graveyard.**                        |
| Two parallel `rack transition <id> done` on tasks sharing the **same base** ref | Serialized at the base-branch merge layer; both DONE, both commits land. On a real merge failure the task **stays in `review`** instead of silently going DONE (fail-loud). |
| Parallel `wt create` of the **same** branch                                     | Exactly one winner; the loser sees `WorktreeCreateError: branch already exists`. No leaked `/tmp/ai-hats-wt-*` dir.                                                         |
| Parallel `wt create` of **different** branches                                  | Both succeed; the create-time `.git/config` contention is absorbed silently.                                                                                                |
| Long-running IDE / manual `git commit` briefly holding `.git/index.lock`        | ai-hats retries with full-jitter backoff (≤8 attempts, ≤5 s cap); user-facing operation succeeds.                                                                           |

Lock files live under `<ai_hats_dir>/sessions/worktrees/`:

```
<key>.json.lifecycle.lock       per (project, wt branch) — 60s timeout
.base-<ref>.lock                per (project, base ref)  — 15s timeout
.git-worktree-create.lock       repo-wide, create-only   — 10s timeout
<key>.json.lock                 per state JSON I/O       — 10s timeout
```

Stale files on disk are harmless — the kernel releases the underlying `fcntl` advisory lock on process death. If a timeout error points you at a lock file and `ps aux | grep ai-hats` shows no live holder, removing the file by hand is safe.

Full architectural picture, including lock-ordering hierarchy and rationale for each layer: **ADR-0006 `Worktree concurrency — layered defense`**.

### 2.8 See also

- [8] — `worktree-isolation` skill — in-session checklist composed into every role that owns a lifecycle.
- [2] — `rack transition <id> execute` and `rack transition <id> done` lifecycle (the most common worktree entry/exit points).
- **ADR-0006** — `docs/adr/0006-worktree-concurrency-layered-defense.md`.

---

## 3. Orchestration

> **TODO** — section not authored yet. Until folded in, the existing standalone doc applies: [4]. Topics it already covers: session tags (`--tag`), JSON output (`--json`), stable exit codes, fanning out via parallel / xargs / CI / webhook orchestrators.

---

## 4. CLI integrations

> **TODO** — section not authored yet. Until folded in, the existing standalone doc applies: [5]. Topics it already covers: wiring external services (Google Workspace, GitHub, BigQuery) as a regular skill that documents a CLI; ai-hats stays secret-agnostic — auth, tokens, and keys are owned by the CLI and the user.

---

## 5. Escape a wedged interactive session

An interactive `ai-hats` session proxies the provider (e.g. `claude`) through a PTY. Normally you quit the provider its own way — for claude, **Ctrl-C twice** — which ends the ai-hats session cleanly.

If the provider ever **wedges** (stops responding to Ctrl-C and never exits), press **Ctrl-C three times in quick succession** (within ~1.5 s). ai-hats intercepts the third press, tears the session down via its bounded shutdown, and exits with code **130**.

The gesture is dormant in healthy sessions: the first two Ctrl-C reach the provider unchanged, and a responsive provider exits on the second — so the third is never reached. Because a forced exit returns a non-zero code, a wedged session is no longer mis-reported as success. Mechanism: [9].

---

## 6. Channel & install-source knobs

`ai-hats self update` pulls the harness from one of three **channels** — the per-project install source recorded as `harness.channel` in `ai-hats.yaml`. Most projects never touch this: the default `stable` channel installs published releases from PyPI. The knobs below are for the cases that do. Channel semantics are defined in [10]; the `harness` config field is documented in [1] §1.

### 6.1 Switch channel

```bash
ai-hats config set --channel stable                  # latest PyPI release (default)
ai-hats config set --channel edge  --repo <url>      # a repo's branch HEAD, via git+https
ai-hats config set --channel local --path <dir>      # editable install of a working tree
```

- **`stable`** — pinned, semver-monotonic. The downgrade guard refuses a published tag lower than the installed one (override `--force-downgrade`).
- **`edge`** — a moving target: `git+https://<repo>@<branch-HEAD-sha>`, reinstalled when HEAD advances. Use it to run your own ai-hats fork or an unreleased branch.
- **`local`** — `uv pip install -e <path>`, an in-place editable install. For developing ai-hats itself; reflects working-tree edits without a reinstall.

Do **not** hand-edit the `harness:` block — the `config set` surface keeps `channel` / `repo` / `path` consistent.

### 6.2 Run edge against a fork

Point `edge` at any public Git remote — a personal fork, a team mirror, a long-lived feature branch:

```bash
ai-hats config set --channel edge --repo https://github.com/<you>/ai-hats.git
ai-hats self update                                  # installs that repo's branch HEAD
```

`self update` resolves the branch HEAD to a concrete sha and installs into `versions/<sha>/`, so a run is pinned to one sha even if HEAD advances mid-session (pin-at-spawn).

### 6.3 `AI_HATS_REPO_URL` override

`AI_HATS_REPO_URL` overrides the `edge` repo for a single invocation without editing `ai-hats.yaml` — useful in CI or a throwaway checkout where you want a one-shot source swap:

```bash
AI_HATS_REPO_URL=https://github.com/<you>/ai-hats.git ai-hats self update
```

The env var wins over `harness.repo` for that run only; the persisted config is untouched.

---

---

## 7. Update notification

When the installed `ai-hats` SHA lags upstream `master`, a three-line **Update banner** appears under the **Session summary** at the end of each interactive session. It tells you the current and latest short SHAs, suggests `ai-hats self update`, and prints the opt-out env var on the dim third line.

The probe is non-blocking: a detached background subprocess fires at session start and caches the result for 24h under `<cache_root>/update-check.json` — outside the project, default `~/.cache/ai-hats/<project-key>/`. The banner reads whatever's currently in the cache (stale-while-revalidate) — first probe results land in the next session, not the current one.

Suppress both probe and banner with `AI_HATS_NO_UPDATE_CHECK=1` (useful for CI / scripted invocations). Term definitions — see [10].

---

## 8. Recovery from accidental change

Every destructive op inside `ai-hats self update` / `self init` (migrations, scaffold rewrites, `.gitignore` edits, `.claude/settings.json` writes, `heal_*` rewrites) snapshots the original content to a per-process **trash session** before touching disk:

```text
$TMPDIR/ai-hats/trash-<utc-ts>-<pid>-XXXXXX/<project-relative-path>
```

The session also writes a `MANIFEST.md` next to the moved files listing every op (timestamp, kind, reason, original → trash path). Recover a single file:

```bash
ls $TMPDIR/ai-hats/                                # list all trash sessions
cat $TMPDIR/ai-hats/trash-<id>/MANIFEST.md         # see what's in this one
cp -r $TMPDIR/ai-hats/trash-<id>/<rel> ./<rel>     # restore
```

Sessions are NOT auto-cleaned — `/tmp` retention is enough in practice (macOS / Linux clean on reboot). To override the trash location, set `AI_HATS_TRASH_DIR=<path>`. To opt out entirely in CI / ephemeral environments, set `AI_HATS_TRASH_DIR=-` (hard-delete mode, no snapshots, WARN per op). On `ENOSPC` / read-only filesystem the destructive op aborts loudly (`TrashFullError`) rather than silently losing data. Term definitions — see [10].

---

## References

**[1]** — [`docs/how-to-configure.md`](how-to-configure.md) — first-time setup, role pick, provider, feedback policy.

**[2]** — [`docs/how-to-hatrack.md`](how-to-hatrack.md) — day-to-day `rack` / `rack hyp` / `rack proposal` recipes.

**[3]** — [`docs/adr/0001-pipelines-as-typed-dataflow.md`](adr/0001-pipelines-as-typed-dataflow.md) — `Step` / `StepIO` / `Pipeline` contract (ADR-0001).

**[4]** — [`docs/how-to-orchestration.md`](how-to-orchestration.md) — orchestration: session tags, JSON, exit codes (will fold into §3).

**[5]** — [`docs/how-to-cli-integrations.md`](how-to-cli-integrations.md) — wiring external services as CLI skills (will fold into §4).

**[6]** — [`docs/adr/0002-pipeline-subsystem-cli.md`](adr/0002-pipeline-subsystem-cli.md) — built-in step inventory and CLI design (ADR-0002).

**[7]** — [`tests/test_user_steps.py`](../tests/test_user_steps.py) — `test_step_runs_in_pipeline_e2e` is the e2e fixture this guide tracks.

**[8]** — [`ai_hats_library/core/skills/worktree-isolation/SKILL.md`](../packages/ai-hats-library/src/ai_hats_library/core/skills/worktree-isolation/SKILL.md) — in-session skill for isolated work.

**[9]** — [`src/ai_hats/runtime.py`](../src/ai_hats/runtime.py) — `_scan_escape` (escape-gesture counter) + `WrapRunner._pty_spawn` (the PTY passthrough loop and force-exit wire).

**[10]** — [`docs/glossary.md`](glossary.md) — **Harness source / channel**: the local / edge / stable channel model and its resolver.
