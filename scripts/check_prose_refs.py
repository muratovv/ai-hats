#!/usr/bin/env python3
"""A reference in library prose must resolve, the way an ADR citation must.

HATS-1825. The generalisation of `check_adr_integrity.py` is NOT "check every
backticked token" — that reads 61% of an ordinary corpus as a defect. It is a
small set of reference SHAPES, each exact enough that a finding is a fact.

The non-obvious half is the anchor: a path is a claim about THIS repository only
when its first segment is a tracked top-level entry. Everything else is counted
and printed, never flagged — the count is what tells you the gate's reach.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import _markdown

REPO_ROOT = Path(__file__).resolve().parent.parent

LIBRARY_RELPATH = "packages/ai-hats-library/src/ai_hats_library"

CHECK = "prose-refs"

#: Composed, so the sentinel never appears whole here — spelled out, this file
#: opts ITSELF out (the trick is `check_adr_integrity.py`'s, HATS-1646).
OPT_OUT = f"{CHECK}: fixtures"
OPT_OUT_RE = re.compile(rf"^[ \t]*(?:#|//|<!--)?[ \t]*{re.escape(OPT_OUT)}", re.MULTILINE)

#: The same escape one line wide. A living doc carries retired entries — a
#: glossary that says a thing is gone must still be able to name it — and a
#: file-level opt-out would blind the other 400 lines. Composed for the reason
#: above: spelled whole, this file would carry the marker on every line of it.
WAS = f"{CHECK}: was"
WAS_RE = re.compile(re.escape(WAS))

#: Prefix that named the library before it moved under `packages/` (HATS-1437
#: moved it; the prose did not follow). `libraries/` is now a real tracked
#: project-local library root, so only `library/` remains stale.
STALE_LIBRARY_PREFIXES = ("library",)

#: Spellings that correctly denote the library root today, defined by the prose
#: itself (the repo-local `ai-hats-behaviorist` prompt defines `$LIB`).
LIVE_LIBRARY_PREFIXES = ("$LIB", "<LIB>")

PATH_SUFFIXES = frozenset(
    {".py", ".sh", ".md", ".yaml", ".yml", ".json", ".toml", ".txt", ".cfg", ".ini"}
)

TICK_RE = re.compile(r"`([^`\n]{1,160})`")

#: The stale library prefix is exact enough to judge OUTSIDE backticks too — it
#: names a directory that does not exist, quoted or not. Nothing else is: an
#: unquoted slash in prose is usually prose (HATS-1825 found two such refs living
#: in `description:` frontmatter, where backticks are unconventional).
BARE_LIBRARY_RE = re.compile(
    #: The `-` in the lookbehind matters: without it the tail of
    #: `packages/ai-hats-library/src/...` reads as a bare `library/` reference.
    r"(?<![\w\-`/])(library/[^\s,;:)\]`\"]+)"
)

#: `component § "Heading"` — as rigid a form as an ADR marker citation, and
#: checked the same way: the component resolves, then the heading must exist.
SECTION_RE = re.compile(r"`([a-z0-9][a-z0-9._-]*)`\s*§\s*[\"“]([^\"”\n]+)[\"”]")

#: `Class.member`, the one code-symbol shape prose actually uses.
SYMBOL_RE = re.compile(r"^([A-Z][A-Za-z0-9]*)\.([a-z_][a-z0-9_]*)$")

COMPONENT_DIRS = ("rules", "skills", "traits", "roles")

#: Prose whose subject is a decision at a date describes the tree of that day,
#: so none of its references are claims about this one: `docs/adr/0013` IS the
#: decision to extract `src/ai_hats/wt/`, and a strikethrough row in
#: `docs/adr/0021` names a flat copy precisely to say it was removed. Correcting
#: either would rewrite the record, so the whole family stays out.
DATED_RECORD_RE = re.compile(r"^docs/(?:adr/|migration-v)")


UNCOVERED = (
    "paths under `~` — outside the repository, so absence is not wrongness",
    "gitignored paths (`.agent/**`): runtime state, absent on a fresh clone",
    "unanchored paths — first segment is not a tracked top-level entry; the "
    "count is printed above, and a claim among them can only be checked by hand",
    "fenced code blocks — samples and commands, not claims about this tree",
    "prose claims with no reference shape at all — `[project.scripts]` in pyproject.toml is one",
    "a bare component name: no marker form separates `reflect-session` from "
    "`benchdiff` or `data-testid`, and every form tried read tool names as "
    "components. The `§` resolver below covers the one case that stayed exact",
    "unquoted references, except the stale `library/` prefix: only backticked "
    "spans are judged, because an unquoted slash in prose is usually prose",
    "behaviour: that a hook DOES what the prose says it does (HATS-1825 class A)",
    "a dated record (`docs/adr/**`, `docs/migration-v*.md`): it describes the tree "
    "of its own day, which is the point of keeping it",
    f"a line carrying the `{WAS}` marker: it says outright that its references "
    "name what a thing used to be",
)


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    token: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: `{self.token}` — {self.message}"


def library_roots(root: Path) -> list[Path]:
    """The library root, every shipped layer under it, plus repo-local `libraries/`.

    Layers are DISCOVERED, not listed: a layer this script had to be told about
    is a layer it silently never scans until someone remembers (HATS-1834). A
    layer is any child dir holding at least one component bucket.
    """
    out: list[Path] = []
    lib = root / LIBRARY_RELPATH
    if lib.is_dir():
        layers = sorted(
            child
            for child in lib.iterdir()
            if child.is_dir()
            and child.name not in {"hooks", "__pycache__"}
            and (any((child / b).is_dir() for b in COMPONENT_DIRS) or any(child.glob("*.yaml")))
        )
        out.extend([lib, *layers])
    local = root / "libraries"
    if local.is_dir():
        out.append(local)
    return out


def tracked_top_level(root: Path) -> frozenset[str]:
    """Top-level entries git tracks. The anchor set: a path claim about this
    repository opens with one of these, or we cannot say what it is relative to."""
    try:
        out = subprocess.run(  # noqa: S603
            ["git", "-C", str(root), "ls-tree", "--name-only", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[{CHECK}] cannot read the git index: {exc}", file=sys.stderr)
        return frozenset()
    return frozenset(name.strip("/") for name in out.split() if name)


def gitignored(root: Path, rel: str) -> bool:
    try:
        return (
            subprocess.run(  # noqa: S603
                ["git", "-C", str(root), "check-ignore", "-q", rel],  # noqa: S607
                capture_output=True,
                timeout=30,
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


def expand_braces(pattern: str) -> list[str]:
    """`{core,usage}/roles/` -> both spellings. glob() has no brace syntax."""
    match = re.search(r"\{([^{}]*)\}", pattern)
    if not match:
        return [pattern]
    out: list[str] = []
    for alt in match.group(1).split(","):
        out.extend(expand_braces(pattern[: match.start()] + alt + pattern[match.end() :]))
    return out


def matches(base: Path, pattern: str) -> bool:
    """Whether `pattern` (glob, `<...>` already wildcarded) hits anything under `base`."""
    pattern = pattern.strip("/") or "*"
    for spelling in expand_braces(pattern):
        try:
            if any(True for _ in base.glob(spelling)):
                return True
        except (ValueError, OSError, IndexError):
            return True  # an unglobbable spelling is not evidence of absence
    return False


def wildcarded(token: str) -> str:
    """`<name>` and `{name}` are placeholders the reader fills; a glob is their
    machine-readable form. `<ai_hats_dir>` is deliberately NOT special-cased —
    what it prefixes is runtime state, which this checker does not claim to see."""
    return re.sub(r"<[^>]+>", "*", token)


def is_path_shaped(token: str) -> bool:
    """Tight on purpose. `database/sql`, `n/a`, `task/<id>` and `samber/lo` all
    carry a slash and none is a path; requiring a suffix or a directory tail with
    at least two segments drops every one of them."""
    if not token or re.search(r"\s", token) or "@" in token:
        return False
    if token.startswith(("~", "http", "//", "$TMPDIR", "/")):
        return False
    if "/" not in token:
        return False
    if Path(token).suffix in PATH_SUFFIXES:
        return True
    stem = token.rstrip("/*")
    return (token.endswith("/") or token.endswith("/**")) and stem.count("/") >= 1


def split_prefix(token: str) -> tuple[str, str]:
    head, _, tail = token.partition("/")
    return head, tail


def check_library_alias(token: str, roots: list[Path]) -> str | None:
    """A library-rooted path, judged against where the library actually lives."""
    head, tail = split_prefix(token)
    if head in LIVE_LIBRARY_PREFIXES:
        if not tail or any(matches(r, wildcarded(tail)) for r in roots):
            return None
        return f"names nothing under {LIBRARY_RELPATH}/"
    if head not in STALE_LIBRARY_PREFIXES:
        return None
    if tail and any(matches(r, wildcarded(tail)) for r in roots):
        return (
            f"stale prefix: `{head}/` is not where the library lives — "
            f"`{tail}` resolves under {LIBRARY_RELPATH}/"
        )
    return f"stale prefix `{head}/`, and `{tail}` names nothing under {LIBRARY_RELPATH}/"


def check_repo_path(token: str, source: Path, root: Path, anchors: frozenset[str]) -> str | None:
    """An anchored repo path must resolve; an unanchored one is not judged."""
    normalised = token[2:] if token.startswith("./") else token
    head, _ = split_prefix(normalised)
    if head not in anchors:
        return None  # unanchored — counted by the caller, never flagged
    if gitignored(root, normalised.rstrip("*/") or normalised):
        return None
    pattern = wildcarded(normalised)
    if matches(root, pattern) or matches(source.parent, pattern):
        return None
    return "names nothing in this tree"


def corpus(root: Path) -> list[Path]:
    """Library prose, plus the docs a human reads.

    Both halves make path claims about this tree and both rot the same way; only
    the library half was ever judged, so the docs kept a library root that moved
    out from under them.
    """
    seen: set[Path] = set()
    for base in (root / LIBRARY_RELPATH, root / "libraries"):
        if base.is_dir():
            seen |= {
                *base.rglob("rules/*.md"),
                *base.rglob("rules/**/*.md"),
                *base.rglob("skills/**/SKILL.md"),
                *base.rglob("prompt.md"),
                *base.rglob("traits/*/config.yaml"),
                *base.rglob("roles/*/config.yaml"),
            }
    docs = root / "docs"
    if docs.is_dir():
        seen |= {
            f
            for f in docs.rglob("*.md")
            if not DATED_RECORD_RE.match(f.relative_to(root).as_posix())
        }
    seen |= {root / n for n in ("README.md", "CONTRIBUTING.md") if (root / n).is_file()}
    return sorted(seen)


def _component_body(name: str, roots: list[Path]) -> str | None:
    rel = name.replace("::", "/")
    for root in roots:
        for bucket in COMPONENT_DIRS:
            directory = root / bucket / rel
            if directory.is_dir():
                return "\n".join(
                    f.read_text(encoding="utf-8", errors="ignore")
                    for f in directory.rglob("*")
                    if f.is_file() and f.suffix in {".md", ".yaml"}
                )
        flat_rule = root / "rules" / f"{rel}.md"
        if flat_rule.is_file():
            return flat_rule.read_text(encoding="utf-8", errors="ignore")
        flat_dir = root / rel
        flat_yaml = root / f"{rel}.yaml"
        if flat_dir.is_dir() or flat_yaml.is_file():
            parts: list[str] = []
            if flat_yaml.is_file():
                parts.append(flat_yaml.read_text(encoding="utf-8", errors="ignore"))
            if flat_dir.is_dir():
                parts.extend(
                    f.read_text(encoding="utf-8", errors="ignore")
                    for f in flat_dir.rglob("*")
                    if f.is_file() and f.suffix in {".md", ".yaml"}
                )
            return "\n".join(parts)
    return None


def scan_file(
    path: Path, root: Path, roots: list[Path], anchors: frozenset[str]
) -> tuple[list[Finding], int]:
    rel = path.relative_to(root).as_posix()
    findings: list[Finding] = []
    unanchored = 0
    prose, _ = _markdown.prose_lines(path.read_text(encoding="utf-8", errors="ignore"))
    for lineno, line in prose:
        # Outside code spans: a doc that documents the marker quotes it, and a
        # quoted marker must not silently exempt the line quoting it.
        if WAS_RE.search(TICK_RE.sub(" ", line)):
            continue  # the line says outright that its references name former things
        for match in SECTION_RE.finditer(line):
            name, heading = match.group(1), match.group(2).strip()
            body = _component_body(name, roots)
            if body is None:
                continue  # the name itself is the marker resolver's business
            if heading.lower() not in body.lower():
                note = f"`{name}` declares no such section"
                findings.append(Finding(rel, lineno, f"{name} § {heading}", note))
        for match in BARE_LIBRARY_RE.finditer(line):
            token = match.group(1).rstrip(".")
            if not is_path_shaped(token):
                continue
            message = check_library_alias(token, roots)
            if message:
                findings.append(Finding(rel, lineno, token, message))
        for match in TICK_RE.finditer(line):
            token = match.group(1).strip()
            symbol = SYMBOL_RE.match(token)
            if symbol:
                cls, member = symbol.groups()
                if not symbol_resolves(root, cls, member):
                    findings.append(
                        Finding(rel, lineno, token, f"no `{member}` on a class named `{cls}`")
                    )
                continue
            if not is_path_shaped(token):
                continue
            head, _ = split_prefix(token)
            if head in STALE_LIBRARY_PREFIXES or head in LIVE_LIBRARY_PREFIXES:
                message = check_library_alias(token, roots)
            else:
                message = check_repo_path(token, path, root, anchors)
                if message is None and head not in anchors and not token.startswith("./"):
                    unanchored += 1
            if message:
                findings.append(Finding(rel, lineno, token, message))
    return findings, unanchored


_SYMBOL_CACHE: dict[tuple[str, str], bool] = {}


def class_members(text: str, cls: str, source: Path) -> set[str] | None:
    """Names declared in the body of `class cls`, or None when the file has none.

    Parsed, not matched: a regex over the whole file accepts a signature
    parameter, a local annotation and an unquoted dict key as members, so a
    prose reference to a field that does not exist would pass.
    """
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        print(f"[{CHECK}] warn: {source} does not parse, skipped: {exc}", file=sys.stderr)
        return None
    names: set[str] = set()
    seen = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef) or node.name != cls:
            continue
        seen = True
        for item in node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(item.name)
            elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                names.add(item.target.id)
            elif isinstance(item, ast.Assign):
                names |= {t.id for t in item.targets if isinstance(t, ast.Name)}
    return names if seen else None


def symbol_resolves(root: Path, cls: str, member: str) -> bool:
    """`Class.member` resolves when a file declaring `class Class` declares it there.

    A member is a def, an annotated field or a plain class attribute — the docs
    cite dataclass and pydantic FIELDS at least as often as methods.
    """
    key = (cls, member)
    if key in _SYMBOL_CACHE:
        return _SYMBOL_CACHE[key]
    class_re = re.compile(rf"^\s*class\s+{re.escape(cls)}\b", re.MULTILINE)
    found = False
    seen_class = False
    for source in [*(root / "src").rglob("*.py"), *(root / "packages").rglob("*.py")]:
        text = source.read_text(encoding="utf-8", errors="ignore")
        if not class_re.search(text):
            continue
        members = class_members(text, cls, source)
        if members is None:
            continue
        seen_class = True
        if member in members:
            found = True
            break
    # An unknown class is somebody else's vocabulary (`Path.cwd`), not a finding.
    _SYMBOL_CACHE[key] = found or not seen_class
    return _SYMBOL_CACHE[key]


def scan(root: Path) -> tuple[list[Finding], list[str], int, int]:
    roots = library_roots(root)
    anchors = tracked_top_level(root)
    findings: list[Finding] = []
    opted_out: list[str] = []
    unanchored = 0
    files = corpus(root)
    for path in files:
        text = path.read_text(encoding="utf-8", errors="ignore")
        if OPT_OUT_RE.search(text):
            opted_out.append(path.relative_to(root).as_posix())
            continue
        file_findings, file_unanchored = scan_file(path, root, roots, anchors)
        findings.extend(file_findings)
        unanchored += file_unanchored
    ordered = sorted(findings, key=lambda f: (f.path, f.line))
    return ordered, sorted(opted_out), unanchored, len(files)


def main(argv: list[str] | None = None) -> int:
    root = Path(argv[0]).resolve() if argv else REPO_ROOT
    findings, opted_out, unanchored, files = scan(root)

    for finding in findings:
        print(f"[{CHECK}] FAIL: {finding}", file=sys.stderr)
    for path in opted_out:
        print(f"[{CHECK}] fixtures, not prose — skipped {path}", file=sys.stderr)

    scope = f"{files} prose files (library + docs); {unanchored} unanchored paths not judged"
    if findings:
        print(f"[{CHECK}] {len(findings)} unresolved references across {scope}", file=sys.stderr)
    else:
        print(f"[{CHECK}] ok: every checked reference resolves across {scope}", file=sys.stderr)
    for item in UNCOVERED:
        print(f"[{CHECK}] not covered: {item}", file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
