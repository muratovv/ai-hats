#!/usr/bin/env python3
"""HATS-1899 / HATS-1952 — single POSIX command parser for Bash PreToolUse guards.

Shared by every Bash guard (`safety_gate`, `ack_prefix_guard`, `wt_git_gate`,
`wt_interpreter_gate`, `pre_bash_task_merge_guard`), which all need the same
lexical view of a command line: where one command ends and the next begins
(including unquoted newlines), which directory a segment runs in once a leading
`cd` has moved, what inline `PATH=` or `AI_HATS_*` assignments bind it, and
which heredoc bodies belong to it as stdin data rather than top-level commands.

Owns no verdict: nothing here denies, nudges, or exits non-zero. Stdlib-only
(hooks run under the system interpreter, mirrored via `AI_HATS_HOOK_LIB`).
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import NamedTuple

#: Shell operators that separate one command from the next.
SEPARATORS = ("&&", "||", ";", "|", "&", "\n", "|&", ";;", "(", ")")

_SEPARATOR_OPS = frozenset(SEPARATORS)

#: Three-, two-, and one-character shell operators, ordered longest-first.
_OPERATORS_3 = ("<<-", "<<<", "&>>")
_OPERATORS_2 = ("&&", "||", ";;", "|&", "<<", "&>", ">>", ">|", ">&", "<&", "<>")
_OPERATORS_1 = (";", "|", "&", ">", "<", "(", ")")

#: Leading reserved words that introduce a command in the same segment.
_COMMAND_PREFIX_KEYWORDS = frozenset({"if", "then", "elif", "else", "do", "{", "!"})

#: Characters escapable by backslash inside POSIX double quotes.
_DQUOTE_ESCAPES = frozenset({'"', "\\", "$", "`"})

ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


class _Command(NamedTuple):
    tokens: list[str]
    heredocs: list[str]


def _consume_heredoc(text: str, pos: int, delim: str, strip_tabs: bool) -> tuple[str, int]:
    """Read raw heredoc lines starting at ``pos`` until ``delim`` or EOF."""
    n = len(text)
    lines: list[str] = []
    while pos < n:
        nl = text.find("\n", pos)
        if nl == -1:
            raw_line = text[pos:]
            next_pos = n
        else:
            raw_line = text[pos : nl + 1]
            next_pos = nl + 1
        body_line = raw_line[:-1] if raw_line.endswith("\n") else raw_line
        if body_line.endswith("\r"):
            body_line = body_line[:-1]
        candidate = body_line.lstrip("\t") if strip_tabs else body_line
        pos = next_pos
        if candidate == delim:
            return "".join(lines), pos
        lines.append(raw_line)
    return "".join(lines), pos


def _scan_heredoc_delim(text: str, pos: int) -> tuple[str, int]:
    """Read a heredoc delimiter word (stripping quotes/escapes) inside ``$(...)``."""
    n = len(text)
    while pos < n and text[pos] in " \t":
        pos += 1
    out: list[str] = []
    while pos < n and text[pos] not in " \t\r\n;|&<>()":
        ch = text[pos]
        if ch == "'":
            end = text.find("'", pos + 1)
            if end == -1:
                raise ValueError("unterminated single quote")
            out.append(text[pos + 1 : end])
            pos = end + 1
        elif ch == '"':
            pos += 1
            while pos < n and text[pos] != '"':
                if text[pos] == "\\" and pos + 1 < n and text[pos + 1] in _DQUOTE_ESCAPES:
                    out.append(text[pos + 1])
                    pos += 2
                else:
                    out.append(text[pos])
                    pos += 1
            if pos >= n:
                raise ValueError("unterminated double quote")
            pos += 1
        elif ch == "\\":
            if pos + 1 >= n:
                raise ValueError("unterminated escape")
            out.append(text[pos + 1])
            pos += 2
        else:
            out.append(ch)
            pos += 1
    return "".join(out), pos


def _scan_cmd_subst(text: str, start: int) -> int:
    """Scan a balanced ``$(...)`` starting at ``(``; return index past matching ``)``."""
    n = len(text)
    i = start + 1
    depth = 1
    pending: list[tuple[str, bool]] = []
    at_word_start = True

    while i < n and depth > 0:
        ch = text[i]
        if ch == "\\":
            if i + 1 >= n:
                raise ValueError("unterminated escape")
            i += 2
            at_word_start = False
            continue
        if ch == "'":
            end = text.find("'", i + 1)
            if end == -1:
                raise ValueError("unterminated single quote")
            i = end + 1
            at_word_start = False
            continue
        if ch == '"':
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\":
                    if i + 1 >= n:
                        raise ValueError("unterminated escape")
                    i += 2
                elif text[i] == "$" and i + 1 < n and text[i + 1] == "(":
                    i = _scan_cmd_subst(text, i + 1)
                else:
                    i += 1
            if i >= n:
                raise ValueError("unterminated double quote")
            i += 1
            at_word_start = False
            continue
        if ch == "#" and at_word_start:
            nl = text.find("\n", i)
            i = n if nl == -1 else nl
            continue
        if ch == "\n":
            i += 1
            if pending:
                for delim, strip_tabs in pending:
                    _, i = _consume_heredoc(text, i, delim, strip_tabs)
                pending.clear()
            at_word_start = True
            continue
        if ch == "<" and i + 1 < n and text[i + 1] == "<":
            if i + 2 < n and text[i + 2] == "<":
                i += 3
                at_word_start = True
                continue
            strip_tabs = i + 2 < n and text[i + 2] == "-"
            i += 3 if strip_tabs else 2
            delim, i = _scan_heredoc_delim(text, i)
            if delim:
                pending.append((delim, strip_tabs))
            at_word_start = True
            continue
        if ch == "$" and i + 1 < n and text[i + 1] == "(":
            i = _scan_cmd_subst(text, i + 1)
            at_word_start = False
            continue
        if ch == "(":
            depth += 1
            i += 1
            at_word_start = True
            continue
        if ch == ")":
            depth -= 1
            i += 1
            at_word_start = True
            continue
        at_word_start = ch in " \t\r;|&<>"
        i += 1

    if depth != 0:
        raise ValueError("unterminated command substitution")
    return i


def _peel_keywords(tokens: list[str]) -> list[str]:
    while len(tokens) > 1 and tokens[0] in _COMMAND_PREFIX_KEYWORDS:
        tokens = tokens[1:]
    return tokens


def _parse_items(command: str) -> list[_Command | str]:
    """Parse ``command`` into ``_Command`` entries and ``(`` / ``)`` grouping markers."""
    n = len(command)
    i = 0
    items: list[_Command | str] = []
    current: _Command | None = None
    expect_heredoc: tuple[bool, _Command] | None = None
    pending_heredocs: list[tuple[str, bool, _Command]] = []

    buf: list[str] = []
    in_word = False

    def flush_word() -> None:
        nonlocal current, expect_heredoc, in_word
        if not in_word:
            return
        word = "".join(buf)
        buf.clear()
        in_word = False
        if current is None:
            current = _Command([], [])
            items.append(current)
        current.tokens.append(word)
        if expect_heredoc is not None:
            strip_tabs, owner = expect_heredoc
            pending_heredocs.append((word, strip_tabs, owner))
            expect_heredoc = None

    def close_current() -> None:
        nonlocal current
        if current is not None:
            peeled = _peel_keywords(current.tokens)
            current.tokens[:] = peeled
            current = None

    def emit_op(op: str) -> None:
        nonlocal current, expect_heredoc
        if op in _SEPARATOR_OPS:
            if expect_heredoc is not None:
                raise ValueError("missing heredoc delimiter")
            close_current()
            if op in ("(", ")"):
                items.append(op)
            return
        if expect_heredoc is not None:
            raise ValueError("missing heredoc delimiter")
        if current is None:
            current = _Command([], [])
            items.append(current)
        current.tokens.append(op)
        if op in ("<<", "<<-"):
            expect_heredoc = (op == "<<-", current)

    while i < n:
        ch = command[i]

        # Backslash escape or POSIX line continuation outside quotes.
        if ch == "\\":
            if i + 1 >= n:
                raise ValueError("unterminated escape")
            if command[i + 1] == "\n":
                i += 2
                continue
            if command[i + 1] == "\r" and i + 2 < n and command[i + 2] == "\n":
                i += 3
                continue
            in_word = True
            buf.append(command[i + 1])
            i += 2
            continue

        # Single quotes: everything literal until closing `'`.
        if ch == "'":
            end = command.find("'", i + 1)
            if end == -1:
                raise ValueError("unterminated single quote")
            in_word = True
            buf.append(command[i + 1 : end])
            i = end + 1
            continue

        # Double quotes: POSIX escapes, line continuations, and balanced `$(...)`.
        if ch == '"':
            in_word = True
            i += 1
            while i < n and command[i] != '"':
                c = command[i]
                if c == "\\":
                    if i + 1 >= n:
                        raise ValueError("unterminated double quote")
                    nxt = command[i + 1]
                    if nxt == "\n":
                        i += 2
                    elif nxt == "\r" and i + 2 < n and command[i + 2] == "\n":
                        i += 3
                    elif nxt in _DQUOTE_ESCAPES:
                        buf.append(nxt)
                        i += 2
                    else:
                        buf.append("\\")
                        buf.append(nxt)
                        i += 2
                elif c == "$" and i + 1 < n and command[i + 1] == "(":
                    end = _scan_cmd_subst(command, i + 1)
                    buf.append(command[i:end])
                    i = end
                else:
                    buf.append(c)
                    i += 1
            if i >= n:
                raise ValueError("unterminated double quote")
            i += 1
            continue

        # Unquoted `$(...)`: keep balanced substitution as part of the word.
        if ch == "$" and i + 1 < n and command[i + 1] == "(":
            in_word = True
            end = _scan_cmd_subst(command, i + 1)
            buf.append(command[i:end])
            i = end
            continue

        # `#` comment at word boundary skips to (but keeps) the terminating newline.
        if ch == "#" and not in_word:
            nl = command.find("\n", i)
            i = n if nl == -1 else nl
            continue

        # Horizontal whitespace ends the current word.
        if ch in " \t":
            flush_word()
            i += 1
            continue

        # Unquoted newline (`\n` or `\r\n`) separates commands and consumes pending heredocs.
        if ch == "\n" or (ch == "\r" and i + 1 < n and command[i + 1] == "\n"):
            flush_word()
            emit_op("\n")
            i += 2 if ch == "\r" else 1
            if pending_heredocs:
                for delim, strip_tabs, owner in pending_heredocs:
                    body, i = _consume_heredoc(command, i, delim, strip_tabs)
                    owner.heredocs.append(body)
                pending_heredocs.clear()
            continue

        if ch == "\r":
            flush_word()
            i += 1
            continue

        # Shell operators (longest-first).
        three = command[i : i + 3]
        if three in _OPERATORS_3:
            flush_word()
            emit_op(three)
            i += 3
            continue
        two = command[i : i + 2]
        if two in _OPERATORS_2:
            flush_word()
            emit_op(two)
            i += 2
            continue
        if ch in _OPERATORS_1:
            flush_word()
            emit_op(ch)
            i += 1
            continue

        in_word = True
        buf.append(ch)
        i += 1

    flush_word()
    if expect_heredoc is not None:
        raise ValueError("missing heredoc delimiter")
    close_current()
    return [item for item in items if not isinstance(item, _Command) or item.tokens]


def split_commands_with_heredocs(command: str) -> list[tuple[list[str], list[str]]]:
    """Split ``command`` into ``(tokens, heredoc_bodies)`` per logical command.

    Raises ``ValueError`` on unbalanced quotes, escapes, or incomplete heredocs.
    """
    return [
        (item.tokens, item.heredocs) for item in _parse_items(command) if isinstance(item, _Command)
    ]


def split_commands(command: str) -> list[list[str]]:
    """Split ``command`` into logical command token lists, honouring POSIX quoting."""
    return [tokens for tokens, _heredocs in split_commands_with_heredocs(command)]


def segments(tokens: list[str]) -> list[list[str]]:
    """Split a pre-tokenized stream on shell separators into individual commands."""
    out: list[list[str]] = [[]]
    for token in tokens:
        if token in _SEPARATOR_OPS:
            out.append([])
        else:
            out[-1].append(token)
    return [_peel_keywords(seg) for seg in out if seg]


def strip_prefix(segment: list[str]) -> tuple[list[str], str | None]:
    """Drop leading ``VAR=value`` assignments and ``env``; return the PATH they set.

    The inline ``PATH=<worktree>/.venv/bin:$PATH <runner>`` form is a remedy the
    project itself recommends, so resolving through it is what keeps a guard off
    the back of a correct command."""
    path_override: str | None = None
    i = 0
    while i < len(segment):
        word = segment[i]
        if word == "env":
            i += 1
            continue
        if ENV_ASSIGN_RE.match(word):
            name, _, value = word.partition("=")
            if name == "PATH":
                path_override = os.path.expandvars(value)
            i += 1
            continue
        break
    return segment[i:], path_override


def leading_assignments(segment: list[str]) -> list[str]:
    """Names a segment SETS before its command word — ``env`` and ``export`` included.

    ``VAR=1 cmd``, a bare ``VAR=1``, ``export VAR=1`` and ``env VAR=1 cmd`` all bind
    VAR for what runs after them in the same shell, so a caller reasoning about what
    a line grants itself has to read all four alike. A ``VAR=1`` in ARGUMENT position
    (``echo VAR=1``) binds nothing and is deliberately not returned: that difference
    is the whole precision of a guard built on this."""
    names: list[str] = []
    for word in segment:
        if word in ("env", "export"):
            continue
        if ENV_ASSIGN_RE.match(word):
            names.append(word.partition("=")[0])
            continue
        break
    return names


def _tokens(command: str) -> list[str]:
    """Flat token list with `;` between parsed commands (legacy compatibility shim)."""
    out: list[str] = []
    for index, seg in enumerate(split_commands(command)):
        if index > 0:
            out.append(";")
        out.extend(seg)
    return out


def walk(command: str, cwd: Path) -> list[tuple[list[str], Path, str | None]] | None:
    """Each runnable segment with the directory it runs in and the PATH it sets.

    None means the line could not be read at all — unbalanced quotes, or a ``cd``
    whose destination was lost. A caller that went on to prove something about a
    command it could not parse would be guessing.

    The directory is tracked per segment rather than taken once from the payload,
    because a leading ``cd`` moves the agent inside the same call; a subshell
    ``(...)`` isolates its ``cd`` from commands that follow it."""
    try:
        items = _parse_items(command)
    except ValueError:
        return None

    out: list[tuple[list[str], Path, str | None]] = []
    effective_cwd = cwd
    cwd_stack: list[Path] = []
    for item in items:
        if item == "(":
            cwd_stack.append(effective_cwd)
            continue
        if item == ")":
            if cwd_stack:
                effective_cwd = cwd_stack.pop()
            continue
        segment, path_override = strip_prefix(item.tokens)
        if not segment:
            continue
        if segment[0] == "cd" and len(segment) > 1:
            try:
                effective_cwd = (effective_cwd / os.path.expanduser(segment[1])).resolve()
            except (OSError, ValueError):
                return None
            continue
        out.append((segment, effective_cwd, path_override))
    return out
