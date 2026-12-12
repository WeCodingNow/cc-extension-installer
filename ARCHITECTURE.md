# ARCHITECTURE

`extension-installer` is a generic, deterministic installer for Claude Code
extensions: skills, hooks, plugins, rule and command collections — anything a
repo in the `cc` monorepo ships for Claude Code to load. One implementation
serves every extension; each extension carries the installer and describes
what to install in its own entry-point script.

The behavioral contract is defined in the `cc` monorepo's `AGENTS.md`
("Deterministic installers"). This document specifies how the installer
meets it: the pieces, how an extension adopts them, the configuration an
extension states, the destination model, and the exact behavior of every
run.

## Pieces

- `installer.py` — the engine. A pure-Python module, byte-identical in every
  extension that vendors this repo. It exposes `main(extension_root,
  config)` and the command-line interface behind it. It requires Python 3
  and the standard library only — no third-party packages.
- `install.py` — lives at the extension repo root, and is both the
  configuration and the executable: a short script whose top states the
  extension's configuration as plain Python data, followed by one call into
  the vendored engine. This is the only entry point users and agents touch;
  nothing else in the extension describes what to install.

An extension therefore installs itself with `./install.py`, and everything a
reader needs to know about what that does is at the top of the file.

## How an extension adopts the installer

1. Vendor this repo as a git submodule pinned to a tag, at
   `vendor/extension-installer` inside the extension repo.
2. Add `install.py` at the repo root (see below).
3. Commit. The submodule pin records exactly which engine version the
   extension ships.

`python3` must be on `PATH`.

## Configuration format

`install.py` holds the configuration as a dictionary literal, so what it
installs is readable without running it. The engine validates the
dictionary: unknown keys, unknown kinds, or a missing name where one is
required make it refuse the run and say so; it never skips what it does not
know.

- `name` — the extension's installed name, used wherever a kind needs one
  (a skill is installed as a directory named after it). Required when any
  entry needs a name and no entry provides its own. It is stated explicitly
  rather than derived from the checkout directory, because the two
  legitimately differ (`skill-feature_branching` installs as
  `feature-branching`).
- `entries` — a list, one entry per thing to install. Each entry has `kind`,
  `source`, and optional `name`. `source` is relative to the extension root;
  a directory installs as a directory, a file as a file. `name` overrides
  the default name (the configuration's `name`, or the source basename when
  that is enough).

Example, from a skill repo that also ships a global rule:

```python
#!/usr/bin/env python3
"""Install this extension. The configuration below states what it installs."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "vendor" / "extension-installer"))
import installer

CONFIG = {
    "name": "feature-branching",
    "entries": [
        {"kind": "skill", "source": "."},
        {"kind": "rule", "source": "rules/feature-branching.md"},
    ],
}

raise SystemExit(installer.main(extension_root=Path(__file__).resolve().parent, config=CONFIG))
```

A kind maps to a category directory under the Claude home:
`skill` → `skills/`, `rule` → `rules/`, `command` → `commands/`,
`hook` → `hooks/`, `plugin` → `plugins/`, and so on — the table of kinds
lives in the engine, and adding a kind means extending that table in one
place. The `claude-md` kind has no category directory: its destination sits
directly at the destination root.

The `*.local.md` suffix is reserved for machine-local files. The
configuration must not reference such a file, and the engine never installs,
backs up, or prunes one.

## Destination model

The scope switch chooses the root the category directories sit under:

- `--global` — `<claude-home>/`, i.e. `~/.claude` by default: a skill lands
  at `~/.claude/skills/<name>`, a rule at `~/.claude/rules/<file>`, and a
  `claude-md` entry at `~/.claude/<name>` — the memory file, named
  `CLAUDE.md`.
- no flag — the current directory, assumed to be a Claude-powered project:
  the same category directories under `./.claude`.

`CLAUDE_HOME` overrides the global Claude home; per-category environment
overrides (`SKILLS_DIR`, `RULES_DIR`) override a single category. Overrides
apply in both scopes and exist so a test run can target a scratch directory.

A destination is a symlink into the extension repo, never a copy: the repo
stays the single source, and an edit there takes effect without
reinstalling.

### What a kind's entry installs

A kind whose category directory Claude Code scans installs completely with
the symlink: a skill is loaded from `skills/`, a rule from `rules/`, a
command from `commands/`, and the memory file from
`<claude-home>/CLAUDE.md` — the `claude-md` entry is the file itself, and
the root-level link takes part in prune, check and uninstall like any other
destination. Kinds Claude Code loads by other means need wiring beyond the
symlink; the engine lays the path down and reports it, and the wiring stays
manual:

- `hook` — the entry installs the hook script, or a directory of scripts, at
  `hooks/<name>`, giving the settings file a path that does not depend on
  where the extension repo lives. Claude Code fires a hook only when a
  matching entry exists in a settings file: `hooks.<Event>` in
  `settings.json` (global) or `settings.local.json` (project), with
  `command` set to the installed path. Adding that entry is the remaining
  manual step.
- `plugin` — the entry installs the plugin root, the directory carrying
  `.claude-plugin/plugin.json`, at `plugins/<name>`. Claude Code loads
  plugins through a marketplace plus its registry files under `plugins/`
  (`known_marketplaces.json`, `installed_plugins.json`), which the engine
  never writes. Registering a marketplace whose entries point at the
  installed path, and enabling the plugin, are the remaining manual steps.

## Run behavior

**Managed** is the precise set an uninstall or prune may touch: a symlink at
a destination whose target resolves inside the extension repo. Anything
else at a destination — a regular file, a copy, a symlink pointing
elsewhere — is not managed and is never removed or overwritten.

- **Install** (the default mode): for every configuration entry, create the
  destination symlink. An already-correct link is reported `ok` and left
  untouched. Something else at the destination is moved into
  `<claude-home>/backups/<extension>-<timestamp>-<pid>/`, preserving its
  path relative to the destination root, and reported `replaced`. Categories
  are created as needed; a no-op run creates nothing.
- **Prune** (part of install): managed links at destinations that no longer
  correspond to a configuration entry — renamed or deleted entries, links
  that now dangle — are backed up and reported `pruned`, so the destination
  never accumulates stale entries. `--no-prune` skips this pass.
  Machine-local files are reported `ignore` and never touched, in every
  mode.
- **Uninstall** (`--uninstall`): back up and remove every managed link.
  Links already gone are reported `absent`. Non-managed paths are refused
  with a non-zero exit. Without `--global`, the project scope is the target;
  when the extension is not installed there, the installer looks in the
  global scope and, finding it, lists what would go and asks once:
  "uninstall from the global scope? [Y/n]" — an empty answer or `y` proceeds,
  anything else aborts without removing. A session without a terminal on
  stdin is refused instead of prompted, with a pointer to `--yes` (confirm
  without asking) or `--global` (target the global scope outright).
- **Check** (`--check`): verify the destinations against the configuration
  and change nothing; exit non-zero and print the drift when the installed
  state differs from what a fresh install would produce. This is what CI
  runs.
- **Dry run** (`--dry-run`, alias `-n`): print what any other mode would do
  and change nothing.
- **`--version`**: print the engine version. **`--help`**: print the
  interface.

Every mode is deterministic: a run depends only on its arguments, the
configuration, and the repo contents — no prompts, no network, no
clock-dependent decisions beyond backup directory names. Running it twice in
a row leaves the same state as running it once.

## Output

The first lines of a run state the repo path and the resolved destination
root; then one line per destination, verb first: `ok`, `linked`, `replaced`,
`backed-up`, `pruned`, `removed`, `absent`, `ignore`, or `skip` (entry
missing in the repo). The final line, when anything was backed up, names the
backup directory. The transcript of a run is a complete account of what the
destination now contains.

## Upgrades

This repo tags releases (`v<semver>`). The engine understands configurations
with kinds it knows and refuses those it does not, so an old engine meeting
a newer configuration fails loudly instead of half-installing. A new engine
version reaches the extensions by bumping the `vendor/extension-installer`
submodule pin in each extension repo — one small commit per extension, no
behavior change unless the configuration uses a new capability.

## Testing

`CLAUDE_HOME=$(mktemp -d)/.claude ./install.py --global` exercises a full
install against a scratch home, then `--check`, then `--uninstall`, without
touching the real one. The engine carries a self-test script that runs this
sequence plus collision, prune, and uninstall-refusal cases and is what this
repo's own CI runs.
