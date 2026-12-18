"""Tests for install.py, run against throwaway project folders.

Run with: ``python3 -m unittest discover tests``
"""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def load_installer():
    spec = importlib.util.spec_from_file_location("sdlc_install", REPO / "install.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


install = load_installer()
TEMPLATE = json.loads((REPO / "templates" / "project-settings.json").read_text(encoding="utf-8"))
NODE = json.loads((REPO / "templates" / "presets" / "node.json").read_text(encoding="utf-8"))
PYTHON = json.loads((REPO / "templates" / "presets" / "python.json").read_text(encoding="utf-8"))


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.target = Path(os.path.realpath(self.tmp.name))
        # A multi-repo folder like prayerLINK: two sub-repos, one gitignore without a final newline.
        for repo in ("api", "app"):
            (self.target / repo / ".git").mkdir(parents=True)
            (self.target / repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        # prayerLINK's root has a stray .git folder with no HEAD; git ignores it and so must we.
        (self.target / ".git" / "info").mkdir(parents=True)
        (self.target / "app" / ".gitignore").write_text("node_modules/\n!.yarn/versions", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_install(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = install.main([str(self.target), *args])
        return code, out.getvalue()

    def settings(self):
        return json.loads((self.target / ".claude" / "settings.json").read_text(encoding="utf-8"))

    def hook_commands(self, settings):
        return [h["command"] for g in settings["hooks"]["PreToolUse"] for h in g["hooks"]]

    # -- fresh install --------------------------------------------------------

    def test_fresh_install_links_skills_and_hook(self):
        code, _ = self.run_install()
        self.assertEqual(code, 0)
        skills = sorted(p.name for p in (REPO / ".claude" / "skills").glob("0*"))
        self.assertTrue(skills)
        for name in skills:
            link = self.target / ".claude" / "skills" / name
            self.assertTrue(link.is_symlink(), name)
            self.assertEqual(link.resolve(), (REPO / ".claude" / "skills" / name).resolve())
        hooks = self.target / ".claude" / "hooks"
        self.assertTrue(hooks.is_symlink())
        self.assertTrue((hooks / "approve-readonly-bash.py").is_file())
        scripts = self.target / ".claude" / "sdlc"
        self.assertTrue(scripts.is_symlink())
        self.assertTrue((scripts / "sdlc.py").is_file())
        self.assertTrue((scripts / "standards" / "structured-logging.md").is_file())

    def test_fresh_install_writes_template_settings(self):
        self.run_install()
        s = self.settings()
        for name in ("allow", "ask"):
            for rule in TEMPLATE["permissions"][name]:
                self.assertIn(rule, s["permissions"][name])
        self.assertEqual(s["permissions"]["defaultMode"], "acceptEdits")
        self.assertEqual(len(self.hook_commands(s)), 1)
        self.assertNotIn("$comment", s)

    def test_gitignores_are_updated_in_every_sub_repo(self):
        self.run_install()
        api = (self.target / "api" / ".gitignore").read_text(encoding="utf-8").splitlines()
        app = (self.target / "app" / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertEqual(api, [".sdlc/", ".worktrees/"])
        # The missing final newline must not glue ".sdlc/" onto the last line.
        self.assertEqual(app, ["node_modules/", "!.yarn/versions", ".sdlc/", ".worktrees/"])
        self.assertFalse((self.target / ".gitignore").exists(), "stray .git without HEAD is not a repo")

    def skill_names(self):
        return sorted(p.name for p in (REPO / ".claude" / "skills").glob("0*") if (p / "skill.md").is_file())

    def test_skills_gitignore_lists_each_linked_skill(self):
        self.run_install()
        lines = (self.target / ".claude" / "skills" / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertTrue(lines[0].startswith("#"))
        # No trailing slash: git sees a symlink as a file, so "name/" would not match.
        self.assertEqual(lines[1:], [f"/{name}" for name in self.skill_names()])

    def test_skills_gitignore_keeps_existing_entries_and_is_idempotent(self):
        path = self.target / ".claude" / "skills" / ".gitignore"
        path.parent.mkdir(parents=True)
        path.write_text("scratch/", encoding="utf-8")
        self.run_install()
        first = path.read_text(encoding="utf-8")
        self.assertEqual(first.splitlines(), ["scratch/"] + [f"/{n}" for n in self.skill_names()])
        self.run_install()
        self.assertEqual(path.read_text(encoding="utf-8"), first)

    def test_skills_gitignore_skips_a_real_skill_folder(self):
        own = self.skill_names()[0]
        (self.target / ".claude" / "skills" / own).mkdir(parents=True)
        self.run_install()
        lines = (self.target / ".claude" / "skills" / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertNotIn(f"/{own}", lines)
        self.assertIn(f"/{self.skill_names()[1]}", lines)

    def claude_gitignore(self):
        return (self.target / ".claude" / ".gitignore").read_text(encoding="utf-8").splitlines()

    def test_claude_gitignore_lists_hook_and_script_links(self):
        self.run_install()
        lines = self.claude_gitignore()
        self.assertTrue(lines[0].startswith("#"))
        # No trailing slash: both are symlinks, which git sees as files.
        self.assertEqual(lines[1:], ["/hooks", "/sdlc"])
        self.run_install()
        self.assertEqual(self.claude_gitignore(), lines)

    def test_claude_gitignore_keeps_a_real_hooks_folder_committed(self):
        hooks = self.target / ".claude" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "mine.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        self.run_install()
        self.assertEqual(self.claude_gitignore()[1:], ["/hooks/approve-readonly-bash.py", "/sdlc"])

    def test_old_hook_command_is_upgraded_in_place(self):
        path = self.target / ".claude" / "settings.json"
        path.parent.mkdir(parents=True)
        old = 'python3 -I "${CLAUDE_PROJECT_DIR}/.claude/hooks/approve-readonly-bash.py"'
        mine = {"type": "command", "command": "./mine.sh"}
        path.write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": old, "timeout": 5}, mine]},
        ]}}), encoding="utf-8")
        _, out = self.run_install()
        commands = self.hook_commands(self.settings())
        wanted = TEMPLATE["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertEqual(commands, [wanted, "./mine.sh"])
        self.assertIn("updated the PreToolUse Bash hook command", out)

    def test_hook_command_does_not_block_when_the_script_is_missing(self):
        # Exit 2 from a PreToolUse hook blocks the tool call, which is what
        # `python3 missing.py` returns; a teammate without the install must
        # get normal prompts instead.
        command = TEMPLATE["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.target)}
        missing = subprocess.run(["sh", "-c", command], input="{}", text=True, env=env, capture_output=True)
        self.assertEqual((missing.returncode, missing.stdout), (0, ""))
        self.run_install()
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git log -1"}, "cwd": str(self.target)})
        present = subprocess.run(["sh", "-c", command], input=payload, text=True, env=env, capture_output=True)
        self.assertEqual(present.returncode, 0)
        self.assertIn('"allow"', present.stdout)

    # -- branch prefix config ---------------------------------------------------

    def config_path(self):
        return self.target / ".claude" / "sdlc-config.json"

    def test_no_branch_prefix_flag_writes_no_config(self):
        self.run_install()
        self.assertFalse(self.config_path().exists())

    def test_empty_branch_prefix_is_written_and_idempotent(self):
        code, _ = self.run_install("--branch-prefix", "")
        self.assertEqual(code, 0)
        first = self.config_path().read_text(encoding="utf-8")
        self.assertEqual(json.loads(first), {"branch_prefix": ""})
        _, out = self.run_install("--branch-prefix", "")
        self.assertIn("already sets branch_prefix", out)
        self.assertEqual(self.config_path().read_text(encoding="utf-8"), first)

    def test_branch_prefix_keeps_other_keys(self):
        self.config_path().parent.mkdir(parents=True)
        self.config_path().write_text(json.dumps({"branch_prefix": "feature/", "other": 1}), encoding="utf-8")
        self.run_install("--branch-prefix", "bugfix/")
        self.assertEqual(json.loads(self.config_path().read_text(encoding="utf-8")),
                         {"branch_prefix": "bugfix/", "other": 1})

    def test_branch_prefix_dry_run_writes_nothing(self):
        self.run_install("--dry-run", "--branch-prefix", "")
        self.assertFalse(self.config_path().exists())

    def test_invalid_branch_prefix_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stderr(io.StringIO()):
            self.run_install("--branch-prefix", "/bad//")
        self.assertEqual(ctx.exception.code, 2)
        self.assertFalse(self.config_path().exists())

    def test_corrupt_config_is_a_conflict(self):
        self.config_path().parent.mkdir(parents=True)
        self.config_path().write_text("{nope", encoding="utf-8")
        code, out = self.run_install("--branch-prefix", "")
        self.assertEqual(code, 1)
        self.assertIn("sdlc-config.json is not a JSON object", out)

    def test_config_is_not_ignored_by_the_claude_gitignore(self):
        # It must be committed so every teammate gets the same branch names.
        repo = self.target / "proj"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(install.main([str(repo), "--branch-prefix", ""]), 0)
        self.assertTrue((repo / ".claude" / "sdlc-config.json").is_file())
        ignored = subprocess.run(["git", "-C", str(repo), "check-ignore", "-q", ".claude/sdlc-config.json"])
        self.assertEqual(ignored.returncode, 1, "sdlc-config.json must not be gitignored")
        self.assertEqual(
            subprocess.run(["git", "-C", str(repo), "check-ignore", "-q", ".claude/sdlc"]).returncode, 0)

    def test_dry_run_writes_no_skills_gitignore(self):
        self.run_install("--dry-run")
        self.assertFalse((self.target / ".claude" / "skills" / ".gitignore").exists())

    def test_worktree_style_git_file_counts_as_a_repo(self):
        (self.target / "wt").mkdir()
        (self.target / "wt" / ".git").write_text("gitdir: /somewhere/.git/worktrees/wt\n", encoding="utf-8")
        self.run_install()
        self.assertTrue((self.target / "wt" / ".gitignore").is_file())

    # -- merging into an existing project ------------------------------------

    def test_existing_rules_mode_and_keys_are_preserved(self):
        path = self.target / ".claude" / "settings.json"
        path.parent.mkdir(parents=True)
        existing = {
            "permissions": {"allow": ["Bash(make test)", "Bash(git log *)"], "defaultMode": "default",
                            "additionalDirectories": ["/data"]},
            "env": {"FOO": "1"},
        }
        path.write_text(json.dumps(existing), encoding="utf-8")
        self.run_install()
        s = self.settings()
        self.assertEqual(s["permissions"]["allow"][:2], ["Bash(make test)", "Bash(git log *)"])
        self.assertEqual(s["permissions"]["allow"].count("Bash(git log *)"), 1)
        self.assertEqual(s["permissions"]["defaultMode"], "default")
        self.assertEqual(s["permissions"]["additionalDirectories"], ["/data"])
        self.assertEqual(s["env"], {"FOO": "1"})
        backups = list(path.parent.glob("settings.json.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text(encoding="utf-8")), existing)

    def test_ask_rules_are_removed_from_allow(self):
        path = self.target / ".claude" / "settings.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"permissions": {"allow": ["Bash(rm -rf *)"]}}), encoding="utf-8")
        self.run_install()
        perms = self.settings()["permissions"]
        self.assertNotIn("Bash(rm -rf *)", perms["allow"])
        self.assertIn("Bash(rm -rf *)", perms["ask"])

    def test_rerun_is_idempotent(self):
        self.run_install("--preset", "node")
        first = self.settings()
        code, out = self.run_install("--preset", "node")
        self.assertEqual(code, 0)
        self.assertEqual(self.settings(), first)
        self.assertIn("already has every template rule", out)
        self.assertEqual(list((self.target / ".claude").glob("settings.json.bak-*")), [])
        self.assertEqual((self.target / "api" / ".gitignore").read_text(encoding="utf-8"), ".sdlc/\n.worktrees/\n")

    def test_preset_adds_tooling_rules(self):
        self.run_install("--preset", "node")
        allow = self.settings()["permissions"]["allow"]
        for rule in NODE["allow"]:
            self.assertIn(rule, allow)

    def test_python_preset_adds_tooling_rules(self):
        self.run_install("--preset", "python")
        allow = self.settings()["permissions"]["allow"]
        for rule in PYTHON["allow"]:
            self.assertIn(rule, allow)

    def test_python_preset_never_allows_arbitrary_code(self):
        # Inline snippets and open-ended runners are never auto-approved.
        rules = PYTHON["allow"]
        self.assertFalse([r for r in rules if " -c" in r], "no python -c rules")
        for broad in ("Bash(python3 *)", "Bash(python *)", "Bash(uv run *)", "Bash(poetry run *)"):
            self.assertNotIn(broad, rules)
        self.assertNotIn("ask", PYTHON)
        self.assertNotIn("deny", PYTHON)

    def test_presets_combine_without_duplicates(self):
        self.run_install("--preset", "node", "--preset", "python")
        allow = self.settings()["permissions"]["allow"]
        self.assertEqual(len(allow), len(set(allow)))
        for rule in NODE["allow"] + PYTHON["allow"]:
            self.assertIn(rule, allow)

    def test_installed_rules_match_the_skill_command_shapes(self):
        # The skills prescribe `yarn --cwd <repo> …`, bare `git -C <repo> push`
        # and a background `sleep 90`; each must match a rule or it prompts.
        self.run_install("--preset", "node")
        allow = self.settings()["permissions"]["allow"]
        for rule in ("Bash(yarn --cwd * install)", "Bash(yarn --cwd * install *)", "Bash(yarn --cwd * test*)",
                     "Bash(yarn --cwd * build*)", "Bash(yarn --cwd * lint*)", "Bash(yarn --cwd * tsc *)",
                     "Bash(yarn --cwd * jest *)", "Bash(git push)", "Bash(git -C * push)", "Bash(sleep *)"):
            self.assertIn(rule, allow)
        self.assertFalse([r for r in allow if r.startswith("Bash(gh ")], "skills are MCP-only; no gh rules")
        self.assertFalse([r for r in allow if r.startswith("Bash(corepack yarn --cwd")],
                         "corepack --cwd runs the wrong yarn version")

    def test_retired_rules_are_removed(self):
        path = self.target / ".claude" / "settings.json"
        path.parent.mkdir(parents=True)
        seeded = ["Bash(make test)", "Bash(gh run list*)", "Bash(gh run view *)"]
        path.write_text(json.dumps({"permissions": {"allow": seeded}}), encoding="utf-8")
        _, out = self.run_install()
        s = self.settings()
        self.assertIn("Bash(make test)", s["permissions"]["allow"])
        for rule in TEMPLATE["retired"]:
            self.assertNotIn(rule, s["permissions"]["allow"])
        self.assertNotIn("retired", s)
        self.assertIn("removed 2 retired rule(s)", out)

    def test_allows_reading_the_sdlc_checkout(self):
        self.run_install()
        self.assertIn(f"Read(/{REPO.resolve()}/**)", self.settings()["permissions"]["allow"])

    def test_no_accept_edits_leaves_mode_unset(self):
        self.run_install("--no-accept-edits")
        self.assertNotIn("defaultMode", self.settings()["permissions"])

    # -- safety ---------------------------------------------------------------

    def test_dry_run_writes_nothing(self):
        code, out = self.run_install("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("[dry-run]", out)
        self.assertFalse((self.target / ".claude").exists())
        self.assertFalse((self.target / "api" / ".gitignore").exists())

    def test_real_directories_are_never_replaced(self):
        skill = self.target / ".claude" / "skills" / "01-investigate-task"
        skill.mkdir(parents=True)
        (skill / "skill.md").write_text("local copy", encoding="utf-8")
        code, out = self.run_install()
        self.assertEqual(code, 1)
        self.assertIn("CONFLICT", out)
        self.assertEqual((skill / "skill.md").read_text(encoding="utf-8"), "local copy")

    def test_foreign_symlink_needs_force(self):
        other = self.target / "elsewhere"
        other.mkdir()
        link = self.target / ".claude" / "skills" / "02-start-task"
        link.parent.mkdir(parents=True)
        link.symlink_to(other)
        code, _ = self.run_install()
        self.assertEqual(code, 1)
        self.assertEqual(link.resolve(), other)
        code, _ = self.run_install("--force")
        self.assertEqual(code, 0)
        self.assertEqual(link.resolve(), (REPO / ".claude" / "skills" / "02-start-task").resolve())

    def test_existing_hooks_directory_gets_only_the_script(self):
        hooks = self.target / ".claude" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "mine.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        self.run_install()
        self.assertFalse(hooks.is_symlink())
        self.assertTrue((hooks / "mine.sh").is_file())
        self.assertTrue((hooks / "approve-readonly-bash.py").is_symlink())

    def test_invalid_settings_json_is_reported_not_overwritten(self):
        path = self.target / ".claude" / "settings.json"
        path.parent.mkdir(parents=True)
        path.write_text("{ not json", encoding="utf-8")
        code, out = self.run_install()
        self.assertEqual(code, 1)
        self.assertIn("not valid JSON", out)
        self.assertEqual(path.read_text(encoding="utf-8"), "{ not json")

    def test_refuses_bad_targets(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(install.main([str(self.target / "missing")]), 2)
            self.assertEqual(install.main([str(REPO)]), 2)


if __name__ == "__main__":
    unittest.main()
