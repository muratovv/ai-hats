"""Session lifecycle + the trace/audit writer surface (HATS-948, T15).

``SessionManager`` (create/get/list) and ``Session`` (per-session artifacts:
trace/audit/metrics writers). Depends only on ``ai_hats_core`` (the ``recovery``
DI seam + ``atomic_write_text``) and observe's own vocab leaves — no integrator.
"""

from __future__ import annotations

import itertools
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Callable

from ai_hats_core import atomic_write_text
from ai_hats_core.diagnostics import Diagnostic
from ai_hats_core.recovery import NoOpRecovery, RecoveryProtocol

from .artifacts import (
    AUDIT_MD,
    FLAG_NOT_FINALIZED,
    META_PROMPT_TXT,
    METRICS_JSON,
    PTY_RAW_LOG,
    REASONING_LOG,
    ROLE_MATERIALIZATION_JSON,
    SESSION_DIR_MODE,
    SESSION_FILE_MODE,
    TRACE_LOG,
    USAGE_JSON,
    private_opener,
    session_dirname,
)
from .composition import CompositionNames, composition_names
from .trace import ENV_SESSION_ID, ENV_TRACE_LOG_PATH, TraceTag

# HATS-948: the metrics.json (machine-readable audit) schema tag — observe's
# first versioned surface (mirrors usage/v1). Bumped by the migration seam.
AUDIT_SCHEMA_VERSION = "audit/v1"
#: metrics.json: every id the surface ran the session under, written once it moved to a second
PROVIDER_SESSION_IDS = "claude_session_ids"


class SessionManager:
    """Manages session lifecycle and directories."""

    # HATS-1248: process-wide, not per-instance — one process can build several
    # managers (`reflect hypothesis` runs two phases), and a per-instance counter
    # restarts at 1 in each. `next()` on a count() is atomic under the GIL.
    _counter = itertools.count(1)

    def __init__(
        self,
        project_dir: Path | None = None,
        *,
        runs_dir: Path,
        recovery: RecoveryProtocol | None = None,
    ) -> None:
        # HATS-864: the runs root is injected integrator policy (``SessionsLayout.runs``).
        # `gitlog_dir` name kept for backwards source compat; it's the runs root.
        self.gitlog_dir = runs_dir
        self.gitlog_dir.mkdir(parents=True, exist_ok=True)
        self.project_dir = project_dir
        # HATS-948: package-pure default = no-op recovery; the integrator injects
        # the real EnvironmentRecovery at the run-path seam (make_session_manager).
        # HATS-649: recovery runs at this create_session chokepoint on every run.
        self._recovery: RecoveryProtocol = recovery or NoOpRecovery()

    def create_session(self, parent_session: str | None = None) -> Session:
        """Create a new session with an id unique across managers and processes.

        Shape ``<YYYYMMDD-HHMMSS>-<counter>-<pid>``: readers parse only the
        timestamp prefix, so the suffix is inert to them (HATS-1248). Keep the
        suffix free of ``.`` and ``/`` — the id round-trips through filenames
        via ``Path.stem`` in the retro store.
        """
        # HATS-649: converge crash-recovery (ref write + cache/version sweeps +
        # orphan-version reclaim) on every run, before allocating the session.
        startup_diagnostics = tuple(self._recovery.run())
        now = datetime.now(timezone.utc)
        base_id = now.strftime("%Y%m%d-%H%M%S")
        # HATS-1248: the counter alone is not cross-process unique (it restarts
        # per process), so two runs in one second shared a session dir.
        suffix = f"{next(SessionManager._counter)}-{os.getpid()}"

        if parent_session:
            session_id = f"{parent_session}_{base_id}-{suffix}"
        else:
            session_id = f"{base_id}-{suffix}"

        session_dir = self.gitlog_dir / session_dirname(session_id)
        session_dir.mkdir(parents=True, exist_ok=True, mode=SESSION_DIR_MODE)
        return Session(
            session_id=session_id,
            session_dir=session_dir,
            startup_diagnostics=startup_diagnostics,
        )

    def get_session(self, session_id: str) -> Session | None:
        """Load an existing session."""
        session_dir = self.gitlog_dir / session_dirname(session_id)
        if not session_dir.exists():
            return None
        return Session(session_id=session_id, session_dir=session_dir)

    def list_sessions(
        self,
        last_n: int | None = None,
        productive_only: bool = False,
        *,
        role_eq: str | None = None,
        tag_filters: dict[str, str] | None = None,
        since_date: str | None = None,
    ) -> list[Session]:
        """List sessions, optionally filtered.

        Filters (AND-combined):

        - ``productive_only`` — skip sessions with 0 turns or 0 tool_calls.
        - ``role_eq`` — exact match on ``metrics["role"]``.
        - ``tag_filters`` — all k=v pairs must match ``metrics["tags"]``.
        - ``since_date`` — ``YYYY-MM-DD``; session-id prefix (first 8 chars)
          must be ``>=`` the given date.

        Sessions without a readable ``metrics.json`` are skipped whenever any
        metric-dependent filter is active (role/tag/productive_only), so
        crashed sessions never produce phantom query hits.
        """
        sessions = []
        if not self.gitlog_dir.exists():
            return sessions

        since_prefix = since_date.replace("-", "") if since_date else None
        metric_filters_active = productive_only or role_eq is not None or tag_filters

        for d in sorted(self.gitlog_dir.iterdir()):
            if not (d.is_dir() and d.name.startswith("session_")):
                continue
            sid = d.name[len("session_") :]

            if since_prefix is not None and sid[:8] < since_prefix:
                continue

            s = Session(session_id=sid, session_dir=d)

            if metric_filters_active:
                metrics = _load_metrics_safe(s)
                if metrics is None:
                    continue
                if productive_only and not s.is_productive():
                    continue
                if role_eq is not None and metrics.get("role") != role_eq:
                    continue
                if tag_filters:
                    session_tags = metrics.get("tags") or {}
                    if any(session_tags.get(k) != v for k, v in tag_filters.items()):
                        continue

            sessions.append(s)

        if last_n:
            sessions = sessions[-last_n:]
        return sessions


def _paths(found: Any) -> list[Any]:
    if found is None:
        return []
    return [found] if isinstance(found, (str, Path)) else list(found)


def _load_metrics_safe(session: "Session") -> dict | None:
    """Return parsed metrics.json, or None if missing/corrupt."""
    if not session.metrics_path.exists():
        return None
    try:
        return json.loads(session.metrics_path.read_text())
    except (json.JSONDecodeError, OSError):
        return None


class Session:
    """A single session with its artifacts."""

    #: What recovery did before this session existed; the runner picks the channel.
    startup_diagnostics: tuple[Diagnostic, ...]

    def __init__(
        self,
        session_id: str,
        session_dir: Path,
        startup_diagnostics: tuple[Diagnostic, ...] = (),
    ) -> None:
        self.session_id = session_id
        self.session_dir = session_dir
        self.startup_diagnostics = startup_diagnostics
        self._provider_session_ids: list[str] = []
        self.trace_path = session_dir / TRACE_LOG
        self.audit_path = session_dir / AUDIT_MD
        self.reasoning_path = session_dir / REASONING_LOG
        self.metrics_path = session_dir / METRICS_JSON
        # HATS-664 producer / HATS-734 consumer: machine-readable usage/v1
        # report (measured always-on, aggregates, timeline). Read by
        # ``session show``'s Usage section.
        self.usage_path = session_dir / USAGE_JSON
        self.meta_prompt_path = session_dir / META_PROMPT_TXT
        self.role_materialization_path = session_dir / ROLE_MATERIALIZATION_JSON
        # HATS-220: pre-strip raw byte dump from PTY (master + stdin). Captures
        # CSI escapes (kitty-keyboard push/pop, DEC modes) that strip_ansi
        # erases from trace.log — needed to diagnose terminal-mode regressions
        # like the Enter-as-newline bug. Created lazily on first write.
        self.pty_raw_path = session_dir / PTY_RAW_LOG

    def is_productive(self) -> bool:
        """Return True if this session had meaningful work (turns > 0 and tool_calls > 0)."""
        metrics = _load_metrics_safe(self)
        if metrics is None:
            return False
        turns = metrics.get("turns")
        tool_calls = metrics.get("tool_calls")
        if turns is None or tool_calls is None:
            return False
        return turns > 0 and tool_calls > 0

    def write_artifact_text(self, path: Path, text: str, *, encoding: str = "utf-8") -> None:
        """Atomically replace a session artifact with private permissions."""
        atomic_write_text(path, text, encoding=encoding, mode=SESSION_FILE_MODE)

    def append_artifact_text(self, path: Path, text: str, *, encoding: str = "utf-8") -> None:
        """Append text after tightening a session artifact to private permissions."""
        with open(path, "a", encoding=encoding, opener=private_opener) as artifact:
            artifact.write(text)

    def copy_artifact(self, source: Path, destination: Path) -> None:
        """Stream a file into a private session artifact."""
        if destination.exists() and source.samefile(destination):
            destination.chmod(SESSION_FILE_MODE)
            return
        with (
            source.open("rb") as source_stream,
            open(destination, "wb", opener=private_opener) as destination_stream,
        ):
            shutil.copyfileobj(source_stream, destination_stream)

    def open_artifact_binary_append(self, path: Path, *, buffering: int = -1) -> BinaryIO:
        """Open a private session artifact for binary append."""
        return open(path, "ab", buffering=buffering, opener=private_opener)

    def record_provider_session_id(self, provider_session_id: str) -> None:
        """Persist the transcript link at launch, while the session is still alive.

        HATS-1397: it used to be written only at teardown, so every killed
        session lost the one field that says which transcript was ours. An empty
        id means the provider never took it (see ``consumed_session_id``) — then
        nothing is written, because naming a session no surface has is worse
        than naming none.
        """
        if not provider_session_id:
            return
        self._provider_session_ids = [provider_session_id]
        metrics = _load_metrics_safe(self) or {}
        metrics["claude_session_id"] = provider_session_id
        self.write_artifact_text(self.metrics_path, json.dumps(metrics, indent=2))

    def record_provider_session_moved(self, provider_session_id: str) -> None:
        """The surface went on under another id — claude's ``/clear`` starts a new
        session and transcript. An id already in the chain is not a move."""
        ids = list(self.provider_session_ids())
        if not provider_session_id or provider_session_id in ids:
            return
        self._provider_session_ids = [*ids, provider_session_id]
        metrics = _load_metrics_safe(self) or {}
        metrics[PROVIDER_SESSION_IDS] = list(self._provider_session_ids)
        self.write_artifact_text(self.metrics_path, json.dumps(metrics, indent=2))

    def transcripts(
        self, resolver: Callable[..., Any], cwd: Path, provider_session_id: str | None
    ) -> list[Path]:
        """The surface's record of this session: every transcript, in order, once
        the surface moved it (claude's ``/clear``); else the one
        ``provider_session_id`` names, or the resolver's own discovery with no id."""
        chain = self.provider_session_ids()
        if len(chain) > 1:
            ids: tuple[str | None, ...] = chain
        elif provider_session_id:
            ids = (provider_session_id,)
        elif chain:
            ids = (chain[0],)
        else:
            ids = (None,)
        return [
            Path(path)
            for sid in ids
            for path in _paths(resolver(cwd, self.session_id, provider_session_id=sid))
        ]

    def provider_session_ids(self) -> tuple[str, ...]:
        """Every id the surface ran this session under, the launch's first; ``()`` if none."""
        if self._provider_session_ids:
            return tuple(self._provider_session_ids)
        metrics = _load_metrics_safe(self) or {}
        chain = metrics.get(PROVIDER_SESSION_IDS)
        if isinstance(chain, list) and chain and all(isinstance(i, str) and i for i in chain):
            return tuple(chain)
        first = metrics.get("claude_session_id")
        return (first,) if isinstance(first, str) and first else ()

    def log_trace(self, tag: str, message: str) -> None:
        """Append a trace entry."""
        ts = datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3]
        entry = f"{ts} {tag} {message}\n"
        self.append_artifact_text(self.trace_path, entry)

    # HATS-948: semantic tag methods keep `TraceTag` private to observe — runtime
    # bricks write traces through the injected session, importing no observe symbol.
    def log_sys(self, message: str) -> None:
        self.log_trace(TraceTag.SYS, message)

    def log_sub(self, message: str) -> None:
        self.log_trace(TraceTag.SUB, message)

    def log_res(self, message: str) -> None:
        self.log_trace(TraceTag.RES, message)

    def init_audit(
        self,
        role: str,
        provider: str,
        model: str = "",
        composition: dict | None = None,
    ) -> None:
        """Initialize incremental audit.md.

        ``composition`` is the composition part of the session record (prompt
        blocks, skills, hooks, trace — ADR-0036 D6), captured at start so a
        reviewer can cite exactly what loaded. Persisted in audit.md and
        surfaced again in metrics.json.
        """
        self._composition = composition  # latched for finalize_audit
        header = (
            f"# Session Audit: {self.session_id}\n\n"
            f"- **Role**: {role}\n"
            f"- **Provider**: {provider}\n"
            f"- **Model**: {model}\n"
            f"- **Started**: {datetime.now(timezone.utc).isoformat()}\n\n"
        )
        if composition:
            header += self._render_composition_md(composition_names(composition)) + "\n"
        header += "## Events\n\n"
        self.write_artifact_text(self.audit_path, header)
        self._write_metrics_stub(role=role, provider=provider, model=model)

    def _write_metrics_stub(self, *, role: str, provider: str, model: str) -> None:
        """Open metrics.json now, so a session killed mid-run is still readable.

        HATS-1374: metrics.json was written only from ``finalize_audit``, i.e.
        only if the teardown ``finally`` ran. A SIGKILLed session left audit.md
        (written just above) and no metrics at all — 48 such dirs on disk, which
        every consumer read as "no session" rather than "not finalized".
        """
        stub = {
            "schema_version": AUDIT_SCHEMA_VERSION,
            "finalized": False,
            "measured": False,
            "flags": [FLAG_NOT_FINALIZED],
            "role": role,
            "provider": provider,
        }
        if model:
            stub["model"] = model
        if self._composition is not None:
            stub["composition"] = self._composition
        self.write_artifact_text(self.metrics_path, json.dumps(stub, indent=2))

    @staticmethod
    def _render_composition_md(names: CompositionNames) -> str:
        """Traits, rules, skills, and any removed terms, each attributed."""
        lines = ["## Composition\n"]
        for label, kind in (
            ("Traits", names.traits),
            ("Rules", names.rules),
            ("Skills", names.skills),
        ):
            if kind:
                lines.append(f"- **{label}**: " + ", ".join(f"{n} ({by})" for n, by in kind))
        if names.removed:
            lines.append(
                "- **Removed**: "
                + ", ".join(
                    f"{n} (brought by {by}, removed by {rem})" for n, by, rem in names.removed
                )
            )
        return "\n".join(lines) + "\n"

    def append_audit(self, event: str) -> None:
        """Append an event to the incremental audit."""
        ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
        self.append_artifact_text(self.audit_path, f"- `{ts}` {event}\n")

    def finalize_audit(self, metrics: dict) -> None:
        """Finalize audit with summary metrics.

        HATS-442: composition snapshot captured at ``init_audit`` is
        embedded into metrics.json as the ``composition`` field so
        post-session reviewers can read it without parsing markdown.
        """
        summary = "\n## Metrics\n\n" + "".join(
            f"- **{key}**: {value}\n" for key, value in metrics.items()
        )
        self.append_artifact_text(self.audit_path, summary)

        # Save metrics as JSON too — fold in the composition snapshot
        # if init_audit was called with one.
        # `finalized` supersedes the init_audit stub: teardown reached its end,
        # so the not-finalized marker goes with it (HATS-1374).
        out = {"schema_version": AUDIT_SCHEMA_VERSION, "finalized": True, **metrics}
        composition = getattr(self, "_composition", None)
        if composition is not None:
            out["composition"] = composition
        self.write_artifact_text(self.metrics_path, json.dumps(out, indent=2))

    def save_meta_prompt(self, prompt: str) -> None:
        """Save the meta-prompt used for sub-agent execution."""
        self.write_artifact_text(self.meta_prompt_path, prompt)

    def save_role_materialization(self, report_dict: dict) -> None:
        """Save the launch-time role materialization report (HATS-1216)."""
        self.write_artifact_text(
            self.role_materialization_path,
            json.dumps(report_dict, indent=2) + "\n",
        )

    def get_env(self) -> dict[str, str]:
        """Environment variables for this session."""
        return session_env(self.session_id, str(self.trace_path))


def session_env(session_id: str, trace_path: str) -> dict[str, str]:
    """The session-scoped variables, without needing a live session.

    Split out for ``--dry-run``, which reports the child's environment before a
    session exists (HATS-1548) — a second spelling of these keys would drift.
    """
    return {
        ENV_SESSION_ID: session_id,
        ENV_TRACE_LOG_PATH: trace_path,
    }
