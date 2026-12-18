#!/usr/bin/env python3
"""Deterministic helpers for the SDLC skills.

The skills are markdown run by an AI agent. Anything with exactly one correct
answer lives here instead, so the agent runs one command and branches on its
JSON output rather than re-deriving the logic from prose every time.

Run it from the project root (the directory the Claude session started in):

    python3 -I .claude/sdlc/sdlc.py state init SOC-15 --jira-server mcp__Atlassian__ --cloud-id <id>
    python3 -I .claude/sdlc/sdlc.py state locate SOC-15 --stage 03
    python3 -I .claude/sdlc/sdlc.py state advance SOC-15 03
    python3 -I .claude/sdlc/sdlc.py state halt SOC-15 03 --reason "2 tests still failing"
    python3 -I .claude/sdlc/sdlc.py logging check ./api --base main
    python3 -I .claude/sdlc/sdlc.py announce "finished executing the task SOC-15"
    python3 -I .claude/sdlc/sdlc.py branch name SOC-15 "Platform templates optimization"
    python3 -I .claude/sdlc/sdlc.py branch find ./api SOC-15

``branch`` names and finds the ticket's branch, ``<prefix><JIRA-KEY>-<slug>``.
The prefix comes from ``branch_prefix`` in the project's
``.claude/sdlc-config.json`` (found like the state file) and defaults to
``feature/``; ``""`` gives branches that start with the Jira key.

``logging check`` flags unstructured log calls in the lines a branch adds to an
application repo (see ``.claude/sdlc/standards/structured-logging.md``).

``state`` owns the pipeline state file ``.sdlc/<JIRA-KEY>.json``: creating it,
validating chained mode, advancing or halting a stage, and the Finished /
Halted announcements. The agent never edits ``stages``, ``current_stage``,
``halted``, ``completed_at`` or ``notes`` by hand.

Output contract: one JSON object on stdout.
  exit 0  ok (``locate`` also exits 0 for standalone mode; read ``mode``)
  exit 1  refused or gate failed; ``reason`` says why
  exit 2  usage error (argparse)

Stdlib only; safe to run with ``python3 -I``. Set ``SDLC_NO_SAY=1`` to skip the
spoken ``say`` announcements (tests do).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

STAGES = {
    "01": "01-investigate-task",
    "02": "02-start-task",
    "03": "03-dev-execute",
    "04": "04-reconcile-work",
    "05": "05-create-pr",
    "06": "06-pr-review",
    "07": "07-complete-task",
}
ORDER = list(STAGES)
STATE_DIR = ".sdlc"
JIRA_SERVERS = ("mcp__Atlassian__", "mcp__claude_ai_Atlassian_MCP__")
KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*-[0-9]+$")
UNTIL_07_WARNING = (
    '⚠️  --until 07 will MERGE the pull request(s) and transition the Jira ticket to "Done" without pausing.'
)


class Refused(Exception):
    """A request the state machine will not carry out (exit 1)."""

    def __init__(self, reason: str, **extra) -> None:
        super().__init__(reason)
        self.payload = {"ok": False, "reason": reason, **extra}


# -- helpers ----------------------------------------------------------------


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def emit(payload: dict, code: int = 0) -> int:
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return code


def announce(text: str) -> None:
    """Speak ``text`` with macOS ``say``; silently skip where unavailable."""
    if os.environ.get("SDLC_NO_SAY") == "1":
        return
    try:
        subprocess.run(["say", text], check=False, timeout=30,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


def one_line(text: str) -> str:
    return " ".join(text.split())


def search_dirs(start: Path) -> Iterator[Path]:
    """``start`` and its ancestors, never above the project root.

    The bound is ``$CLAUDE_PROJECT_DIR`` when ``start`` is inside it, else the
    user's home directory, so an unrelated pipeline elsewhere is never found.
    """
    start = start.resolve()
    bound = None
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if project:
        candidate = Path(project).resolve()
        if start == candidate or candidate in start.parents:
            bound = candidate
    if bound is None:
        home = Path.home().resolve()
        bound = home if (start == home or home in start.parents) else Path(start.anchor)
    current = start
    while True:
        yield current
        if current == bound or current.parent == current:
            return
        current = current.parent


def find_state(key: str, start: Optional[Path] = None) -> Optional[Path]:
    for directory in search_dirs(start or Path.cwd()):
        path = directory / STATE_DIR / f"{key}.json"
        if path.is_file():
            return path
    return None


def load(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("top level is not an object")
    return data


def save(path: Path, state: dict) -> None:
    """Write atomically so an interrupted run never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def check_key(key: str) -> None:
    if not KEY_RE.match(key):
        raise Refused(f"'{key}' is not a Jira key like SOC-15")


def stage_call(state: dict, num: str) -> dict:
    """The exact Skill tool call that runs stage ``num``."""
    args = state["jira_key"]
    if num == "02" and state.get("worktree"):
        args += " --worktree"
    return {"stage": num, "skill": STAGES[num], "args": args}


def summary_table(state: dict) -> str:
    rows = ["| Stage | Skill | Status |", "| ----- | ----- | ------ |"]
    for num in ORDER:
        status = state.get("stages", {}).get(num, {}).get("status", "?")
        rows.append(f"| {num} | /{STAGES[num]} | {status} |")
    return "\n".join(rows)


def open_chained(key: str, stage: Optional[str]) -> Tuple[Path, dict, Optional[str]]:
    """Locate and validate the state file.

    Returns ``(path, state, problem)``; ``problem`` is None when the file puts
    this invocation in chained mode (and, if ``stage`` is given, that stage is
    ``in_progress``). Raises Refused when there is no usable file at all.
    """
    path = find_state(key)
    if path is None:
        raise Refused(f"no state file .sdlc/{key}.json in this directory or its ancestors")
    try:
        state = load(path)
    except (OSError, ValueError) as exc:
        raise Refused(f"{path}: unreadable state file ({exc})", file=str(path))
    if state.get("jira_key") != key:
        return path, state, f"{path}: jira_key is {state.get('jira_key')!r}, not {key!r}"
    if state.get("mode") != "chained":
        return path, state, f"{path}: mode is {state.get('mode')!r}, not 'chained'"
    if stage is not None:
        status = state.get("stages", {}).get(stage, {}).get("status")
        if status != "in_progress":
            return path, state, f"{path}: stage {stage} is {status!r}, not 'in_progress'"
    return path, state, None


def finish(path: Path, state: dict) -> dict:
    key, until = state["jira_key"], state["until"]
    state["current_stage"] = None
    state["completed_at"] = now()
    save(path, state)
    announce(f"finished the SDLC pipeline for {key}")
    if until == "07":
        next_step = f"Pipeline finished. PR merged and {key} is Done."
    else:
        nxt = stage_call(state, ORDER[ORDER.index(until) + 1])
        what = "before merge" if until == "06" else f"after stage {until}"
        next_step = f"Pipeline finished {what}. When you are ready:\n  /{nxt['skill']} {nxt['args']}"
    return {
        "ok": True,
        "finished": True,
        "file": str(path),
        "message": f"{summary_table(state)}\n\n{next_step}",
    }


# -- state subcommands ------------------------------------------------------


def cmd_init(args: argparse.Namespace) -> int:
    key = args.jira_key
    check_key(key)
    first, last = args.from_stage, args.until
    if ORDER.index(first) > ORDER.index(last):
        raise Refused(f"--from {first} is after --until {last}")
    path = Path.cwd() / STATE_DIR / f"{key}.json"
    if path.exists():
        try:
            existing = load(path)
        except (OSError, ValueError):
            existing = {}
        current = existing.get("current_stage")
        raise Refused(
            "a pipeline state file already exists; refusing to start over it",
            file=str(path),
            current_stage=current,
            status=existing.get("stages", {}).get(current or "", {}).get("status"),
            halted=existing.get("halted"),
            options=[f"/00-run-sdlc {key} --resume", f"/00-run-sdlc {key} --reset", f"/00-run-sdlc {key} --status"],
        )
    warning = UNTIL_07_WARNING if last == "07" else None
    if args.check:
        return emit({"ok": True, "check": True, "file": str(path), "warning": warning})
    if not args.jira_server or not args.cloud_id:
        raise Refused("--jira-server and --cloud-id are required (from the preflight Jira lookup)")

    started = now()
    first_i, last_i = ORDER.index(first), ORDER.index(last)
    stages = {}
    for i, num in enumerate(ORDER):
        if i < first_i or i > last_i:
            stages[num] = {"status": "skipped"}
        elif num == first:
            stages[num] = {"status": "in_progress", "started_at": started}
        else:
            stages[num] = {"status": "pending"}
    state = {
        "jira_key": key,
        "mode": "chained",
        "from": first,
        "until": last,
        "worktree": not args.no_worktree,
        "pipeline_root": str(Path.cwd().resolve()),
        "started_at": started,
        "jira": {"server_prefix": args.jira_server, "cloud_id": args.cloud_id, "review_transition": None},
        "pr_template": args.pr_template,
        "repos": [],
        "current_stage": first,
        "stages": stages,
        "halted": None,
        "completed_at": None,
        "notes": [],
    }
    save(path, state)
    return emit({"ok": True, "file": str(path), "warning": warning, "next": stage_call(state, first)})


def cmd_status(args: argparse.Namespace) -> int:
    check_key(args.jira_key)
    path = find_state(args.jira_key)
    if path is None:
        raise Refused(f"no state file .sdlc/{args.jira_key}.json")
    state = load(path)
    current = state.get("current_stage")
    halted = state.get("halted")
    if halted:
        summary = f"halted at stage {halted.get('stage')}: {halted.get('reason')}"
    elif current:
        summary = f"stage {current} ({STAGES.get(current, '?')}) is {state['stages'][current]['status']}"
    else:
        summary = f"finished at {state.get('completed_at')}"
    return emit({"ok": True, "file": str(path), "summary": summary,
                 "table": summary_table(state), "state": state})


def cmd_resume(args: argparse.Namespace) -> int:
    key = args.jira_key
    check_key(key)
    path, state, problem = open_chained(key, None)
    if problem:
        raise Refused(problem, file=str(path))
    span = ORDER[ORDER.index(state["from"]): ORDER.index(state["until"]) + 1]
    todo = [n for n in span if state["stages"][n]["status"] not in ("done", "skipped")]
    if not todo:
        return emit({"ok": True, "finished": True, "file": str(path),
                     "message": f"Nothing to resume: every stage {span[0]}–{span[-1]} is done.\n\n{summary_table(state)}"})
    num = todo[0]
    entry = state["stages"][num]
    entry["status"] = "in_progress"
    entry["started_at"] = now()
    entry.pop("finished_at", None)
    state["current_stage"] = num
    state["halted"] = None
    state["completed_at"] = None
    save(path, state)
    return emit({"ok": True, "file": str(path), "next": stage_call(state, num)})


def cmd_reset(args: argparse.Namespace) -> int:
    check_key(args.jira_key)
    path = Path.cwd() / STATE_DIR / f"{args.jira_key}.json"
    existed = path.is_file()
    if existed:
        path.unlink()
    return emit({"ok": True, "file": str(path), "removed": existed})


def cmd_locate(args: argparse.Namespace) -> int:
    key, stage = args.jira_key, args.stage
    check_key(key)
    try:
        path, state, problem = open_chained(key, stage)
    except Refused as exc:
        return emit({"ok": True, "mode": "standalone", "reason": exc.payload["reason"],
                     "file": exc.payload.get("file")})
    if problem:
        return emit({"ok": True, "mode": "standalone", "reason": problem, "file": str(path), "stale": True})
    return emit({"ok": True, "mode": "chained", "file": str(path), "stage": stage,
                 "until": state["until"], "worktree": state.get("worktree"),
                 "jira": state.get("jira"), "repos": state.get("repos"),
                 "pr_template": state.get("pr_template")})


def cmd_advance(args: argparse.Namespace) -> int:
    key, num = args.jira_key, args.stage
    check_key(key)
    path, state, problem = open_chained(key, num)
    if problem:
        # Re-running advance after a compaction must not skip a stage: if this
        # stage is already done and the next one is running, repeat the answer.
        stages = state.get("stages", {})
        i = ORDER.index(num)
        nxt = ORDER[i + 1] if i + 1 < len(ORDER) else None
        if (state.get("jira_key") == key and state.get("mode") == "chained"
                and stages.get(num, {}).get("status") == "done"
                and nxt and state.get("current_stage") == nxt
                and stages.get(nxt, {}).get("status") == "in_progress"):
            return emit({"ok": True, "already_advanced": True, "file": str(path), "next": stage_call(state, nxt)})
        raise Refused(problem, file=str(path))
    entry = state["stages"][num]
    entry["status"] = "done"
    entry["finished_at"] = now()
    if num == state["until"]:
        return emit(finish(path, state))
    nxt = ORDER[ORDER.index(num) + 1]
    state["stages"][nxt].update({"status": "in_progress", "started_at": now()})
    state["current_stage"] = nxt
    save(path, state)
    return emit({"ok": True, "file": str(path), "next": stage_call(state, nxt)})


def load_advisory_diff(file: str) -> dict:
    try:
        with open(file, encoding="utf-8") as fh:
            diff = json.load(fh)
    except (OSError, ValueError) as exc:
        raise Refused(f"--advisory-diff {file}: {exc}")
    if not isinstance(diff, dict) or not diff:
        raise Refused("--advisory-diff must map repo names to {new, fixed, unchanged}")
    for repo, sets in diff.items():
        if not isinstance(sets, dict) or any(not isinstance(sets.get(k), list) for k in ("new", "fixed", "unchanged")):
            raise Refused(f"--advisory-diff: {repo!r} needs list values for new, fixed and unchanged")
    return diff


def cmd_halt(args: argparse.Namespace) -> int:
    key, num = args.jira_key, args.stage
    check_key(key)
    reason = one_line(args.reason)
    if not reason:
        raise Refused("--reason must not be empty")
    diff = load_advisory_diff(args.advisory_diff) if args.advisory_diff else None
    path, state, problem = open_chained(key, None)
    if problem:
        raise Refused(problem, file=str(path))
    status = state["stages"].get(num, {}).get("status")
    if status not in ("in_progress", "failed"):
        raise Refused(f"stage {num} is {status!r}; only a running stage can halt", file=str(path))
    state["stages"][num]["status"] = "failed"
    state["stages"][num]["finished_at"] = now()
    state["current_stage"] = num
    state["halted"] = {"stage": num, "reason": reason, "at": now()}
    if diff is not None:
        state["halted"]["advisory_diff"] = diff
    save(path, state)
    announce(f"the SDLC pipeline halted at stage {num} for {key}")
    message = (f"Pipeline halted at stage {num} (/{STAGES[num]}): {reason}\n\n"
               f"Fix the issue, then continue with:\n  /00-run-sdlc {key} --resume")
    return emit({"ok": True, "halted": True, "file": str(path), "message": message})


def cmd_note(args: argparse.Namespace) -> int:
    key = args.jira_key
    check_key(key)
    text = one_line(args.text)
    if not text:
        raise Refused("note text must not be empty")
    path, state, problem = open_chained(key, None)
    if problem:
        raise Refused(problem, file=str(path))
    state.setdefault("notes", []).append(text)
    save(path, state)
    return emit({"ok": True, "file": str(path), "notes": state["notes"]})


# -- logging subcommands ----------------------------------------------------
#
# Enforces the deterministic part of .claude/sdlc/standards/structured-logging.md
# on the lines a branch adds to an application repo.

JS_EXTS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}
PY_EXTS = {".py"}
TEST_PATH_RE = re.compile(
    r"(^|/)(__tests__|__mocks__|tests?|e2e|spec)/"
    r"|\.(test|spec|e2e)\.[cm]?[jt]sx?$"
    r"|(^|/)test_[^/]*\.py$|_test\.py$|(^|/)conftest\.py$"
)
ALLOW_MARKER = "sdlc-logging: allow"
CONSOLE_RE = re.compile(r"\bconsole\.(log|info|warn|error|debug)\s*\(")
PRINT_RE = re.compile(r"(?<![\w.])print\s*\(")
LOG_LEVELS = "trace|debug|info|warn|warning|error|exception|critical|fatal"
LOGGER_CALL_RE = re.compile(
    r"\b(?:[A-Za-z_$][\w$]*\.)?(?:logger|log|logging|LOGGER|LOG|[a-z][\w$]*Logger)\."
    rf"(?:{LOG_LEVELS})\s*\((?P<args>.*)$"
)
INTERPOLATION_RES = (
    re.compile(r"`[^`]*\$\{"),                     # JS template literal with ${...}
    re.compile(r"(?<![\w])(?:[rRbB]?[fF]|[fF][rR])[\"']"),  # Python f-string
    re.compile(r"\.format\s*\("),                  # str.format
    re.compile(r"[\"']\s*%\s*[\w(\[{]"),           # "..." % value
    re.compile(r"[\"'`]\s*\+|\+\s*[\"'`]"),        # string concatenation
)
STRING_LITERAL_RE = re.compile(r"`(?:\\.|[^`\\])*`|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'")
SECRET_WORDS = (r"(?:password|passwd|secret|client_?secret|[a-z_]*token|authorization"
                r"|api_?key|apikey|private_?key|cookie)")
SECRET_RE = re.compile(rf"\b{SECRET_WORDS}\b", re.IGNORECASE)
SECRET_KEY_RE = re.compile(rf"[\"'`]{SECRET_WORDS}[\"'`]\s*:", re.IGNORECASE)
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
JS_LOGGERS = ("pino", "winston", "bunyan", "react-native-logs", "loglevel", "consola", "log4js", "roarr", "tslog")
PY_LOGGERS = ("structlog", "loguru", "python-json-logger")


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise Refused(f"git {' '.join(args)} failed: {one_line(proc.stderr) or proc.returncode}")
    return proc.stdout


def added_lines(repo: Path, base: str) -> Iterator[Tuple[str, int, str]]:
    """``(path, line_number, text)`` for every line added since ``base``.

    Compares the merge base of ``base`` and HEAD with the working tree, so
    committed and uncommitted changes are both covered; untracked files count
    as wholly added.
    """
    merge_base = git(repo, "merge-base", base, "HEAD").strip()
    diff = git(repo, "diff", "--unified=0", "--no-color", "--no-ext-diff", "--no-renames", merge_base)
    path, line_no = None, 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            target = raw[4:]
            path = target[2:] if target.startswith("b/") else None
        elif raw.startswith("@@"):
            match = HUNK_RE.match(raw)
            line_no = int(match.group(1)) if match else 0
        elif raw.startswith("+") and path is not None:
            yield path, line_no, raw[1:]
            line_no += 1
    for name in git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
        if not name or Path(name).suffix not in JS_EXTS | PY_EXTS:
            continue
        try:
            text = (repo / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            yield name, i, line


def scan_line(lang: str, text: str) -> List[str]:
    """The logging rules ``text`` breaks (see the standard's "The Check")."""
    rules = []
    if lang == "js" and CONSOLE_RE.search(text):
        rules.append("console-call")
    if lang == "py" and PRINT_RE.search(text):
        rules.append("print-call")
    call = LOGGER_CALL_RE.search(text)
    if call:
        args = call.group("args")
        if any(rx.search(args) for rx in INTERPOLATION_RES):
            rules.append("interpolated-message")
        # Bare identifiers and keyword args outside string literals, or quoted
        # dict keys ({'token': ...}); message text such as 'Token refreshed' is fine.
        if SECRET_RE.search(STRING_LITERAL_RE.sub("''", args)) or SECRET_KEY_RE.search(args):
            rules.append("secret-field")
    return rules


def detect_logger(repo: Path) -> Optional[dict]:
    pkg = repo / "package.json"
    if pkg.is_file():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        deps = {}
        for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
            if isinstance(data.get(section), dict):
                deps.update(data[section])
        for name in JS_LOGGERS:
            if name in deps:
                return {"name": name, "source": "package.json"}
    for manifest in [repo / "pyproject.toml", *sorted(repo.glob("requirements*.txt"))]:
        if not manifest.is_file():
            continue
        text = manifest.read_text(encoding="utf-8", errors="replace")
        for name in PY_LOGGERS:
            if re.search(rf"(?im)^\s*[\"']?{re.escape(name)}\b", text):
                return {"name": name, "source": manifest.name}
    return None


def cmd_announce(args: argparse.Namespace) -> int:
    text = one_line(args.text)
    if not text:
        raise Refused("announce needs non-empty text")
    announce(text)
    return emit({"ok": True, "message": text})


def resolve_base(repo: Path, base: str) -> str:
    """The ref to diff against: ``origin/<base>`` when it exists, else ``base``.

    A local trunk branch goes stale in worktree mode and after a branch merges
    ``origin/<trunk>`` in; diffing against the stale ref would scan every line
    other people merged since. The remote-tracking ref is what the PR targets.
    """
    candidates = [base] if "/" in base else [f"origin/{base}", base]
    for ref in candidates:
        try:
            git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
            return ref
        except Refused:
            continue
    raise Refused(f"--base {base!r} is not a branch or commit in {repo}", repo=str(repo))


def cmd_logging_check(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        raise Refused(f"{args.repo}: not a directory")
    repo = Path(git(repo, "rev-parse", "--show-toplevel").strip())
    base = resolve_base(repo, args.base)
    findings, files = [], set()
    for path, line_no, text in added_lines(repo, base):
        suffix = Path(path).suffix
        lang = "js" if suffix in JS_EXTS else "py" if suffix in PY_EXTS else None
        if lang is None or TEST_PATH_RE.search(path):
            continue
        files.add(path)
        if ALLOW_MARKER in text:
            continue
        for rule in scan_line(lang, text):
            findings.append({"file": path, "line": line_no, "rule": rule, "text": text.strip()[:200]})
    counts: dict = {}
    for finding in findings:
        counts[finding["rule"]] = counts.get(finding["rule"], 0) + 1
    payload = {"ok": not findings, "repo": str(repo), "base": base,
               "logger": detect_logger(repo), "files_scanned": len(files),
               "findings": findings, "counts": counts,
               "standard": ".claude/sdlc/standards/structured-logging.md"}
    if findings:
        payload["reason"] = (f"{len(findings)} structured-logging finding(s) in added lines; "
                             "fix them per the standard or mark intentional terminal output "
                             f"with '{ALLOW_MARKER}'")
        return emit(payload, 1)
    return emit(payload)


# -- branch naming ------------------------------------------------------------
#
# The ticket's branch is ``<prefix><JIRA-KEY>-<slug>``. The prefix is a project
# setting in ``.claude/sdlc-config.json`` (``{"branch_prefix": ""}`` for repos
# whose branches start with the key); without one it is ``feature/``.

CONFIG_FILE = Path(".claude") / "sdlc-config.json"
DEFAULT_BRANCH_PREFIX = "feature/"
PREFIX_SEGMENT = r"[A-Za-z0-9_][A-Za-z0-9._-]*"
PREFIX_RE = re.compile(rf"^(?:{PREFIX_SEGMENT}(?:/{PREFIX_SEGMENT})*/?)?$")
SLUG_MAX = 50


def valid_prefix(prefix: object) -> bool:
    """``""`` or ``/``-separated ref-safe segments, optionally ending in ``/``."""
    return (isinstance(prefix, str) and ".." not in prefix and not prefix.endswith(".")
            and PREFIX_RE.match(prefix) is not None)


def find_config(start: Optional[Path] = None) -> Optional[Path]:
    for directory in search_dirs(start or Path.cwd()):
        path = directory / CONFIG_FILE
        if path.is_file():
            return path
    return None


def branch_prefix(start: Optional[Path] = None) -> Tuple[str, Optional[Path]]:
    """The configured branch prefix and the config file it came from."""
    path = find_config(start)
    if path is None:
        return DEFAULT_BRANCH_PREFIX, None
    try:
        config = load(path)
    except (OSError, ValueError) as exc:
        raise Refused(f"{path}: not a JSON object ({one_line(str(exc))})", config=str(path))
    prefix = config.get("branch_prefix", DEFAULT_BRANCH_PREFIX)
    if not valid_prefix(prefix):
        raise Refused(f"{path}: branch_prefix {prefix!r} is not a valid branch name prefix "
                      "(letters, digits, '.', '_', '-' and '/' separators; use \"\" for none)",
                      config=str(path))
    return prefix, path


def slugify(text: str) -> str:
    """Kebab-case ``text``, cut on a word boundary at ``SLUG_MAX`` characters."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if len(slug) > SLUG_MAX:
        cut = slug[:SLUG_MAX + 1]
        slug = cut[:cut.rfind("-")] if "-" in cut else slug[:SLUG_MAX]
    return slug.strip("-")


def cmd_branch_prefix(args: argparse.Namespace) -> int:
    prefix, path = branch_prefix()
    return emit({"ok": True, "prefix": prefix, "config": str(path) if path else None})


def cmd_branch_name(args: argparse.Namespace) -> int:
    check_key(args.jira_key)
    slug = slugify(args.description)
    if not slug:
        raise Refused("the description has no letters or digits to name the branch with")
    prefix, path = branch_prefix()
    return emit({"ok": True, "branch": f"{prefix}{args.jira_key}-{slug}", "prefix": prefix,
                 "config": str(path) if path else None})


def cmd_branch_find(args: argparse.Namespace) -> int:
    """Local branches for the ticket: ``<prefix><KEY>`` or ``<prefix><KEY>-*``.

    The ``-`` matters: ``SOC-1*`` would also match ``SOC-12-…``.
    """
    check_key(args.jira_key)
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        raise Refused(f"{args.repo}: not a directory")
    prefix, path = branch_prefix()
    exact = f"{prefix}{args.jira_key}"
    out = git(repo, "branch", "--list", "--format=%(refname:short)", exact, f"{exact}-*")
    branches = sorted({line.strip() for line in out.splitlines() if line.strip()})
    return emit({"ok": True, "repo": str(repo), "branches": branches, "prefix": prefix,
                 "config": str(path) if path else None})


# -- CLI --------------------------------------------------------------------


def stage_arg(value: str) -> str:
    value = value.zfill(2)
    if value not in STAGES:
        raise argparse.ArgumentTypeError(f"stage must be one of {', '.join(ORDER)}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sdlc.py", description="Deterministic helpers for the SDLC skills.")
    groups = parser.add_subparsers(dest="group", required=True)

    state = groups.add_parser("state", help="pipeline state file .sdlc/<JIRA-KEY>.json")
    sub = state.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="validate arguments and create a new pipeline")
    p.add_argument("jira_key")
    p.add_argument("--from", dest="from_stage", type=stage_arg, default="01")
    p.add_argument("--until", type=stage_arg, default="06")
    p.add_argument("--no-worktree", action="store_true")
    p.add_argument("--jira-server", choices=JIRA_SERVERS)
    p.add_argument("--cloud-id")
    p.add_argument("--pr-template", default=None, help="path of the PR template, if any")
    p.add_argument("--check", action="store_true", help="validate only; write nothing")
    p.set_defaults(func=cmd_init)

    for name, func, text in (("status", cmd_status, "print the state and a one-line summary"),
                             ("resume", cmd_resume, "restart the first unfinished stage"),
                             ("reset", cmd_reset, "delete the state file")):
        p = sub.add_parser(name, help=text)
        p.add_argument("jira_key")
        p.set_defaults(func=func)

    p = sub.add_parser("locate", help="find the state file and decide chained vs standalone mode")
    p.add_argument("jira_key")
    p.add_argument("--stage", type=stage_arg, required=True)
    p.set_defaults(func=cmd_locate)

    p = sub.add_parser("advance", help="mark a stage done and name the next skill to invoke")
    p.add_argument("jira_key")
    p.add_argument("stage", type=stage_arg)
    p.set_defaults(func=cmd_advance)

    p = sub.add_parser("halt", help="mark a stage failed and stop the pipeline")
    p.add_argument("jira_key")
    p.add_argument("stage", type=stage_arg)
    p.add_argument("--reason", required=True)
    p.add_argument("--advisory-diff", help="JSON file: {repo: {new: [], fixed: [], unchanged: []}}")
    p.set_defaults(func=cmd_halt)

    p = sub.add_parser("note", help="append a non-blocking observation to notes")
    p.add_argument("jira_key")
    p.add_argument("text")
    p.set_defaults(func=cmd_note)

    p = groups.add_parser("announce", help="speak a stage announcement (macOS say; no-op elsewhere or with SDLC_NO_SAY=1)")
    p.add_argument("text")
    p.set_defaults(func=cmd_announce)

    logging_group = groups.add_parser("logging", help="structured-logging checks on application repos")
    sub = logging_group.add_subparsers(dest="command", required=True)
    p = sub.add_parser("check", help="flag unstructured log calls in the lines a branch adds")
    p.add_argument("repo", help="path of the application git repo")
    p.add_argument("--base", default="main",
                   help="trunk the change is compared against; origin/<base> is preferred when it exists (default: main)")
    p.set_defaults(func=cmd_logging_check)

    branch_group = groups.add_parser("branch", help="the ticket's branch name (prefix from .claude/sdlc-config.json)")
    sub = branch_group.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prefix", help="print the configured branch prefix (default feature/)")
    p.set_defaults(func=cmd_branch_prefix)
    p = sub.add_parser("name", help="print the branch name for a ticket: <prefix><KEY>-<slug>")
    p.add_argument("jira_key")
    p.add_argument("description", help="short description, turned into a kebab-case slug")
    p.set_defaults(func=cmd_branch_name)
    p = sub.add_parser("find", help="list a repo's local branches for a ticket")
    p.add_argument("repo", help="path of the git repo or worktree")
    p.add_argument("jira_key")
    p.set_defaults(func=cmd_branch_find)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Refused as exc:
        return emit(exc.payload, 1)


if __name__ == "__main__":
    sys.exit(main())
