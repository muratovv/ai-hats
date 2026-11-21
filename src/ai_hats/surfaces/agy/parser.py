"""Antigravity (agy) transcript parser.

Parses Antigravity CLI's ``transcript.jsonl`` (located under
``~/.gemini/antigravity-cli/brain/<uuid>/.system_generated/logs/transcript.jsonl``)
into observe's surface-agnostic ``ParsedTranscript`` + ``usage/v1``.
"""

from __future__ import annotations

from datetime import datetime
import json
import logging
from pathlib import Path
import re
from typing import Any, Iterable


from ai_hats_observe.artifacts import (
    FLAG_NO_TOKEN_TELEMETRY,
    FLAG_TOKEN_TELEMETRY_ESTIMATED,
)
from ai_hats_observe.parsers.base import ParsedTranscript, Turn
from ai_hats_observe.parsers.trace import TraceParser
from ai_hats_observe.usage import empty_usage_report

logger = logging.getLogger(__name__)


def _parse_created_at(ts_raw: Any) -> float:
    if not ts_raw:
        return 0.0
    try:
        s = str(ts_raw).replace("Z", "+00:00")
        return datetime.fromisoformat(s).timestamp()
    except (ValueError, TypeError):
        return 0.0


def _clean_user_text(text: str) -> str | None:
    if not text or not isinstance(text, str):
        return None
    if "<USER_REQUEST>" in text:
        parts = text.split("<USER_REQUEST>")
        if len(parts) > 1:
            req_part = parts[1].split("</USER_REQUEST>")[0]
            text = req_part.strip()
    if text.startswith(("<SYSTEM_MESSAGE>", "<SYSTEM_REMINDER>", "<USER_SETTINGS_CHANGE>")):
        return None
    return text.strip() if text.strip() else None


def _clean_arg_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str) and len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        try:
            decoded = json.loads(val)
            return decoded if isinstance(decoded, str) else str(decoded)
        except ValueError:
            return val
    return str(val)


def _summarize_tool_args(name: str, args: Any) -> str:
    if not isinstance(args, dict):
        return _clean_arg_str(args)[:80]
    if name == "run_command":
        return _clean_arg_str(args.get("CommandLine", ""))[:100]
    if name in (
        "read_file",
        "write_file",
        "edit_file",
        "view_file",
        "replace_file_content",
        "multi_replace_file_content",
        "write_to_file",
    ):
        return _clean_arg_str(
            args.get("Path") or args.get("AbsolutePath") or args.get("TargetFile") or ""
        )
    if name == "grep_search":
        return _clean_arg_str(args.get("Query", ""))
    if name == "list_dir":
        return _clean_arg_str(args.get("DirectoryPath", ""))
    if name == "read_url_content":
        return _clean_arg_str(args.get("Url", ""))
    if name == "invoke_subagent":
        subagents = args.get("Subagents", [])
        if isinstance(subagents, list) and subagents:
            roles = [
                _clean_arg_str(s.get("Role") or s.get("TypeName") or "")
                for s in subagents
                if isinstance(s, dict)
            ]
            return ", ".join(roles)[:80]
    for v in args.values():
        if isinstance(v, str) and v:
            cleaned = _clean_arg_str(v)
            if cleaned:
                return cleaned[:80]
    return str(args)[:80]


def _get_tokens_from_metrics(trace_path: Path) -> dict[str, int] | None:
    session_dir = trace_path.parent
    metrics_file = session_dir / "metrics.json"
    if not metrics_file.is_file():
        return None
    try:
        data = json.loads(metrics_file.read_text(encoding="utf-8"))
        tokens = data.get("tokens")
        if isinstance(tokens, dict) and (tokens.get("input") or tokens.get("output")):
            return {
                "input_tokens": tokens.get("input", 0),
                "output_tokens": tokens.get("output", 0),
                "cache_read_input_tokens": tokens.get("cache_read", 0),
                "cache_creation_input_tokens": tokens.get("cache_creation", 0),
            }
    except (OSError, json.JSONDecodeError):
        pass
    return None


def _extract_tokens_from_trace(trace_path: Path) -> dict[str, int] | None:
    if not trace_path.is_file():
        return None
    try:
        text = trace_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    def _parse_num(s: str) -> int:
        s = s.strip().lower()
        if s.endswith("k"):
            return int(float(s[:-1]) * 1000)
        return int(float(s))

    thought_matches = re.findall(
        r"Thought for [^,\n]+,\s*([\d\.]+\s*k?)\s+tokens", text, re.IGNORECASE
    )
    ctx_matches = re.findall(r"[↓·]\s*([\d\.]+\s*k?)\s+tokens", text, re.IGNORECASE)
    generic_matches = re.findall(r"([\d\.]+\s*k?)\s+tokens", text, re.IGNORECASE)

    out_toks = sum(_parse_num(m) for m in thought_matches) if thought_matches else 0
    in_toks = max((_parse_num(m) for m in ctx_matches), default=0)

    if not in_toks and not out_toks and generic_matches:
        out_toks = sum(_parse_num(m) for m in generic_matches)

    if in_toks or out_toks:
        return {
            "input_tokens": in_toks,
            "output_tokens": out_toks,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        }
    return None


def _estimate_tokens_from_turns(turns: list[Turn] | None) -> dict[str, int] | None:
    if not turns:
        return None
    from ai_hats.costs import count_tokens_approx

    in_toks = 0
    out_toks = 0
    for t in turns:
        if getattr(t, "user_input", None):
            in_toks += count_tokens_approx(t.user_input)
        if getattr(t, "response", None):
            out_toks += count_tokens_approx(t.response)
        if getattr(t, "tools", None):
            for tool_item in t.tools:
                in_toks += count_tokens_approx(str(tool_item))

    if in_toks or out_toks:
        return {
            "input_tokens": in_toks,
            "output_tokens": out_toks,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        }
    return None


def _safe_int(val: Any) -> int:
    if val is None or isinstance(val, bool):
        return 0
    try:
        return int(val)
    except (TypeError, ValueError):
        return 0


def _extract_tokens_from_records(
    records: list[dict[str, Any]] | None,
) -> dict[str, int] | None:
    if not records:
        return None
    in_toks = 0
    out_toks = 0
    cache_read = 0
    cache_creation = 0
    for rec in records:
        if not isinstance(rec, dict) or rec.get("type") != "PLANNER_RESPONSE":
            continue
        in_toks += _safe_int(rec.get("input_tokens"))
        out_toks += _safe_int(rec.get("output_tokens"))
        cache_read += _safe_int(rec.get("cache_read_tokens") or rec.get("cache_read_input_tokens"))
        cache_creation += _safe_int(
            rec.get("cache_creation_tokens") or rec.get("cache_creation_input_tokens")
        )
    if in_toks > 0 or out_toks > 0 or cache_read > 0 or cache_creation > 0:
        return {
            "input_tokens": in_toks,
            "output_tokens": out_toks,
            "cache_read_input_tokens": cache_read,
            "cache_creation_input_tokens": cache_creation,
        }
    return None


def _extract_model_stats(records: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    stats: dict[str, dict[str, int]] = {}
    for rec in records:
        if not isinstance(rec, dict) or rec.get("type") != "PLANNER_RESPONSE":
            continue
        tok_in = _safe_int(rec.get("input_tokens"))
        tok_out = _safe_int(rec.get("output_tokens"))
        raw_model = rec.get("model")
        if raw_model or tok_in > 0 or tok_out > 0:
            model = str(raw_model or "unknown")
            row = stats.setdefault(model, {"in": 0, "out": 0, "calls": 0})
            row["calls"] += 1
            row["in"] += tok_in
            row["out"] += tok_out
    return stats


MEASURED = "measured"
ESTIMATED = "estimated"


def _resolve_agy_tokens(
    trace_path: Path,
    turns: list[Turn] | None = None,
    records: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, int] | None, str | None]:
    """Token counts plus where they came from — the one ladder both reports use.

    metrics.json and per-step PLANNER_RESPONSE token fields are measurements.
    Scraping the rendered TUI text and counting characters are guesses; a guess
    that reaches a record unmarked is read as fact by every consumer downstream.
    Returning the provenance here is what keeps ``metrics.json`` and
    ``usage.json`` from describing the same session differently.
    """
    if tokens := _get_tokens_from_metrics(trace_path):
        return tokens, MEASURED
    if tokens := _extract_tokens_from_records(records):
        return tokens, MEASURED
    extracted = _extract_tokens_from_trace(trace_path)
    estimated = _estimate_tokens_from_turns(turns)
    if extracted:
        # A half the scrape missed falls back to the text estimate, never to a
        # constant — an invented 100/10 is a number with no source at all.
        fallback = estimated or {"input_tokens": 0, "output_tokens": 0}
        return {
            "input_tokens": extracted["input_tokens"] or fallback["input_tokens"],
            "output_tokens": extracted["output_tokens"] or fallback["output_tokens"],
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        }, ESTIMATED
    if estimated:
        return estimated, ESTIMATED
    return None, None


def _telemetry_flags(provenance: str | None) -> list[str]:
    if provenance == MEASURED:
        return []
    if provenance == ESTIMATED:
        return [FLAG_TOKEN_TELEMETRY_ESTIMATED]
    return [FLAG_NO_TOKEN_TELEMETRY]


_ZERO_TOKENS = {
    "input_tokens": 0,
    "output_tokens": 0,
    "cache_read_input_tokens": 0,
    "cache_creation_input_tokens": 0,
}


def _apply_tokens(report: dict, tokens: dict[str, int] | None, provenance: str | None) -> None:
    """Write the resolved counts and their provenance flag into a usage report.

    The usage half of the same decision ``parse`` makes, so the two reports of
    one session cannot describe it differently.
    """
    resolved = tokens or _ZERO_TOKENS
    agg = report.get("aggregates")
    if isinstance(agg, dict):
        for key, value in resolved.items():
            agg[key] = value
    totals = report.get("usage_totals")
    if isinstance(totals, dict):
        for key, value in resolved.items():
            totals[key] = value
    kept = [f for f in report.get("flags", []) if f != FLAG_NO_TOKEN_TELEMETRY]
    report["flags"] = kept + _telemetry_flags(provenance)


class AgyParser:
    """Parse an `agy` (Antigravity CLI) `transcript.jsonl` into `ParsedTranscript` / `usage/v1`.

    JSONL present → structured turns + tool calls (token metrics from session metrics if measured);
    else → trace-log fallback (`TraceParser`).
    """

    def __init__(self) -> None:
        self._trace = TraceParser()

    def parse(self, jsonl_path: Path | Iterable[Path] | None, trace_path: Path) -> ParsedTranscript:
        lines = self._load_lines(jsonl_path)
        if lines is None:
            if jsonl_path:
                logger.debug("agy transcript.jsonl unusable at %s — trace fallback", jsonl_path)
            parsed = self._trace.parse(None, trace_path)
            agg_tokens, provenance = _resolve_agy_tokens(trace_path, parsed.turns)
            structural = [f for f in parsed.flags if f != FLAG_NO_TOKEN_TELEMETRY]
            return ParsedTranscript(
                turns=parsed.turns,
                model_stats=parsed.model_stats,
                agg_usage=agg_tokens or _ZERO_TOKENS.copy(),
                flags=structural + _telemetry_flags(provenance),
            )

        turns = self._parse_lines(lines)
        # agy rotates its brain segment on a checkpoint.
        # Now that we resolve all segments in the window, if trace still carries more
        # turns (e.g. unpersisted trace turns), trace wins and trace.log MUST be kept.
        traced = self._trace.parse(None, trace_path).turns
        used_trace = False
        if len(traced) > len(turns):
            turns = traced
            used_trace = True

        agg_tokens, provenance = _resolve_agy_tokens(
            trace_path, turns, records=None if used_trace else lines
        )

        flags: list[str] = ["trace-used"] if used_trace else []
        flags += _telemetry_flags(provenance)
        agg_usage = agg_tokens or _ZERO_TOKENS.copy()
        model_stats = {} if used_trace else _extract_model_stats(lines)

        return ParsedTranscript(
            turns=turns,
            model_stats=model_stats,
            agg_usage=agg_usage,
            flags=flags,
        )

    def parse_usage(
        self, jsonl_path: Path | Iterable[Path] | None, trace_path: Path
    ) -> dict[str, Any]:
        lines = self._load_lines(jsonl_path)
        if lines is None:
            report = self._trace.parse_usage(None, trace_path)
            # Turns off the trace parse, not off `report`: the old
            # getattr(report, "turns") read a dict and always saw None, leaving
            # the estimate tier dead on this path ever since report became a dict.
            traced_turns = self._trace.parse(None, trace_path).turns
            agg_tokens, provenance = _resolve_agy_tokens(trace_path, traced_turns)
            _apply_tokens(report, agg_tokens, provenance)
            return report

        turns = self._parse_lines(lines)
        traced = self._trace.parse(None, trace_path).turns
        if len(traced) > len(turns):
            logger.debug(
                "agy transcript.jsonl covers %d turns, trace %d — using trace for usage",
                len(turns),
                len(traced),
            )
            return self._trace.parse_usage(None, trace_path)

        first_name = "transcript.jsonl"
        if isinstance(jsonl_path, (Path, str)):
            first_name = Path(jsonl_path).name
        elif jsonl_path:
            p_list = list(jsonl_path)
            if p_list:
                first_name = Path(p_list[0]).name

        report = empty_usage_report(first_name)
        agg_tokens, provenance = _resolve_agy_tokens(trace_path, turns, records=lines)
        _apply_tokens(report, agg_tokens, provenance)

        agg = report["aggregates"]
        timeline = report["timeline"]
        entry_types = report["entry_types_seen"]

        for rec in lines:
            if not isinstance(rec, dict):
                continue
            msg_type = rec.get("type")
            if msg_type:
                msg_type_str = str(msg_type)
                entry_types[msg_type_str] = entry_types.get(msg_type_str, 0) + 1

            if msg_type == "PLANNER_RESPONSE":
                report["api_calls"] += 1
                tool_calls = rec.get("tool_calls") or []
                if isinstance(tool_calls, list):
                    for tc in tool_calls:
                        if not isinstance(tc, dict):
                            continue
                        name = tc.get("name", "")
                        args = tc.get("args")
                        if name in ("read_file", "view_file") and isinstance(args, dict):
                            fp = _clean_arg_str(
                                args.get("Path")
                                or args.get("AbsolutePath")
                                or args.get("TargetFile")
                                or ""
                            )
                            if (
                                fp.endswith("/SKILL.md")
                                or fp.endswith("\\SKILL.md")
                                or fp == "SKILL.md"
                            ):
                                skill_name = Path(fp.replace("\\", "/")).parent.name or "SKILL.md"
                                agg["skill_loads"][skill_name] = (
                                    agg["skill_loads"].get(skill_name, 0) + 1
                                )
                                agg["reference_reads"][fp] = agg["reference_reads"].get(fp, 0) + 1
                            elif "/references/" in fp:
                                agg["reference_reads"][fp] = agg["reference_reads"].get(fp, 0) + 1
            elif (
                msg_type == "GENERIC"
                and rec.get("source") == "MODEL"
                and rec.get("status") in ("DONE", "ERROR")
            ):
                agg["tool_results"] += 1
                if rec.get("status") == "ERROR":
                    agg["tool_errors"] += 1

        if agg["tool_results"] > 0:
            agg["tool_success_rate"] = round(1.0 - agg["tool_errors"] / agg["tool_results"], 4)

        for turn in turns:
            for tool_str in turn.tools:
                agg["tool_calls"] += 1
                tool_name = tool_str.split(":")[0].strip() if ":" in tool_str else tool_str
                timeline.append({"ts": turn.timestamp, "kind": "tool", "name": tool_name})

        return report

    def _load_lines(
        self,
        jsonl_path: Path | Iterable[Path] | None,
        session_start_iso: str | None = None,
    ) -> list[dict[str, Any]] | None:
        if not jsonl_path:
            return None
        paths = (
            [Path(jsonl_path)]
            if isinstance(jsonl_path, (Path, str))
            else [Path(p) for p in jsonl_path]
        )
        all_records: list[dict[str, Any]] = []
        seen_fps: set[tuple[Any, ...]] = set()

        min_ts = _parse_created_at(session_start_iso) if session_start_iso else 0.0

        for p in paths:
            if not p.exists():
                continue
            try:
                for line in p.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    rec = json.loads(line)
                    if isinstance(rec, dict):
                        created_at_ts = _parse_created_at(rec.get("created_at"))
                        if min_ts > 0.0 and created_at_ts > 0.0 and created_at_ts < min_ts:
                            continue
                        fp = (
                            rec.get("created_at"),
                            rec.get("type"),
                            rec.get("source"),
                            rec.get("step_index"),
                            str(rec.get("content")),
                            json.dumps(rec.get("tool_calls"), sort_keys=True)
                            if rec.get("tool_calls")
                            else "",
                        )
                        if fp not in seen_fps:
                            seen_fps.add(fp)
                            all_records.append(rec)
            except (OSError, json.JSONDecodeError):
                continue

        if not all_records:
            return None

        all_records.sort(
            key=lambda r: (_parse_created_at(r.get("created_at")), r.get("step_index") or 0)
        )
        return all_records

    def _parse_lines(self, records: list[dict[str, Any]]) -> list[Turn]:
        turns: list[Turn] = []
        current: Turn | None = None

        for rec in records:
            if not isinstance(rec, dict):
                continue

            source = rec.get("source")
            msg_type = rec.get("type")
            ts = (rec.get("created_at") or "")[:19]

            if msg_type == "USER_INPUT" or source == "USER_EXPLICIT":
                raw_text = rec.get("content", "")
                text = _clean_user_text(raw_text)
                if text:
                    current = Turn(timestamp=ts, user_input=text)
                    turns.append(current)

            elif msg_type == "PLANNER_RESPONSE":
                if current is None:
                    current = Turn(timestamp=ts)
                    turns.append(current)

                thinking = rec.get("thinking", "")
                if isinstance(thinking, str) and thinking:
                    secs = max(1, len(thinking) // 200)
                    current.thinking_secs = max(current.thinking_secs, secs)
                    stripped_thinking = thinking.strip()
                    if stripped_thinking:
                        current.thinking.append(stripped_thinking)

                tool_calls = rec.get("tool_calls", [])
                if isinstance(tool_calls, list):
                    for tc in tool_calls:
                        if isinstance(tc, dict):
                            name = tc.get("name", "unknown")
                            args = tc.get("args", {})
                            summary = _summarize_tool_args(name, args)
                            current.tools.append(f"{name}: {summary}")

                content = rec.get("content", "")
                if isinstance(content, str) and content.strip():
                    if current.response:
                        current.response += "\n" + content.strip()
                    else:
                        current.response = content.strip()

        return turns
