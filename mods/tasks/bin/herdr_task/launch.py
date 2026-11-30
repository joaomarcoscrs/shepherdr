"""Starting agents: their argv, labels, brief, tab and coordinator.

The launch allow-list ("an agent's own herdr-task commands never ask": OWN, own_rules, own_argv,
cmd_allow) is the one place an agent's launch is given commands it may run without asking; allow
another command (herdr-secret's, say) there."""

import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import time

from .base import ASK_HOME, ENTRY, Fail, git, guard, hc_json, now, run, WORKTREES
from .settings import AGENTS, agent_key, ASSISTANT_TEMPLATES, keep_delivery, trust_roots, bare, BRANCH_PATTERN, branch_pattern_problem, keep_review, notes, notes_part, review_limits, settings_block, settings_for
from .templates import instructions
from .agents import agent_running, detail, HELPER_ROLES, LINE_MAX, live_agents, SUMMARY_MAX
from .github import finish, remote_of
from .browsers import browser_line, browser_path
from .shared import ALLOW as SHARED_ALLOW, allows as shared_read


# ---- an agent's own herdr-task commands never ask -------------------------------------------
# As Shepherdr: at each launch the agent is allowed exactly this herdr-task's path, verb by verb,
# without touching the person's CLI settings: Claude Code in the --settings it gets at launch,
# Codex through a PermissionRequest hook given with -c (`herdr-task _allow` answers it, and hands
# anything else to the chat's card: ask_card).

# How long Codex waits on the permission hook: as the chat's card waits (ask-hook.sh).
ASK_TIMEOUT = 1800
OWN = ["ready", "reviewed", "status", "alert", "feedback", "show", "list", "where"]
# herdr-secret's agent commands (~/.config/herdr-app/bin/herdr-secret): asking for a secret and
# using one by name never ask either, as Shepherdr's secret commands. Written by its full path or
# its bare name. Reviewers get none (launch() skips own_argv for them; herdr-secret refuses them).
SECRET = ["ask", "run", "env", "list"]
# herdr-artifact's verbs a worker uses for its proof (#866): Codex's sandbox can't write its store,
# so they run escalated and never ask either. Never --custom (a panel installs code in the window).
ARTIFACT = ["guide", "new", "publish", "update", "show", "list", "link", "preview", "where"]
# Committing as it goes (#866): Codex keeps every .git read-only in its sandbox, a worktree's
# (the main checkout's .git) too, so a Codex worker's `git add`/`git commit` run escalated. Only
# these, as one plain command with no git options before the verb (-c, -C, --git-dir...).
GIT = ["add", "commit"]


def secret_path():
    """herdr-secret on PATH (~/.local/bin, here or on another machine), else None."""
    return shutil.which("herdr-secret")


def own_path():
    """This herdr-task as agents write it: the one on PATH when that is this file, else this file."""
    me = ENTRY
    found = shutil.which("herdr-task")
    return found if found and os.path.realpath(found) == me else me


def own_rules(path):
    """Claude's allow rules for this exact path; a path a rule can't state literally gets none."""
    if not re.fullmatch(r"[\w@%+=:,./-]+", path):
        return []
    rules = [f"Bash({path} {verb}:*)" for verb in OWN]
    sp = secret_path()
    for p in [sp, "herdr-secret"] if sp and re.fullmatch(r"[\w@%+=:,./-]+", sp) else []:
        rules += [f"Bash({p} {verb}:*)" for verb in SECRET]
    # The task's browser (HERD-57): every herdr-browser command, as the brief writes it.
    bp = browser_path()
    for p in [bp, "herdr-browser"] if bp and re.fullmatch(r"[\w@%+=:,./-]+", bp) else []:
        rules += [f"Bash({p}:*)"]
    return rules


def ask_command(path, sandboxed=False):
    """The PermissionRequest hook every task worker gets at launch (`herdr-task _allow`): its own
    commands allowed, anything else (a permission, its question tool, a plan) on the chat's card.
    sandboxed (Codex's): its proof and commits also run escalated, so they're its own too (#866)."""
    return f"{shlex.quote(sys.executable)} {shlex.quote(ENTRY)} _allow --command {shlex.quote(path)}" + (" --sandboxed" if sandboxed else "")


def artifact_path():
    """herdr-artifact on PATH, else None."""
    return shutil.which("herdr-artifact")


def own_argv(argv, folder=None):
    """An agent's argv with its own herdr-task commands allowed and its asks on the chat's card
    (Claude Code and Codex). SHEP-139: a Claude worker gets the card's hook in its --settings too,
    so a machine whose ~/.claude/settings.json lacks Shepherdr's hook (one that only runs tasks)
    still asks on the card; ask-hook.sh's own copy steps aside for it."""
    path, out = own_path(), list(argv)
    k = agent_key(out)
    if k == "claude":
        rules = own_rules(path)
        hook = {"hooks": [{"type": "command", "command": ask_command(path), "timeout": ASK_TIMEOUT}]}
        cur, i = {}, None
        if "--settings" in out[:-1]:
            i = out.index("--settings")
            try:
                cur = json.loads(out[i + 1])
            except ValueError:
                try:
                    with open(os.path.expanduser(out[i + 1])) as f:
                        cur = json.load(f)
                except (OSError, ValueError):
                    cur = None
            if not isinstance(cur, dict):
                # a settings file it can't read: left as it is, and these go in a --settings of their own
                cur, i = {}, None
        merged = dict(cur)
        if rules:
            perms = dict(cur.get("permissions") or {})
            perms["allow"] = list(perms.get("allow") or []) + [r for r in rules if r not in (perms.get("allow") or [])]
            merged["permissions"] = perms
        hooks = dict(cur.get("hooks") or {}) if isinstance(cur.get("hooks"), dict) else {}
        asks = list(hooks.get("PermissionRequest") or [])
        if not any(" _allow --command " in str(h.get("command", "")) for e in asks if isinstance(e, dict)
                   for h in e.get("hooks") or [] if isinstance(h, dict)):
            asks.append(hook)
        hooks["PermissionRequest"] = asks
        merged["hooks"] = hooks
        # #1021: a Ready worker rests for hours; Claude Code's idle compaction would start a turn
        # nobody asked for about hourly, and each one flips the task back to Working.
        merged.setdefault("idleCompaction", False)
        if i is not None:
            out[i + 1] = json.dumps(merged)
            return out
        return out[:1] + ["--settings", json.dumps(merged)] + out[1:]
    if k == "codex":
        hook = ask_command(path, sandboxed=True)
        # Codex runs a new hook only once trusted. This one hook's trust comes with it, for this
        # launch only: Codex's own key and hash for a -c hook (codex-rs/hooks discovery.rs
        # hook_hash, config fingerprint.rs version_for_toml), so no other hook is trusted by it.
        ident = {"event_name": "permission_request", "hooks": [{"async": False, "command": hook, "timeout": ASK_TIMEOUT, "type": "command"}]}
        state = {"/<session-flags>/config.toml:permission_request:0:0": codex_hook_hash(ident)}
        # #977: Shepherdr's own hooks in ~/.codex/hooks.json (the chat's question card) trusted for
        # this launch too, else a new or updated one stops the worker at "Hooks need review" with
        # nobody at its keys. Only ours, exactly as written there: the person's own stay theirs.
        state.update(own_codex_hooks())
        # Its folder trusted for this run (#866: "Trust this folder?" would stop it before the brief, nobody at the
        # keys), its repository's root too: Codex asks for that one in a worktree. Skipped when argv says already.
        roots = [] if any(str(a).startswith("projects") for a in out) else trust_roots(folder)
        trust = ["-c", "projects={" + ",".join(f'{json.dumps(r)}={{trust_level="trusted"}}' for r in roots) + "}"] if roots else []
        return out[:1] + ["-c", f"hooks.PermissionRequest=[{{hooks=[{{type=\"command\",command={json.dumps(hook)},timeout={ASK_TIMEOUT}}}]}}]",
                          "-c", "hooks.state={" + ",".join(f'{json.dumps(k)}={{trusted_hash="sha256:{v}"}}' for k, v in state.items()) + "}",
                          *trust] + out[1:]
    return out


def codex_hook_hash(ident):
    """Codex's trusted_hash for one hook group (codex-rs/hooks discovery.rs hook_hash)."""
    return hashlib.sha256(json.dumps(ident, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


# Codex's event names in hooks.state keys, from hooks.json's.
CODEX_EVENTS = {"SessionStart": "session_start", "PermissionRequest": "permission_request"}


def own_codex_hooks():
    """{hooks.state key: hash} for Shepherdr's own hooks in Codex's hooks.json (the installer's
    session-note.sh and ask-hook.sh), as Codex keys and hashes them; {} when there are none or
    one has a shape whose hash we can't be sure of (it then asks, as before)."""
    path = os.path.join(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"), "hooks.json")
    try:
        with open(path) as f:
            hooks = json.load(f).get("hooks") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    out = {}
    for event, name in CODEX_EVENTS.items():
        groups = hooks.get(event) if isinstance(hooks, dict) else None
        for g, group in enumerate(groups if isinstance(groups, list) else []):
            entries = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(entries, list) or len(entries) != 1 or set(group) - {"hooks", "matcher"}:
                continue
            h = entries[0]
            cmd = h.get("command") if isinstance(h, dict) else None
            if (not isinstance(cmd, str) or not re.search(r"/mods/chat/(session-note|ask-hook)\.sh'?$", cmd)
                    or set(h) - {"type", "command", "timeout", "async"} or not isinstance(h.get("timeout"), int)):
                continue
            ident = {"event_name": name, "hooks": [{"async": bool(h.get("async", False)), "command": cmd,
                                                    "timeout": h["timeout"], "type": h.get("type", "command")}]}
            if group.get("matcher") is not None:
                ident["matcher"] = group["matcher"]
            out[f"{path}:{name}:{g}:0"] = codex_hook_hash(ident)
    return out


# One plain word: no expansion, redirect, separator or line break outside quotes, nor $ or ` inside.
WORD = re.compile(r"""(?:[\w@%+=:,./-]+|'[^']*'|"(?:[^"\\$`]|\\["\\])*")+""")
UNQUOTE = re.compile(r"""'([^']*)'|"((?:[^"\\]|\\.)*)\"""")


def own_command(path, text, sandboxed=False):
    """Whether a shell command is exactly one of this herdr-task's own verbs: one simple command,
    nothing that expands, redirects or chains (as Shepherdr's ownCommand). sandboxed (a Codex
    worker's): herdr-artifact's proof verbs and git add/commit too."""
    if not isinstance(text, str):
        return False
    task = os.environ.get("HERDR_BROWSER_TASK") or ""
    if sandboxed and re.fullmatch(r"[\w#.@-]+", task):
        # the reviewer's label as the brief writes it, its one variable: this worker's own task
        text = text.replace('"herdr.task=$HERDR_BROWSER_TASK"', f'"herdr.task={task}"')
    words, at, text = [], 0, text.strip(" \t\n")
    while at < len(text):
        if text[at] in " \t":
            at += 1
            continue
        m = WORD.match(text, at)
        if not m:
            return False
        words.append(UNQUOTE.sub(lambda g: g.group(1) if g.group(1) is not None else re.sub(r"\\(.)", r"\1", g.group(2)), m.group(0)))
        at = m.end()
    if len(words) >= 2 and words[0] == path and words[1] in OWN:
        return True
    if login_words(path, words):
        return True
    if sandboxed and len(words) == 2 and words[1] in ("-h", "--help"):
        # The install alias can be absent from the worker's PATH. Trust it only for this launcher.
        alias = os.path.expanduser("~/.local/bin/herdr-task")
        if words[0] in (path, alias) and os.path.realpath(words[0]) == ENTRY:
            return True
    bp = browser_path()
    if bp and len(words) >= 2 and words[0] in (bp, "herdr-browser"):
        return True
    ap = artifact_path()
    if sandboxed and len(words) >= 2 and words[0] in (ap, "herdr-artifact") and words[1] in ARTIFACT and "--custom" not in words:
        return True
    if sandboxed and len(words) >= 2 and words[0] == "git" and words[1] in GIT:
        return True
    if words and helper_hc(words, sandboxed):
        return True
    sp = secret_path()
    return bool(sp) and len(words) >= 2 and words[0] in (sp, "herdr-secret") and words[1] in SECRET


def login_words(path, words):
    """Only the sign-in request. No global flags, other verbs, or command expansion."""
    if len(words) < 3 or words[0] not in (path, "herdr-task") or words[1] != "ask-login":
        return False
    if words[0] == "herdr-task" and os.path.realpath(shutil.which("herdr-task") or "") != ENTRY:
        return False
    if len(words) == 3:
        return words[2] in ("--terminal", "--browser")
    if len(words) == 4 and words[2] == "--site":
        from .login import safe_origin
        try:
            safe_origin(words[3])
            return True
        except Fail:
            pass
    return False


def login_decision(path, command):
    if not isinstance(command, str):
        return None
    prefix = r"^[ \t]*(?:" + re.escape(path) + r"|herdr-task)[ \t]+ask-login(?:[ \t]|$)"
    if not re.match(prefix, command):
        return None
    # Refuse malformed calls here so even an accidentally supplied redirect never becomes a permission card.
    if own_command(path, command):
        return SHARED_ALLOW
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {
        "behavior": "deny", "message": "Use one plain ask-login command with an HTTP(S) site origin, --terminal, or --browser."
    }}}


# A Codex worker's review (#866): its sandbox can't reach hc. Keep the read-only launch shape
# from the brief. Lifecycle requests from either provider check the actual child in the core.
REVIEWERS = {"codex": (["codex", "--no-daemon", "--sandbox", "read-only", "--ask-for-approval", "never"],
                       {"--disable": re.compile(r"hooks"), "-m": re.compile(r"[\w.:-]+"),
                        "-c": re.compile(r'projects=\{.*\}|model_reasoning_effort="?\w+"?', re.S)}),
             "claude": (["claude", "--permission-mode", "plan"], {"--model": re.compile(r"[\w.:\[\]-]+"), "--effort": re.compile(r"\w+")})}
HELPER = re.compile(r"[\w.-]+-(?:review|helper)(?:-[\w.-]+)?")
# hc reserves these addresses and never reuses them on a core. Names can change holders.
TERMINAL_ADDRESS = re.compile(r"t[1-9][0-9bcdfghjkmnpqrstvwxyz]*")
HELPER_ACTIONS = {"wait": "--timeout", "read": "--lines", "interrupt": "--timeout",
                  "kill": None, "rm": None, "get": None}


def helper_hc(words, sandboxed):
    """Allow the existing Codex reviewer launch or a typed action on a verified local child."""
    if len(words) < 2:
        return False
    if words[1] in HELPER_ACTIONS:
        binary = shutil.which("hc")
        if binary and os.path.isabs(binary) and words[0] in ("hc", binary):
            address = helper_address(words[2:], HELPER_ACTIONS[words[1]])
            return bool(address and own_helper(binary, address, words[1]))
        return False
    return sandboxed and words[0] == "hc" and reviewer_run(words)


def helper_address(args, numeric_flag):
    """One literal local address, optionally --json and the operation's numeric option."""
    address, seen, i = None, set(), 0
    while i < len(args):
        arg = args[i]
        if arg == "--json" and arg not in seen:
            seen.add(arg)
        elif arg == numeric_flag and arg not in seen and i + 1 < len(args) and re.fullmatch(r"[0-9]+", args[i + 1]):
            seen.add(arg)
            i += 1
        elif address is None and TERMINAL_ADDRESS.fullmatch(arg):
            address = arg
        else:
            return None
        i += 1
    return address


def helper_terminal(binary, address, env=None):
    result = subprocess.run([binary, "get", address, "--json"], env=env, text=True, capture_output=True, timeout=2)
    terminal = json.loads(result.stdout) if result.returncode == 0 else None
    return terminal if isinstance(terminal, dict) and terminal.get("address") == address else {}


def own_helper(binary, address, verb):
    """Read ownership from the caller's local core. A failed or ambiguous lookup leaves the ask alone."""
    caller = os.environ.get("HC_TERMINAL_ID", "")
    endpoint = os.environ.get("HC_TERMINAL_SOCKET", "")
    chosen = os.environ.get("HC_SOCKET")
    task = os.environ.get("HERDR_BROWSER_TASK")
    if not task or not TERMINAL_ADDRESS.fullmatch(caller) or caller == address or not os.path.isabs(endpoint):
        return False
    if chosen and chosen != endpoint:
        return False
    try:
        guard(["hc"])
        if not stat.S_ISSOCK(os.stat(endpoint).st_mode):
            return False
        env = {**os.environ, "HC_SOCKET": endpoint}
        worker = helper_terminal(binary, caller, env)
        labels = worker.get("labels")
        if worker.get("state") != "live" or not isinstance(labels, dict) or labels.get("herdr.task") != task:
            return False
        if not chosen:
            # The command itself will use hc's default routing. Match the live worker on that
            # route too, in case config points it at a different core with colliding addresses.
            routed = helper_terminal(binary, caller)
            if not worker.get("pid") or worker.get("created_ms") is None or any(
                    routed.get(k) != worker.get(k) for k in ("pid", "created_ms", "state")):
                return False
        child = helper_terminal(binary, address, env)
    except (Fail, OSError, ValueError, subprocess.SubprocessError):
        return False
    kid = child.get("labels")
    if child.get("parent") != caller or not isinstance(kid, dict):
        return False
    space = labels.get("herdr.task.space") or labels.get("herdr.space")
    return (kid.get("herdr.task") == task and kid.get("herdr.role") in HELPER_ROLES
            and all(k not in kid or kid[k] == space for k in ("herdr.task.space", "herdr.space"))
            and child.get("state") in (("finished",) if verb == "rm" else ("live", "finished")))


def reviewer_run(words):
    """Whether the worker starts a read-only reviewer in the existing allowed launch shape."""
    if len(words) < 4 or words[1] != "run" or "--" not in words:
        return False
    i = words.index("--")
    opts, cmd = words[2:i], words[i + 1:]
    j = 0
    while j < len(opts):
        if opts[j] == "--bg":
            j += 1
        elif opts[j] == "--name" and j + 1 < len(opts) and HELPER.fullmatch(opts[j + 1]):
            j += 2
        elif opts[j] == "--label" and j + 1 < len(opts) and re.fullmatch(r"herdr\.(?:task=[\w#.@-]+|role=(?:reviewer|helper)|agent=(?:codex|claude))", opts[j + 1]):
            j += 2
        else:
            return False
    for base, flags in REVIEWERS.values():
        if cmd[:len(base)] != base:
            continue
        rest = cmd[len(base):]
        k = 0
        while k < len(rest) - 1 and rest[k] in flags:
            if not flags[rest[k]].fullmatch(rest[k + 1]):
                return False
            k += 2
        return len(rest) - k <= 1 and not (rest[k:] and rest[k].startswith("-"))
    return False


def ask_hook():
    """The chat's question-card hook (mods/chat/ask-hook.sh): Herdr's app home's, else the copy a
    sync left on a machine that only runs tasks (ASK_HOME); None when there's neither."""
    app = os.environ.get("HERDR_APP_HOME") or os.path.join(os.path.expanduser("~"), ".config", "herdr-app")
    for p in (os.path.join(app, "mods", "chat", "ask-hook.sh"), os.path.join(os.path.expanduser("~"), ASK_HOME, "ask-hook.sh")):
        if os.path.isfile(p):
            return p
    return None


def ask_card(raw):
    """What the chat's card answers for a request (SHEP-91: a Codex worker's permission is answerable
    in its chat, on the web too), or "" (no decision: Codex asks in its terminal). Codex runs every
    hook it has and waits for all, so ask-hook.sh's own copy (~/.codex/hooks.json) steps aside for
    an agent with this hook, and this one runs it, marked HERDR_ASK_CHAINED."""
    hook = ask_hook()
    if not hook:
        return ""
    try:
        r = subprocess.run(["sh", hook], input=raw, capture_output=True, timeout=ASK_TIMEOUT - 10,
                           env={**os.environ, "HERDR_ASK_CHAINED": "1"})
    except (OSError, subprocess.SubprocessError):
        return ""
    out = r.stdout.decode("utf-8", "replace").strip()
    try:
        json.loads(out)
    except ValueError:
        return ""
    return out


def bash_command(data):
    cmd = (data.get("tool_input") or {}).get("command") if isinstance(data.get("tool_input"), dict) else None
    if isinstance(cmd, list) and all(isinstance(w, str) for w in cmd):
        # Older requests can use argv. Unwrap only a recognized shell, never another executable.
        cmd = cmd[2] if len(cmd) == 3 and cmd[0] in ("/bin/bash", "/bin/sh", "/bin/zsh", "bash", "sh", "zsh") \
            and cmd[1] in ("-c", "-lc") else shlex.join(cmd)
    return cmd


def cmd_login_allow(_args):
    try:
        data = json.loads(sys.stdin.buffer.read(1 << 20))
    except ValueError:
        return
    if isinstance(data, dict) and data.get("tool_name") == "Bash":
        decision = login_decision(own_path(), bash_command(data))
        if decision:
            print(json.dumps(decision))


def cmd_allow(args):
    """The PermissionRequest hook of a task worker (Claude Code and Codex, own_argv): allows this
    launch's own herdr-task commands and Claude's Read of a picture the person shared in a chat (shared);
    anything else goes to the chat's card (ask_card), and without one's answer the agent asks the person
    in its terminal as usual."""
    raw = sys.stdin.buffer.read(1 << 20)
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    cmd = bash_command(data) if data.get("tool_name") == "Bash" else None
    decision = login_decision(args.command, cmd)
    if decision:
        print(json.dumps(decision))
        return
    if os.environ.get("HERDR_TASK_HOOK_LOG"):
        with open(os.environ["HERDR_TASK_HOOK_LOG"], "a") as f:
            f.write(json.dumps(data) + "\n")
    # SHEP-1: a picture the person shared in a chat (a screenshot its brief names) is read without asking
    if shared_read(data):
        print(json.dumps(SHARED_ALLOW))
        return
    if data.get("tool_name") == "Bash" and own_command(args.command, cmd, getattr(args, "sandboxed", False)):
        print(json.dumps(SHARED_ALLOW))
        return
    out = ask_card(raw)
    if out:
        print(out)


# ---- starting agents ------------------------------------------------------------------------


def claude_mode(argv, folder=None):
    """The permission mode a new Claude Code session would start in (#1056): argv's own flag, else the defaultMode of
    its --settings, the folder's .claude/settings.local.json and .claude/settings.json, then the person's
    (CLAUDE_CONFIG_DIR or ~/.claude), as Claude Code ranks them; "default" when none says."""
    for i, a in enumerate(argv):
        if a == "--dangerously-skip-permissions":
            return None
        if a == "--permission-mode" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--permission-mode="):
            return a.split("=", 1)[1]
    found = []
    for i, a in enumerate(argv[:-1]):
        if a == "--settings":
            found.append(argv[i + 1])
    home = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    files = ([os.path.join(folder, ".claude", "settings.local.json"), os.path.join(folder, ".claude", "settings.json")] if folder else []) \
        + [os.path.join(home, "settings.json")]
    for src in found + files:
        try:
            if src.lstrip().startswith("{"):
                d = json.loads(src)
            else:
                with open(os.path.expanduser(src)) as f:
                    d = json.load(f)
        except (OSError, ValueError):
            continue
        mode = ((d.get("permissions") or {}) if isinstance(d, dict) else {}).get("defaultMode")
        if isinstance(mode, str) and mode:
            return mode
    return "default"


def resume_argv(argv, session, folder=None):
    """argv resuming `session`. Claude Code brings a resumed session back in the permission mode it ended in (#1056: a
    switch replacing a stuck agent came up in plan or ask mode, not the person's auto): the mode a new one would get
    is said, unless argv already says one."""
    k = agent_key(argv)
    if k == "claude":
        mode = claude_mode(argv, folder)
        has = mode is None or any(a == "--permission-mode" or a.startswith("--permission-mode=") for a in argv)
        return argv + ([] if has else ["--permission-mode", mode]) + ["--resume", session]
    if k == "codex":
        return [argv[0], "resume"] + argv[1:] + [session]
    if k == "cursor":
        return argv + ["--resume", session]
    return None


# ---- agents never inherit a parent Claude Code session (SHEP-86) ------------------------------
# herdr-core's holder keeps the environment of whatever started it, and every terminal gets it: a
# holder started from inside Claude Code hands each agent CLAUDECODE, CLAUDE_PID and
# CLAUDE_CODE_CHILD_SESSION, SESSION_ID, MESSAGING_*... Claude Code then saves no transcript (the
# web Chat can't find the conversation) and skips the folder-trust prompt. hc can only add
# variables, so the launch unsets them first: CLAUDECODE, CLAUDE_PID and CLAUDE_CODE_*, keeping the
# person's own Claude Code config (_USE_*, _SKIP_*, _DISABLE_*, _OAUTH_*..., CLAUDE_CONFIG_DIR).
# The same line is core/clean-env.js CLEAN_ENV and mods/coordinator/restart.sh's (test_repo keeps
# them equal).
ENV_TO_CLEAN = ("env | sed -nE 's/^(CLAUDECODE|CLAUDE_PID|CLAUDE_CODE_[A-Za-z0-9_]+)=.*/\\1/p' | "
                "grep -vE '^CLAUDE_CODE_(USE|SKIP|DISABLE|ENABLE|MAX|OAUTH|CLIENT|API)_'")
CLEAN_ENV = f'for v in $({ENV_TO_CLEAN}); do unset "$v"; done;'


def clean_env(argv):
    """argv run without a parent Claude Code session's markers (CLEAN_ENV)."""
    return ["sh", "-c", CLEAN_ENV + ' exec "$@"', "herdr-clean", *argv]


def in_shell(argv):
    """Runs the agent in the person's interactive shell, as Herdr does: their functions and
    aliases apply (claude() adding flags), and the shell stays when the agent exits."""
    sh = os.environ.get("SHELL") or "/bin/sh"
    name = os.path.basename(sh)
    flag = "-lic" if sys.platform == "darwin" else "-ic"
    if name in ("bash", "zsh", "sh", "ksh", "dash"):
        return [sh, flag, '"$@"; exec "$0" -i', sh] + argv
    if name == "fish":
        return [sh, flag, " ".join(shlex.quote(a) for a in argv) + "; exec fish -i"]
    return argv


# ---- workers run at low priority (HERD-61) ---------------------------------------------------
# So agents never take the machine down: a task's worker and reviewer start below everything else
# (Settings > Machines "Workers run at low priority", on unless turned off): CPU nice 10, IO
# best-effort 7, and an OOM score of +500, so under memory pressure the kernel ends a worker
# first, never herdr-core's holder or an Assistant. Where systemd's user manager runs, each worker
# also gets its own scope (with the optional per-worker memory cap as MemoryHigh), so oomd, which
# ends whole cgroups, ends that worker rather than the holder that keeps every terminal. On a Mac:
# nice 10 and the utility QoS clamp (taskpolicy). Anything missing is skipped, never fatal.

LOW = ('{ echo 500 > /proc/self/oom_score_adj; } 2>/dev/null; '
       'command -v ionice >/dev/null 2>&1 && ionice -c2 -n7 -p $$ >/dev/null 2>&1; '
       'command -v taskpolicy >/dev/null 2>&1 && exec nice -n 10 taskpolicy -c utility "$@"; '
       'exec nice -n 10 "$@"')
_scope = {}


def scope_argv():
    """systemd-run's words for a scope of its own under the user manager, or None where there's
    none. systemd 254+ expands $ in the command unless told not to: checked once, by running."""
    if "argv" in _scope:
        return _scope["argv"]
    _scope["argv"] = None
    if sys.platform.startswith("linux") and shutil.which("systemd-run"):
        for extra in (["--expand-environment=no"], []):
            argv = ["systemd-run", "--user", "--scope", "--quiet", "--collect", *extra]
            try:
                r = subprocess.run(argv + ["--", "sh", "-c", 'echo "$0"', "herdr-ok"], stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, universal_newlines=True, timeout=10)
            except (OSError, subprocess.SubprocessError):
                break
            if r.returncode == 0 and r.stdout.strip() == "herdr-ok":
                _scope["argv"] = argv
                break
    return _scope["argv"]


def low_priority(argv, name):
    """argv started low (LOW), in a scope of its own where there is one; as is when the person
    turned it off."""
    from .settings import machine_option
    if machine_option("low_priority", True) is False or sys.platform.startswith("win"):
        return argv
    out = ["sh", "-c", LOW, "herdr-low", *argv]
    scope = scope_argv()
    if scope:
        cap = machine_option("worker_memory")
        unit = re.sub(r"[^A-Za-z0-9_.-]+", "-", f"herdr-{name}-{secrets.token_hex(3)}")
        out = [*scope, f"--unit={unit}", *([f"--property=MemoryHigh={int(cap)}G"] if isinstance(cap, (int, float)) and cap > 0 else []),
               "--", *out]
    return out


def caller_labels():
    me = os.environ.get("HC_TERMINAL_ID")
    k = hc_json("get", me) if me else None
    return (k or {}).get("labels") or {}


def caller_space():
    """The caller's own space from its labels (a pane's, a coordinator's behind a chat, a task
    agent's), or None."""
    labels = caller_labels()
    return labels.get("herdr.space") or labels.get("herdr.coordinator.space") or labels.get("herdr.task.space") or None


def default_space():
    """The caller's space: its pane's, a coordinator's behind a chat, or a pane-less task agent's."""
    labels = caller_labels()
    sp = labels.get("herdr.space") or labels.get("herdr.coordinator.space") or labels.get("herdr.task.space")
    if sp:
        return sp
    if shutil.which("herdr-app"):
        r = run(["herdr-app", "status"])
        try:
            sp = json.loads(r.stdout).get("space")
        except ValueError:
            sp = None
        if sp and "/" not in sp:
            return sp
    raise Fail("Which space? Pass --space <space id>.")


def tab_title(s, task):
    return f"{s.ref(task)} {task['title']}"


def name_tab(tab, title):
    """Names a tab once Herdr has seen it (it appears when the agent's labels are read)."""
    if not shutil.which("herdr-app"):
        return False
    for _ in range(60):
        if run(["herdr-app", "do", "tab.rename", "--id", tab, "--name", title]).returncode == 0:
            return True
        time.sleep(0.1)
    return False


def name_tabs(pairs):
    """Names tabs [(tab, name)]; returns the ones left for the machine with the window (a call
    through --on names them from there)."""
    return [{"tab": tab, "name": name} for tab, name in pairs if tab and not name_tab(tab, name)]


def task_tabs(s, task):
    """The tabs its live agents are in (hc ls leaves labels out: hc get has them)."""
    return sorted({(detail(k).get("labels") or {}).get("herdr.tab") for k in live_agents(s.key(task))} - {None})


def retag_tabs(s):
    """After the prefix changes: each running task's tab starts with its new id. A name someone
    gave the tab is kept, only its old id ("#4", "HAT-4") swapped; elsewhere the id goes in front."""
    names = {}
    if shutil.which("herdr-app"):
        try:
            for sp in json.loads(run(["herdr-app", "ls"]).stdout).get("spaces", []):
                for tb in sp.get("tabs", []):
                    names[bare(tb["id"])] = tb.get("name") or ""
        except ValueError:
            pass
    pairs = []
    for t in s.data["tasks"]:
        for tab in task_tabs(s, t):
            old = names.get(tab)
            if old is None or re.fullmatch(r"\d+", old):
                pairs.append((tab, tab_title(s, t)))
                continue
            rest = re.sub(r"^(#\d+|[A-Z]+\d*-\d+)\s*", "", old)
            pairs.append((tab, f"{s.ref(t)} {rest}".strip()))
    return name_tabs(pairs)


def closing_line(s, task, parent=None, argv=None):
    """How the worker finishes: every task, worktree or in the folder, says ready with a summary.
    It names this herdr-task by its full path: only that form runs without asking (own_argv)."""
    done = "finished and committed" if task.get("mode") == "worktree" else "finished"
    ht = own_path()
    text = (f"When the work is {done}, run `{ht} ready {s.ref(task)} --folder {shlex.quote(s.loc['folder'])} "
            f"--summary \"<what the person now sees or can do, plain words, at most {SUMMARY_MAX} characters>\"` (optionally "
            f"`--details \"<a few short bullets in plain words, one per line: what changed for the person first, then how it was checked>\"`; with `--agents-md \"<one line>\"` when you learned something "
            f"about setting up or testing this repo that its AGENTS.md lacks). The person accepts it from there; never mark it done yourself.")
    on, rounds = review_limits(s, task)
    if on:
        text += (f" Review is on: after each review round, record it on the commit it reviewed with `{ht} reviewed {s.ref(task)} "
                 f"--folder {shlex.quote(s.loc['folder'])} --report \"<its findings in a line>\"` (add `--commit <sha>` if you committed fixes since; at most {rounds} rounds); "
                 f"ready refuses a final commit no round was recorded on.")
    text += (f" At the start, at each natural step and at least every 5 minutes while you work, say how it's going: `{ht} status {s.ref(task)} --folder {shlex.quote(s.loc['folder'])} "
             f"\"<what you're doing now, at most {LINE_MAX} characters>\" --done <% of the whole task> --left <your best guess of how long is left, like 20m>`: "
             f"always give `--left`, from your very first status on, and revise it honestly each time from how the work is really going; "
             f"a rough guess beats none.")
    text += (f" Only for what truly can't wait, `{ht} alert \"<what, a few words>\" --body \"<why>\"` reaches the person at once "
             f"(a toast and a sound); a question waits in your chat instead.")
    from .feedback import feedback_on
    if feedback_on(task.get("space")):
        text += (f" A problem in Shepherdr itself, not this task's code: `{ht} feedback \"<one line>\" --details \"<goal, what was "
                 f"tried, what went wrong, expected, suggested fix>\"` returns at once and your Assistant offers the person to file "
                 f"it; carry on.")
    text += (f" Your herdr-task command is {ht}: write that full path each time (never the bare name), as one plain command; "
             f"then its {', '.join(OWN)} commands run without asking.")
    text += (f" To ask for sign-in, run `{ht} ask-login --site https://app.example.com` (site origin only), "
             f"`{ht} ask-login --terminal` for this CLI, or `{ht} ask-login --browser` for this task’s existing Herdr Browser. "
             "These wait for the person without a separate approval in Shepherdr’s managed launches. Verify sign-in after confirmation.")
    text += browser_line()
    if secret_path():
        text += (" Secrets (keys, tokens, passwords) are used by name, never seen: `herdr-secret ask NAME --why \"…\"` "
                 "(then end your turn), `herdr-secret run NAME -- <command>`, `herdr-secret list`; these run without asking too.")
    if argv and agent_key(argv) == "codex":
        text += (" Codex's sandbox can't reach Herdr nor write git's data, so give those commands, herdr-artifact's (your proof), "
                 "`git add`/`git commit`, the reviewer's `hc run` (its prompt in single quotes), and lifecycle commands "
                 "on your own helper's exact terminal address "
                 "sandbox_permissions \"require_escalated\" from the first try, each as one plain command (no && chains, no $(…), "
                 "no git options before the verb): then they run without asking.")
    if argv and agent_key(argv) == "cursor":
        text += cursor_line(argv)
    # No "report to your coordinator": Herdr tells the Assistant itself (news_pass).
    return text


def cursor_line(argv):
    """What a Cursor worker needs to know: Cursor Agent reports no status to Herdr (no working, idle or asking), so its
    status line and ready are all the person sees of its progress; without --force it asks in its own terminal before
    a command its allowlist doesn't have (Ask), or that Cursor's Auto-review doesn't judge safe (--auto-review),
    herdr-task's own too."""
    text = (" Cursor can't tell Herdr whether you are working, done or asking: your status line and ready are how the "
            "person knows, so keep the status line current, and before you stop to wait for the person set it to why "
            "and end your reply with the question.")
    if any(a in ("--force", "-f", "--yolo") for a in argv):
        return text
    if "--auto-review" in argv:
        text += (" You run in Cursor's Auto-review: Cursor runs the commands it judges safe, and one it doesn't, these "
                 "herdr-task commands too, waits for the person's yes in your terminal.")
    else:
        text += (" You run in Cursor's Ask mode: a command its allowlist doesn't have, these herdr-task commands too, "
                 "waits for the person's yes in your terminal.")
    return text


def where_line(task):
    if not task.get("worktree"):
        return ""
    base = f", from {task['base']}, which it merges into" if task.get("base") else ""
    return f"You work in {task['worktree']} on branch {task['branch']}{base}."


def brief(s, task, parent=None, space=None, argv=None):
    instructions("reviewer")  # the file its review's reviewer gets (WORKER_MD)
    keep_review(s, task, space)
    if not isinstance(task.get("brief_delivery"), dict):
        # SHEP-7: its delivery profile, decided at its first brief and kept (a later change of the setting is for tasks
        # briefed after; its own --set still wins)
        keep_delivery(task, space or task.get("space"))
    start = notes_part("Before you start", notes(s, task, "start", space))
    if start and task.get("worktree"):
        start += f"\n(The main folder is {s.loc['folder']}.)"
    body = "Your task, " + s.ref(task) + ":\n" + ((task.get("prompt") or "").strip() or task["title"])
    finish = notes_part("Before you say ready", notes(s, task, "finish", space))
    return "\n\n".join(x for x in [instructions("worker"), start, body, where_line(task), finish, closing_line(s, task, parent, argv),
                                    settings_block(s, task, space, argv, live=True)] if x)


def handoff(s, task, prev, parent=None, argv=None):
    lines = [f"You are taking over task {s.ref(task)} \"{task['title']}\" from another agent.", instructions("worker")]
    lines.append(where_line(task))
    lines.append("The task:\n" + ((task.get("prompt") or "").strip() or task["title"]))
    if prev and prev.get("log"):
        lines.append(f"The previous agent ({prev.get('agent') or 'agent'}) kept its session log at {prev['log']}: read the recent part to pick up where it left off.")
    elif prev:
        lines.append(f"The previous agent ({prev.get('agent') or 'agent'}) left no session log; check the folder's state (git status, git log) before you continue.")
    lines.append(notes_part("Before you continue, if it isn't done yet", notes(s, task, "start")))
    lines.append(notes_part("Before you say ready", notes(s, task, "finish")))
    lines.append(closing_line(s, task, parent, argv))
    lines.append(settings_block(s, task, None, argv, live=True))
    return "\n\n".join(x for x in lines if x)


def current_base(main):
    """The folder's base: the branch checked out in it (else its commit)."""
    ok, base, _ = git(main, "symbolic-ref", "--short", "HEAD")
    return base if ok else git(main, "rev-parse", "HEAD")[1]


def base_ref(main, base):
    """A task's own base branch (--base), ready to branch from: the local branch, else the remote's
    (fetched; a local branch is made to track it). Fails when neither has it."""
    if not re.fullmatch(r"[\w./@+-]+", base) or base.startswith("-"):
        raise Fail(f"{base!r} isn't a branch name.")
    if git(main, "show-ref", "--verify", "--quiet", f"refs/heads/{base}")[0]:
        return base
    names = git(main, "remote")[1].split()
    remote = remote_of(main)
    if remote in names:
        git(main, "fetch", remote, base)
        if git(main, "show-ref", "--verify", "--quiet", f"refs/remotes/{remote}/{base}")[0]:
            ok, _, err = git(main, "branch", "--track", base, f"{remote}/{base}")
            if not ok:
                raise Fail(err or f"Couldn't make a local {base}.")
            return base
        raise Fail(f"There is no branch {base} here or on {remote}.")
    raise Fail(f"There is no branch {base} here.")


def git_quick(cwd, *args, timeout=15):
    """git that may reach the network (fetch, ls-remote): never asks for a password and gives up
    after `timeout` seconds, so an offline or slow remote costs a moment, not a hang."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": os.environ.get("GIT_SSH_COMMAND") or "ssh -o BatchMode=yes"}
    try:
        r = subprocess.run(["git", "-C", cwd, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, env=env, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return False, "", "timed out"
    return r.returncode == 0, r.stdout.strip(), r.stderr.strip()


def fresh_start(main, base):
    """Where a new worktree on `base` starts (#574): the base fetched from the remote first, so a
    task branches from the latest even when others merge on GitHub. The remote's when it holds
    everything the local branch has (the local one is only behind); else the local branch (it has
    work of its own, or the fetch failed: offline, no remote, no such branch there). The folder's
    own checkout is never moved."""
    remote = remote_of(main)
    if remote not in git(main, "remote")[1].split() or not git(main, "show-ref", "--verify", "--quiet", f"refs/heads/{base}")[0]:
        return base
    git_quick(main, "fetch", "--quiet", "--no-tags", remote, f"+refs/heads/{base}:refs/remotes/{remote}/{base}")
    theirs = f"refs/remotes/{remote}/{base}"
    if git(main, "show-ref", "--verify", "--quiet", theirs)[0] and git(main, "merge-base", "--is-ancestor", f"refs/heads/{base}", theirs)[0]:
        return f"{remote}/{base}"
    return base


def branch_problem(main, name):
    """Why `name` can't be a branch (git check-ref-format's rules), or None."""
    if not name or name.startswith("-") or not git(main, "check-ref-format", "--branch", name)[0]:
        return f"{name!r} isn't a valid branch name."
    return None


def branch_taken(s, t, name):
    """Who has branch `name` already: another task here, this repo, or its remote (asked now when
    it answers within seconds, else as git last fetched it). None: it's free."""
    for o in s.data.get("tasks") or []:
        if o is not t and o.get("branch") == name:
            return f"{s.ref(o)} already uses it"
    main = s.loc["folder"]
    if git(main, "show-ref", "--verify", "--quiet", f"refs/heads/{name}")[0]:
        return "a branch by that name is already here"
    remote = remote_of(main)
    if remote in git(main, "remote")[1].split():
        ok, out, _ = git_quick(main, "ls-remote", "--heads", remote, f"refs/heads/{name}", timeout=10)
        if (ok and out) or (not ok and git(main, "show-ref", "--verify", "--quiet", f"refs/remotes/{remote}/{name}")[0]):
            return f"{remote} already has a branch by that name"
    return None


def set_branch(s, t, name):
    """--branch: the task's exact branch name (#570), e.g. a ticket's ABC-2137, instead of its
    folder's pattern. Checked as git does, and refused when that branch exists already (here, on
    the remote, or another task's): never a silent suffix. "" goes back to the pattern."""
    if name is None:
        return
    name = name.strip()
    if t.get("worktree"):
        if name == t.get("branch"):
            return
        raise Fail(f"{s.ref(t)} already has its worktree on {t.get('branch')}; its branch can't change now.")
    if not name:
        t.pop("branch", None)
        return
    if t.get("mode") != "worktree":
        raise Fail("--branch is for tasks in a worktree; this one works in the folder itself.")
    if name == t.get("branch"):
        return
    problem = branch_problem(s.loc["folder"], name)
    if problem:
        raise Fail(problem)
    taken = branch_taken(s, t, name)
    if taken:
        raise Fail(f"Branch {name}: {taken}. Pick another name.")
    t["branch"] = name


def branch_for(s, task):
    """A task's branch: its own (--branch), else its folder's pattern (Shepherdr settings > Tasks >
    Branch names: {n} its number, {key} its id, {slug} its title's words), else task/{n}-{slug}."""
    if task.get("branch"):
        return task["branch"]
    words = re.sub(r"[^a-z0-9]+", "-", task["title"].lower()).strip("-")[:40].strip("-") or "task"
    pattern = str(settings_for(s, task.get("space"))["tasks"].get("branch") or "").strip()
    if not pattern or branch_pattern_problem(pattern):
        pattern = BRANCH_PATTERN
    name = pattern.replace("{n}", str(task["id"])).replace("{key}", s.ref(task)).replace("{slug}", words)
    if branch_problem(s.loc["folder"], name):
        name = BRANCH_PATTERN.replace("{n}", str(task["id"])).replace("{slug}", words)
    return name


def folder_for(s, task):
    if task.get("mode") != "worktree":
        return s.loc["folder"]
    if task.get("worktree") and os.path.isdir(task["worktree"]):
        return task["worktree"]
    if s.loc["kind"] != "repo":
        raise Fail("Worktrees need a git repo. Use --here.")
    main = s.loc["folder"]
    branch = branch_for(s, task)
    # New worktrees under Shepherdr's data (Settings > Tasks > Worktree folder: another root, a bigger disk);
    # a task that has one keeps it wherever it is (git keeps its absolute path).
    root = os.path.expanduser(str(settings_for(s, task.get("space"))["tasks"].get("worktree_root") or "").strip()) or WORKTREES
    path = os.path.join(root, os.path.basename(main), re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-"))
    # Its own base (--base) branches from that branch; else from what the folder has checked out.
    own = task.get("base") if task.get("base_set") else None
    base = base_ref(main, own) if own else current_base(main)
    have = registered_worktree(main, path)
    if have:
        # #1023: its worktree is still there, registered with this repo, though the task no longer
        # names it (its agent may have switched it to another branch): it goes on there, on the branch
        # checked out now, never a failed "already exists".
        br = have.get("branch") or branch
        base = task.get("base") or base
        start = task.get("start") or git(main, "merge-base", base, have.get("head") or br)[1] or have.get("head")
        task.update(worktree=path, branch=br, base=base, start=start)
        return path
    exists = git(main, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")[0]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if exists:
        add = ["worktree", "add", path, branch]
    else:
        # From the base's latest (fetched first); a detached folder (base is a commit) from HEAD.
        branchy = git(main, "show-ref", "--verify", "--quiet", f"refs/heads/{base}")[0]
        add = ["worktree", "add", "--no-track", "-b", branch, path, fresh_start(main, base) if branchy else (own or "HEAD")]
    ok, _, err = git(main, *add)
    if not ok:
        raise Fail(err or "git worktree add failed")
    # Where the branch starts: work past it that turns up in the base branch means merged.
    start = git(path, "rev-parse", "HEAD")[1] if not exists else task.get("start")
    task.update(worktree=path, branch=branch, base=task.get("base") or base, start=start)
    return path


def registered_worktree(main, path):
    """The worktree git has registered at path for the repo at main ({path, head, branch}: branch
    None when detached), when its folder is there; else None."""
    if not os.path.isdir(path):
        return None
    ok, out, _ = git(main, "worktree", "list", "--porcelain")
    want = os.path.realpath(path)
    for block in out.split("\n\n") if ok else []:
        rows = dict((ln.split(" ", 1) + [""])[:2] for ln in block.splitlines() if ln.strip())
        if rows.get("worktree") and os.path.realpath(rows["worktree"]) == want and "prunable" not in rows:
            ref = rows.get("branch") or ""
            return {"path": path, "head": rows.get("HEAD"),
                    "branch": ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else None}
    return None


def launch(s, task, argv, space, message=None, parent=None, resume=None, role=None):
    """Starts one agent for the task with no tab or pane of its own (a space can hold thousands
    of tasks): an hc child of `parent`, which parent_for() makes the space's coordinator, reached
    through the Tasks panel. Labels: herdr.task (its task), herdr.task.space (its space; never
    herdr.space, which Herdr gives a pane), herdr.agent, herdr.coordinator (its coordinator's tab,
    which keeps it under a restarted coordinator) and herdr.role=reviewer for a reviewer, kept
    apart from the task's agents. Returns its record."""
    key = s.key(task)
    cmd = list(resume or argv)
    if not role:
        cmd = own_argv(cmd, folder_for(s, task))
    if message:
        cmd = cmd + [message]
    labels = ["--label", f"herdr.task={key}", "--label", f"herdr.task.space={bare(space)}",
              "--label", f"herdr.agent={agent_key(argv)}"]
    ctab = coordinator_tab(parent)
    if ctab:
        labels += ["--label", f"herdr.coordinator={ctab}"]
    if role:
        labels += ["--label", f"herdr.role={role}"]
    rel = ["--parent", parent, "--outlive-parent"] if parent else ["--no-parent"]
    name = agent_name(s, task, "review" if role else None)
    # HERDR_BROWSER_TASK: which task's browser herdr-browser drives (HERD-57), for it and its children.
    r = run(["hc", "run", "--bg", "--json", "--keep", "--cwd", folder_for(s, task), "--name", name,
             *labels, *rel, "--", *low_priority(clean_env(["env", f"HERDR_BROWSER_TASK={key}", *in_shell(cmd)]), name)])
    try:
        out = json.loads(r.stdout)
    except ValueError:
        out = {}
    if r.returncode != 0 or not out.get("address"):
        raise Fail((r.stderr or r.stdout).strip() or "hc run failed")
    a = {"address": out["address"], "agent": agent_key(argv), "argv": argv, "at": now()}
    if parent:
        a["parent"] = parent
    s.dirty = True
    if role:
        task.setdefault("reviewers", []).append(a)
        return a
    task["agents"].append(a)
    # A tab from before tasks had none stays with its old agent, not the task.
    task["space"] = bare(space)
    task.pop("tab", None)
    track(s, task, out["address"])
    return a


def is_coordinator(k):
    return (k.get("labels") or {}).get("herdr.role") == "coordinator" or k.get("template") in ASSISTANT_TEMPLATES


def task_assistant(parent=None):
    """The live Assistant asking for a task, or an explicit launch parent when called on its behalf."""
    addr = os.environ.get("HC_TERMINAL_ID") or parent
    k = hc_json("get", addr) if addr and not addr.startswith("-") else None
    if not k or k.get("state") != "live" or not is_coordinator(k):
        return None
    labels, fg = k.get("labels") or {}, k.get("foreground") or {}
    if labels.get("herdr.task") or labels.get("herdr.role") not in (None, "coordinator"):
        return None
    if fg.get("name") and not agent_running(k):
        return None  # a kept terminal can still have its dead Assistant's labels and status
    # Prefer a recognized foreground program to a label left by the previous program. Some launchers
    # wrap the CLI (Cursor's chat bridge, for example), so also read Herdr's agent metadata.
    status = k.get("status")
    app = status.get("app") if isinstance(status, dict) else None
    provider = None
    for argv in (fg.get("argv") or [fg.get("name")], [fg.get("name")], [app]):
        provider = assistant_command_provider(argv)
        if provider:
            break
    if not provider:
        declared = labels.get("herdr.agent") or k.get("agent")
        if isinstance(declared, str) and re.fullmatch(r"[a-zA-Z0-9][\w.-]*", declared):
            provider = assistant_command_provider([declared]) or agent_key([declared])
    provider = provider or assistant_command_provider(k.get("argv"))
    return {"parent": k.get("address") or addr, "agent": provider,
            "space": labels.get("herdr.space") or labels.get("herdr.coordinator.space")}


def assistant_command_provider(argv):
    if not argv or not argv[0]:
        return None
    key = agent_key(argv)
    if key in AGENTS or key == "pi":
        return key
    # With a shebang the foreground may be python3 /path/to/herdr-task cursor-chat.
    command = argv[1:] if key.startswith("python") else argv
    if key == "cursor-chat" or (len(command) > 1 and os.path.basename(command[0]) == "herdr-task" and command[1] == "cursor-chat"):
        return "cursor"
    return None


def coordinator_tab(addr):
    """The tab a coordinator lives in (a pane's herdr.tab, or behind a chat herdr.coordinator.tab),
    or None when addr isn't a coordinator."""
    k = hc_json("get", addr) if addr else None
    if not k or not is_coordinator(k):
        return None
    labels = k.get("labels") or {}
    return labels.get("herdr.tab") or labels.get("herdr.coordinator.tab")


def coordinators():
    """The live coordinators' addresses on this machine (without labels: hc get each)."""
    # Only coordinators get an hc get (labels): there can be thousands of terminals.
    found = [k for k in (hc_json("ls") or {}).get("terminals", []) if k.get("template") in ASSISTANT_TEMPLATES]
    found += (hc_json("ls", "--label", "herdr.role=coordinator") or {}).get("terminals", [])
    return list(dict.fromkeys(k["address"] for k in found if k.get("state") == "live" and "/" not in k["address"]))


def coordinator_in(space):
    """The space's live coordinator on this machine, or None."""
    if not space:
        return None
    for addr in coordinators():
        k = hc_json("get", addr) or {}
        labels = k.get("labels") or {}
        if k.get("state") == "live" and bare(space) in (labels.get("herdr.space"), labels.get("herdr.coordinator.space")):
            return addr
    return None


def parent_for(parent, space):
    """A task agent's parent: `parent` while it's live, else the space's coordinator."""
    return live_parent(parent) or coordinator_in(space)


def agent_name(s, task, suffix=None):
    """The agent's hc name: its id and title as hc allows names (hat-4-fix-login, at most 32),
    with -2, -3 while another live terminal has it (an agent taking over beside the old one)."""
    base = re.sub(r"[^a-z0-9]+", "-", f"{s.ref(task)} {task['title']}".lower()).strip("-")[:32 - (len(suffix) + 1 if suffix else 0)].rstrip("-")
    if suffix:
        base += f"-{suffix}"
    for n in range(1, 20):
        name = base if n == 1 else f"{base[:32 - len(str(n)) - 1].rstrip('-')}-{n}"
        k = hc_json("get", name)
        if not k or k.get("state") != "live":
            return name
    return f"{base[:24].rstrip('-')}-{secrets.token_hex(3)}"


def track(s, task, address):
    """Watches the agent in the background and records its session as it changes, so a stopped
    task can be resumed later."""
    me = ENTRY
    subprocess.Popen([sys.executable, me, "_track", str(task["id"]), address, "--folder", s.loc["folder"]],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def live_parent(addr):
    """A coordinator to report to, if it's still there (one that restarted has a new address)."""
    k = hc_json("get", addr) if addr else None
    return addr if k and k.get("state") == "live" else None
