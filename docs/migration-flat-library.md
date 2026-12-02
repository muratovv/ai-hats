# Migration: flat library

Version `0.20.0` removes the candidate flag and the old library catalogs. The
flat library is the only launch. This page is the breaking-change note required
by the release protocol [1].

**Your task data is not touched.** The tracker layout is unchanged.

## What changed

- `-re` is an error. It does not start a session and it does not build a plan.
  A launch with no flag, and `ai-hats -r <expression>`, both read the flat library.
- The shipped library no longer has `roles/`, `traits/`, or `experimental/`.
  A role or trait is `<layer>/<name>.yaml` (`type: composite`) with a sibling
  `prompt.md`. Rules are `rules/<name>.md`. Hook bindings are `hooks/**/*.yaml`.
- Any library root (layered or standalone) that still has old `roles/*/config.yaml`,
  `traits/*/config.yaml`, or `rules/**/rule.md` catalogs refuses at startup.
  The message names the file and the migrator command. The process does not
  rewrite the directory.

## Why

The flat form was already the default reader, but the files it read lived in a
second tree. One library, one launch.

## Migrate

From the checkout that holds an old library root — either a layered root
(`core/` and `usage/`) or a standalone `library.paths` / `<project>/libraries`
root (`roles/`, `traits/`, `rules/`, `skills/`):

```bash
ai-hats migrate --root <library> --cutover
```

A second run changes nothing. A file that is not the old catalog and already
differs is refused by path; move that file aside and run the command again.
The same refusal covers every `experimental/` file whose bytes or symlink target
differ from the generated flat file: that shadow is the active reader's input,
so cutover never discards its edits silently.

For a user directory (`~/.ai-hats`) or project directory that still has
`customizations.yaml`, `library_paths.yaml`, `default_role`, `active_role`, or
user-level `roles/` / `traits/` / `rules/` / `skills/`:

```bash
# User home: flat library moves to ~/.ai-hats/library, library_paths.yaml -> ~/.ai-hats/config.yaml
ai-hats migrate --home ~/.ai-hats --out ~/.ai-hats/library

# Project directory: if <dir>/libraries has old catalogs (roles/traits/rules/skills),
# cut it over first, then migrate the project config, customizations, user-rules and drop-ins:
ai-hats migrate --root <dir>/libraries --cutover
ai-hats migrate --home <dir> --out <dir>/libraries
```

Inside a Python virtual environment with `ai-hats` installed, `python -m ai_hats.migrate`
accepts the same flags.

That command writes the flat library files (composites, overrides, rules,
skills, hooks) into `--out`. When `<dir>/library_paths.yaml` exists, it writes
`<dir>/config.yaml` (`library.paths`) beside `--out`, not inside it. When
`<dir>/ai-hats.yaml` is a project config, the same run rewrites that file to
schema 5: `provider`, `feedback`, `harness`, `worktree`, `task_prefix`,
`migration_step`, and `ai_hats_dir` stay; `default_role` becomes
`library.default`; `library_paths` becomes `library.paths`. `active_role` and
`venv_path` move to `<ai_hats_dir>/local.yaml` as `active` and `venv`. Those
config files are not written under `--out`. A second run changes nothing.

A schema 5 file that still has `default_role`, `active_role`, `library_paths`,
`customizations`, or `venv_path` is refused. The message names this command.
Schema 4 `ai-hats.yaml` and legacy `~/.ai-hats/library_paths.yaml` still load in
`v0.20.0`, and startup does not rewrite them (`library_paths.yaml` emits a
deprecation warning pointing at `ai-hats migrate`). An automatic rewrite of that
file is what took down a live checkout; run the command yourself.

## Timeline

No earlier release warned on `-re` or the old catalogs; the removal and the
packaged `ai-hats migrate` command ship together in `v0.20.0`. Legacy
`~/.ai-hats/library_paths.yaml` is deprecated in `v0.20.0` (loads with a warning)
and scheduled for removal in a later MAJOR release. Live roots on a machine
(`~/.ai-hats` and other projects) are not migrated automatically; run the
command there yourself when you choose to.

[1]: RELEASING.md
