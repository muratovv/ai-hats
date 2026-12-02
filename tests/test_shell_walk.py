"""HATS-1899 — the shared command walk behind the worktree guards on Bash.

The module owns no verdict; what it owes its callers is that a segment is
reported with the directory it will really run in, and that a line nobody can
read comes back as None rather than as a guess.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE = REPO_ROOT / "packages/ai-hats-library/src/ai_hats_library/hooks/shell_walk.py"


@pytest.fixture(scope="module")
def walk_mod():
    """Imported by location, the way the flattened hooks import each other."""
    spec = importlib.util.spec_from_file_location("shell_walk", MODULE)
    module = importlib.util.module_from_spec(spec)
    sys.modules["shell_walk"] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("separator", ["&&", "||", ";", "|", "&"])
def test_every_separator_starts_a_new_command(walk_mod, separator):
    assert walk_mod.segments(["a", separator, "b"]) == [["a"], ["b"]]


def test_an_inline_path_assignment_is_reported_not_swallowed(walk_mod):
    """`PATH=<venv>/bin:$PATH pytest` is a remedy the project prints, so the
    caller has to resolve THROUGH it rather than read the bare name."""
    segment, path_override = walk_mod.strip_prefix(["env", "PATH=/w/.venv/bin", "pytest"])
    assert segment == ["pytest"]
    assert path_override == "/w/.venv/bin"


def test_an_unrelated_assignment_leaves_no_override(walk_mod):
    segment, path_override = walk_mod.strip_prefix(["FOO=1", "pytest"])
    assert segment == ["pytest"]
    assert path_override is None


def test_a_cd_moves_the_directory_the_next_segment_runs_in(tmp_path, walk_mod):
    """The reason the walk exists: reading only the payload's cwd puts this
    command in the checkout the agent just left."""
    (tmp_path / "wt").mkdir()
    steps = walk_mod.walk(f"cd {tmp_path / 'wt'} && pytest tests/", tmp_path)
    assert [seg for seg, _cwd, _path in steps] == [["pytest", "tests/"]]
    assert steps[0][1] == (tmp_path / "wt").resolve()


def test_a_cd_does_not_leak_backwards(tmp_path, walk_mod):
    """A segment BEFORE the cd still belongs to where it was issued."""
    (tmp_path / "wt").mkdir()
    steps = walk_mod.walk(f"pytest a ; cd {tmp_path / 'wt'} ; pytest b", tmp_path)
    assert [cwd for _seg, cwd, _path in steps] == [tmp_path, (tmp_path / "wt").resolve()]


def test_a_separator_needs_no_space_around_it(tmp_path, walk_mod):
    """Deleting a space must not hide a command from a guard.

    Under ``shlex.split`` this line was three words with ``/x;git`` in the
    middle: it read as one long ``cd``, the walk returned nothing, and a deny
    had nothing to judge."""
    (tmp_path / "x").mkdir()
    steps = walk_mod.walk(f"cd {tmp_path / 'x'};git reset --hard", tmp_path)
    assert [seg for seg, _cwd, _path in steps] == [["git", "reset", "--hard"]]
    assert steps[0][1] == (tmp_path / "x").resolve()


def test_a_quoted_command_is_still_one_argument(walk_mod):
    """The other half: tokenizing punctuation must not start reading strings.

    ``echo 'git reset --hard'`` names no command but its own."""
    steps = walk_mod.walk("echo 'git reset --hard'", Path("/tmp"))
    assert [seg for seg, _cwd, _path in steps] == [["echo", "git reset --hard"]]


def test_an_unreadable_line_is_none_rather_than_a_guess(walk_mod):
    """Unbalanced quotes: shlex cannot say what runs, so neither can a caller."""
    assert walk_mod.walk("cd 'unbalanced && pytest", Path("/tmp")) is None


def test_a_cd_that_cannot_be_resolved_abandons_the_whole_line(walk_mod):
    """An embedded null byte reaches Path.resolve, and losing the directory
    invalidates every LATER segment — so the answer is None, not a partial walk."""
    assert walk_mod.walk("cd \x00bad && pytest", Path("/tmp")) is None


# --- HATS-1952: explicit separator corpus, multiline, quoting, heredocs -----


@pytest.mark.parametrize(
    ("label", "command"),
    [
        ("and-list", "echo a && git reset --hard"),
        ("or-list", "echo a || git reset --hard"),
        ("semicolon", "echo a ; git reset --hard"),
        ("pipe", "echo a | git reset --hard"),
        ("pipe-stderr", "echo a |& git reset --hard"),
        ("background", "echo a & git reset --hard"),
        ("newline", "echo a\ngit reset --hard"),
        ("crlf", "echo a\r\ngit reset --hard"),
        ("newline-indented", "echo a\n  \tgit reset --hard"),
    ],
)
def test_explicit_separators_split_into_distinct_commands(walk_mod, label, command):
    """Every shell command separator — explicitly enumerated, never derived from
    SEPARATORS — must start a fresh segment."""
    steps = walk_mod.walk(command, Path("/tmp"))
    assert steps is not None, f"unreadable: {label}"
    assert [seg for seg, _cwd, _path in steps] == [
        ["echo", "a"],
        ["git", "reset", "--hard"],
    ], f"failed to split on {label}"


def test_newline_after_cd_moves_effective_cwd(tmp_path, walk_mod):
    (tmp_path / "wt").mkdir()
    steps = walk_mod.walk(f"cd {tmp_path / 'wt'}\nai-hats wt merge", tmp_path)
    assert steps is not None
    assert [seg for seg, _cwd, _path in steps] == [["ai-hats", "wt", "merge"]]
    assert steps[0][1] == (tmp_path / "wt").resolve()


def test_inl_087_cd_on_second_line_updates_cwd_instead_of_gluing_to_echo(tmp_path, walk_mod):
    """INL-087 repro: a trailing `|| echo ...` before a newline must not swallow
    the next line's `cd <other>` and leave git attributed to the initial checkout."""
    other = tmp_path / "other"
    other.mkdir()
    cmd = f"lsof -i :8000 || echo none\ncd {other} && git reset --hard 14be0a9"
    steps = walk_mod.walk(cmd, tmp_path)
    assert steps is not None
    assert [(seg, cwd) for seg, cwd, _path in steps] == [
        (["lsof", "-i", ":8000"], tmp_path),
        (["echo", "none"], tmp_path),
        (["git", "reset", "--hard", "14be0a9"], other.resolve()),
    ]


@pytest.mark.parametrize(
    ("label", "command", "expected"),
    [
        ("double-quoted newline", 'echo "line1\nline2"', [["echo", "line1\nline2"]]),
        ("single-quoted newline", "echo 'line1\nline2'", [["echo", "line1\nline2"]]),
        ("quoted semicolon", "echo ';' rm -rf /", [["echo", ";", "rm", "-rf", "/"]]),
        ("quoted and-list", 'echo "&&" rm -rf /', [["echo", "&&", "rm", "-rf", "/"]]),
        ("quoted bare newline", 'echo "\n" rm -rf /', [["echo", "\n", "rm", "-rf", "/"]]),
        ("backslash continuation lf", "ai-hats \\\n  wt \\\n  merge", [["ai-hats", "wt", "merge"]]),
        ("backslash continuation crlf", "echo a \\\r\n  b", [["echo", "a", "b"]]),
        (
            "comment ends at newline",
            "echo hi # git reset --hard\npytest",
            [["echo", "hi"], ["pytest"]],
        ),
        ("hash mid-word is not comment", "echo foo#bar\npytest", [["echo", "foo#bar"], ["pytest"]]),
        (
            "here-string is not heredoc",
            "cat <<< 'hello'\npytest",
            [["cat", "<<<", "hello"], ["pytest"]],
        ),
    ],
)
def test_quoting_continuations_and_comments(walk_mod, label, command, expected):
    assert walk_mod.split_commands(command) == expected, label


def test_heredoc_body_is_data_not_top_level_commands(walk_mod):
    """Heredoc bodies (even with unmatched apostrophes or gated words) must not
    synthesize top-level commands, while commands after the delimiter still parse."""
    cmd = (
        "cat <<'EOF' > /tmp/note.md && echo wrote\n"
        "don't run ai-hats wt merge\n"
        "rm -rf /\n"
        "EOF\n"
        "git status"
    )
    parsed = walk_mod.split_commands_with_heredocs(cmd)
    assert parsed == [
        (["cat", "<<", "EOF", ">", "/tmp/note.md"], ["don't run ai-hats wt merge\nrm -rf /\n"]),
        (["echo", "wrote"], []),
        (["git", "status"], []),
    ]


def test_heredoc_dash_strips_leading_tabs_for_delimiter(walk_mod):
    cmd = "cat <<-EOF\n\tgit reset --hard\n\t\tEOF\necho after"
    parsed = walk_mod.split_commands_with_heredocs(cmd)
    assert parsed == [
        (["cat", "<<-", "EOF"], ["\tgit reset --hard\n"]),
        (["echo", "after"], []),
    ]


def test_multiple_heredocs_on_one_line_consume_in_fifo_order(walk_mod):
    cmd = "cmd <<A <<B\nbodyA\nA\nbodyB\nB\necho done"
    parsed = walk_mod.split_commands_with_heredocs(cmd)
    assert parsed == [
        (["cmd", "<<", "A", "<<", "B"], ["bodyA\n", "bodyB\n"]),
        (["echo", "done"], []),
    ]


def test_heredoc_inside_double_quoted_command_substitution_stays_one_command(walk_mod):
    cmd = (
        "rack transition HATS-1 --set description=\"$(cat <<'EOF'\n"
        'do not run "ai-hats wt merge" directly\n'
        "EOF\n"
        ')"'
    )
    segs = walk_mod.split_commands(cmd)
    assert len(segs) == 1
    assert segs[0][:4] == ["rack", "transition", "HATS-1", "--set"]
    assert segs[0][4].startswith("description=$(")


def test_subshell_cd_does_not_leak_to_following_command(tmp_path, walk_mod):
    wt = tmp_path / "wt"
    wt.mkdir()
    steps = walk_mod.walk(f"(cd {wt} && pytest a); pytest b", tmp_path)
    assert steps is not None
    assert [(seg, cwd) for seg, cwd, _path in steps] == [
        (["pytest", "a"], wt.resolve()),
        (["pytest", "b"], tmp_path),
    ]


@pytest.mark.parametrize(
    ("label", "command", "expected_segment"),
    [
        ("if-then single line", "if true; then rm -rf volumes/; fi", ["rm", "-rf", "volumes/"]),
        ("if-then multiline", "if true; then\n  rm -rf volumes/\nfi", ["rm", "-rf", "volumes/"]),
        ("for-do single line", "for x in a; do ai-hats wt merge; done", ["ai-hats", "wt", "merge"]),
        (
            "for-do multiline",
            "for x in a; do\n  ai-hats wt merge\ndone",
            ["ai-hats", "wt", "merge"],
        ),
        ("brace group", "{ rm -rf volumes/; }", ["rm", "-rf", "volumes/"]),
        ("negation", "! git reset --hard", ["git", "reset", "--hard"]),
    ],
)
def test_compound_constructs_expose_inner_commands(walk_mod, label, command, expected_segment):
    segs = walk_mod.split_commands(command)
    assert expected_segment in segs, f"{label}: got {segs}"


def test_redirect_tokens_match_safety_gate_contract(walk_mod):
    assert walk_mod.split_commands("rack transition HATS-1 --log x 2>&1") == [
        ["rack", "transition", "HATS-1", "--log", "x", "2", ">&", "1"]
    ]
    assert walk_mod.split_commands("echo x >&/tmp/out") == [["echo", "x", ">&", "/tmp/out"]]
    assert walk_mod.split_commands("echo x >| /tmp/out") == [["echo", "x", ">|", "/tmp/out"]]
    assert walk_mod.split_commands("cp /tmp/a /tmp/b 2>&-") == [
        ["cp", "/tmp/a", "/tmp/b", "2", ">&", "-"]
    ]
