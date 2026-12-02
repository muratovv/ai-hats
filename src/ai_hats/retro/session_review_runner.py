"""SessionReviewRunner — single-LLM-call post-session review.

Replaces the prior two-step flow (SessionRetroBuilder → ReflectSessionRunner).
Pure-Python computes factual fields via :mod:`facts`; one LLM call (role
``session-reviewer``) returns the analysis fields; runner merges and writes
``<ai_hats_dir>/sessions/retros/sessions/<session_id>.md`` (schema
``hats-session-review/v1``).

Failure-proposal filing lives in the harness layer
(:mod:`ai_hats.cli.reflect_session_main`) — single ownership, no double-fire.
"""

from __future__ import annotations

from ai_hats_core.layout import ProjectLayout

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import ValidationError

from ..harness.diagnostic import diagnose_silent_session
from ..harness.errors import HarnessReliabilityError
from ..rack_workspace import (
    HypView,
    PropView,
    active_hypotheses,
    created_at_or_before,
    open_proposals,
    rack_workspace,
)
from ai_hats_observe import stored_composition_names
from ai_hats_observe.artifacts import AUDIT_MD, METRICS_JSON, TRANSCRIPT_TXT, session_dirname
from ..paths import PROJECT_CONFIG
from .facts import compute_facts
from .loader import parse
from .reflect_session_schema import HypothesisVerdict, ProposalAction
from .session_review_schema import SCHEMA_VERSION, SessionReviewV1
from .window import session_cut
from .writer import dump

if TYPE_CHECKING:
    from ..pipeline import HarnessPolicy
    from ..runtime import SubAgentRunner

logger = logging.getLogger(__name__)

REVIEW_DELIM_START = "BEGIN_REFLECT_SESSION_RETRO"
REVIEW_DELIM_END = "END_REFLECT_SESSION_RETRO"

#: keys the LLM is allowed to emit in its frontmatter — the runner injects the rest
_ALLOWED_LLM_KEYS = {
    "summary",
    "observations",
    "hypothesis_verdicts",
    "proposal_actions",
    "self_problems",
}


def _format_hidden_note(n: int, kind: str) -> str:
    if kind == "hypotheses":
        label = "hypothesis" if n == 1 else "hypotheses"
    else:
        label = "open proposal" if n == 1 else "open proposals"
    return (
        f"({n} more {label} hidden — created after this session ended, "
        "so this session cannot be evidence for them. The list above is not the whole backlog.)"
    )


class SessionReviewError(Exception):
    """Session-review run failed; harness layer is responsible for the meta-proposal."""


class SessionReviewRunner:
    """Run session-reviewer on one session and persist a SessionReviewV1."""

    def __init__(
        self,
        layout: ProjectLayout,
        *,
        subagent_runner: "SubAgentRunner | None" = None,
    ) -> None:
        self.layout = layout
        self.project_dir = layout.root
        self.out_dir = layout.sessions.retros / "sessions"
        self.gitlog_dir = layout.sessions.runs
        self._ws = rack_workspace(layout)
        self._subagent_runner = subagent_runner

    # ---- public API ----

    def run(
        self,
        session_id: str,
        *,
        max_retries: int = 1,
        harness_policy: "HarnessPolicy | None" = None,
    ) -> Path:
        """Run session-reviewer on ``session_id``. Returns path to saved review.

        Raises :class:`SessionReviewError` on validation/schema failure
        (target=session-reviewer). Raises :class:`HarnessReliabilityError`
        when the harness-layer guard fires — those propagate
        unwrapped so callers can route the meta-PROP to
        ``target=harness-incident``.
        """
        try:
            facts = compute_facts(self.layout, session_id)
            prompt = self._build_prompt(facts)
            analysis = self._run_and_validate(
                prompt,
                facts.session_id,
                max_retries,
                harness_policy=harness_policy,
            )
            review = self._merge(facts, analysis)
            self._validate_integrity(review, facts.session_id)
            return self._save(review)
        except HarnessReliabilityError:
            # Don't wrap — caller routes harness-incident vs
            # session-reviewer via meta-PROP target.
            raise
        except Exception as exc:  # noqa: BLE001 — surface every failure to harness
            error_msg = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "session-reviewer failed for %s: %s",
                session_id,
                error_msg,
                exc_info=True,
            )
            raise SessionReviewError(error_msg) from exc

    # ---- prompt ----

    def _hyps(self, session_id: str) -> tuple[list[HypView], int]:
        """Кандидаты сессии и число скрытых как более поздних."""
        every = active_hypotheses(self._ws)
        kept = created_at_or_before(every, session_cut(self.layout, session_id))
        return kept, len(every) - len(kept)

    def _props(self, session_id: str) -> tuple[list[PropView], int]:
        """Кандидаты сессии и число скрытых как более поздних."""
        every = open_proposals(self._ws)
        kept = created_at_or_before(every, session_cut(self.layout, session_id))
        return kept, len(every) - len(kept)

    def _build_prompt(self, facts) -> str:
        sid = facts.session_id
        sections: list[str] = []
        sections.append(
            "You are running as the session-reviewer role over ONE session.\n"
            f"Session id: {sid}\n"
            f"Emit a YAML mapping between {REVIEW_DELIM_START} and "
            f"{REVIEW_DELIM_END}. The mapping MUST contain ONLY: summary, "
            "observations, hypothesis_verdicts, proposal_actions, self_problems."
        )
        sections.append(self._render_active_hypotheses(sid))
        sections.append(self._render_open_proposals(sid))
        composition_section = self._render_composition(facts)
        if composition_section:
            sections.append(composition_section)
        sections.append(self._render_session_evidence(sid))
        sections.append(
            "## Output requirements (STRICT — extras are rejected)\n\n"
            "The runner injects schema/session_id/timestamp/project/role/date/"
            "metrics/artifacts/links. You emit ONLY:\n\n"
            "  summary: <one-paragraph narrative>\n"
            "  observations:\n"
            "    - <bullet>\n"
            "    - ...                          # 0..6 bullets typical\n"
            "  hypothesis_verdicts:\n"
            "    - hyp_id: HYP-NNN\n"
            "      verdict: confirmed | refuted | inconclusive | n/a\n"
            "      evidence: <one-line cite>\n"
            "      recommendation: close_confirmed | close_refuted | "
            "keep | extend_window\n"
            "    (one entry PER active HYP listed above; do not skip)\n"
            # Semantics live in review-hypothesis/SKILL.md, which no
            # reviewer run opens — unstated, each model guesses from its own prior.
            "\n    What each verdict means — choose by the evidence, not by confidence:\n"
            "      confirmed    — the session SHOWS the mechanism operating, and that\n"
            "                     observation meets the HYP's success criterion\n"
            "      refuted      — the session shows the opposite: the baseline the HYP\n"
            "                     predicts away from persists, or got worse\n"
            "      inconclusive — the session has relevant data, but it is mixed,\n"
            "                     partial, or does not settle the question\n"
            "      n/a          — the session PHYSICALLY CANNOT test this HYP\n"
            "    Two bars that are easy to get wrong:\n"
            "      `n/a` is narrow. Merely being unsure whether the HYP applies is\n"
            "      `inconclusive`, never `n/a`.\n"
            "      Absence of the failure a guard prevents is NOT evidence the guard\n"
            "      worked — without the guard visibly firing, that is `inconclusive`,\n"
            "      never `confirmed`.\n"
            "  proposal_actions:\n"
            "    - action: created | voted\n"
            "      prop_id: PROP-NNN\n"
            "  self_problems: [PROP-NNN, ...]\n\n"
            "Before listing a proposal action, USE THE CLI to materialize it:\n"
            f"  rack proposal create <title> --category ... "
            f"--target ... --description ... --rationale ... --failed-session-id {sid}\n"
            f"  rack proposal vote PROP-NNN --session-id {sid} "
            "--reasoning ...\n"
            "If you cannot follow the format or hit a meta-problem, file:\n"
            "  rack proposal create <title> --category process --target "
            "session-reviewer \\\n"
            f"    --description <what failed> --rationale <why> "
            f"--failed-session-id {sid}\n"
            "and reference the resulting PROP-NNN in `self_problems`. "
            "NEVER silently drop entries."
        )
        sections.append(f"\n{REVIEW_DELIM_START}\n... your YAML here ...\n{REVIEW_DELIM_END}\n")
        return "\n\n".join(sections)

    def _render_active_hypotheses(self, session_id: str) -> str:
        active, hidden = self._hyps(session_id)
        note = f"\n\n{_format_hidden_note(hidden, 'hypotheses')}" if hidden > 0 else ""
        if not active:
            return f"## Active hypotheses\n\n(none — emit empty hypothesis_verdicts list){note}"
        lines = ["## Active hypotheses (vote per each below — do not skip)"]
        for h in active:
            lines.append(
                f"- **{h.id}** — {h.title}\n"
                f"  success_criterion: {h.success_criterion!r}\n"
                f"  observation_window: {h.observation_window!r}"
            )
            # Surface verification_protocol as a YAML literal block
            # scalar so multi-line protocols stay verbatim for the auditor.
            vp = h.verification_protocol
            if vp:
                indented = "\n".join(f"    {line}" for line in str(vp).splitlines())
                lines.append(f"  verification_protocol: |\n{indented}")
        if note:
            lines.append(f"\n{note.lstrip()}")
        return "\n".join(lines)

    @staticmethod
    def _render_composition(facts) -> str:
        """Surface what loaded, each name tagged by what brought it.

        Empty when the session recorded no composition; a session before
        2026-09-16 carries the older snapshot, which observe's legacy reader
        projects to the same three lists.
        """
        composition = getattr(facts, "composition", None) or {}
        if not composition:
            return ""
        names = stored_composition_names(composition)

        def _fmt(kind: tuple[tuple[str, str], ...]) -> str:
            return ", ".join(f"{n} ({by})" for n, by in kind) if kind else "(none)"

        lines = [
            "## Effective composition (what actually loaded for this session)",
            "",
            f"Role: {facts.role}",
            f"Traits: {_fmt(names.traits)}",
            f"Rules:  {_fmt(names.rules)}",
            f"Skills: {_fmt(names.skills)}",
        ]
        if names.removed:
            lines.append(
                "Removed: "
                + ", ".join(
                    f"{n} (brought by {by}, removed by {rem})" for n, by, rem in names.removed
                )
            )
        lines.extend(
            [
                "",
                "The tag after each name is what brought it: a role or trait name = "
                "the composite whose expansion carried it (a framework default); "
                "`(overrides::global)` = user overrides under `~/.ai-hats/library/overrides/`; "
                "`(overrides::project)` = project overrides under `<project>/libraries/overrides/`; "
                "`(expression)` = added by the launched role expression itself. A "
                "session before 2026-09-16 carries the older tags instead: "
                "`(built-in)` = a framework default, `(global)` = the user's overlay, "
                "`(project)` = this project's overlay. When "
                "citing why a behaviour occurred (or didn't), the tag tells you "
                "whether the issue belongs to framework defaults, the user's personal "
                "overlay, or this project's overlay — useful for the proposal's "
                "`target` field.",
            ]
        )
        return "\n".join(lines)

    def _render_open_proposals(self, session_id: str) -> str:
        open_props, hidden = self._props(session_id)
        note = f"\n\n{_format_hidden_note(hidden, 'open proposals')}" if hidden > 0 else ""
        if not open_props:
            return (
                "## Open proposals\n\n(inbox empty — create new ones with "
                f"`rack proposal create` if you spot improvements){note}"
            )
        lines = ["## Open proposals (vote on similar; create only if novel)"]
        for p in open_props:
            lines.append(
                f"- **{p.id}** [{p.category}/{p.target}] {p.title}\n  description: {p.description}"
            )
        if note:
            lines.append(f"\n{note.lstrip()}")
        return "\n".join(lines)

    def _render_session_evidence(self, session_id: str) -> str:
        sdir = self.gitlog_dir / session_dirname(session_id)
        parts = [f"## Session evidence for {session_id}"]
        metrics_path = sdir / METRICS_JSON
        if metrics_path.exists():
            try:
                metrics = json.loads(metrics_path.read_text())
                parts.append(f"metrics.json:\n```json\n{json.dumps(metrics, indent=2)}\n```")
            except json.JSONDecodeError:
                pass
        audit_path = sdir / AUDIT_MD
        if audit_path.exists():
            audit_text = self._truncate_audit(audit_path.read_text())
            parts.append(f"audit.md:\n```\n{audit_text}\n```")
        # Named, not inlined: `confirmed` demands the guard visibly firing and
        # this is the only record of it, but the file is unbounded.
        catches = sdir / "catches.jsonl"
        if catches.is_file():
            parts.append(
                "catches.jsonl — every gate that FIRED this session, one JSON object "
                "per line (kind/hook/rule/verdict/cmd). Absence of a firing is not "
                f"evidence a guard worked; this file is. Read it at:\n{catches}"
            )
        return "\n\n".join(parts)

    # Content-aware audit *delivery* (generation stays lossless).
    # The bulk of audit bytes is the first-turn 👤
    # ingested-evidence echo (PROJECT_STATE backlog dump / Reflect-all handoff /
    # harness-context) — redundant, since the reviewer already has the target's
    # real content. So: (1) bound that first-turn block to a small head-keep cap
    # (a real request sits at its head); (2) keep ALL real signal verbatim — NO
    # tight budget. Capping signal was itself the cause of "cannot cite
    # evidence" → n/a verdicts (a chain of prior incidents). A high safety-valve
    # catches pathological runaways only.
    _INGESTED_CAP = 2000  # bound the first-turn 👤 ingested-evidence echo

    # Invariant: end-of-session events (self-retro Skill calls, final
    # commits, transitions, judge-report writes) live in the audit tail. The
    # safety-valve trim keeps both ends so late-session signal survives even a
    # pathological-size audit.
    _SAFETY_VALVE = 250_000  # absolute ceiling; never fires on the live corpus
    _VALVE_HEAD = 8000
    _VALVE_TAIL = 8000

    @classmethod
    def _truncate_audit(cls, text: str) -> str:
        text = cls._bound_first_user_block(text)
        if len(text) <= cls._SAFETY_VALVE:
            return text
        dropped = len(text) - (cls._VALVE_HEAD + cls._VALVE_TAIL)
        marker = f"\n... ({dropped} bytes truncated from middle) ...\n"
        return text[: cls._VALVE_HEAD] + marker + text[-cls._VALVE_TAIL :]

    @classmethod
    def _bound_first_user_block(cls, text: str) -> str:
        """Head-keep the first-turn 👤 block to ``_INGESTED_CAP`` bytes.

        The block runs from the first ``👤`` line to the next signal marker
        (``🔧``/``👾``/``💭``) or ``## Turn`` header. Conservative by design: when
        ingested evidence embeds a nested audit (reviewer-as-target), the block is
        delimited at the first nested marker — which only bounds *more* of the
        redundant echo, never real signal. Real requests, when present, sit at the
        block head and survive the head-keep.
        """
        m = re.search(r"^👤 ", text, re.M)
        if not m:
            return text
        start = m.start()
        nxt = re.search(r"^(?:🔧|👾|💭|## Turn \d+)", text[m.end() :], re.M)
        end = m.end() + nxt.start() if nxt else len(text)
        block = text[start:end]
        if len(block) <= cls._INGESTED_CAP:
            return text
        elided = len(block) - cls._INGESTED_CAP
        bounded = (
            block[: cls._INGESTED_CAP] + f"\n…[ingested-evidence bounded: {elided} bytes elided]…\n"
        )
        return text[:start] + bounded + text[end:]

    # ---- run + validate ----

    def _get_runner(self) -> "SubAgentRunner":
        if self._subagent_runner is not None:
            return self._subagent_runner
        from ..composition_seam import build_composition_payload, make_session_manager
        from ..runtime import SubAgentRunner

        # Compose ONCE at this integrator-side seam; the retry loop
        # in _run_and_validate shares the composition. strict=False — a broken
        # session-reviewer role surfaces as an empty transcript, not
        # a seam raise.
        payload = build_composition_payload(
            self.project_dir,
            role_override="session-reviewer",
            strict=False,
        )
        return SubAgentRunner(
            self.layout,
            payload,
            session_mgr=make_session_manager(self.layout),
        )

    def _review_model(self) -> str:
        """Read ``feedback.session_retro.review_model`` (with deprecated alias).

        Returns empty string when unset — SubAgentRunner treats falsy as
        "no override" and the provider CLI's default applies.
        """
        from ..models import ProjectConfig

        cfg_path = self.project_dir / PROJECT_CONFIG
        if not cfg_path.exists():
            return ""
        try:
            cfg = ProjectConfig.from_yaml(cfg_path)
        except Exception:  # silent-ok: unreadable config means "no override" — see docstring
            return ""
        sr = cfg.feedback.session_retro
        return sr.review_model or sr.reflect_model or ""

    def _run_and_validate(
        self,
        prompt: str,
        session_id: str,
        max_retries: int,
        *,
        harness_policy: "HarnessPolicy | None" = None,
    ) -> dict[str, Any]:
        runner = self._get_runner()
        review_model = self._review_model()
        attempt = 0
        current_prompt = prompt
        last_error: Exception | None = None
        last_md = ""
        while True:
            session = runner.run(
                task=current_prompt,
                model=review_model,
                # NONE: sub-agent needs access to real .agent/ (gitignored,
                # invisible inside a worktree) so its CLI calls land in the
                # project's hypothesis backlog. Trust model: role injection
                # forbids non-CLI mutations.
                isolation_mode="none",
                harness_policy=harness_policy,
            )
            transcript_path = session.session_dir / TRANSCRIPT_TXT
            transcript = transcript_path.read_text() if transcript_path.exists() else ""
            # Empty transcript means the sub-agent itself failed
            # (subprocess timeout, claude CLI error, auth/quota issue) — not
            # a schema mismatch. Retrying with a "fix your YAML" prompt is
            # pointless and produces a misleading "Empty frontmatter" final
            # error that hides the real cause. Surface the failure with the
            # sub-agent's diagnostic context immediately.
            if not transcript.strip():
                raise ValueError(
                    "session-reviewer sub-agent produced no output: "
                    f"{diagnose_silent_session(session)}"
                )
            md = self._extract_yaml(transcript)
            last_md = md
            try:
                raw, _body = parse(md if md.startswith("---\n") else f"---\n{md}\n---\n")
                self._check_allowed_keys(raw)
                # Light shape validation only — full SessionReviewV1 happens
                # after merging facts.
                self._validate_analysis_shape(raw, session_id)
                # Normalise non-string observation entries BEFORE
                # the strict list[str] validation in _merge (which runs
                # outside this retry loop). A dict-shaped observation would
                # otherwise pass the lenient shape check, return here, then
                # crash terminally in _merge with no chance to retry.
                if "observations" in raw:
                    raw["observations"] = self._coerce_observations(raw["observations"])
                return raw
            except (ValidationError, ValueError, yaml.YAMLError) as e:
                last_error = e
                if attempt >= max_retries:
                    break
                attempt += 1
                current_prompt = self._retry_prompt(prompt, md, str(e))
        raise ValueError(
            f"session-reviewer output failed validation after "
            f"{attempt + 1} attempt(s): {last_error}\n"
            f"Last extracted YAML (truncated):\n{last_md[:500]}"
        )

    def _extract_yaml(self, transcript: str) -> str:
        if not transcript:
            return ""
        s = transcript.find(REVIEW_DELIM_START)
        if s >= 0:
            e = transcript.find(REVIEW_DELIM_END, s + len(REVIEW_DELIM_START))
            if e > s:
                body = transcript[s + len(REVIEW_DELIM_START) : e].strip()
                return self._strip_code_fence(body)
        return self._strip_code_fence(transcript)

    @staticmethod
    def _strip_code_fence(body: str) -> str:
        """Strip a surrounding markdown code-fence (```yaml ... ``` or ``` ... ```).

        Defensive: the session-reviewer prompt asks for raw YAML between the
        REVIEW_DELIM markers, but the model often wraps it in a markdown
        code-fence. Stripping in the parser is deterministic; prompt
        instructions are not. Plain YAML (no fence) passes through unchanged.
        """
        if not body:
            return body
        stripped = body.strip()
        if not stripped.startswith("```"):
            return body
        lines = stripped.splitlines()
        # First line is fence opener (```yaml, ``` or ```<lang>); drop it.
        # Walk from the end to find the closing fence; drop trailing blanks too.
        inner = lines[1:]
        while inner and not inner[-1].strip():
            inner.pop()
        if inner and inner[-1].strip() == "```":
            inner.pop()
        return "\n".join(inner).strip()

    @staticmethod
    def _check_allowed_keys(raw: dict[str, Any]) -> None:
        extras = set(raw.keys()) - _ALLOWED_LLM_KEYS
        if extras:
            raise ValueError(
                "session-reviewer output contains forbidden keys "
                f"(facts are runner-injected): {sorted(extras)}"
            )

    def _validate_analysis_shape(self, raw: dict[str, Any], session_id: str) -> None:
        """Validate analysis dict in isolation — fast feedback for retry loop."""
        summary = raw.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("missing or empty `summary`")
        if "observations" in raw and not isinstance(raw["observations"], list):
            raise ValueError("`observations` must be a list")
        verdicts = raw.get("hypothesis_verdicts", []) or []
        if not isinstance(verdicts, list):
            raise ValueError("`hypothesis_verdicts` must be a list")
        # Construct each verdict to surface field-level errors here, not after merge.
        for entry in verdicts:
            HypothesisVerdict.model_validate(entry)
        for entry in raw.get("proposal_actions", []) or []:
            ProposalAction.model_validate(entry)
        active_ids = {h.id for h in self._hyps(session_id)[0]}
        verdict_ids = {v["hyp_id"] for v in verdicts if isinstance(v, dict)}
        missing = active_ids - verdict_ids
        if missing:
            raise ValueError(
                f"hypothesis_verdicts missing entries for active HYPs: {sorted(missing)}"
            )

    @staticmethod
    def _coerce_observations(observations: Any) -> list[str]:
        """Coerce observation entries to strings.

        The session-reviewer LLM occasionally emits an ``observations``
        bullet as a single-key mapping (``{'<title>': '<detail>'}``)
        instead of a plain string. ``SessionReviewV1.observations`` is
        ``list[str]`` (``extra="forbid"``), so such an entry crashes
        ``_merge`` *outside* the retry loop — un-recoverable, killing the
        whole retro (the root cause of a flaky e2e).

        ``observations`` are non-critical narrative, so coerce rather than
        crash (HYP/PROP refs stay strict — those mutate the tracker):

        - ``str``  → kept verbatim
        - ``dict`` → ``"k: v, ..."`` (e.g. ``{title: detail}`` → ``"title: detail"``)
        - other    → ``str(entry)``

        By the time this runs ``_validate_analysis_shape`` has already
        guaranteed ``observations`` is a list (or absent); the falsy guard
        also covers ``None``/``[]``.
        """
        if not observations:
            return []
        coerced: list[str] = []
        for entry in observations:
            if isinstance(entry, str):
                coerced.append(entry)
            elif isinstance(entry, dict):
                coerced.append(", ".join(f"{k}: {v}" for k, v in entry.items()))
            else:
                coerced.append(str(entry))
        return coerced

    def _retry_prompt(self, original: str, bad_output: str, error: str) -> str:
        return (
            "Your previous session-reviewer output failed validation. Correct "
            "and reprint between the markers.\n\n"
            "--- Original task ---\n"
            f"{original}\n\n"
            "--- Previous output (failed) ---\n"
            f"{bad_output}\n\n"
            "--- Validation error ---\n"
            f"{error}\n\n"
            f"Reprint the corrected document between {REVIEW_DELIM_START} "
            f"and {REVIEW_DELIM_END}. No commentary outside the markers."
        )

    # ---- merge + save ----

    def _merge(self, facts, analysis: dict[str, Any]) -> SessionReviewV1:
        return SessionReviewV1.model_validate(
            {
                "schema": SCHEMA_VERSION,
                "session_id": facts.session_id,
                "project": facts.project,
                "role": facts.role,
                "date": facts.date,
                "timestamp": datetime.now(tz=timezone.utc),
                "metrics": facts.metrics.model_dump(),
                "artifacts": facts.artifacts.model_dump(),
                "links": facts.links.model_dump(exclude_none=True),
                "summary": analysis["summary"],
                "observations": analysis.get("observations") or [],
                "hypothesis_verdicts": analysis.get("hypothesis_verdicts") or [],
                "proposal_actions": analysis.get("proposal_actions") or [],
                "self_problems": analysis.get("self_problems") or [],
            }
        )

    def _validate_integrity(self, review: SessionReviewV1, expected_session_id: str) -> None:
        if review.session_id != expected_session_id:
            raise ValueError(
                f"session_id mismatch: review has {review.session_id!r}, "
                f"expected {expected_session_id!r}"
            )
        active_ids = {h.id for h in self._hyps(expected_session_id)[0]}
        verdict_ids = {v.hyp_id for v in review.hypothesis_verdicts}

        missing = active_ids - verdict_ids
        if missing:
            raise ValueError(
                f"hypothesis_verdicts missing entries for active HYPs: {sorted(missing)}"
            )

    def _save(self, review: SessionReviewV1) -> Path:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        path = self.out_dir / f"{review.session_id}.md"
        body = self._render_body(review)
        dump(review, path, body=body)
        return path

    @staticmethod
    def _render_body(review: SessionReviewV1) -> str:
        lines: list[str] = [
            f"# Session Review: {review.session_id}",
            "",
            f"**Role:** {review.role}  ",
            f"**Date:** {review.date.isoformat()}  ",
            f"**Project:** {review.project}",
            "",
            "## Summary",
            "",
            review.summary,
            "",
        ]
        if review.observations:
            lines.append("## Observations")
            lines.append("")
            for obs in review.observations:
                lines.append(f"- {obs}")
            lines.append("")
        if review.hypothesis_verdicts:
            lines.append("## Hypothesis verdicts")
            lines.append("")
            for v in review.hypothesis_verdicts:
                lines.append(f"- **{v.hyp_id}** — {v.verdict} ({v.recommendation}): {v.evidence}")
            lines.append("")
        if review.proposal_actions:
            lines.append("## Proposal actions")
            lines.append("")
            for a in review.proposal_actions:
                lines.append(f"- {a.action} {a.prop_id}")
            lines.append("")
        if review.artifacts.files_changed:
            lines.append("## Files changed")
            lines.append("")
            for f in review.artifacts.files_changed:
                lines.append(f"- {f}")
            lines.append("")
        if review.artifacts.commits:
            lines.append("## Commits")
            lines.append("")
            for c in review.artifacts.commits:
                lines.append(f"- {c}")
            lines.append("")
        return "\n".join(lines)
