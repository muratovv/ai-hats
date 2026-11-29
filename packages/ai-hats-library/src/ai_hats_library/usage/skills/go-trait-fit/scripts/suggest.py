#!/usr/bin/env python3
"""Which optional `dev::go-*` composites a project's `go.mod` shows direct evidence for.

`go-dev` ships a lean core (`dev::go-core` + `dev::go-testing-extended`); this script
inspects direct `go.mod` requires and suggests additive `+ dev::go-*` overrides only
for domains the module actually uses.

Stdlib only and read-only: no ai-hats import, and it prints the flat override YAML
and one-shot `-r` expression rather than writing files. The human decides.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Prefix-matched against direct module paths, so a `/v5` suffix still hits.
GO_TRAIT_SIGNALS: dict[str, tuple[str, ...]] = {
    "dev::go-database": (
        "github.com/jackc/pgx",
        "github.com/jackc/pgconn",
        "github.com/jmoiron/sqlx",
        "gorm.io/gorm",
        "entgo.io/ent",
        "github.com/lib/pq",
        "github.com/go-sql-driver/mysql",
        "github.com/mattn/go-sqlite3",
        "github.com/golang-migrate/migrate",
        "github.com/pressly/goose",
    ),
    "dev::go-grpc": (
        "google.golang.org/grpc",
        "google.golang.org/protobuf",
        "github.com/grpc-ecosystem/go-grpc-middleware",
        "connectrpc.com/connect",
    ),
    "dev::go-cli": (
        "github.com/spf13/cobra",
        "github.com/spf13/viper",
        "github.com/urfave/cli",
        "github.com/alecthomas/kong",
    ),
    "dev::go-samber": (
        "github.com/samber/lo",
        "github.com/samber/mo",
        "github.com/samber/oops",
        "github.com/samber/hot",
        "github.com/samber/ro",
    ),
}


def direct_requires(go_mod: str) -> set[str]:
    """Module paths a `go.mod` requires directly (excluding `// indirect`)."""
    deps: set[str] = set()
    in_block = False
    for raw in go_mod.splitlines():
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        if in_block:
            if line.startswith(")"):
                in_block = False
                continue
        elif line.startswith("require ("):
            in_block = True
            continue
        elif line.startswith("require "):
            line = line[len("require ") :].strip()
        else:
            continue
        if "// indirect" in line:
            continue
        parts = line.split()
        if parts:
            deps.add(parts[0])
    return deps


def _matches(dep: str, signal: str) -> bool:
    return dep == signal or dep.startswith(signal + "/")


def supported_traits(go_mod: str) -> list[str]:
    """The `GO_TRAIT_SIGNALS` traits with direct-dependency evidence, ordered."""
    deps = direct_requires(go_mod)
    return [
        trait
        for trait, signals in GO_TRAIT_SIGNALS.items()
        if any(_matches(dep, sig) for dep in deps for sig in signals)
    ]


def unsupported_traits(go_mod: str) -> list[str]:
    """The `GO_TRAIT_SIGNALS` traits with no direct-dependency evidence, ordered."""
    supported = set(supported_traits(go_mod))
    return [trait for trait in GO_TRAIT_SIGNALS if trait not in supported]


def suggestion_lines(go_mod: str, role: str) -> list[str]:
    """Format additive override lines for matched Go domains."""
    matched = supported_traits(go_mod)
    if not matched:
        return [
            "No optional Go domain dependencies found in go.mod — nothing to suggest "
            "(lean core default fits)."
        ]

    deps = direct_requires(go_mod)
    lines = ["", "Direct dependencies in go.mod match:"]
    for trait in matched:
        hits = [
            sig.rsplit("/", 1)[-1]
            for sig in GO_TRAIT_SIGNALS[trait]
            if any(_matches(dep, sig) for dep in deps)
        ]
        lines.append(f"  {trait} — found {', '.join(hits)}")
    additions = " ".join(f"+ {t}" for t in matched)
    return lines + [
        "",
        "Add them persistently for this project (libraries/overrides/go-trait-fit.yaml):",
        "",
        "  schema_version: 1",
        "  type: override",
        f'  apply: "^{role}$"',
        f'  expr: "{additions}"',
        "",
        "Or try for a single session:",
        "",
        f'  ai-hats -r "{role} {additions}"',
        "",
        "Undo any addition by deleting its `+ <name>` term from the override file.",
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--role", default="go-dev", help="role composite the override targets")
    parser.add_argument("--go-mod", default="go.mod", type=Path, help="path to the module file")
    args = parser.parse_args(argv)

    if not args.go_mod.is_file():
        print(f"No {args.go_mod} here — nothing to suggest.")
        print(f"`{args.role}` ships the lean Go core; that is the intended default.")
        return 0

    print(f"go.mod: {args.go_mod}")
    for line in suggestion_lines(args.go_mod.read_text(), args.role):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
