# SDLC Skills Workflow

A software development lifecycle, written in markdown for an AI agent to run. Seven stage skills take a Jira ticket from investigation to merge. The `/00-run-sdlc` runner chains them, and a small tested script owns the parts that have exactly one right answer.

## Overview

**Key Principles:**
- **Jira-first**: requirements come from the ticket, and every stage reports back to it, once per stage, with a tagged comment
- **Git-centric**: one feature branch per ticket per repo, cut from the remote trunk, and one PR per repo
- **Quality-focused**: every ticket is investigated, reconciled against its acceptance criteria and reviewed before merge
- **Observable by default**: Every change emits structured logs per [the structured logging standard](../sdlc/standards/structured-logging.md), planned in `01`/`03`, checked in `03`/`04`/`06`, documented in `05`
- **Facts on disk, not in memory**: the pipeline state file records the repos, trunks, branch names and Jira server, so no stage guesses them
- **Honest reporting**: only measured numbers, and no claims about effects nobody checked
- **Automatable**: `/00-run-sdlc` chains the skills with an on-disk state file, stopping before merge by default

The shared rules every skill follows are in [`.claude/sdlc/conventions.md`](../sdlc/conventions.md): shell and tool rules, the exact command shapes, pipeline facts, untrusted input, Jira comment tags, reported numbers and attribution.

---

## The Pipeline

```
/00-run-sdlc SOC-15        # runs 01 → 06, then stops before merge
  01 investigate  →  02 start  →  03 execute  →  04 reconcile  →  05 create PR  →  06 review
/07-complete-task SOC-15   # you merge and close, when ready (or pass --until 07)
```

Every stage runs for every ticket. Depth scales with the ticket: a one-line fix gets a short investigation and a short reconciliation, not a skipped one.

| Stage | Skill | Does | Leaves behind |
| --- | --- | --- | --- |
| 00 | `/00-run-sdlc <KEY>` | Validates args, preflights Jira/GitHub/clean trees, creates the state file, starts `01` | `.sdlc/<KEY>.json` |
| 01 | `/01-investigate-task <KEY>` | Reads the ticket and code, records repos (merge order, trunk, yarn), plans log events, lists decisions | `[sdlc KEY · 01 investigation]` Jira comment |
| 02 | `/02-start-task <KEY> [--worktree]` | Cuts `<prefix><KEY>-<desc>` (`feature/` unless configured, see "Branch naming") from `origin/<trunk>` per in-scope repo (worktree by default under `00`), records `branch`, moves Jira to In Progress | branches/worktrees, `[… 02 started]` |
| 03 | `/03-dev-execute <KEY>` | Plans, implements, tests, runs `logging check`, **commits** | committed branch, clean tree |
| 04 | `/04-reconcile-work <KEY>` | Compares commits with the ticket's tasks and acceptance criteria; decides Ready for PR: Yes / With conditions / No | `[… 04 reconciliation]` |
| 05 | `/05-create-pr <KEY>` | Pushes, opens (or reuses) one PR per repo using the repo's PR template, moves Jira to In Review | PRs, `[… 05 review]` |
| 06 | `/06-pr-review <KEY>` | Independent review (a fresh subagent when available), fixes in-scope findings, gets CI green, marks ready | ✅ summary comment per PR |
| 07 | `/07-complete-task <KEY> [--prune-branches]` | Re-verifies, merges in merge order (stops at the first failure), closes Jira, removes worktrees, fast-forwards the local trunk | merged PRs, `[… 07 done]` |

### Running the pipeline

```bash
/00-run-sdlc SOC-15                      # 01 → 06, then stop before merge
/00-run-sdlc SOC-15 --from 02 --until 03 # Any contiguous range
/00-run-sdlc SOC-15 --until 07           # Full run including merge and Jira "Done"
/00-run-sdlc SOC-15 --no-worktree        # Work in-place instead of a worktree
/00-run-sdlc SOC-15 --resume             # Continue a halted pipeline
/00-run-sdlc SOC-15 --status             # Show pipeline state
/00-run-sdlc SOC-15 --reset              # Discard state and start over
```

**Defaults**: `--from 01`, `--until 06`, worktree mode on (`/02-start-task --worktree`). Stage `07` (merge + Done) only runs when you pass `--until 07`.

**How it works:**
1. Preflight: validates args, fetches the Jira ticket, checks the GitHub MCP is available (if `until ≥ 05`), checks the working tree is clean (if `from ≤ 02`)
2. Runs `sdlc.py state init`, which writes a state file `.sdlc/<JIRA-KEY>.json` (gitignored) with `mode: chained`, the `from`/`until` range, and a status per stage
3. Invokes the first stage. Each stage's closing **"⛔ Stop or Hand Off"** section runs `sdlc.py state advance`, which marks the stage `done` and names the next skill to invoke, or `sdlc.py state halt`, which marks it `failed` and stops the chain
4. When the stage equal to `until` finishes, the pipeline says it is finished and prints the next manual step

**Halt gates** (the chain stops and keeps the state file for `--resume`):

| Stage | Halts when |
| --- | --- |
| 01 | Ticket not found / Atlassian MCP unavailable; no testable acceptance criteria; a decision needs human input; the ticket asks for a forbidden change (CI, permissions, secrets, SDLC files) |
| 02 | Dirty tree, trunk-protection failure, no "In Progress" transition, repos in scope unclear |
| 03 | Ticket not In Progress; a test this branch broke cannot be fixed; `logging check` findings remain; uncommitted changes remain |
| 04 | Report says **Ready for PR: No** ("With conditions" continues, conditions recorded in `notes`) |
| 05 | On trunk branch, GitHub MCP unavailable, push/PR failure |
| 06 | CI cannot be made green, documented blocker (including a pre-existing audit failure), PR already merged |
| 07 | Any pre-merge check fails, merge fails |

**Safety**: chained mode exists only when the state file says so. A skill invoked by hand with no state file (or a stale one) stops exactly as before. A conversation summary is never treated as evidence that the chain should continue. Merging needs either `/07-complete-task` typed by you or `--until 07`.

### Running stages by hand

Each stage also works standalone, in order, with the same `<KEY>`. Without a state file a stage discovers the facts itself: repos from the investigation comment or the folder, the branch from `sdlc.py branch find <repo> <KEY>`, and the trunk from `origin`. It then stops and names the next command instead of chaining.

---

## Install into a project

The skills, the permission hook and the permission rules live in this repo. `install.py` at the repo root wires them into a project. It needs only `python3`.

```bash
# Preview first: prints every change, writes nothing
python3 /path/to/sdlc-markdown/install.py /path/to/your/project --preset node --dry-run

# Install
python3 /path/to/sdlc-markdown/install.py /path/to/your/project --preset node
```

The script does five things:

1. **Links the skills.** Each `.claude/skills/0*` skill is symlinked into the project's `.claude/skills/`, so edits here reach every project at once. Each linked skill is also listed in `.claude/skills/.gitignore` (as `/<name>`, no trailing slash, because git treats a symlink as a file). Skill folders the project owns itself are not ignored.
2. **Links the hook.** `.claude/hooks` is symlinked into the project. If the project already has its own `.claude/hooks` folder, only `approve-readonly-bash.py` is linked into it.
3. **Links the pipeline script.** `.claude/sdlc` (holding `sdlc.py`) is symlinked into the project. See "Pipeline script" below. The hook and script links are listed in `.claude/.gitignore` (`/hooks` and `/sdlc`, or `/hooks/approve-readonly-bash.py` when the project has its own hooks folder, whose hooks stay committed).
4. **Merges the permission rules** from `templates/project-settings.json` into the project's `.claude/settings.json`, plus any `--preset` rules. Commit that file so teammates get the same behaviour.
5. **Updates `.gitignore`** to include `.sdlc/` and `.worktrees/` in the project and in every immediate sub-folder that is a git repo, which covers multi-repo folders.

How the merge treats an existing `settings.json`:

- Missing `allow`, `ask` and `deny` rules are appended. Existing rules are kept as they are, in their original order.
- If one of the template's `ask` rules is also in `allow`, it is removed from `allow`. Those are the force-push and delete rules, and they must always prompt.
- Rules listed under `retired` in the template (or a preset) are removed from `allow`. These are rules an earlier version shipped that the skills no longer use, such as the `gh run …` rules from before the skills went MCP-only. Only exact matches are removed.
- `defaultMode` is set to `acceptEdits` only when the project has no mode yet.
- The PreToolUse Bash hook is registered once. If an older command for it is already registered, it is replaced with the template's, which skips the hook when the script is missing (see "What to commit").
- Every other key is left untouched.
- The previous file is saved next to it as `settings.json.bak-<timestamp>`. Delete the backup once you are happy with the result.

`settings.local.json` is never touched. Keep personal, machine-specific rules there, and keep branch-specific "don't ask again" entries out of the committed file.

#### What to commit

Commit `.claude/settings.json`, `.claude/.gitignore`, `.claude/skills/.gitignore` and the `.gitignore` changes. Do not commit the skill, hook or `sdlc` links: they point at this checkout by absolute path, so they are broken on any other machine. Each person runs `install.py` once to create their own links.

Until someone runs it, they get the normal permission prompts and no SDLC skills; nothing breaks. The registered hook command checks for the script first and does nothing when it is missing. That check matters: running `python3` on a missing file exits with code 2, and a PreToolUse hook that exits with 2 blocks the tool call, so without the check every Bash command would be blocked.

The script is safe to re-run. Run it again after changing the template or a preset to push the new rules out to a project. It only adds rules: a rule you delete from the template must also be deleted from each project by hand.

| Option | Effect |
| --- | --- |
| `--preset NAME` | Also add the tooling rules in `templates/presets/NAME.json`. Repeatable. `node` covers yarn, npx, npm and `docker build`; `react-native` covers read-only `adb` device queries; `python` covers pytest, tox/nox, ruff, mypy/pyright, black/isort, pip, uv and poetry (named tools only, never `python -c` or `uv run *`). |
| `--branch-prefix PREFIX` | Set the ticket branch prefix in `.claude/sdlc-config.json` (see "Branch naming"). `""` gives branches that start with the Jira key. Without it the file is left alone. |
| `--dry-run` | Print what would change and write nothing. |
| `--force` | Repoint skill or hook symlinks that currently point somewhere else. |
| `--no-accept-edits` | Leave `defaultMode` unset, so file edits keep prompting. |

The script never replaces a real file or folder. If the project has its own copy of a skill, or a symlink pointing elsewhere without `--force`, it prints a `CONFLICT` line, carries on with the other steps and exits with code 1. An unreadable `settings.json` is reported the same way and is not overwritten.

To add a preset for another stack, create `templates/presets/<name>.json` with an `allow` list, plus `ask` and `deny` lists if needed, using `node.json` as the model.

Notes:

- File edits stop prompting because of `defaultMode: "acceptEdits"`. The pipeline writes a state file and many source files per run. Git, network and MCP calls follow the permission rules either way.
- The template's MCP rules assume servers named `Atlassian` and `github`, which is how local `.mcp.json` servers are named. A project that uses the claude.ai Atlassian connector instead needs the `mcp__claude_ai_Atlassian_MCP__` prefix in its rules.

### Branch naming

Stage `02` names each ticket's branch `<prefix><KEY>-<short-description>`. The prefix is `feature/` unless the project sets another one in `.claude/sdlc-config.json`:

```json
{ "branch_prefix": "" }
```

| `branch_prefix` | Branch |
| --- | --- |
| missing (default) | `feature/SOC-15-platform-templates-optimization` |
| `""` (e.g. Kordara) | `KOR-15-platform-templates-optimization` |
| `"bugfix/"` | `bugfix/SOC-15-platform-templates-optimization` |

Write it with `install.py <project> --branch-prefix ""`, or by hand, and commit it so every teammate cuts the same names. It sits at the project root (the folder Claude Code starts in), so one file covers every repo in a multi-repo folder. The skills never type the prefix themselves: `sdlc.py branch name` applies it, and `sdlc.py branch find` looks a ticket's branch up by its exact key (`SOC-1` never matches `SOC-12-…`). Projects without the file keep `feature/` branches, so existing installs need no change.

### Verify the install

Hooks and settings load only when a session starts, and only from the folder the session starts in. Restart any session that was already open in the project.

**1. Check the hook is registered (terminal).** Start Claude Code from the project root and run `/hooks`:

```bash
cd /path/to/your/project
claude
```

In the `/hooks` menu, pick **PreToolUse**. There should be an entry with matcher **Bash** and this command:

```
f="${CLAUDE_PROJECT_DIR}/.claude/hooks/approve-readonly-bash.py"; [ ! -f "$f" ] || python3 -I "$f"
```

If the entry is missing, Claude Code did not read the project's `.claude/settings.json`. The usual causes are a session started from a different folder, or a session that was already running when the settings changed. Also check there are no startup warnings about invalid permission rules.

**2. Check the hook approves read-only commands (terminal or VS Code).** The `/hooks` menu may not be available in the VS Code extension, so this check is the one to use there. Open a new session with the project as the workspace and ask Claude to run:

```bash
cd <sub-repo> && git log -3 --oneline | head -3
```

This shape always prompted before the hook. It should now run without asking. A force push such as `git push --force` must still prompt.

**3. Check a real run.** Run `/01-investigate-task <KEY>` on a ticket. Read-only work should produce no prompts. If something still prompts, start the session with `SDLC_HOOK_DEBUG=1` set, and the hook prints why it did not approve each command.

---

## Shell & Tool Conventions

The full rules and the exact command shapes live once, in [`.claude/sdlc/conventions.md`](../sdlc/conventions.md). `install.py` links it into every project along with the pipeline script. Each skill carries a short summary near its top and tells the agent to read that file before its first tool call. The rules exist because Claude Code only auto-approves commands it can prove are read-only, and prompts for anything else:

| Shape | Why it prompts | Use instead |
| --- | --- | --- |
| `cd <repo> && git …` | git after a `cd` into another directory could run that repo's hooks | `git -C <absolute-path> …`, one call per repo |
| `a; b; c` with one non-read-only part | every segment of a compound command must be allowed | split the call, or keep every segment read-only |
| `for r in …; do …; done` | control flow is not analysed | one command per repo per call |
| `python3 -c` / `node -e` | arbitrary code | `jq` |
| `node smoke.js`, `python3 check.py` (ad-hoc script file) | arbitrary code | a test in the repo's suite, run via its test script |
| `cat <<EOF > file`, `echo > file` | writes through the shell | `Write` / `Edit` tools |
| `curl https://…` | network from the shell | `WebFetch` tool |
| odd quoting, `$(…)`, backticks | unparseable or executes | simple single-line commands |

The one exception to "no scripts" is the shipped, tested pipeline script below. It is allow-listed by exact shape.

---

## Pipeline script

`.claude/sdlc/sdlc.py` (stdlib Python, run as `python3 -I .claude/sdlc/sdlc.py …` from the project root) holds the parts of the pipeline that have exactly one correct answer. The agent runs one command and branches on its JSON output instead of working the logic out from prose. Exit codes: `0` ok, `1` refused (see `reason`), `2` usage error.

| Command | Replaces |
| --- | --- |
| `state init <KEY> [--from NN] [--until NN] [--no-worktree] [--check] --jira-server … --cloud-id … [--pr-template …]` | Argument validation, the existing-file refusal, the `--until 07` warning, writing the state file |
| `state status \| resume \| reset <KEY>` | `/00-run-sdlc --status / --resume / --reset` |
| `state locate <KEY> --stage NN` | The ancestor search for the state file (bounded by `$CLAUDE_PROJECT_DIR`) and the chained-mode check |
| `state advance <KEY> NN` | Marking a stage done, starting the next one (`06` hands to `07` only with `--until 07`), the **Finished** announcement |
| `state halt <KEY> NN --reason "…" [--advisory-diff file]` | Marking a stage failed and the **Halted** announcement |
| `state note <KEY> "…"` | Appending to `notes` |
| `logging check <repo-path> [--base <trunk>]` | Spotting unstructured logging by eye: flags `console-call`, `print-call`, `interpolated-message` and `secret-field` in the lines the branch adds, and reports the repo's logger. It diffs against `origin/<trunk>` when that exists |
| `branch prefix` | Reading the project's branch prefix (`feature/` unless `.claude/sdlc-config.json` sets one) |
| `branch name <KEY> "<description>"` | Hand-building `<prefix><KEY>-<kebab-description>` in `02` |
| `branch find <repo-path> <KEY>` | `git branch --list 'feature/<KEY>*'` in the standalone fallbacks; matches `<prefix><KEY>` or `<prefix><KEY>-*` only |
| `announce "<text>"` | Each stage's spoken "finished …" line: macOS `say`, a no-op elsewhere or with `SDLC_NO_SAY=1` |

The script owns `stages`, `current_stage`, `halted`, `completed_at` and `notes`. Skills edit only `repos`, `jira` and `pr_template`, with the `Edit` tool. Set `SDLC_NO_SAY=1` to silence the spoken announcements. Tests: `tests/test_sdlc_cli.py`.

---

## Structured logging standard

Structured logging is a default tenet of this SDLC: the application code the skills change must emit JSON log events with stable `event` names, bound context, correlation IDs and no secrets, so it is ready for log pipelines and OpenTelemetry backends. The rules live in one place, [`.claude/sdlc/standards/structured-logging.md`](../sdlc/standards/structured-logging.md), shipped with the pipeline script, so `install.py` makes it available in every project.

| Stage | What it does with the standard |
| --- | --- |
| `01` | Assesses the existing logger and correlation, and lists planned log events in the report |
| `03` | Designs an Observability plan (event table), implements it, asserts key events in tests, and runs `logging check` (blocking; halts if findings remain) |
| `04` | Runs `logging check` (findings → not ready) and reconciles planned vs emitted events (missing → condition) |
| `05` | Adds an Observability section and checklist item to the PR |
| `06` | Reviews the **Observability (Must Fix)** category, treats secrets in logs as critical, and treats `logging check` findings as a failing check |

Intentional terminal output (CLIs, scripts) is marked `// sdlc-logging: allow` or `# sdlc-logging: allow`.

---

## Permissions

`templates/project-settings.json` has three parts:

- **allow**: read-only commands the built-in set misses (`sed -n`, `jq`, `git show`, `yarn why`, version checks, …), the pipeline script (`python3 -I .claude/sdlc/sdlc.py *`), the git workflow the skills perform (`checkout`, `add`, `commit`, `push`, `worktree`, …), the read and comment/transition MCP tools, and the advisory domains for `WebFetch`.
- **ask**: force pushes, `git reset --hard`, `git branch -D`, `git clean`, `rm -r`. An `ask` rule wins over any `allow` rule and over the hook, so these always prompt.
- **hooks**: `.claude/hooks/approve-readonly-bash.py`, a `PreToolUse` hook that re-parses each Bash command and answers "allow" only when every segment is a read-only command from its allow-list, every `cd`/`git -C` path stays inside the project, and nothing can write or execute. It never denies; when unsure it prints nothing and the normal permission flow decides. Set `SDLC_HOOK_DEBUG=1` to trace its decisions on stderr. Known limit: in plan mode the hook cannot approve calls Claude Code itself does not consider read-only, so `cd … && git log` may still prompt there.

Project-specific tooling rules live in `templates/presets/`, and `install.py` merges both into a project. The hook's tests are in `tests/test_readonly_hook.py` and the installer's are in `tests/test_install.py`. Both run with the rest of the suite.

---

## Tests

The skills are markdown, so the test suite checks their structure rather than running them. It verifies the hand-off chain (each stage names the right next skill, `06` guards the merge behind `--until 07`, `07` invokes nothing), the standalone no-chaining wording, the runner defaults, and that every `/NN-skill` reference resolves to a real skill directory.

```bash
python3 -m unittest discover tests
```

## Prerequisites

- Each repo initialized, with an `origin` remote on GitHub
- Jira (Atlassian) MCP server configured in `.mcp.json`, or the claude.ai Atlassian connector
- GitHub MCP server configured in `.mcp.json` (required from `05` on; the `gh` CLI is never used)
- Clean working trees in the repos a ticket touches
- `install.py` run against the project (skills, hook, pipeline script and permission rules)

---

## Troubleshooting

### "Working directory not clean"
**Solution**: Commit or stash your pending changes yourself before `/02-start-task`. The skills never stash or discard your work.

### "Jira ticket not found"
**Solution**: Verify the ticket key and your Jira access. `00` tries the local Atlassian MCP first, then the claude.ai connector.

### "Tests failing"
**Solution**: `/03-dev-execute` re-runs a failing test once and checks it on the trunk. Only a failure this branch caused blocks; a pre-existing one is recorded in the pipeline `notes`.

### "PR creation failed"
**Solution**: Check that the GitHub MCP server is configured and authenticated, and that the branch was pushed. `/05-create-pr` never falls back to the `gh` CLI.

### "Pipeline halted at 01: decision needs human input"
**Solution**: Answer the decision in the Jira ticket or the investigation comment, then run `/00-run-sdlc <KEY> --resume`.

---

## FAQ

**Q: Do I need to use all 7 skills for every task?**
A: Yes, in order, though depth scales with the ticket. `/00-run-sdlc` runs `01`–`06` for you. You can start later with `--from` when an earlier stage was done by hand.

**Q: Does the chain survive a context compaction?**
A: Yes. `/00-run-sdlc` records chained mode and the current stage in `.sdlc/<JIRA-KEY>.json`. After a compaction the stage re-reads that file and re-verifies its own outputs. A summary saying a step was "pending" is never used as a reason to continue. Tagged Jira comments and the existing-PR check stop a re-run from posting duplicates.

**Q: Will the chain ever merge my PR without asking?**
A: Only if you pass `--until 07`. The default stops after `/06-pr-review` and tells you to run `/07-complete-task` yourself.

**Q: What if I run a skill by hand while a pipeline state file exists?**
A: The skill only hands off if the file says that exact stage is `in_progress`. Otherwise it prints a stale-file warning and stops as usual. Use `/00-run-sdlc <KEY> --status`, `--resume`, or `--reset` to manage the file.

**Q: My repo's trunk is `master`. Does that work?**
A: Yes. `01` records each repo's trunk (`main`, `master` or `trunk`, whichever exists on `origin`), and every command shape uses it.

**Q: Can I use these skills for non-Jira projects?**
A: Skills are Jira-first by design. For non-Jira projects, you'd need to adapt or skip certain steps.

---

## Change Log

### 2026-12-14 - Configurable Branch Prefix
- ✅ The ticket branch prefix is a project setting, `branch_prefix` in `.claude/sdlc-config.json`. Default `feature/`, so existing projects are unchanged. `""` gives Kordara-style `<KEY>-<desc>` branches
- ✅ Added `sdlc.py branch prefix|name|find`. `02` names branches with `branch name`, and the standalone fallbacks in `02`, `04`, `05` and `07` find them with `branch find`, which matches the key exactly (the old `'feature/SOC-1*'` glob also matched `SOC-12`)
- ✅ Added `install.py --branch-prefix`

### 2026-11-21 - Critical Review Fixes
- ✅ Shared rules moved into one file, `.claude/sdlc/conventions.md`. Each skill now has a short summary plus a "Read it first" instruction instead of a 28-line copy
- ✅ The state file's `repos` entries record `trunk` and `branch` and are kept in merge order. The command shapes use `<trunk>`/`<branch>`, so `master` repos and `feature/<KEY>-<desc>` branches work. PR lookup uses the exact `head` branch
- ✅ `sdlc.py logging check` prefers `origin/<base>`, so a stale local trunk no longer flags other people's lines. Added `sdlc.py announce`, so stages no longer call `say` directly
- ✅ `01` halts on untestable tickets and on decisions that need a human. `02` cuts branches with `git -C` (no `cd`) and dropped the keyword heuristic. `03` commits its work, and only failures the branch caused block. `04` has an explicit readiness rule and counts instead of invented percentages. `05` reuses existing PRs and the repo's PR template. `06` reviews in a fresh subagent, with fixes limited to code the PR changes. `07` merges in order and stops at the first failure, makes no deployment claims, and rolls back via a revert PR
- ✅ Jira comments carry `[sdlc <KEY> · NN kind]` tags, so re-runs don't duplicate them. The `03` milestone comments are gone
- ✅ Investigation and reconciliation are mandatory everywhere; the contradictory "optional/skip" guidance is gone. The generic teaching sections were removed from the skills

### 2026-11-21 - Structured Logging Tenet
- ✅ Added `.claude/sdlc/standards/structured-logging.md`: reuse-first logger rule, defaults per stack (pino, react-native-logs, structlog), required fields, levels, what must be logged, redaction, OpenTelemetry alignment, testing
- ✅ Added `sdlc.py logging check`, which flags unstructured log calls in a branch's added lines and detects the repo's logger
- ✅ `01` plans log events, `03` implements and gates on the check, `04` reconciles planned vs emitted events, `05` documents them in the PR, `06` reviews an Observability (Must Fix) category
- ✅ Tests in `tests/test_sdlc_cli.py`, `tests/test_skill_contracts.py` and `tests/test_install.py`

### 2026-11-20 - Pipeline Script (state machine)
- ✅ Added `.claude/sdlc/sdlc.py` with `state init/status/resume/reset/locate/advance/halt/note`. The agent no longer hand-edits stage bookkeeping, works out the next skill, or writes timestamps
- ✅ Every stage's "Stop or Hand Off" section and the `/00-run-sdlc` steps now call the script; the standalone NO AUTO-CHAINING rules are unchanged
- ✅ `install.py` links `.claude/sdlc`; the template allow-lists the script and retires `rm .sdlc/*`
- ✅ Added `tests/test_sdlc_cli.py`

### 2026-11-17 - Fewer Permission Prompts
- ✅ Added `.claude/hooks/approve-readonly-bash.py`, a PreToolUse hook that auto-approves provably read-only Bash (covers `cd <repo> && git log`, loops, odd quoting) and `tests/test_readonly_hook.py`
- ✅ Added `templates/project-settings.json` with generic allow/ask rules and the hook registration; documented "Install into a project"
- ✅ Added `install.py`, which links the skills and hook, merges the permission rules into a project's `settings.json` with a backup, and updates `.gitignore` in every sub-repo. Re-runnable, with `--dry-run`, `--preset`, `--force` and `--no-accept-edits`
- ✅ Added `templates/presets/node.json` for Node/Yarn tooling rules, and `tests/test_install.py`
- ✅ Added `templates/presets/python.json` for pytest, ruff, mypy, pip, uv and poetry rules
- ✅ `install.py` now writes `.claude/skills/.gitignore` listing each linked skill, so the symlinks are not committed
- ✅ `install.py` writes `.claude/.gitignore` for the hook and `sdlc` links, and the hook command now skips when the script is missing (before, a missing script made every Bash call blocked); old registrations are upgraded in place
- ✅ Added a "Shell & Tool Conventions" block to every skill (`git -C` not `cd && git`, `jq` not inline scripts, `Write`/`Edit` for files, `WebFetch` for advisories)
- ✅ Bounded the state-file search at the project root; state file written and updated with `Write`/`Edit`; reconciliation report moves to the scratchpad
- ✅ Added `__pycache__/` to `.gitignore`

### 2026-11-16 - Automated Chaining
- ✅ Added `/00-run-sdlc` runner with `--from`, `--until`, `--no-worktree`, `--resume`, `--reset`, `--status` (worktree mode is the default)
- ✅ Added `tests/test_skill_contracts.py` to guard the chaining invariants (`python3 -m unittest discover tests`)
- ✅ Replaced each skill's "Stop Here" block with "Stop or Hand Off", driven by `.sdlc/<JIRA-KEY>.json`
- ✅ Default run stops before merge; `--until 07` opts into merge + Jira "Done"
- ✅ Added `.sdlc/` to `.gitignore`

### 2026-01-08 - Initial Workflow
- ✅ Jira-first `/03-dev-execute`, ADR templates, integration-testing guidance, reconciliation report
