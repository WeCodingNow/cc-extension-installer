#!/usr/bin/env python3
"""Self-test for the installer engine, per ARCHITECTURE.md ("Testing").

Builds a throwaway extension fixture and drives the engine through install,
reinstall, collision, prune, uninstall, refusal, dry-run, check, scope, and
override scenarios, asserting on the output verbs and the filesystem state.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import installer

REPO = Path(__file__).resolve().parent
FAILURES: list[str] = []


def check(condition, label) -> None:
    status = "pass" if condition else "FAIL"
    if not condition:
        FAILURES.append(label)
    print(f"  {status}  {label}")


class _FakeTty(io.StringIO):
    def isatty(self) -> bool:
        return True


def _apply_env(home, extra_env) -> None:
    for key in ("CLAUDE_HOME", "SKILLS_DIR", "RULES_DIR", "COMMANDS_DIR",
                "HOOKS_DIR", "PLUGINS_DIR", "CLAUDE_MD_DIR"):
        os.environ.pop(key, None)
    if home is not None:
        os.environ["CLAUDE_HOME"] = str(home)
    for key, value in (extra_env or {}).items():
        os.environ[key] = str(value)


def run(root, config, argv, home=None, extra_env=None, cwd=None, stdin_text=None, tty=False):
    """Run installer.main with a controlled environment; returns (code, output)."""
    old_env = os.environ.copy()
    old_cwd = os.getcwd()
    old_stdin = sys.stdin
    _apply_env(home, extra_env)
    if cwd is not None:
        os.chdir(cwd)
    if stdin_text is not None:
        sys.stdin = _FakeTty(stdin_text) if tty else io.StringIO(stdin_text)
    try:
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = installer.main(extension_root=root, config=config, argv=argv)
            except SystemExit as exit_code:  # argparse --version/--help
                code = exit_code.code
        return code, out.getvalue() + err.getvalue()
    finally:
        sys.stdin = old_stdin
        os.chdir(old_cwd)
        os.environ.clear()
        os.environ.update(old_env)


def snapshot(base) -> list:
    """(path, islink, target) for every file, dir, and link under ``base``."""
    items: list = []
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        for name in dirnames + filenames:
            path = os.path.join(dirpath, name)
            target = os.readlink(path) if os.path.islink(path) else None
            items.append((path, os.path.islink(path), target))
    return sorted(items)


def make_extension(base) -> tuple:
    """A demo extension: SKILL.md at the root plus one rule file."""
    root = base / "skill-demo"
    (root / "rules").mkdir(parents=True)
    (root / "SKILL.md").write_text("demo skill\n", encoding="utf-8")
    (root / "rules" / "extra.md").write_text("extra rule\n", encoding="utf-8")
    (root / "vendor").mkdir(parents=True)
    os.symlink(REPO, str(root / "vendor" / "extension-installer"))
    full = {
        "name": "demo",
        "entries": [
            {"kind": "skill", "source": "."},
            {"kind": "rule", "source": "rules/extra.md", "name": "extra"},
        ],
    }
    partial = {
        "name": "demo",
        "entries": [{"kind": "skill", "source": "."}],
    }
    return root, full, partial

# --- (tests are inserted here by the next edits) ---


def test_claude_md_kind(base) -> None:
    root, _full, _partial = make_extension(base)
    memory = root / "CLAUDE.md"
    memory.write_text("global memory\n", encoding="utf-8")
    config = {
        "entries": [{"kind": "claude-md", "source": "CLAUDE.md"}],
    }
    home = base / "home"
    dest = home / "CLAUDE.md"
    code, out = run(root, config, ["--global"], home=home)
    check(code == 0, "claude-md install exit 0")
    check("linked" in out, "claude-md entry linked")
    check(os.path.islink(str(dest)) and os.readlink(str(dest)) == str(memory),
          "claude-md link target is the destination root file")
    code, out = run(root, config, ["--global", "--check"], home=home)
    check(code == 0, "claude-md check passes after install")
    check("no drift" in out, "claude-md check reports no drift")
    os.unlink(str(dest))
    dest.write_text("tampered\n", encoding="utf-8")
    code, out = run(root, config, ["--global", "--check"], home=home)
    check(code != 0, "claude-md check reports drift on a replaced destination")
    run(root, config, ["--global"], home=home)
    code, out = run(root, config, ["--global", "--uninstall"], home=home)
    check(code == 0, "claude-md uninstall exit 0")
    check("removed" in out, "claude-md link removed")
    check(not os.path.lexists(str(dest)), "claude-md destination empty")
    code, out = run(root, config, ["--global", "--uninstall"], home=home)
    check(code == 0, "claude-md second uninstall exit 0")
    check("absent" in out, "claude-md already uninstalled reported absent")
    alt = base / "alt-home"
    code, _out = run(root, config, ["--global"], home=home, extra_env={"CLAUDE_MD_DIR": alt})
    check(code == 0, "claude-md install with CLAUDE_MD_DIR exit 0")
    check(os.path.islink(str(alt / "CLAUDE.md")), "CLAUDE_MD_DIR honored")


def test_hook_kind(base) -> None:
    root, _full, _partial = make_extension(base)
    script = root / "scripts" / "on-stop.sh"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\necho stopped\n", encoding="utf-8")
    config = {
        "name": "demo",
        "entries": [{"kind": "hook", "source": "scripts/on-stop.sh", "name": "on-stop.sh"}],
    }
    home = base / "home"
    dest = home / "hooks" / "on-stop.sh"
    code, out = run(root, config, ["--global"], home=home)
    check(code == 0, "hook install exit 0")
    check("linked" in out, "hook entry linked")
    check(os.path.islink(str(dest)) and os.readlink(str(dest)) == str(script),
          "hook link target")
    code, out = run(root, config, ["--global", "--check"], home=home)
    check(code == 0, "hook check passes after install")
    check("no drift" in out, "hook check reports no drift")
    os.unlink(str(dest))
    dest.write_text("tampered\n", encoding="utf-8")
    code, out = run(root, config, ["--global", "--check"], home=home)
    check(code != 0, "hook check reports drift on a replaced destination")
    run(root, config, ["--global"], home=home)
    code, out = run(root, config, ["--global", "--uninstall"], home=home)
    check(code == 0, "hook uninstall exit 0")
    check("removed" in out, "hook link removed")
    check(not os.path.lexists(str(dest)), "hook destination empty")
    code, out = run(root, config, ["--global", "--uninstall"], home=home)
    check(code == 0, "hook second uninstall exit 0")
    check("absent" in out, "hook already uninstalled reported absent")
    alt = base / "alt-hooks"
    code, _out = run(root, config, ["--global"], home=home, extra_env={"HOOKS_DIR": alt})
    check(code == 0, "hook install with HOOKS_DIR exit 0")
    check(os.path.islink(str(alt / "on-stop.sh")), "HOOKS_DIR honored")


def test_plugin_kind(base) -> None:
    root, _full, _partial = make_extension(base)
    (root / ".claude-plugin").mkdir()
    (root / ".claude-plugin" / "plugin.json").write_text('{"name": "demo"}\n', encoding="utf-8")
    config = {
        "name": "demo",
        "entries": [{"kind": "plugin", "source": ".", "name": "demo-plugin"}],
    }
    home = base / "home"
    dest = home / "plugins" / "demo-plugin"
    code, out = run(root, config, ["--global"], home=home)
    check(code == 0, "plugin install exit 0")
    check("linked" in out, "plugin entry linked")
    check(os.path.islink(str(dest)) and os.readlink(str(dest)) == str(root),
          "plugin link target")
    check(os.path.isfile(str(dest / ".claude-plugin" / "plugin.json")),
          "plugin root reachable through the link")
    code, out = run(root, config, ["--global", "--check"], home=home)
    check(code == 0, "plugin check passes after install")
    check("no drift" in out, "plugin check reports no drift")
    os.unlink(str(dest))
    dest.write_text("tampered\n", encoding="utf-8")
    code, out = run(root, config, ["--global", "--check"], home=home)
    check(code != 0, "plugin check reports drift on a replaced destination")
    run(root, config, ["--global"], home=home)
    code, out = run(root, config, ["--global", "--uninstall"], home=home)
    check(code == 0, "plugin uninstall exit 0")
    check("removed" in out, "plugin link removed")
    check(not os.path.lexists(str(dest)), "plugin destination empty")
    code, out = run(root, config, ["--global", "--uninstall"], home=home)
    check(code == 0, "plugin second uninstall exit 0")
    check("absent" in out, "plugin already uninstalled reported absent")
    alt = base / "alt-plugins"
    code, _out = run(root, config, ["--global"], home=home, extra_env={"PLUGINS_DIR": alt})
    check(code == 0, "plugin install with PLUGINS_DIR exit 0")
    check(os.path.islink(str(alt / "demo-plugin")), "PLUGINS_DIR honored")


def test_fresh_install(base) -> None:
    root, full, _partial = make_extension(base)
    home = base / "home"
    code, out = run(root, full, ["--global"], home=home)
    check(code == 0, "exit 0")
    check(out.count("linked") == 2, "two linked lines")
    skill = home / "skills" / "demo"
    rule = home / "rules" / "extra"
    check(os.path.islink(str(skill)) and os.readlink(str(skill)) == str(root), "skill link target")
    check(os.path.islink(str(rule)) and os.readlink(str(rule)) == str(root / "rules" / "extra.md"), "rule link target")


def test_reinstall_ok(base) -> None:
    root, full, _partial = make_extension(base)
    home = base / "home"
    run(root, full, ["--global"], home=home)
    code, out = run(root, full, ["--global"], home=home)
    check(code == 0, "exit 0")
    check(out.count(" ok ") == 2, "two ok lines")


def test_replaced_with_backup(base) -> None:
    root, full, _partial = make_extension(base)
    home = base / "home"
    dest = home / "skills" / "demo"
    dest.parent.mkdir(parents=True)
    dest.write_text("previous contents\n", encoding="utf-8")
    code, out = run(root, full, ["--global"], home=home)
    check(code == 0, "exit 0")
    check("replaced" in out, "replaced verb reported")
    check("backups:" in out, "backup directory reported")
    check(os.path.islink(str(dest)), "destination is now a symlink")
    saved = list((home / "backups").rglob("*"))
    check(any(p.is_file() and p.read_text() == "previous contents\n" for p in saved),
          "displaced file preserved under backups")


def test_wrong_managed_link(base) -> None:
    root, full, _partial = make_extension(base)
    (root / "other.txt").write_text("other\n", encoding="utf-8")
    home = base / "home"
    dest = home / "skills" / "demo"
    dest.parent.mkdir(parents=True)
    os.symlink(str(root / "other.txt"), str(dest))
    code, out = run(root, full, ["--global"], home=home)
    check(code == 0, "exit 0")
    check("replaced" in out, "managed-but-wrong link replaced")
    check(os.readlink(str(dest)) == str(root), "destination now links to the skill root")


def test_prune(base) -> None:
    root, full, partial = make_extension(base)
    home = base / "home"
    run(root, full, ["--global"], home=home)
    code, out = run(root, partial, ["--global"], home=home)
    check(code == 0, "exit 0")
    check("pruned" in out, "dropped entry pruned")
    check(not os.path.lexists(str(home / "rules" / "extra")), "dropped link removed")
    check(os.path.islink(str(home / "skills" / "demo")), "kept link intact")


def test_dangling_prune_skip(base) -> None:
    root, full, _partial = make_extension(base)
    home = base / "home"
    run(root, full, ["--global"], home=home)
    (root / "rules" / "extra.md").unlink()
    code, out = run(root, full, ["--global"], home=home)
    check(code == 0, "exit 0")
    check("pruned" in out, "dangling link pruned")
    check("skip" in out, "missing source reported skip")
    check(not os.path.lexists(str(home / "rules" / "extra")), "nothing left at destination")


def test_no_prune(base) -> None:
    root, full, partial = make_extension(base)
    home = base / "home"
    run(root, full, ["--global"], home=home)
    code, out = run(root, partial, ["--global", "--no-prune"], home=home)
    check(code == 0, "exit 0")
    check("pruned" not in out, "nothing pruned with --no-prune")
    check(os.path.islink(str(home / "rules" / "extra")), "stale link kept")


def test_skip_missing_source(base) -> None:
    root, full, _partial = make_extension(base)
    (root / "rules" / "extra.md").unlink()
    home = base / "home"
    code, out = run(root, full, ["--global"], home=home)
    check(code == 0, "exit 0")
    check("skip" in out, "missing source skipped")
    check(not os.path.lexists(str(home / "rules" / "extra.md")), "no destination for skipped entry")


def test_uninstall_project_default(base) -> None:
    root, full, _partial = make_extension(base)
    project = base / "project"
    project.mkdir()
    run(root, full, [], home=None, cwd=project)
    code, out = run(root, full, [], home=None, cwd=project)
    check(os.path.islink(str(project / ".claude" / "skills" / "demo")), "installed in project scope")
    code, out = run(root, full, ["--uninstall"], home=None, cwd=project)
    check(code == 0, "exit 0")
    check("removed" in out, "project link removed")
    check(not os.path.lexists(str(project / ".claude" / "skills" / "demo")), "project link gone")


def test_uninstall_fallback_yes(base) -> None:
    root, full, _partial = make_extension(base)
    home = base / "home"
    run(root, full, ["--global"], home=home)
    code, out = run(root, full, ["--uninstall", "--yes"], home=home)
    check(code == 0, "exit 0")
    check("removed" in out, "global link removed via --yes fallback")
    check(not os.path.lexists(str(home / "skills" / "demo")), "global link gone")


def test_uninstall_fallback_confirm(base) -> None:
    root, full, _partial = make_extension(base)
    home = base / "home"
    run(root, full, ["--global"], home=home)
    code, out = run(root, full, ["--uninstall"], home=home, stdin_text="y\n", tty=True)
    check(code == 0, "exit 0")
    check("uninstall from the global scope? [Y/n]" in out, "prompt shown")
    check(not os.path.lexists(str(home / "skills" / "demo")), "global link removed after confirm")


def test_uninstall_fallback_decline(base) -> None:
    root, full, _partial = make_extension(base)
    home = base / "home"
    run(root, full, ["--global"], home=home)
    code, out = run(root, full, ["--uninstall"], home=home, stdin_text="n\n", tty=True)
    check(code == 0, "declining is not an error")
    check("aborted" in out, "abort reported")
    check(os.path.islink(str(home / "skills" / "demo")), "global link kept")


def test_uninstall_fallback_non_tty(base) -> None:
    root, full, _partial = make_extension(base)
    home = base / "home"
    run(root, full, ["--global"], home=home)
    code, out = run(root, full, ["--uninstall"], home=home, stdin_text="")
    check(code != 0, "non-interactive run refused")
    check("refusing" in out, "refusal explained")
    check(os.path.islink(str(home / "skills" / "demo")), "global link kept")


def test_uninstall_nothing_anywhere(base) -> None:
    root, full, _partial = make_extension(base)
    project = base / "project"
    project.mkdir()
    code, out = run(root, full, ["--uninstall"], home=None, cwd=project)
    check(code == 0, "exit 0")
    check("absent" in out, "absent reported")


def test_uninstall_project_preferred(base) -> None:
    root, full, _partial = make_extension(base)
    project = base / "project"
    project.mkdir()
    home = base / "home"
    run(root, full, [], cwd=project)
    run(root, full, ["--global"], home=home)
    code, out = run(root, full, ["--uninstall"], home=home, cwd=project, stdin_text="")
    check(code == 0, "exit 0")
    check("removed" in out, "project scope uninstalled without prompting")
    check(not os.path.lexists(str(project / ".claude" / "skills" / "demo")), "project link gone")
    check(os.path.islink(str(home / "skills" / "demo")), "global link untouched")


def test_uninstall(base) -> None:
    root, full, _partial = make_extension(base)
    home = base / "home"
    run(root, full, ["--global"], home=home)
    code, out = run(root, full, ["--global", "--uninstall"], home=home)
    check(code == 0, "exit 0")
    check(out.count("removed") == 2, "two removed lines")
    check(not os.path.lexists(str(home / "skills" / "demo")), "skill link gone")
    check(not os.path.lexists(str(home / "rules" / "extra")), "rule link gone")
    code, out = run(root, full, ["--global", "--uninstall"], home=home)
    check(code == 0, "second uninstall exit 0")
    check(out.count("absent") == 2, "two absent lines on re-run")


def test_uninstall_refusal(base) -> None:
    root, full, _partial = make_extension(base)
    home = base / "home"
    run(root, full, ["--global"], home=home)
    dest = home / "rules" / "extra"
    os.unlink(str(dest))
    dest.write_text("someone else's file\n", encoding="utf-8")
    code, out = run(root, full, ["--global", "--uninstall"], home=home)
    check(code != 0, "uninstall refused")
    check(dest.read_text() == "someone else's file\n", "foreign file untouched")
    check(os.path.islink(str(home / "skills" / "demo")), "other managed link left in place")


def test_local_override(base) -> None:
    root, full, _partial = make_extension(base)
    home = base / "home"
    local = home / "rules" / "notes.local.md"
    local.parent.mkdir(parents=True)
    local.write_text("machine-private\n", encoding="utf-8")
    code, out = run(root, full, ["--global"], home=home)
    check(code == 0, "install exit 0")
    check("ignore" in out, "local override reported on install")
    check(local.read_text() == "machine-private\n", "local override untouched by install")
    run(root, full, ["--global", "--uninstall"], home=home)
    check(local.read_text() == "machine-private\n", "local override untouched by uninstall")


def test_dry_run(base) -> None:
    root, full, _partial = make_extension(base)
    home = base / "home"
    dest = home / "skills" / "demo"
    dest.parent.mkdir(parents=True)
    dest.write_text("existing\n", encoding="utf-8")
    before = snapshot(home)
    code, out = run(root, full, ["--global", "--dry-run"], home=home)
    check(code == 0, "exit 0")
    check("replaced" in out, "dry run reports what would happen")
    check("backups:" not in out, "no backup directory named on a dry run")
    check(snapshot(home) == before, "filesystem untouched")


def test_check(base) -> None:
    root, full, partial = make_extension(base)
    home = base / "home"
    code, out = run(root, full, ["--global", "--check"], home=home)
    check(code != 0, "check before install reports drift")
    run(root, full, ["--global"], home=home)
    code, out = run(root, full, ["--global", "--check"], home=home)
    check(code == 0, "check after install passes")
    check("no drift" in out, "no drift reported")
    dest = home / "skills" / "demo"
    os.unlink(str(dest))
    dest.write_text("tampered\n", encoding="utf-8")
    code, out = run(root, full, ["--global", "--check"], home=home)
    check(code != 0, "check after tampering fails")
    check("drift" in out, "drift reported")
    run(root, full, ["--global"], home=home)
    run(root, partial, ["--global", "--no-prune"], home=home)
    code, out = run(root, partial, ["--global", "--check"], home=home)
    check(code != 0, "check flags stale link when pruning disabled")


def test_project_scope(base) -> None:
    root, full, _partial = make_extension(base)
    project = base / "project"
    project.mkdir()
    code, out = run(root, full, [], home=None, cwd=project)
    check(code == 0, "exit 0")
    link = project / ".claude" / "skills" / "demo"
    check(os.path.islink(str(link)) and os.readlink(str(link)) == str(root), "project-scope skill link")


def test_env_overrides(base) -> None:
    root, full, _partial = make_extension(base)
    home = base / "home"
    alt = base / "alt-skills"
    code, out = run(root, full, ["--global"], home=home, extra_env={"SKILLS_DIR": alt})
    check(code == 0, "exit 0")
    check(os.path.islink(str(alt / "demo")), "SKILLS_DIR honored")
    check(os.path.islink(str(home / "rules" / "extra")), "other category unaffected")


def test_validation(base) -> None:
    root, full, _partial = make_extension(base)
    home = base / "home"
    bad_kind = {"name": "demo", "entries": [{"kind": "widget", "source": "."}]}
    code, _out = run(root, bad_kind, ["--global"], home=home)
    check(code == 2, "unknown kind refused with exit 2")
    bad_key = {"name": "demo", "entries": [{"kind": "skill", "source": ".", "mode": "x"}]}
    code, _out = run(root, bad_key, ["--global"], home=home)
    check(code == 2, "unknown entry key refused")
    bad_source = {"name": "demo", "entries": [{"kind": "rule", "source": "../outside"}]}
    code, _out = run(root, bad_source, ["--global"], home=home)
    check(code == 2, "escaping source refused")
    no_name = {"entries": [{"kind": "skill", "source": "."}]}
    code, _out = run(root, no_name, ["--global"], home=home)
    check(code == 2, "dot source without any name refused")
    local_source = {"name": "demo", "entries": [{"kind": "rule", "source": "secret.local.md"}]}
    code, _out = run(root, local_source, ["--global"], home=home)
    check(code == 2, "local-suffix source refused")
    code, out = run(root, full, ["--global", "--version"], home=home)
    check(code == 0 and "installer engine" in out, "--version prints engine version")


def main() -> int:
    with tempfile.TemporaryDirectory() as raw:
        base = Path(raw)
        tests = [test_fresh_install, test_reinstall_ok, test_replaced_with_backup,
                 test_wrong_managed_link, test_prune, test_dangling_prune_skip,
                 test_no_prune, test_skip_missing_source, test_uninstall,
                 test_uninstall_project_default, test_uninstall_fallback_yes,
                 test_uninstall_fallback_confirm, test_uninstall_fallback_decline,
                 test_uninstall_fallback_non_tty, test_uninstall_nothing_anywhere,
                 test_uninstall_project_preferred, test_uninstall_refusal,
                 test_local_override, test_dry_run, test_check, test_project_scope,
                 test_env_overrides, test_hook_kind, test_plugin_kind,
                 test_claude_md_kind, test_validation]
        for test in tests:
            scope = base / test.__name__
            scope.mkdir()
            print(f"{test.__name__}:")
            test(scope)
    if FAILURES:
        print(f"\n{len(FAILURES)} FAILED:")
        for label in FAILURES:
            print(f"  - {label}")
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
