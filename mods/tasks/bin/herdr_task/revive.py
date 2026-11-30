"""Agents come back after a crash, a power loss or a reboot (SHEP-30).

herdr-core keeps a kept terminal (hc run --keep) through a lost program, but never runs it again:
the terminal comes back with its labels and a plain shell (its argv becomes that shell, its
template goes). So while an Assistant or a task's agent runs, each tick here records on its
terminal (label herdr.resume) how to start it again on its own session: the agent's flags, the
exact session id and log (session_of(), as the chat finds them), its folder, and the terminal's
own process. A terminal whose process changed since (the core gave it a new shell) and where no
agent runs now starts its agent inside that shell: the same terminal, labels, chat and
task, resuming that very session. Its session gone (no log, or the CLI says "No conversation
found"): a new one starts there with a short handover (as the chat's lostSession), which its
chat shows as a New session. Each machine's tick does its own terminals only, under the tick's
lock, so one agent never comes back twice."""

import json
import os
import re
import shlex
import stat
import tempfile
import time
from pathlib import Path

from .base import HOME, WHERE, hc_json, now, run, SHELLS
from .agents import agent_running, status_word
from .sessions import codex_parent_id, saved_codex_log, session_of
from .settings import ASSISTANT_TEMPLATES
from .launch import CLEAN_ENV, ENV_TO_CLEAN

LABEL = "herdr.resume"
# Claude Code: "No conversation found with session ID: …". Codex: "ERROR: No saved session found with ID …"
# (core/chat-view.js LOST).
LOST = re.compile(r"\bno (?:saved )?(?:conversation|session|rollout)\b.*\bfound\b|\b(?:conversation|session)\b.*\bnot found\b", re.I)
# What a new agent hears when its earlier session is gone (core/chat-view.js FRESH and lostMessage).
FRESH = ("Your earlier session is gone, so this is a new one that remembers none of it. Check what is already here "
         "and preserve existing work.")
# What a resumed agent hears when the restart cut its turn short.
CUT = ("Herdr restarted (a crash, power loss or reboot) while you were working, and your session is resumed. "
       "Carry on where you left off.")
# hc send can wait a minute for a draft. Give the shell time to take the handoff before expiring it.
START_MS = 2 * 60000
PAYLOADS = Path(WHERE.roots["state"]) / "recovery"
POSIX_SHELLS = {"bash", "zsh", "sh", "dash", "ksh"}
START_MARKER = "Shepherdr recovery "

# Flags whose next word is their value (core/agents.js CLAUDE_VALUE, CODEX_VALUE), so it isn't taken
# for a first message.
CLAUDE_VALUE = {"--add-dir", "--mcp-config", "--append-system-prompt", "--system-prompt", "--allowedTools", "--allowed-tools",
                "--disallowedTools", "--disallowed-tools", "--agent", "--agents", "--plugin-dir", "--fallback-model",
                "--output-format", "--input-format", "--name", "--setting-sources", "--betas", "--debug-file",
                "--model", "--effort", "--settings", "--permission-mode"}
CODEX_VALUE = {"-c", "--config", "-m", "--model", "-p", "--profile", "-s", "--sandbox", "-a", "--ask-for-approval",
               "-C", "--cd", "--add-dir", "-i", "--image", "--enable", "--disable", "--local-provider", "--oss"}
# Cursor Agent's (core/agents.js CURSOR_VALUE; its --resume takes an optional id, read on its own).
CURSOR_VALUE = {"--model", "--mode", "--sandbox", "--workspace", "--output-format", "-H", "--header", "--plugin-dir",
                "--worktree-base", "--api-key"}
# A program word and its kind: Cursor Agent's CLI is cursor-agent, or agent as newer installs call it; cursor-chat is
# herdr-task's chat bridge that runs it as an Assistant (herdr-task cursor-chat, SHEP-6).
KINDS = {"claude": "claude", "codex": "codex", "cursor-agent": "cursor", "agent": "cursor", "cursor-chat": "cursor"}


def kind_of(word):
    return KINDS.get(os.path.basename(str(word)))


def base_argv(argv):
    """(kind, argv) for starting the agent in `argv` again: from its claude, codex or cursor-agent word on, without
    what resumed a conversation or its first message (core/agents.js freshArgv), or (None, None)."""
    argv = list(argv or [])
    at = next((i for i, a in enumerate(argv) if (i == 0 or not str(a).startswith("-")) and kind_of(a)), None)
    if at is None:
        return None, None
    kind, rest, out = kind_of(argv[at]), argv[at + 1:], [argv[at]]
    if argv[at] == "cursor-chat":
        out = ["herdr-task", "cursor-chat"]   # herdr-task's command, as on any machine's PATH
    i = 0
    while i < len(rest):
        a = rest[i]
        if kind == "claude":
            if a in ("--resume", "-r", "--session-id"):
                i += 2 if i + 1 < len(rest) and not rest[i + 1].startswith("-") else 1
                continue
            if re.match(r"^--(resume|session-id)=", a) or a in ("--continue", "-c", "--fork-session"):
                i += 1
                continue
            if a in CLAUDE_VALUE and i + 1 < len(rest):
                out += [a, rest[i + 1]]
                i += 2
                continue
        elif kind == "cursor":
            if i == 0 and a == "agent":
                i += 1
                continue
            if i == 0 and a == "resume" or a == "--continue" or re.match(r"^--resume=", a):
                i += 1
                continue
            if a == "--resume":
                i += 2 if i + 1 < len(rest) and not rest[i + 1].startswith("-") else 1
                continue
            if a in CURSOR_VALUE and i + 1 < len(rest):
                out += [a, rest[i + 1]]
                i += 2
                continue
        else:
            if i == 0 and a in ("resume", "fork"):
                i += 2 if i + 1 < len(rest) and not rest[i + 1].startswith("-") else 1
                continue
            if a == "--last":
                i += 1
                continue
            if a in CODEX_VALUE and i + 1 < len(rest):
                out += [a, rest[i + 1]]
                i += 2
                continue
        # A word that isn't a flag or a flag's value: a session's id or a first message.
        if a.startswith("-"):
            out.append(a)
        i += 1
    return kind, out


def resume_argv(kind, argv, session, message=None):
    """argv (base_argv's) resuming `session`, with a first message when given."""
    tail = [message] if message else []
    if kind in ("claude", "cursor"):
        return [*argv, "--resume", session, *tail]
    return [argv[0], "resume", *argv[1:], session, *tail]


def lost_message(ref=None, template=None):
    """A new agent's first message once its session is gone (core/chat-view.js lostMessage)."""
    msg = f"<restart>{FRESH}</restart>"
    if ref:
        msg += f"\n\nYou work on task {ref}: read its brief with `herdr-task show {ref}` and carry on from what is already done."
    body = "---".join(re.split(r"^---[ \t]*$", template or "", flags=re.M)[2:]).strip()
    if body:
        msg += f"\n\n{body}"
    return msg


def without_caller():
    """The environment for hc send into a shell: no HC_TERMINAL_ID, so hc names no caller. A caller that is an
    agent makes hc wrap the text in <hc from=…> when the shell reports its status too (herdr-core's tagged()),
    and bash or zsh then fails to run the line (SHEP-202, GitHub #925). The line is the person's, not an agent's."""
    return {k: v for k, v in os.environ.items() if k != "HC_TERMINAL_ID"}


def shell_line(shell, cwd, env, argv, direct=False):
    """The payload runs in the recovered shell, using its cwd and launch environment. `direct`
    bypasses the person's aliases and functions, as when the agent first launched without a shell."""
    fish = shell == "fish"
    quote = fish_word if fish else shlex.quote
    words = " ".join(quote(str(a)) for a in argv)
    if direct:
        words = f"command {words}"
    pre = " ".join(f"{k}={quote(str(v))}" for k, v in sorted((env or {}).items()))
    cmd = f"{pre} {words}" if pre else words
    line = f"cd {quote(cwd)} && {cmd}" if cwd else cmd
    # The recovered shell has the holder's environment: clear a parent Claude Code session's markers
    # first (SHEP-86, launch.CLEAN_ENV).
    clean = f"for v in ({ENV_TO_CLEAN}); set -e $v; end;" if fish else CLEAN_ENV
    return f"{clean} {line}"


def fish_word(word):
    # Inside fish's single quotes, backslashes and apostrophes escape differently from POSIX sh.
    return "'" + word.replace("\\", "\\\\").replace("'", "\\'") + "'"


def payload_dir():
    PAYLOADS.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = PAYLOADS.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise OSError("Recovery files need a private directory owned by this user")
    return PAYLOADS


def expire_payloads(folder):
    """Remove handoffs the shell never read, even if their terminal or scheduler went away."""
    cutoff = time.time() - START_MS / 1000
    for path in folder.glob("launch-*"):
        try:
            st = path.lstat()
            if stat.S_ISREG(st.st_mode) and st.st_mtime < cutoff:
                path.unlink()
        except FileNotFoundError:
            pass


def stage_launch(k, rec, argv, direct):
    shell = os.path.basename((k.get("argv") or [""])[0])
    fish = shell == "fish"
    quote = fish_word if fish else shlex.quote
    fd, name = tempfile.mkstemp(prefix="launch-", dir=payload_dir())
    path = Path(name)
    try:
        word = quote(name)
        # The first reader to unlink the file owns the launch. Others may already have opened it.
        # Use the existing shell for its aliases and functions. Other shells launch through sh,
        # as their usual worker launch also skips using that shell to interpret the agent argv.
        head = "source" if fish else "." if shell in POSIX_SHELLS else "/bin/sh"
        line = f"{head} {word}"
        if len(os.fsencode(line)) >= 1024 or "\n" in line or "\r" in line:
            raise OSError("Recovery file path is too long for a terminal command")
        marker = quote(START_MARKER + path.name)
        shell_pid = "$fish_pid" if fish else "$PPID" if head == "/bin/sh" else "$$"
        # A queued send can arrive after another crash. Only this shell can consume it.
        same_shell = f'command test "{shell_pid}" = {int(k["pid"])}'
        consume = f"command rm -- {word} 2>/dev/null"
        opening = f"if {same_shell}; and {consume}" if fish else f"if {same_shell} && {consume}; then"
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = None
            f.write(opening + "\n")
            f.write(f"printf '%s\\n' {marker}\n")
            f.write(shell_line(shell, rec.get("cwd") or k.get("cwd"), env_of(k), argv, direct) + "\n")
            f.write("end\n" if fish else "fi\n")
    except BaseException:
        if fd is not None:
            os.close(fd)
        path.unlink(missing_ok=True)
        raise
    return path, line


def read_record(k):
    try:
        rec = json.loads(((k.get("labels") or {}).get(LABEL)) or "null")
    except ValueError:
        return None
    return rec if isinstance(rec, dict) else None


def write_record(k, rec):
    return run(["hc", "label", k["address"], f"{LABEL}={json.dumps(rec, separators=(',', ':'))}"]).returncode == 0


def watched(k):
    """An Assistant or a task's agent (its worker or reviewer): what comes back."""
    labels = k.get("labels") or {}
    return labels.get("herdr.role") == "coordinator" or k.get("template") in ASSISTANT_TEMPLATES or bool(labels.get("herdr.task"))


def task_ref(k):
    """A task agent's task id (herdr-task names its agents shep-30-fix-login)."""
    m = re.match(r"^([a-z][a-z0-9]*)-(\d+)(?:-|$)", k.get("name") or "")
    return f"{m.group(1).upper()}-{m.group(2)}" if m and (k.get("labels") or {}).get("herdr.task") else None


def env_of(k):
    """What the agent's launch set besides its argv: a task's browser (launch.launch)."""
    key = (k.get("labels") or {}).get("herdr.task")
    return {"HERDR_BROWSER_TASK": key} if key else {}


def confirmed(rec, new):
    return (rec and rec.get("attempt") and not rec.get("failed") and rec.get("pid") == new["pid"]
            and rec.get("kind") == new["kind"] and (rec.get("how") == "fresh" or rec.get("session") == new["session"]))


def record_of(k, rec=None):
    """How to start the running agent in `k` again on its own session, or None."""
    fg = k.get("foreground") or {}
    pid = fg.get("pid")
    if not pid:
        return None
    # Its launch argv says how it started (in the person's shell, as a task's agent, or not); one typed
    # into a shell (argv: the shell) has only its process's.
    kind, argv = base_argv(k.get("argv"))
    launch = k.get("argv") or []
    shell = any(os.path.basename(str(a)) in SHELLS for a in launch[:launch.index(argv[0])]) if kind else True
    if not kind:
        kind, argv = base_argv(fg.get("argv"))
        if kind and argv[0] != "herdr-task":
            argv[0] = "cursor-agent" if kind == "cursor" else kind
    if not kind:
        return None
    sid, log = session_of(pid)
    if not sid or (kind == "codex" and codex_parent_id(log) != sid):
        return None
    new = {"kind": kind, "session": sid, "log": log, "argv": argv, "cwd": fg.get("cwd") or k.get("cwd"),
           "pid": k.get("pid"), "working": status_word(k) in ("working", "blocked"), "shell": shell}
    # A recovered terminal's argv now names its shell. Keep the recorded launch mode and base
    # flags for that agent, so the next crash neither adds aliases to direct launches nor reapplies
    # flags the user's shell already added.
    if rec and rec.get("argv") and rec.get("kind") == kind and (rec.get("recovered_pid") == pid or confirmed(rec, new)):
        new.update(argv=rec["argv"], shell=bool(rec.get("shell")), recovered_pid=pid)
    return new


def task_of(k):
    """A task agent's task (read only), or None (gone, archived)."""
    from .store import read_list
    from .base import STORE
    key = (k.get("labels") or {}).get("herdr.task") or ""
    slug, _, n = key.rpartition("#")
    d = read_list(os.path.join(STORE, slug + ".json")) if slug and n.isdigit() else None
    return next((t for t in (d or {}).get("tasks") or [] if t.get("id") == int(n)), None)


def task_record(k, t):
    """A task agent with no record of its own: the session its task recorded (sessions.refresh_sessions)."""
    from .launch import own_argv
    a = next((a for a in (t.get("agents") or []) + (t.get("reviewers") or []) if a.get("address") == k["address"]), None)
    kind, argv = base_argv((a or {}).get("argv"))
    if not kind:
        return None
    if (k.get("labels") or {}).get("herdr.role") != "reviewer":
        argv = own_argv(argv, k.get("cwd"))
    return {"kind": kind, "session": a.get("session"), "log": a.get("log"), "argv": argv, "cwd": k.get("cwd"),
            "pid": None, "working": t.get("state") == "running", "shell": True}


def template_of(name="assistant"):
    """(command, text) of a herdr-core template on this machine."""
    try:
        with open(os.path.join(HOME, ".config", "herdr-core", "templates", f"{name}.md")) as f:
            text = f.read()
    except OSError:
        return None, None
    head = re.match(r"^---\n([\s\S]*?)\n---", text)
    m = re.search(r"^command:[ \t]*(.+)$", head.group(1), re.M) if head else None
    cmd = re.sub(r"^exec\s+", "", m.group(1).strip()) if m else None
    return cmd, text


def restarted(k):
    """A terminal the core gave a new process (a plain shell) since its agent ran there, and where
    no agent runs now."""
    fg = os.path.basename((k.get("foreground") or {}).get("name") or (k.get("argv") or [""])[0])
    return k.get("state") == "live" and k.get("pid") and fg in SHELLS and not agent_running(k)


def bare_shell(k):
    argv = k.get("argv") or []
    return bool(argv) and os.path.basename(argv[0]) in SHELLS and all(
        a in ("-i", "-l", "-il", "-li", "--login", "--interactive") for a in argv[1:])


def session_lost(k, rec):
    from .news import history_lines  # Codex: its screen alone (reading its history scrolls it, SHEP-14)
    screen = run(["hc", "read", k["address"], "--lines", str(history_lines(k, 40))]).stdout
    # An old error in scrollback must not launch a fresh session on top of a pending resume.
    _, marker, screen = screen.rpartition(START_MARKER + rec["attempt"])
    return bool(marker and LOST.search("\n".join(screen.split("\n")[-30:])))


def plan(k, rec, running):
    """What to do in `k` now: (how, argv, direct, record) or None. `running`: the
    sessions agents run here now."""
    labels = k.get("labels") or {}
    assistant = labels.get("herdr.role") == "coordinator" or k.get("template") in ASSISTANT_TEMPLATES
    # A task's agent only while its task is at work (Working, or Ready for follow-ups): a finished
    # task's stays a shell, as its end would leave it.
    task = task_of(k) if labels.get("herdr.task") else None
    if labels.get("herdr.task") and (task or {}).get("state") not in ("running", "ready"):
        return None
    if rec and rec.get("pid") == k.get("pid"):
        # A shell submission is not proof of startup. Don't type again on an ambiguous result.
        if not rec.get("sent") or rec.get("failed"):
            return None
        expired = now() - rec["sent"] >= START_MS
        if rec.get("how") == "resume" and rec.get("attempt") and session_lost(k, rec):
            rec = dict(rec, session=None, log=None)
        else:
            return ("failed", None, False, rec) if expired else None
    if not rec:
        # From before records (or lost before the first one): only a terminal the core plainly gave a shell.
        if not bare_shell(k):
            return None
        rec = task_record(k, task) if task else None
    if rec and rec.get("kind") == "codex":
        log = saved_codex_log(rec)
        rec = dict(rec, log=log, session=rec.get("session") if log else None)
    if rec and rec.get("session") and rec["session"] in running:
        return ("running", None, False, rec)
    if rec and rec.get("session") and rec.get("log") and os.path.isfile(rec["log"]):
        argv = resume_argv(rec["kind"], rec["argv"], rec["session"], CUT if rec.get("working") else None)
        return ("resume", argv, not rec.get("shell"), rec)
    # Its session is gone: a new one, with the handover (and an Assistant's role, its template's words).
    command, template = template_of() if assistant else (None, None)
    argv = (rec or {}).get("argv") or (shlex.split(command) if command else None)
    if not argv:
        return None
    # Without a record, an Assistant starts as its template does: without the person's shell.
    rec = dict(rec or {}, kind=(rec or {}).get("kind") or base_argv(argv)[0],
               argv=argv, session=None, log=None, shell=bool((rec or {}).get("shell")))
    return ("fresh", [*argv, lost_message(task_ref(k), template)], not rec["shell"], rec)


def launch_failed(k, rec, report, why):
    write_record(k, dict(rec, failed=True))
    report.setdefault("revive_failed", []).append({"terminal": k["address"], "why": why})


def submit(k, rec, argv, direct, report):
    try:
        path, line = stage_launch(k, rec, argv, direct)
    except OSError:
        launch_failed(k, rec, report, "Could not prepare a private recovery file")
        return False
    delivered = False
    try:
        rec = dict(rec, attempt=path.name)
        # Record the attempt before sending. A tick that crashes after sending mustn't send again.
        if not write_record(k, rec):
            report.setdefault("revive_failed", []).append({"terminal": k["address"], "why": "Could not record recovery"})
            return False
        r = run(["hc", "send", k["address"], line], env=without_caller())
        if r.returncode != 0:
            launch_failed(k, rec, report, "Could not send the recovery command")
            return False
        delivered = True
        report.setdefault("revive_submitted", []).append({"terminal": k["address"], "how": rec["how"]})
        return True
    finally:
        if not delivered:
            path.unlink(missing_ok=True)


def revive_pass(report):
    """Records each running Assistant's and task agent's session here, and brings back the ones the
    core gave a plain shell."""
    if PAYLOADS.exists():
        try:
            expire_payloads(payload_dir())
        except OSError:
            report["revive_cleanup_error"] = "Could not clean up recovery files"
    d = hc_json("ls") or {}
    mine = [k for k in d.get("terminals") or [] if "/" not in k.get("address", "") and k.get("state") == "live"]
    terms = [x for x in (hc_json("get", k["address"]) for k in mine) if x and watched(x)]
    running, pending, back = set(), set(), []
    for k in terms:
        rec = read_record(k)
        active = agent_running(k)
        if (rec and rec.get("pid") == k.get("pid") and rec.get("how") == "resume" and rec.get("session")
                and not rec.get("failed") and (active or now() - (rec.get("sent") or 0) < START_MS)):
            pending.add(rec["session"])
        if active:
            new = record_of(k, rec)
            if new:
                running.add(new["session"])
                if rec != new and write_record(k, new) and confirmed(rec, new):
                    report.setdefault("revived", []).append({"terminal": k["address"], "how": rec["how"],
                                                           "session": new["session"]})
            elif rec and rec.get("kind") == "codex" and rec.get("session") and not saved_codex_log(rec):
                write_record(k, dict(rec, session=None, log=None))
        elif restarted(k):
            back.append((k, rec))
    for k, rec in back:
        step = plan(k, rec, running)
        if not step:
            continue
        how, argv, direct, rec = step
        if how == "failed":
            launch_failed(k, rec, report, "The terminal stayed at its shell")
            continue
        rec = {x: v for x, v in rec.items() if x not in ("attempt", "failed", "sent", "recovered_pid")}
        rec.update(pid=k["pid"], how=how)
        if how == "running":
            if write_record(k, rec):
                report.setdefault("revive_skipped", []).append({"terminal": k["address"], "how": how})
        elif how != "resume" or rec["session"] not in pending:
            if submit(k, dict(rec, sent=now()), argv, direct, report) and how == "resume":
                pending.add(rec["session"])
