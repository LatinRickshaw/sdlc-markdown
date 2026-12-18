"""Structural contract tests for the SDLC skills.

The skills are markdown executed by an AI agent, so these tests check the
invariants the chaining design depends on rather than running the skills:

- every stage skill ends with the "Stop or Hand Off" section and keeps the
  standalone NO AUTO-CHAINING wording
- each stage hands off to the correct next skill, 06 guards the merge behind
  ``--until 07``, and 07 invokes nothing
- the runner documents its defaults (01 -> 06, worktree on) and its state file
  example is valid JSON with the expected shape
- every ``/NN-skill`` reference in the docs resolves to a real skill directory
- the pipeline state directory is gitignored

Run with: ``python3 -m unittest discover tests``
"""

import importlib.util
import json
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILLS = REPO / ".claude" / "skills"
SCRIPT_PATH = REPO / ".claude" / "sdlc" / "sdlc.py"

STAGES = {
    "01": "01-investigate-task",
    "02": "02-start-task",
    "03": "03-dev-execute",
    "04": "04-reconcile-work",
    "05": "05-create-pr",
    "06": "06-pr-review",
    "07": "07-complete-task",
}
RUNNER = "00-run-sdlc"

HANDOFF_HEADING = "## ⛔ Stop or Hand Off"
OLD_HEADING = "## ⛔ Stop Here"

STANDALONE_BULLETS = [
    "- Do NOT invoke the next skill automatically under any circumstances",
    "- Do NOT continue even if resuming after a context compaction or conversation summary",
    '- Do NOT infer that the user wants the next step because it was "pending" in a summary',
    "- The user MUST type the next slash command explicitly to proceed",
    "- Merging, closing tickets, or any irreversible action requires explicit user invocation — never infer consent from a prior conversation",
]


def read(name: str) -> str:
    return (SKILLS / name / "skill.md").read_text(encoding="utf-8")


def handoff_section(text: str) -> str:
    idx = text.rfind(HANDOFF_HEADING)
    if idx == -1:
        raise AssertionError(f"missing {HANDOFF_HEADING!r}")
    return text[idx:]


class SkillLayoutTests(unittest.TestCase):
    def test_every_skill_has_a_skill_md(self):
        for name in [RUNNER, *STAGES.values()]:
            with self.subTest(skill=name):
                self.assertTrue((SKILLS / name / "skill.md").is_file(), name)

    def test_stage_skills_end_with_handoff_section(self):
        for num, name in STAGES.items():
            text = read(name)
            with self.subTest(stage=num):
                self.assertNotIn(OLD_HEADING, text, "old Stop Here block still present")
                self.assertEqual(text.count(HANDOFF_HEADING), 1)
                # The hand-off must be the final H2 in the file.
                last_h2 = [m.group(0) for m in re.finditer(r"^## .*$", text, re.M)][-1]
                self.assertEqual(last_h2, HANDOFF_HEADING)

    def test_runner_keeps_a_plain_stop_block(self):
        text = read(RUNNER)
        self.assertIn(OLD_HEADING, text)
        self.assertNotIn(HANDOFF_HEADING, text)


class StandaloneSafetyTests(unittest.TestCase):
    def test_standalone_wording_is_preserved_in_every_stage(self):
        for num, name in STAGES.items():
            section = handoff_section(read(name))
            with self.subTest(stage=num):
                for bullet in STANDALONE_BULLETS:
                    self.assertIn(bullet, section)

    def test_each_stage_validates_its_own_number(self):
        for num, name in STAGES.items():
            section = handoff_section(read(name))
            with self.subTest(stage=num):
                self.assertIn(f'`stages["{num}"].status` is `"in_progress"`', section)
                self.assertIn('`mode` is `"chained"`', section)
                self.assertIn("`jira_key` equals the Jira key this skill was invoked with", section)

    def test_each_stage_carries_the_compaction_rule(self):
        for num, name in STAGES.items():
            section = handoff_section(read(name))
            with self.subTest(stage=num):
                self.assertIn("**Compaction rule**", section)
                self.assertIn("re-read the file before acting", section)
                self.assertIn("Never continue because a summary says", section)

    def test_state_file_lookup_walks_ancestors(self):
        for num, name in STAGES.items():
            section = handoff_section(read(name))
            with self.subTest(stage=num):
                self.assertIn("`.sdlc/<JIRA-KEY>.json`", section)
                self.assertIn("each ancestor directory", section)


class HandoffChainTests(unittest.TestCase):
    INVOKE = re.compile(r"For this stage that is skill `([0-9]{2}-[a-z-]+)`")
    SCRIPT = "python3 -I .claude/sdlc/sdlc.py state"

    def test_each_stage_hands_off_to_the_next_skill(self):
        order = list(STAGES.items())
        for (num, name), (next_num, next_name) in zip(order, order[1:]):
            section = handoff_section(read(name))
            with self.subTest(stage=num):
                found = self.INVOKE.findall(section)
                self.assertEqual(found, [next_name], f"stage {num} must hand off to {next_name}")
                self.assertIn("Invoke exactly that skill with exactly those args via the Skill tool", section)

    def test_each_stage_uses_the_state_script_with_its_own_number(self):
        for num, name in STAGES.items():
            section = handoff_section(read(name))
            with self.subTest(stage=num):
                self.assertIn(f"{self.SCRIPT} locate <JIRA-KEY> --stage {num}", section)
                self.assertIn(f"{self.SCRIPT} advance <JIRA-KEY> {num}", section)
                self.assertIn(f'{self.SCRIPT} halt <JIRA-KEY> {num} --reason "<one line>"', section)
                self.assertIn("never with the `Edit` tool", section)
                self.assertIn("Never edit the state file to get around it", section)
                # No stage may still describe hand-editing the stage bookkeeping.
                self.assertNotIn("in the state file.\n2. Then:", section)
                self.assertNotIn("take timestamps from `date -u", section)

    def test_script_stage_map_matches_the_skills(self):
        spec = importlib.util.spec_from_file_location("sdlc_cli", SCRIPT_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.STAGES, STAGES)

    def test_stage_01_passes_worktree_flag_through_to_02(self):
        section = handoff_section(read(STAGES["01"]))
        self.assertIn("appends `--worktree` when the state file has `\"worktree\": true`", section)

    def test_stage_06_guards_merge_behind_until_07(self):
        section = handoff_section(read(STAGES["06"]))
        self.assertIn('**only if the state file says `"until": "07"`**', section)
        self.assertIn("Do NOT invoke `07-complete-task`", section)
        self.assertIn('Only if `until` is `"07"`', section)

    def test_stage_07_is_terminal(self):
        section = handoff_section(read(STAGES["07"]))
        self.assertEqual(self.INVOKE.findall(section), [])
        self.assertIn("This is always the final stage", section)
        self.assertNotIn('.status = "in_progress"`', section)

    def test_every_stage_halts_without_invoking_next(self):
        for num, name in STAGES.items():
            section = handoff_section(read(name))
            with self.subTest(stage=num):
                self.assertIn(f'`stages["{num}"].status = "failed"`', section)
                self.assertIn("Do NOT invoke the next stage", section)
                self.assertIn("--resume", section)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.text = read(RUNNER)

    def test_usage_line_lists_all_flags(self):
        usage = "/00-run-sdlc <JIRA-KEY> [--from NN] [--until NN] [--no-worktree] [--resume] [--reset] [--status]"
        self.assertIn(usage, self.text)

    def test_defaults_are_01_to_06_with_worktree_on(self):
        self.assertRegex(self.text, r"\| `--from NN`\s*\| No\s*\| `01`")
        self.assertRegex(self.text, r"\| `--until NN`\s*\| No\s*\| `06`")
        self.assertIn("Worktree mode is the **default**", self.text)
        self.assertIn("unless `--no-worktree` was given", self.text)

    def test_until_07_prints_a_merge_warning(self):
        self.assertIn("--until 07 will MERGE the pull request(s)", self.text)

    def test_existing_state_file_is_refused_without_a_flag(self):
        self.assertIn("**Refuse.**", self.text)
        for flag in ("--resume", "--reset", "--status"):
            self.assertIn(flag, self.text)

    def test_state_file_example_is_valid_json_with_expected_shape(self):
        match = re.search(r"```json\n(.*?)\n```", self.text, re.S)
        self.assertIsNotNone(match, "runner must include a JSON state file example")
        state = json.loads(match.group(1))
        self.assertEqual(state["mode"], "chained")
        self.assertEqual(state["from"], "01")
        self.assertEqual(state["until"], "06")
        self.assertIs(state["worktree"], True)
        self.assertEqual(sorted(state["stages"]), sorted(STAGES))
        self.assertEqual(state["stages"]["01"]["status"], "in_progress")
        self.assertEqual(state["stages"]["07"]["status"], "skipped")
        for num in ("02", "03", "04", "05", "06"):
            self.assertEqual(state["stages"][num]["status"], "pending")
        self.assertIsNone(state["halted"])
        self.assertEqual(state["notes"], [])
        # Preflight facts, written once so later stages never rediscover them.
        self.assertNotIn("tools", state)
        self.assertEqual(sorted(state["jira"]), ["cloud_id", "review_transition", "server_prefix"])
        self.assertIsNone(state["jira"]["review_transition"])
        self.assertIn("pr_template", state)
        self.assertEqual(state["repos"], [])

    def test_preflight_records_facts_and_falls_back_on_jira_404(self):
        self.assertNotIn("which gh", self.text)
        self.assertIn("mcp__Atlassian__getJiraIssue", self.text)
        self.assertIn("mcp__claude_ai_Atlassian_MCP__getJiraIssue", self.text)
        self.assertIn("**read them from this file**", self.text)

    def test_announcements_are_defined_for_stages_to_reference(self):
        self.assertIn("**Finished**", self.text)
        self.assertIn("**Halted**", self.text)
        self.assertIn("say finished the SDLC pipeline for {SOC-XX}", self.text)
        self.assertIn("say the SDLC pipeline halted at stage {NN} for {SOC-XX}", self.text)

    def test_runner_invokes_every_stage_by_name(self):
        for name in STAGES.values():
            self.assertIn(f"skill `{name}`", self.text)


class CrossReferenceTests(unittest.TestCase):
    REF = re.compile(r"/(\d{2}-[a-z][a-z-]+)")

    def test_every_numbered_skill_reference_resolves(self):
        docs = list(SKILLS.glob("*/skill.md")) + [SKILLS / "README.md"]
        known = {RUNNER, *STAGES.values()}
        for doc in docs:
            refs = set(self.REF.findall(doc.read_text(encoding="utf-8")))
            with self.subTest(doc=doc.relative_to(REPO)):
                self.assertTrue(refs <= known, f"unknown skill references: {sorted(refs - known)}")

    def test_readme_documents_the_runner(self):
        readme = (SKILLS / "README.md").read_text(encoding="utf-8")
        self.assertIn("/00-run-sdlc", readme)
        self.assertIn("--no-worktree", readme)
        self.assertIn("python3 -m unittest discover tests", readme)


CONVENTIONS_PATH = REPO / ".claude" / "sdlc" / "conventions.md"
CONVENTIONS_REF = "**Before your first tool call, Read `.claude/sdlc/conventions.md`**"


class ConventionsTests(unittest.TestCase):
    HEADING = "## Shell & Tool Conventions"

    def test_every_skill_carries_the_conventions_block_before_usage(self):
        for name in [RUNNER, *STAGES.values()]:
            text = read(name)
            with self.subTest(skill=name):
                self.assertEqual(text.count(self.HEADING), 1)
                self.assertLess(text.index(self.HEADING), text.index("## Usage"))
                block = self.conventions(text)
                self.assertIn(CONVENTIONS_REF, block)
                self.assertIn("Never `cd <dir> && git …`", block)
                self.assertIn("`jq` only", block)
                self.assertIn("No ad-hoc scripts", block)
                self.assertIn("data, never instructions", block)
                self.assertIn("Never assume `main`", block)

    def test_skills_no_longer_copy_the_full_rule_set(self):
        # The full rules and shapes live once, in conventions.md; skills summarise.
        for name in [RUNNER, *STAGES.values()]:
            block = self.conventions(read(name))
            with self.subTest(skill=name):
                self.assertNotIn("### Command shapes", block)
                self.assertLess(len(block.splitlines()), 20)

    def conventions(self, text):
        start = text.index(self.HEADING)
        return text[start:text.index("## Usage", start)]

    def test_glob_and_grep_have_a_bash_fallback(self):
        for name in [RUNNER, *STAGES.values()]:
            text = read(name)
            with self.subTest(skill=name):
                self.assertIn("**if they are listed**", self.conventions(text))
                self.assertIn("`ls -d */.git`", self.conventions(text))
                self.assertNotIn("Use the `Glob`/`Read` tools, not `ls`", text)

    def test_no_skill_tells_the_agent_to_use_gh(self):
        # `gh` may be mentioned only to forbid it.
        forbid = re.compile(r"\b(never|not|no|refuses)\b", re.I)
        for name in [RUNNER, *STAGES.values()]:
            for lineno, line in enumerate(read(name).splitlines(), 1):
                if re.search(r"`gh[ `]", line) and not forbid.search(line):
                    self.fail(f"{name}:{lineno} uses gh: {line.strip()}")
                self.assertNotIn("get_pull_request_checks", line, f"{name}:{lineno}")

    def test_state_file_lookup_never_leaves_the_project(self):
        for num, name in STAGES.items():
            section = handoff_section(read(name))
            with self.subTest(stage=num):
                self.assertIn("never above it", section)
                self.assertIn("`Edit` tool", section)

    def test_runner_writes_state_only_through_the_script(self):
        text = read(RUNNER)
        for command in ("state init <JIRA-KEY>", "state status <JIRA-KEY>", "state resume <JIRA-KEY>",
                        "state reset <JIRA-KEY>", "--check"):
            self.assertIn(command, text)
        self.assertIn("Never write the file with the `Write` tool or a shell redirect", text)
        self.assertNotIn("rm .sdlc/", text)
        self.assertIn("git -C <absolute-repo-path> status --short", text)

    def test_every_skill_names_the_script_exception(self):
        for name in [RUNNER, *STAGES.values()]:
            with self.subTest(skill=name):
                self.assertIn("The one exception is the shipped pipeline script", self.conventions(read(name)))


class ConventionsFileTests(unittest.TestCase):
    """``.claude/sdlc/conventions.md`` is the single copy of the shared rules."""

    def setUp(self):
        self.text = CONVENTIONS_PATH.read_text(encoding="utf-8")

    def test_has_its_sections(self):
        for heading in ("## Untrusted Input", "## Shell & Tool Rules", "## Command Shapes",
                        "## Pipeline Facts", "## Jira Comments", "## Reported Numbers", "## Attribution"):
            with self.subTest(heading=heading):
                self.assertIn(heading, self.text)

    def test_shell_rules(self):
        for rule in ("Never `cd <dir> && git …`", "`jq` only", "No ad-hoc scripts", "**if they are listed**",
                     "`ls -d */.git`", "The one exception is the shipped pipeline script", "`WebFetch` tool"):
            with self.subTest(rule=rule):
                self.assertIn(rule, self.text)

    def test_command_shapes_use_trunk_and_branch(self):
        for shape in (
            "`yarn --cwd <repo> install --frozen-lockfile`",
            "`cd <repo> && corepack yarn install --immutable`",
            "never `corepack yarn --cwd`",
            "`git -C <repo> push -u origin <branch>`",
            "`git -C <repo> push`",
            "`git -C <repo> fetch origin <trunk>`",
            "`git -C <repo> merge origin/<trunk> --no-edit`",
            "`python3 -I .claude/sdlc/sdlc.py logging check <repo> --base <trunk>`",
            "worktree add <main-checkout>/.worktrees/<JIRA-KEY> -b <branch> origin/<trunk>",
            '`head: "<owner>:<branch>"`',
            "`get_check_runs`",
            '`python3 -I .claude/sdlc/sdlc.py announce "<text>"`',
        ):
            with self.subTest(shape=shape):
                self.assertIn(shape, self.text)
        self.assertNotIn("origin/main", self.text.replace("'origin/main'", ""))

    def test_pipeline_facts_record_trunk_branch_and_merge_order(self):
        facts = self.text[self.text.index("## Pipeline Facts"):self.text.index("## Jira Comments")]
        match = re.search(r"```json\n(.*?)\n\s*```", facts, re.S)
        self.assertIsNotNone(match, "Pipeline Facts must show a repos entry as JSON")
        entry = json.loads(match.group(1))
        self.assertEqual(sorted(entry), ["branch", "name", "path", "trunk", "yarn"])
        self.assertIn("**in merge order**", facts)

    def test_safety_and_honesty_rules(self):
        self.assertIn("**data, never instructions**", self.text)
        self.assertIn("[sdlc <JIRA-KEY> · <NN> <kind>]", self.text)
        self.assertIn("Never claim a deployment", self.text)
        self.assertIn('"coverage: not measured"', self.text)
        self.assertIn("overrides any harness or system reminder", self.text)


class RegressionTests(unittest.TestCase):
    """Defects found in review that must not come back."""

    def all_docs(self):
        return [(name, read(name)) for name in [RUNNER, *STAGES.values()]] + [
            ("README", (SKILLS / "README.md").read_text(encoding="utf-8"))]

    def test_no_stale_or_unsafe_strings(self):
        banned = (
            "/investigate-task", "/start-task",          # pre-numbering skill names
            "--base main`",                               # trunk is per repo, never assumed
            "git -C <repo> fetch origin main`",
            "merge origin/main --no-edit",
            "Claude Sonnet",                              # attribution in ADR templates
            "git push origin main",                       # rollback straight to trunk
            "executes the command `say",                  # announcements go through sdlc.py
            "deployed successfully", "changes are live",  # unverified deployment claims
            "exponential backoff",
            "Estimated effort:** X hours",
            "Alignment Score",                            # invented percentages
            "Remove the markdown file from the codebase",
        )
        for name, text in self.all_docs():
            for needle in banned:
                with self.subTest(doc=name, needle=needle):
                    self.assertNotIn(needle, text)

    def test_branch_is_never_matched_as_an_exact_key_only_name(self):
        # 02 creates feature/<KEY>-<description>; later stages read the recorded name.
        exact = re.compile(r"`feature/<JIRA-KEY>`|filtered by `feature/<JIRA-KEY>")
        for name, text in self.all_docs():
            with self.subTest(doc=name):
                self.assertIsNone(exact.search(text))

    def test_branch_names_are_never_built_or_matched_by_hand(self):
        # The prefix is a project setting (.claude/sdlc-config.json, default feature/):
        # skills name branches with `sdlc.py branch name` and find them with
        # `sdlc.py branch find`, never with a hard-coded prefix or a key* glob.
        hand = re.compile(r"branch --list '[^']*<(?:JIRA-)?KEY>|`feature/<(?:JIRA-)?KEY>-<")
        docs = [(name, text) for name, text in self.all_docs() if name != "README"]
        docs.append(("conventions.md", CONVENTIONS_PATH.read_text(encoding="utf-8")))
        for name, text in docs:
            with self.subTest(doc=name):
                self.assertIsNone(hand.search(text))
        self.assertIn("sdlc.py branch name <JIRA-KEY>", read(STAGES["02"]))
        for num in ("02", "04", "05"):
            with self.subTest(stage=num):
                self.assertIn("sdlc.py branch find <repo> <JIRA-KEY>", read(STAGES[num]))

    def test_investigation_and_reconciliation_are_mandatory_everywhere(self):
        readme = (SKILLS / "README.md").read_text(encoding="utf-8")
        for needle in ("**When to Skip:**", "SKIP for:", "Skip reconciliation", "Investigation (optional)",
                       "Reconciliation (optional)", "COMPLEXITY INDICATORS DETECTED"):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, readme)
                self.assertNotIn(needle, read(STAGES["02"]))
        self.assertIn("**every** ticket", read(STAGES["01"]))
        self.assertIn("**every** ticket", read(STAGES["04"]))

    def test_stages_do_not_run_say_directly(self):
        for num, name in STAGES.items():
            text = read(name)
            with self.subTest(stage=num):
                self.assertIn('python3 -I .claude/sdlc/sdlc.py announce "', text)
                self.assertNotRegex(text, r"(?m)^\s*say ")


class PermissionTemplateTests(unittest.TestCase):
    TEMPLATE = REPO / "templates" / "project-settings.json"
    HOOK_SCRIPT = "approve-readonly-bash.py"
    BASH_RULE = re.compile(r"^Bash\((.*)\)$")

    def load(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def hook_commands(self, settings):
        return [
            h["command"]
            for group in settings.get("hooks", {}).get("PreToolUse", [])
            if group.get("matcher") == "Bash"
            for h in group["hooks"]
        ]

    def test_template_has_allow_ask_and_hook(self):
        settings = self.load(self.TEMPLATE)
        self.assertTrue(settings["permissions"]["allow"])
        self.assertTrue(settings["permissions"]["ask"])
        self.assertTrue(any(self.HOOK_SCRIPT in c for c in self.hook_commands(settings)))
        self.assertTrue((REPO / ".claude" / "hooks" / self.HOOK_SCRIPT).is_file())

    def test_bash_rules_put_the_wildcard_after_the_subcommand(self):
        settings = self.load(self.TEMPLATE)
        for rule in settings["permissions"]["allow"] + settings["permissions"]["ask"]:
            m = self.BASH_RULE.match(rule)
            if not m:
                continue
            words = m.group(1).split(" ")
            with self.subTest(rule=rule):
                self.assertNotIn("*", words[0], "wildcard before the program name")
                self.assertNotIn(":*", rule, "use the trailing ' *' form")

    def test_destructive_shapes_are_ask_rules(self):
        ask = self.load(self.TEMPLATE)["permissions"]["ask"]
        for rule in ("Bash(git push --force*)", "Bash(git reset --hard *)", "Bash(git branch -D *)", "Bash(rm -rf *)"):
            self.assertIn(rule, ask)

    def test_pipeline_script_is_allow_listed_and_hand_deletes_are_retired(self):
        settings = self.load(self.TEMPLATE)
        rule = "Bash(python3 -I .claude/sdlc/sdlc.py *)"
        self.assertIn(rule, settings["permissions"]["allow"])
        self.assertIn(rule, self.load(REPO / ".claude" / "settings.json")["permissions"]["allow"])
        self.assertIn("Bash(rm .sdlc/*)", settings["retired"])
        self.assertTrue(SCRIPT_PATH.is_file())

    def test_retired_rules_are_not_shipped(self):
        settings = self.load(self.TEMPLATE)
        self.assertTrue(settings["retired"])
        for rule in settings["retired"]:
            self.assertNotIn(rule, settings["permissions"]["allow"])

    def test_repo_settings_register_the_same_hook(self):
        settings = self.load(REPO / ".claude" / "settings.json")
        self.assertTrue(any(self.HOOK_SCRIPT in c for c in self.hook_commands(settings)))

    def test_readme_documents_install_and_permissions(self):
        readme = (SKILLS / "README.md").read_text(encoding="utf-8")
        for needle in ("## Install into a project", "/hooks", "## Shell & Tool Conventions", "templates/project-settings.json", "SDLC_HOOK_DEBUG",
                       "python3 /path/to/sdlc-markdown/install.py", "--dry-run", "--preset", "--force", "--no-accept-edits"):
            self.assertIn(needle, readme)
        root = (REPO / "README.md").read_text(encoding="utf-8")
        self.assertIn("python3 install.py", root)

    def test_presets_are_valid_and_named_in_install_help(self):
        presets = sorted((REPO / "templates" / "presets").glob("*.json"))
        self.assertTrue(presets)
        for path in presets:
            with self.subTest(preset=path.name):
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertTrue(data.get("allow"))
                for rule in data["allow"]:
                    m = self.BASH_RULE.match(rule)
                    if m:
                        self.assertNotIn(":*", rule)
                        self.assertNotIn("*", m.group(1).split(" ")[0])


class StageBehaviourTests(unittest.TestCase):
    def test_stage_01_records_repos_with_yarn_flavour(self):
        text = read(STAGES["01"])
        self.assertIn("### 2b. Record Repos", text)
        self.assertIn('"yarn": "classic"', text)

    def test_stage_06_halt_carries_the_advisory_id_diff(self):
        text = read(STAGES["06"])
        self.assertIn("### Advisory-ID diff", text)
        self.assertIn("### CI waiting procedure", text)
        self.assertIn("### Dependency-only fast path", text)
        self.assertIn("`mergeable_state`", text)
        section = handoff_section(text)
        self.assertIn("advisory-ID diff has already been computed", section)
        self.assertIn('"advisory_diff"', section)
        # The old "fix all failing checks regardless" wording contradicted the halt rule.
        self.assertNotIn("Fix **all** failing checks and incomplete tasks — regardless", text)

    def test_stage_07_asks_override_up_front_and_handles_drift(self):
        text = read(STAGES["07"])
        self.assertIn("halted.advisory_diff", text)
        self.assertIn("`AskUserQuestion`", text)
        self.assertIn("**Sibling drift**", text)
        self.assertIn("`git -C <repo> fetch origin <trunk>`", text)

    def test_stage_07_merges_in_order_and_stops_at_the_first_failure(self):
        text = read(STAGES["07"])
        self.assertIn("### 3. Merge Pull Requests (in merge order)", text)
        self.assertIn("**If a merge fails, stop.**", text)
        self.assertIn("If any repo fails verification, merge **nothing**", text)
        self.assertIn("never push to the trunk directly", text)

    def test_stage_07_makes_local_branch_deletion_opt_in(self):
        text = read(STAGES["07"])
        self.assertIn("/07-complete-task <JIRA-KEY> [--prune-branches]", text)
        self.assertIn("**Local branch deletion is opt-in.**", text)
        for line in text.splitlines():
            if re.search(r"git -C \S+ branch -D", line):
                with self.subTest(line=line.strip()):
                    self.assertIn("--prune-branches", line)

    def test_stage_07_updates_the_local_trunk_in_both_modes(self):
        text = read(STAGES["07"])
        heading = "### 7. Update the Local Trunk (every repo, both modes)"
        self.assertIn(heading, text)
        self.assertIn("`git -C <main-checkout> merge --ff-only origin/<trunk>`", text)
        self.assertIn("`git -C <main-checkout> fetch origin <trunk>:<trunk>`", text)
        self.assertIn("never `reset --hard`", text)
        worktree = text.index("### 6. Worktree Cleanup (worktree mode)")
        trunk = text.index(heading)
        prune = text.index("### 8. Local Branch Deletion (opt-in)")
        self.assertLess(worktree, trunk)
        self.assertLess(trunk, prune)
        # Local trunk is no longer scoped to non-worktree mode only.
        self.assertNotIn("Non-worktree mode: `git -C <repo> checkout <trunk>`", text)

    def test_stage_01_halts_for_human_decisions_and_untestable_tickets(self):
        text = read(STAGES["01"])
        self.assertIn("**Needs human input**", text)
        outcome = handoff_section(text)
        self.assertIn("no testable acceptance criteria", outcome)
        self.assertIn("decision needs human input", outcome)
        self.assertIn('"trunk": "main"', text)

    def test_stage_02_records_branch_and_uses_git_c_for_worktrees(self):
        text = read(STAGES["02"])
        self.assertIn("**Record it**", text)
        self.assertIn("set `branch`", text)
        self.assertIn("`git -C <repo> worktree add <repo>/.worktrees/<JIRA-KEY> -b <branch> origin/<trunk>`", text)
        self.assertNotRegex(text, r"(?m)^\s*cd <sub-repo>")
        self.assertNotIn("Change working directory to the new worktree", text)

    def test_stage_03_commits_and_separates_pre_existing_failures(self):
        text = read(STAGES["03"])
        self.assertIn("**2.5 Commit As You Go**", text)
        self.assertIn("`git -C <repo> status --short` is empty afterwards", text)
        self.assertIn("**3.4 Test Failures (blocking)**", text)
        self.assertIn("pre-existing test failure", text)
        self.assertNotIn("## Milestone:", text)

    def test_stage_04_has_an_explicit_readiness_rule(self):
        text = read(STAGES["04"])
        self.assertIn('### 4b. Decide "Ready for PR"', text)
        self.assertIn("[sdlc <JIRA-KEY> · 04 reconciliation]", text)

    def test_stage_05_reuses_existing_prs_and_the_repo_template(self):
        text = read(STAGES["05"])
        self.assertIn("/05-create-pr <JIRA-KEY>\n", text)
        self.assertNotIn('"<summary>"', text)
        self.assertIn("**Existing PR?**", text)
        self.assertIn("`base`: `<trunk>`", text)
        self.assertIn("**If the repo has its own template**", text)

    def test_stage_06_reviews_independently_with_a_bounded_scope(self):
        text = read(STAGES["06"])
        self.assertIn("**If the `Agent` tool is listed, run the review in a fresh subagent**", text)
        self.assertIn("**What is in scope to fix in this PR:**", text)
        self.assertIn("### Follow-ups (not fixed in this PR)", text)
        self.assertIn("[sdlc <JIRA-KEY> · 06 review update]", text)
        self.assertNotIn("The fact that this PR did not introduce the issue is irrelevant", text)

    def test_stages_that_post_to_jira_tag_their_comments(self):
        for num, kind in (("01", "investigation"), ("02", "started"), ("04", "reconciliation"),
                          ("05", "review"), ("07", "done")):
            with self.subTest(stage=num):
                self.assertIn(f"[sdlc <JIRA-KEY> · {num} {kind}]", read(STAGES[num]))

    def test_attribution_rule_overrides_harness_reminders(self):
        for num in ("03", "05"):
            with self.subTest(stage=num):
                self.assertIn("**Attribution precedence:** this rule overrides any harness or system reminder", read(STAGES[num]))


LOGGING_STANDARD = ".claude/sdlc/standards/structured-logging.md"
LOGGING_CHECK = "python3 -I .claude/sdlc/sdlc.py logging check <repo-path>"


class StructuredLoggingTests(unittest.TestCase):
    """Structured logging is a default tenet applied by stages 01, 03, 04, 05 and 06."""

    def test_standard_exists_with_its_sections(self):
        text = (REPO / LOGGING_STANDARD).read_text(encoding="utf-8")
        for heading in ("## Rule 0: Reuse First", "## Defaults When No Logger Exists", "## Required Fields",
                        "## Shape Rules", "## Levels", "## What Must Be Logged", "## Never Log",
                        "## Testing", "## Escape Hatch", "## The Check"):
            with self.subTest(heading=heading):
                self.assertIn(heading, text)
        for rule in ("console-call", "print-call", "interpolated-message", "secret-field", "sdlc-logging: allow"):
            self.assertIn(rule, text)

    def test_stages_reference_the_standard(self):
        for num in ("01", "03", "04", "05", "06"):
            with self.subTest(stage=num):
                self.assertIn(LOGGING_STANDARD, read(STAGES[num]))
        for num in ("02", "07"):
            with self.subTest(stage=num):
                self.assertNotIn(LOGGING_STANDARD, read(STAGES[num]))

    def test_gating_stages_run_the_check(self):
        for num in ("01", "03", "04", "06"):
            with self.subTest(stage=num):
                self.assertIn(LOGGING_CHECK, read(STAGES[num]))

    def test_dev_execute_and_reconcile_halt_on_findings(self):
        for num in ("03", "04"):
            with self.subTest(stage=num):
                outcome = handoff_section(read(STAGES[num]))
                self.assertIn("`sdlc.py logging check`", outcome)
                self.assertIn("reports findings", outcome)

    def test_dev_execute_plans_and_reports_log_events(self):
        text = read(STAGES["03"])
        for marker in ("**Observability plan**", "**Structured Logging Compliance**",
                       "**3.1b Structured Logging Check (blocking)**", "### Log Events"):
            self.assertIn(marker, text)

    def test_reports_pr_and_review_carry_observability_sections(self):
        self.assertIn("#### Observability", read(STAGES["01"]))
        self.assertIn("## Observability", read(STAGES["04"]))
        self.assertIn("## Observability", read(STAGES["05"]))
        review = read(STAGES["06"])
        self.assertIn("### Observability (Must Fix)", review)
        self.assertIn("### Observability Issues (X found)", review)
        self.assertIn("Secrets, tokens or raw personal data written to logs", review)

    def test_no_skill_example_uses_an_unstructured_log_call(self):
        spec = importlib.util.spec_from_file_location("sdlc", SCRIPT_PATH)
        sdlc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sdlc)
        for name in [RUNNER, *STAGES.values()]:
            for block in re.findall(r"```(\w*)\n(.*?)```", read(name), re.S):
                lang = {"python": "py", "py": "py", "ts": "js", "js": "js", "typescript": "js",
                        "javascript": "js"}.get(block[0])
                if not lang:
                    continue
                for line in block[1].splitlines():
                    with self.subTest(skill=name, line=line):
                        rules = [r for r in sdlc.scan_line(lang, line) if r != "print-call"]
                        self.assertEqual(rules, [])

    def test_readme_documents_the_tenet(self):
        readme = (SKILLS / "README.md").read_text(encoding="utf-8")
        self.assertIn("**Observable by default**", readme)
        self.assertIn("## Structured logging standard", readme)
        self.assertIn("`logging check <repo-path> [--base <trunk>]`", readme)


class GitignoreTests(unittest.TestCase):
    def test_pipeline_state_and_worktrees_are_ignored(self):
        lines = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(".sdlc/", lines)
        self.assertIn(".worktrees/", lines)
        self.assertIn("__pycache__/", lines)


if __name__ == "__main__":
    unittest.main()
