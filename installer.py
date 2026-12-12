"""Deterministic installer engine for Claude Code extensions.

One copy of this module ships in every extension that adopts it, vendored at
``vendor/extension-installer`` inside the extension repo. The extension's own
``install.py`` (example in ``ARCHITECTURE.md``) states its configuration as
plain Python data and calls :func:`main` with it; this module holds everything
else — configuration validation, destination resolution, the symlink
operations, and the run modes. The behavior contract is the ``cc`` monorepo's
``AGENTS.md`` ("Deterministic installers") and this tool's ``ARCHITECTURE.md``.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

__version__ = "0.1.0"

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2

LOCAL_SUFFIX = ".local.md"

# kind -> (category directory under the destination root, override env var).
# An empty directory name means the destination root itself. Adding a kind
# means adding a row here and nothing else.
KINDS = {
    "skill": ("skills", "SKILLS_DIR"),
    "rule": ("rules", "RULES_DIR"),
    "command": ("commands", "COMMANDS_DIR"),
    "hook": ("hooks", "HOOKS_DIR"),
    "plugin": ("plugins", "PLUGINS_DIR"),
    "claude-md": ("", "CLAUDE_MD_DIR"),
}

# --- configuration ----------------------------------------------------------

def _valid_name(name) -> bool:
    ok = isinstance(name, str) and bool(name) and os.sep not in name
    ok = ok and name not in (".", "..") and not name.startswith(".")
    ok = ok and not name.endswith(LOCAL_SUFFIX)
    return ok


def _valid_source(source) -> bool:
    if not isinstance(source, str) or not source:
        return False
    if os.path.isabs(source):
        return False
    normalized = os.path.normpath(source)
    return normalized != ".." and not normalized.startswith("../")


def _unknown_key_problems(obj, allowed, label) -> list[str]:
    return [f"{label}: unknown key: {key!r}" for key in obj if key not in allowed]


def _validate_entry(index, entry, config_name) -> list[str]:
    label = f"entry {index}"
    if not isinstance(entry, dict):
        return [f"{label}: must be an entry dict"]
    problems = _unknown_key_problems(entry, ("kind", "source", "name"), label)
    if entry.get("kind") not in KINDS:
        problems.append(f"{label}: unknown kind: {entry.get('kind')!r}")
    source = entry.get("source")
    if not _valid_source(source):
        problems.append(f"{label}: invalid source: {source!r}")
        return problems
    problems += _entry_name_problems(entry, config_name, label, source)
    return problems


def _entry_name_problems(entry, config_name, label, source) -> list[str]:
    problems: list[str] = []
    entry_name = entry.get("name")
    if entry_name is not None and not _valid_name(entry_name):
        problems.append(f"{label}: invalid name: {entry_name!r}")
    problems += _missing_name_problems(entry, config_name, label, source)
    if os.path.basename(source).endswith(LOCAL_SUFFIX):
        problems.append(
            f"{label}: {source!r} ends in {LOCAL_SUFFIX}, which is reserved"
            " for machine-local files"
        )
    return problems


def _missing_name_problems(entry, config_name, label, source) -> list[str]:
    if entry.get("name") is not None or config_name is not None:
        return []
    base = os.path.basename(os.path.normpath(source))
    if base and base != ".":
        return []
    return [
        f"{label}: source {source!r} has no basename to install as;"
        " give the entry or the config a name"
    ]


def validate_config(config) -> list[str]:
    """Return the problems with ``config``; an empty list means valid."""
    if not isinstance(config, dict):
        return [f"config must be a dict, got {type(config).__name__}"]
    problems = _unknown_key_problems(config, ("name", "entries"), "config")
    name = config.get("name")
    if name is not None and not _valid_name(name):
        problems.append(f"config: invalid name: {name!r}")
    entries = config.get("entries", [])
    if not isinstance(entries, list):
        problems.append("config: 'entries' must be a list")
        return problems
    for index, entry in enumerate(entries):
        problems += _validate_entry(index, entry, name)
    return problems


def _installed_name(entry, config_name) -> str:
    if entry.get("name") is not None:
        return entry["name"]
    if config_name is not None:
        return config_name
    return os.path.basename(os.path.normpath(entry["source"]))


# --- destinations -----------------------------------------------------------

def _dest_root(scope: str) -> Path:
    """Where the category directories sit for ``scope`` ("global"/"project")."""
    if scope == "global":
        home = os.environ.get("CLAUDE_HOME", "~/.claude")
        return Path(home).expanduser()
    return Path.cwd() / ".claude"


def _category_dir(dest_root: Path, kind: str) -> Path:
    dirname, env = KINDS[kind]
    override = os.environ.get(env)
    if override:
        return Path(override).expanduser()
    return dest_root / dirname


def _destinations(root: Path, config, scope: str) -> dict[str, str]:
    """Map each destination path to the source path it must link to."""
    dest_root = _dest_root(scope)
    config_name = config.get("name")
    result: dict[str, str] = {}
    for entry in config.get("entries", []):
        dest = _category_dir(dest_root, entry["kind"]) / _installed_name(entry, config_name)
        result[str(dest)] = str(root / entry["source"])
    return result


# --- filesystem helpers -----------------------------------------------------

def is_managed(path: str, repo_real: str) -> bool:
    """True when ``path`` is a symlink resolving inside the extension repo."""
    if not os.path.islink(path):
        return False
    real = os.path.realpath(path)
    return real == repo_real or real.startswith(repo_real + os.sep)


def _scan_links(dest_root: Path) -> list[str]:
    """Every symlink directly inside an existing category directory."""
    found: list[str] = []
    for dirname, _env in KINDS.values():
        category = dest_root / dirname
        if not category.is_dir():
            continue
        for child in sorted(category.iterdir()):
            if os.path.islink(str(child)):
                found.append(str(child))
    return found


def _local_overrides(dest_root: Path) -> list[str]:
    """Machine-local files (*.local.md) in the category directories."""
    found: list[str] = []
    for dirname, _env in KINDS.values():
        category = dest_root / dirname
        if not category.is_dir():
            continue
        for child in sorted(category.iterdir()):
            if child.name.endswith(LOCAL_SUFFIX):
                found.append(str(child))
    return found


class Run:
    """One invocation's output and filesystem plan; a dry run changes nothing."""

    def __init__(self, repo_root: Path, dest_root: Path, extension_name: str, dry: bool):
        self.repo_real = str(Path(repo_root).resolve())
        self.dest_root = dest_root
        self.extension_name = extension_name
        self.dry = dry
        self.backup_dir_value: str | None = None
        print(f"repo: {repo_root}")
        print(f"dest: {dest_root}")

    def rel(self, path: str) -> str:
        return os.path.relpath(path, str(self.dest_root))

    def say(self, verb: str, display: str, detail: str = "") -> None:
        line = f"  {verb:<10} {display}"
        if detail:
            line += f" ({detail})"
        print(line)

    def backup_dir(self) -> str:
        if self.backup_dir_value is None:
            stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
            name = f"{self.extension_name}-{stamp}-{os.getpid()}"
            self.backup_dir_value = str(self.dest_root / "backups" / name)
        if not self.dry:
            os.makedirs(self.backup_dir_value, exist_ok=True)
        return self.backup_dir_value

    def move_to_backup(self, path: str) -> None:
        rel = os.path.relpath(path, str(self.dest_root))
        dest = os.path.join(self.backup_dir(), rel)
        if not self.dry:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            os.rename(path, dest)

    def make_link(self, source: str, dest: str) -> None:
        if not self.dry:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            os.symlink(source, dest)


# --- actions ----------------------------------------------------------------

def _replace(run, dest, source) -> None:
    run.move_to_backup(dest)
    run.make_link(source, dest)


def _plan_and_run(run, actions, refused) -> int:
    for message in refused:
        print(f"refusing: {message}", file=sys.stderr)
    if refused:
        return EXIT_REFUSED
    for verb, display, fn in actions:
        if fn is not None and not run.dry:
            fn()
        run.say(verb, display)
    if run.backup_dir_value is not None:
        print(f"backups: {run.backup_dir_value}")
    return EXIT_OK


def _report_local_overrides(run) -> None:
    for path in _local_overrides(run.dest_root):
        run.say("ignore", run.rel(path), "local override -- never managed")


# --- modes ------------------------------------------------------------------

def run_install(run, desired, prune: bool) -> int:
    actions: list[tuple] = []
    refused: list[str] = []
    _report_local_overrides(run)
    actions += _prune_actions(run, desired, prune)
    for dest, source in sorted(desired.items()):
        action = _entry_action(run, dest, source)
        if len(action) == 1:
            refused.append(action[0])
        else:
            actions.append(action)
    return _plan_and_run(run, actions, refused)


def _prune_actions(run, desired, prune: bool) -> list[tuple]:
    if not prune:
        return []
    actions: list[tuple] = []
    for path in _scan_links(run.dest_root):
        rel = run.rel(path)
        if rel.endswith(LOCAL_SUFFIX):
            continue
        dangling = not os.path.exists(path)
        unwanted = path not in desired or dangling
        if unwanted and is_managed(path, run.repo_real):
            actions.append(("pruned", rel, lambda p=path: run.move_to_backup(p)))
    return actions


def _source_present(source) -> bool:
    return os.path.exists(source) or os.path.islink(source)


def _correct_link(dest, source) -> bool:
    matches = os.path.islink(dest) and os.readlink(dest) == source
    return matches and os.path.exists(dest)


def _entry_action(run, dest, source):
    rel = run.rel(dest)
    if not _source_present(source):
        return ("skip", rel, None)
    if _correct_link(dest, source):
        return ("ok", rel, None)
    return _occupied_action(run, dest, source, rel)


def _occupied_action(run, dest, source, rel):
    if not os.path.lexists(dest):
        return ("linked", rel, lambda: run.make_link(source, dest))
    if os.path.basename(dest).endswith(LOCAL_SUFFIX):
        refusal = f"{rel} is a local override and cannot be replaced"
        return (refusal,)
    return ("replaced", rel, lambda: _replace(run, dest, source))


def run_uninstall(run, desired) -> int:
    managed = _managed_links(run.dest_root, run.repo_real)
    _report_local_overrides(run)
    refused = _uninstall_refusals(run, desired, managed)
    if refused:
        for message in refused:
            print(f"refusing: {message}", file=sys.stderr)
        return EXIT_REFUSED
    actions = _uninstall_actions(run, desired, managed)
    return _plan_and_run(run, actions, [])


def _uninstall_refusals(run, desired, managed) -> list[str]:
    refusals: list[str] = []
    for dest in sorted(desired):
        occupied = os.path.lexists(dest) and dest not in managed
        if occupied and not run.rel(dest).endswith(LOCAL_SUFFIX):
            message = f"{run.rel(dest)} is not managed by this installer; remove it yourself"
            refusals.append(message)
    return refusals


def _uninstall_actions(run, desired, managed) -> list[tuple]:
    actions = [
        ("removed", run.rel(path), lambda p=path: run.move_to_backup(p))
        for path in sorted(managed)
    ]
    absent = [
        ("absent", run.rel(dest), None)
        for dest in sorted(desired)
        if dest not in managed and not os.path.lexists(dest)
    ]
    return actions + absent


def _managed_links(dest_root: Path, repo_real: str) -> set[str]:
    links = _scan_links(dest_root)
    return {p for p in links if is_managed(p, repo_real)}


def _installed_links(root: Path, config, scope: str) -> set[str]:
    """This extension's managed links in the given scope, without any output."""
    repo_real = str(Path(root).resolve())
    return _managed_links(_dest_root(scope), repo_real)


def _uninstall(root: Path, config, args) -> int:
    """Uninstall with the scope fallback: with --global, the global scope is
    the target outright; without it, the project scope goes first, and only
    when the extension is not installed there does the global scope come
    into play — with a confirmation prompt."""
    name = config.get("name") or "extension"
    if args.scope == "global":
        return _uninstall_scope(root, config, name, "global", args)
    if _installed_links(root, config, "project"):
        return _uninstall_scope(root, config, name, "project", args)
    global_links = sorted(_installed_links(root, config, "global"))
    if not global_links:
        return _uninstall_scope(root, config, name, "project", args)
    return _uninstall_global_with_confirmation(root, config, name, global_links, args)


def _uninstall_scope(root, config, name, scope, args) -> int:
    run = Run(root, _dest_root(scope), name, dry=args.dry_run)
    return run_uninstall(run, _destinations(root, config, scope))


def _uninstall_global_with_confirmation(root, config, name, global_links, args) -> int:
    if args.dry_run:
        run = Run(root, _dest_root("global"), name, dry=True)
        print("dry run: would ask to uninstall these global links:")
        for path in global_links:
            print(f"  {os.path.relpath(path, str(run.dest_root))}")
        return EXIT_OK
    if not args.yes:
        if not sys.stdin.isatty():
            print(
                "refusing: found only in the global scope; re-run with --yes"
                " to confirm, or with --global --uninstall to uninstall from"
                " there without asking",
                file=sys.stderr,
            )
            return EXIT_REFUSED
        if not _confirm_removal(root, name, global_links):
            print("aborted; nothing was removed")
            return EXIT_OK
    return _uninstall_scope(root, config, name, "global", args)


def _confirm_removal(root, name, global_links) -> bool:
    run = Run(root, _dest_root("global"), name, dry=True)
    print("found in the global Claude directory; these links would go:")
    for path in global_links:
        rel = os.path.relpath(path, str(run.dest_root))
        print(f"  {rel} -> {os.path.realpath(path)}")
    answer = input("uninstall from the global scope? [Y/n] ")
    return answer.strip().lower() in ("", "y", "yes")


# --- check mode -------------------------------------------------------------

def run_check(run, desired) -> int:
    drift: list[str] = []
    correct: set[str] = set()
    for dest, source in sorted(desired.items()):
        entry_drift = _entry_drift(run, dest, source)
        if entry_drift:
            drift += entry_drift
        else:
            correct.add(dest)
    drift += _stale_link_drift(run, correct, set(desired))
    if drift:
        for line in drift:
            print(f"  drift      {line}")
        return EXIT_REFUSED
    run.say("ok", "no drift")
    return EXIT_OK


def _entry_drift(run, dest, source) -> list[str]:
    rel = run.rel(dest)
    if not _source_present(source):
        return _drift_without_source(dest, rel)
    if _correct_link(dest, source):
        return []
    return _drift_with_source(dest, rel)


def _drift_with_source(dest, rel) -> list[str]:
    if not os.path.lexists(dest):
        return [f"{rel} (missing)"]
    if os.path.islink(dest):
        if not os.path.exists(dest):
            return [f"{rel} (dangling)"]
        return [f"{rel} (wrong target)"]
    return [f"{rel} (not a symlink)"]


def _drift_without_source(dest, rel) -> list[str]:
    if os.path.lexists(dest):
        return [f"{rel} (source missing; nothing should be installed)"]
    return []


def _stale_link_drift(run, correct, desired_paths) -> list[str]:
    drift: list[str] = []
    for path in _scan_links(run.dest_root):
        handled = path in correct or path in desired_paths
        if not handled and is_managed(path, run.repo_real):
            drift.append(f"{run.rel(path)} (stale link, would be pruned)")
    return drift


# --- entry point ------------------------------------------------------------

def main(extension_root, config, argv=None) -> int:
    """Run the installer for the extension at ``extension_root`` with
    ``config``; ``argv`` defaults to ``sys.argv[1:]``. Returns the exit code.
    """
    parser = argparse.ArgumentParser(
        prog="install.py",
        description="Install this extension into a Claude Code extension"
                    " layout via symlinks.",
    )
    parser.add_argument(
        "--global", dest="scope", action="store_const", const="global",
        default="project",
        help="install under the Claude home (~/.claude by default);"
             " without it, the current directory's .claude",
    )
    parser.add_argument(
        "--uninstall", action="store_true",
        help="remove the links this installer manages",
    )
    parser.add_argument(
        "--check", action="store_true",
        help="verify the installed state, change nothing",
    )
    parser.add_argument(
        "--dry-run", "-n", action="store_true",
        help="print what would happen, change nothing",
    )
    parser.add_argument(
        "--yes", "-y", action="store_true",
        help="with --uninstall, confirm removing globally-installed links"
             " without prompting",
    )
    parser.add_argument(
        "--no-prune", action="store_true",
        help="skip removing stale managed links on install",
    )
    parser.add_argument(
        "--version", action="version", version=f"installer engine {__version__}",
    )
    args = parser.parse_args(argv)

    problems = validate_config(config)
    if problems:
        for problem in problems:
            print(f"configuration error: {problem}", file=sys.stderr)
        return EXIT_USAGE

    root = Path(extension_root).resolve()
    if args.uninstall:
        return _uninstall(root, config, args)
    desired = _destinations(root, config, args.scope)
    name = config.get("name") or "extension"
    run = Run(root, _dest_root(args.scope), name, dry=args.dry_run)
    if args.check:
        return run_check(run, desired)
    return run_install(run, desired, prune=not args.no_prune)


if __name__ == "__main__":
    print("this module is an engine; run the extension's install.py", file=sys.stderr)
    sys.exit(EXIT_USAGE)
