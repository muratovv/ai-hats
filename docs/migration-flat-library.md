# Migration: flat library

The unreleased version removes the candidate flag and the old library
catalogs. The flat library is the only launch. This page is the breaking-change
note required by the release protocol [1]. The version number is not bumped
here; the entry lives under Unreleased until the release that ships it.

**Your task data is not touched.** The tracker layout is unchanged.

## What changed

- `-re` is an error. It does not start a session and it does not build a plan.
  A launch with no flag, and `ai-hats -r <expression>`, both read the flat library.
- The shipped library no longer has `roles/`, `traits/`, or `experimental/`.
  A role or trait is `<layer>/<name>.yaml` (`type: composite`) with a sibling
  `prompt.md`. Rules are `rules/<name>.md`. Hook bindings are `hooks/**/*.yaml`.
- A layer that still has both `roles/*/config.yaml` and `traits/*/config.yaml`
  refuses at startup. The message names the file and the migrator command.
  The process does not rewrite the directory. A fixture that only has
  `roles/<name>/config.yaml` still composes through the old reader.

## Why

The flat form was already the default reader, but the files it read lived in a
second tree. One library, one launch.

## Migrate

From the checkout that holds the old library root (the directory whose children
are `core/` and `usage/`):

```bash
python scripts/migrate_experimental.py --root <library> --cutover
```

A second run changes nothing. A file that is not the old catalog and already
differs is refused by path; move that file aside and run the command again.

For a project or user directory that still has `customizations.yaml`,
`library_paths.yaml`, `default_role`, or `active_role`:

```bash
python scripts/migrate_experimental.py --home <dir> --out <dir>/libraries
```

That command writes the flat files into `--out`. It does not run on startup.

## Timeline

No earlier release warned on these surfaces. The removal and the migrator ship
together in the unreleased version. Live roots on a machine (`~/.ai-hats` and
other projects) are not migrated by this change; run the command there yourself
when you choose to.

[1]: RELEASING.md
