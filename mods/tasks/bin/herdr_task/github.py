"""GitHub and merging: pull requests, checks, and finishing a merged task."""

import contextlib
import json
import os
import re
import shutil
from urllib.parse import urlencode

from .base import Fail, GH, git, hc_json, now, run, STORE
from .agents import agent_running, detail, live_agents, live_helpers, mid_turn_agents


# ---- GitHub ---------------------------------------------------------------------------------

def gh(*args, cwd=None, timeout=None):
    # gh not installed (or not on this caller's PATH, as a background service's): it doesn't work here, said plainly
    try:
        r = run([GH, *args], cwd=cwd or STORE, timeout=timeout)
    except FileNotFoundError:
        return False, "", "gh isn't installed here (GitHub CLI)"
    return r.returncode == 0, r.stdout.strip(), (r.stderr or r.stdout).strip()


def github(s):
    """The repo on GitHub ("owner/name") when it has a GitHub remote and gh works there; asked
    again after an hour. None: tasks merge locally. gh failing on a repo whose remote is on GitHub
    (a network blip, its sign-in lapsed) is never remembered as "not on GitHub" (#988: that hour of
    None merged a task locally while its pull request stayed open): None, with why in
    github_unreachable(s)."""
    if s.loc["kind"] != "repo" or not shutil.which(GH):
        return None
    g = s.data.get("github") or {}
    if g and now() - g.get("at", 0) < 3600000:
        return g.get("repo")
    ok, out, err = gh("repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner", cwd=s.loc["folder"])
    if not (ok and out) and not settled(err) and on_github(s.loc["folder"]):
        s.github_error = err or "gh couldn't read the repo"
        return None
    s.data["github"] = {"repo": out if ok and out else None, "at": now()}
    s.dirty = True
    return s.data["github"]["repo"]


# gh's answers that say for sure it won't work here (never signed in, no such repo or no access): tasks
# merge locally, as before; anything else (the network, GitHub's own errors) may pass.
SETTLED = ("auth login", "not logged in", "could not resolve to a repository", "none of the git remotes",
           "no git remotes", "not a git repository", "isn't installed")


def settled(err):
    return any(x in (err or "").lower() for x in SETTLED)


def on_github(folder):
    """A remote of the repo at folder points at github.com."""
    ok, out, _ = git(folder, "remote", "-v")
    return ok and bool(re.search(r"github\.com[:/]", out))


def github_unreachable(s):
    """Why GitHub couldn't be asked about a repo whose remote is there (github() said None), else None."""
    return getattr(s, "github_error", None) if s.loc["kind"] == "repo" and shutil.which(GH) else None


def released(s):
    """The task list's lock let go around slow git work (Store.released(), #1007); a no-op elsewhere."""
    let_go = getattr(s, "released", None)
    return let_go() if let_go else contextlib.nullcontext()


def remote_of(main):
    names = git(main, "remote")[1].split()
    return "origin" if "origin" in names else (names[0] if names else "origin")


def base_pushes(s, task):
    """Local evidence that this task pushed work to its explicitly selected base branch.

    A task can fast-forward to its base with no work of its own. Require a work commit in the
    task branch's reflog and a matching push in a remote-tracking reflog. A fetch is not a push.
    This also works for tasks started before existing PR handoffs were recorded on the task.
    """
    base, branch, start = (task.get(k) for k in ("base", "branch", "start"))
    if not (base and branch and base != branch and task.get("base_set")
            and task.get("base_by") != "space" and not task.get("pr")):
        return {}
    folder = s.loc["folder"]
    remotes = git(folder, "remote")[1].split()
    pushed = {}
    for remote in remotes:
        ok, out, _ = git(folder, "reflog", "show", "--format=%H%x09%gs", f"refs/remotes/{remote}/{base}")
        if ok:
            pushed[remote] = [line.split("\t", 1)[0] for line in out.splitlines() if line.endswith("\tupdate by push")]
    if not any(pushed.values()):
        return {}
    ok, out, _ = git(folder, "reflog", "show", "--format=%H%x09%gs", f"refs/heads/{branch}")
    if not ok:
        return {}
    changes = set()
    for line in out.splitlines():
        sha, _, action = line.partition("\t")
        if (sha != start and action.startswith(("commit", "cherry-pick", "rebase (finish)", "am", "merge "))
                and not action.endswith(": Fast-forward")):
            changes.add(sha)
    matched = {}
    for remote, tips in pushed.items():
        for sha in tips:
            if sha in changes and (not start or git(folder, "merge-base", "--is-ancestor", start, sha)[0]):
                matched[remote] = sha
                break
    return matched


def existing_pr_repo(s, remotes):
    """The selected GitHub repository must agree with both URLs of the repo's task remote."""
    folder = s.loc["folder"]
    remote = remote_of(folder)
    if remotes != [remote]:
        raise Fail(f"The push to the task's base branch needs to be on {remote}, its task remote.")
    ok, repo, _ = gh("repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner", cwd=folder)
    if not ok or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise Fail("Couldn't verify the task repository on GitHub just now.")
    for flag in ([], ["--push"]):
        ok, urls, _ = git(folder, "remote", "get-url", "--all", *flag, remote)
        match = re.fullmatch(r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)([^/\s]+/[^/\s]+)", urls)
        if not ok or not match or match[1].removesuffix(".git").lower() != repo.lower():
            raise Fail(f"The fetch and push URLs of {remote} must both point to {repo} for an existing PR hand-off.")
    return repo


def matches_existing_pr(repo, pr, target):
    """The REST payload confirms both repos, both branches and the pinned PR identity."""
    head, base = pr.get("head"), pr.get("base")
    if not isinstance(head, dict) or not isinstance(base, dict):
        return False
    return (pr.get("number") == target.get("number") and head.get("ref") == target.get("branch")
            and base.get("ref") == target.get("base") and pr.get("html_url") == target.get("url")
            and all(isinstance(end.get("repo"), dict) and str(end["repo"].get("full_name")).lower() == repo.lower()
                    for end in (head, base)))


def existing_pr_target(repo, branch):
    """Discover one open PR from this repo's exact head branch, then pin its identity for direct reads."""
    query = urlencode({"state": "open", "head": f"{repo.split('/')[0]}:{branch}", "per_page": 100})
    ok, out, _ = gh("api", "--paginate", f"repos/{repo}/pulls?{query}", "--jq", ".[]")
    try:
        candidates = [json.loads(line) for line in out.splitlines()] if ok else None
    except ValueError:
        candidates = None
    if candidates is None:
        raise Fail(f"Couldn't verify the open pull request for {branch} on GitHub just now.")
    if len(candidates) != 1:
        raise Fail(f"Expected one open pull request for {repo}:{branch}, found {len(candidates)}.")
    pr = candidates[0]
    if not isinstance(pr, dict):
        raise Fail(f"GitHub returned incomplete pull request details for {branch}.")
    number, base = pr.get("number"), pr.get("base")
    url = f"https://github.com/{repo}/pull/{number}"
    target = {"repo": repo, "number": number, "branch": branch,
              "base": base.get("ref") if isinstance(base, dict) else None, "url": pr.get("html_url")}
    if (type(number) is not int or number < 1 or not target["base"] or target["base"] == branch
            or str(target["url"]).lower() != url.lower() or pr.get("state") != "open"
            or not matches_existing_pr(repo, pr, target)):
        raise Fail(f"Couldn't verify pull request #{number}'s repository and branches for {branch}.")
    return target


class ReadyChanged(Fail):
    """The task changed while Ready had its store unlocked."""


def pr_branch(task):
    return task["worktree"], task["branch"], (task.get("pr") or {}).get("branch") or task["branch"]


@contextlib.contextmanager
def delivery_unlocked(s, task):
    fields = ("worktree", "branch", "state", "ready_at", "head", "pr", "handoff")

    def delivery_state():
        return tuple(task.get(k) for k in fields)

    before = delivery_state()
    try:
        with released(s):
            yield
    finally:
        tasks = s.data.get("tasks") if getattr(s, "released", None) else None
        if before != delivery_state() or (tasks is not None and not any(t is task for t in tasks)):
            raise ReadyChanged("The task changed during PR delivery. Run ready again.")


def remote_tip(wt, remote, ref):
    # Read the server that will receive the push, even when origin has a separate push URL.
    ok, urls, _ = git(wt, "remote", "get-url", "--push", "--all", remote)
    if not ok or len(urls.splitlines()) != 1:
        raise Fail(f"Couldn't resolve a single push destination for {remote}. Check your Git remote and run ready again.")
    ok, rows, _ = git(wt, "ls-remote", "--refs", "--", urls, ref)
    if ok and not rows:
        return urls, None
    fields = rows.split()
    if ok and len(fields) == 2 and fields[1] == ref and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", fields[0]):
        return urls, fields[0]
    raise Fail(f"Couldn't read {remote}'s {ref.removeprefix('refs/heads/')}. Check remote access and run ready again.")


def pr_prepare(s, task, repo, head):
    """Bring a behind worktree up to its PR branch before Ready checks the commit."""
    if not (task.get("pr") or {}).get("number") and pr_at_tip(task, repo):
        s.dirty = True
    wt, br, to = pr_branch(task)
    remote = remote_of(s.loc["folder"])
    ref = f"refs/heads/{to}"
    with delivery_unlocked(s, task):
        url, there = remote_tip(wt, remote, ref)
        if there and there != head:
            if not git(wt, "cat-file", "-e", f"{there}^{{commit}}")[0] and not git(
                    wt, "fetch", "--no-tags", "--no-write-fetch-head", "--", url, there)[0]:
                raise Fail(f"Couldn't fetch the current head of {remote}/{to}. Check remote access and run ready again.")
            if not git(wt, "merge-base", "--is-ancestor", there, head)[0]:
                if not git(wt, "merge-base", "--is-ancestor", head, there)[0]:
                    raise Fail(f"Couldn't fast-forward {br}: its history and {remote}/{to} have diverged or couldn't be verified. "
                               "Fetch and reconcile the branches, then run ready again.")
                ff_pr_branch(wt, br, head, there, f"{remote}/{to}")
                head = there
    if git(wt, "rev-parse", "HEAD")[1] != head:
        raise Fail("The worktree changed while checking the pull request. Run ready again.")
    return head


def ff_pr_branch(wt, br, head, there, target):
    top = git(wt, "rev-parse", "--show-toplevel")[1]
    if (not top or os.path.realpath(top) != os.path.realpath(wt)
            or git(wt, "symbolic-ref", "--quiet", "HEAD")[1] != f"refs/heads/{br}"
            or git(wt, "rev-parse", "HEAD")[1] != head):
        raise Fail(f"Couldn't fast-forward to {target}. Check out {br} in its task worktree and run ready again.")
    clean, changes, _ = git(wt, "status", "--porcelain", "--untracked-files=no")
    if not clean or changes:
        raise Fail(f"Couldn't fast-forward to {target}. Finish or save local changes and run ready again.")
    ok, out, err = git(wt, "merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", there)
    if not ok:
        raise Fail(f"Couldn't fast-forward to {target}. Resolve the worktree issue and run ready again.\n{push_error(out, err)}")


def pr_push(s, task, repo, *, head=None):
    """Deliver the selected commit with a non-force push, outside the task-list lock (#1007)."""
    wt, br, to = pr_branch(task)
    remote = remote_of(s.loc["folder"])
    ref = f"refs/heads/{to}"
    with delivery_unlocked(s, task):
        has, tip, _ = git(wt, "rev-parse", "--verify", "--quiet", f"refs/heads/{br}")
        if not has or not tip or (head is not None and tip != head):
            raise Fail(f"The commit on {br} changed or couldn't be read. Check the task worktree and run ready again.")
        _, there = remote_tip(wt, remote, ref)
        if there != tip:
            # A configured mirror would force updates. Deliver just this commit and branch.
            ok, out, err = git(wt, "-c", f"remote.{remote}.mirror=false", "push", "--no-follow-tags", "--", remote, f"{tip}:{ref}")
            if not ok:
                raise Fail(f"Couldn't push {br}" + (f" to {to}" if to != br else "")
                           + f". Resolve the push failure and run ready again.\n{push_error(out, err)}")
            if to == br:
                git(wt, "branch", f"--set-upstream-to={remote}/{br}", br)
    if head is not None and git(wt, "rev-parse", "HEAD")[1] != head:
        raise Fail("The worktree moved during PR delivery. Run ready again to check its current commit.")


def pr_open(s, task, repo, summary=None, *, head=None):
    """Pushes the task's branch and opens its pull request (or keeps the open one, also one opened
    by hand or by its agent for the branch: SHEP-13's "already exists"). Its description follows
    each ready (#1004) when Herdr wrote it."""
    br = task["branch"]
    # Continuing a pull request already open on another branch, its work pushed there (#828): that
    # one is the task's, never a second with the same commits.
    if not (task.get("pr") or {}).get("number") and pr_at_tip(task, repo):
        s.dirty = True
    pr_push(s, task, repo, head=head)
    pr = task.get("pr") or {}
    if pr.get("number"):
        ok, out, _ = gh("pr", "view", str(pr["number"]), "--repo", repo, "--json", "state", "-q", ".state")
        if ok and out == "OPEN":
            pr_describe(s, task, summary)
            if summary:
                pr_note(task, repo, summary)
            return pr
        if pr.get("branch"):
            # The other branch's pull request it continued was closed or merged: its own branch from here.
            task.pop("pr")
            s.dirty = True
            return pr_open(s, task, repo, summary, head=head)
    if pr_adopt(task, repo):
        pr_describe(s, task, summary)
        if summary:
            pr_note(task, repo, summary)
        return task["pr"]
    # SHEP-59: never a second pull request for a branch that already had one merged (one at its tip
    # is done before this: already_merged()); commits made since go on a new branch.
    done = pr_merged(task, repo)
    if done:
        raise Fail(f"Pull request #{done['number']} for {br} is already merged, and {br} has commits since. "
                   f"Put them on a new branch (a new task) rather than a second pull request.")
    ok, out, err = gh("pr", "create", "--repo", repo, "--head", br, "--base", task.get("base") or "main",
                      "--title", pr_title(s, task), "--body", pr_body(s, task, summary))
    if not ok or not out:
        raise Fail(f"Couldn't open a pull request: {err}")
    url = out.split()[-1]
    task["pr"] = {"number": int(url.rstrip("/").split("/")[-1]), "url": url, "repo": repo}
    if summary and summary.strip():
        task["pr_note"] = {"number": task["pr"]["number"], "said": summary.strip()}  # its body says it already
    return task["pr"]


def push_error(out, err, lines=15):
    """What a failed push said, for ready's refusal (#963): a pre-push hook's own words (what failed,
    where its log is) often go to stdout, which git leaves there; both, its last lines only."""
    said = [x for x in (out + "\n" + err).splitlines() if x.strip()]
    return "\n".join(said[-lines:]) or "git push failed"


def pr_note(task, repo, summary):
    """Ready's summary on the task's open pull request: one comment, edited in place on a later ready, and
    nothing when it says the same as last time (#1058: each ready posted another copy under the person's
    name). task["pr_note"] = {number, id (the comment's), said}, for the pull request it was on."""
    summary = (summary or "").strip()
    number = task["pr"]["number"]
    note = task.get("pr_note") or {}
    if note.get("number") != number:
        note = {"number": number}
    if not summary or note.get("said") == summary:
        return
    if note.get("id"):
        ok, _, _ = gh("api", "-X", "PATCH", f"repos/{repo}/issues/comments/{note['id']}", "-f", f"body={summary}")
        if ok:
            task["pr_note"] = {**note, "said": summary}
            return
    # none yet, or it was deleted: a new one, its id (gh prints the comment's link, …#issuecomment-<id>) kept
    ok, out, _ = gh("pr", "comment", str(number), "--repo", repo, "--body", summary)
    if ok:
        m = re.search(r"#issuecomment-(\d+)", out or "")
        task["pr_note"] = {"number": number, "id": int(m.group(1)) if m else None, "said": summary}


def pr_describe(s, task, summary=None):
    """#1004: an open pull request whose description Herdr wrote (pr_body(), "Task: SHEP-n" first)
    gets the one this ready says (its summary, details and proof); one written by a person or an
    agent, or another branch's it continues (#828), is left as it is."""
    pr = task.get("pr") or {}
    if not pr.get("number") or pr.get("branch"):
        return
    ok, body, _ = gh("pr", "view", str(pr["number"]), "--repo", pr["repo"], "--json", "body", "-q", ".body")
    want = pr_body(s, task, summary)
    if ok and body.strip().splitlines()[:1] == [f"Task: {s.ref(task)}"] and body.strip() != want.strip():
        gh("pr", "edit", str(pr["number"]), "--repo", pr["repo"], "--body", want)


def pr_title(s, task):
    """Use the task's title without its internal Herdr reference."""
    title = " ".join(str(task.get("title") or "").split())
    ref = rf"(?<![\w-]){re.escape(s.ref(task))}(?![\w-])"
    tag = rf"(?:\[\s*{ref}\s*\]|\(\s*{ref}\s*\)|{ref})"
    divider = r"(?:[:|–—]|(?<!\S)-(?!\S))"
    # Keep one divider when the reference occupies a whole section of the title.
    title = re.sub(rf"({divider})\s*{tag}\s*\1", r"\1", title, flags=re.I)
    # Drop an edge divider with its tag and keep sentence punctuation next to the remaining text.
    title = re.sub(rf"^{tag}(?:\s*{divider})?"
                   rf"|(?:{divider}\s*)?{tag}$"
                   rf"| {tag}(?=[,.!?;:)])"
                   rf"|{tag}", "", title, flags=re.I)
    return " ".join(title.split()) or "Update project"


def pr_body(s, task, summary=None):
    """Short: the task's ref, what ready said (summary), the details and its proof's title. Never the
    brief: that stays with the task in Shepherdr."""
    lines = [f"Task: {s.ref(task)}"]
    if summary and summary.strip():
        lines += ["", "## Summary", "", summary.strip()]
    if (task.get("details") or "").strip():
        lines += ["", "## Details", "", task["details"].strip()]
    proof = (task.get("proof") or {}).get("title")
    if proof:
        lines += ["", "## Proof", "", f"Shepherdr's proof artifact: {proof}"]
    return "\n".join(lines)


def pr_adopt(task, repo):
    """The open pull request for the task's branch, opened by hand or by its agent, recorded on the
    task; None when there is none (SHEP-13: ready failed with "already exists"). Only one from this
    repo (never a fork's branch of the same name), into the task's base, at the branch's tip here."""
    ok, out, _ = gh("pr", "list", "--repo", repo, "--head", task["branch"], "--state", "open",
                    "--json", "number,url,isCrossRepository,baseRefName,headRefOid")
    tip_ok, tip, _ = git(task["worktree"], "rev-parse", task["branch"])
    try:
        found = next((p for p in json.loads(out) if not p.get("isCrossRepository")
                      and p.get("baseRefName") == (task.get("base") or "main")
                      and tip_ok and tip and p.get("headRefOid") == tip), None) if ok and out else None
    except (ValueError, TypeError, AttributeError):
        found = None
    if found:
        task["pr"] = {"number": found["number"], "url": found["url"], "repo": repo}
    return task.get("pr") if found else None


def pr_for_branch(task, repo):
    """The open pull request from this repo for the task's branch into its base, whatever its head
    (opened by its agent, ready never knowing: #988), as gh lists it, or None."""
    ok, out, _ = gh("pr", "list", "--repo", repo, "--head", task["branch"], "--state", "open",
                    "--json", "number,url,isCrossRepository,baseRefName,headRefOid")
    try:
        return next((p for p in json.loads(out) if not p.get("isCrossRepository")
                     and p.get("baseRefName") == (task.get("base") or "main")), None) if ok and out else None
    except (ValueError, TypeError, AttributeError):
        return None


def pr_at_tip(task, repo):
    """An open pull request from this repo, into the task's base, on another branch whose head is
    exactly the task branch's tip: recorded on the task, else None (#828)."""
    ok, tip, _ = git(task["worktree"], "rev-parse", "--verify", "--quiet", f"refs/heads/{task['branch']}")
    if not (ok and tip):
        return None
    ok, out, _ = gh("pr", "list", "--repo", repo, "--state", "open", "--search", tip,
                    "--json", "number,url,isCrossRepository,baseRefName,headRefName,headRefOid")
    try:
        found = next((p for p in json.loads(out) if not p.get("isCrossRepository") and p.get("headRefOid") == tip
                      and p.get("headRefName") and p.get("headRefName") != task["branch"]
                      and p.get("baseRefName") == (task.get("base") or "main")), None) if ok and out else None
    except (ValueError, TypeError, AttributeError):
        found = None
    if found:
        task["pr"] = {"number": found["number"], "url": found["url"], "repo": repo, "branch": found["headRefName"]}
    return task.get("pr") if found else None


def pr_merged(task, repo):
    """The merged pull request for the task's branch (from this repo, into its base), or None
    (SHEP-59: a squash merge leaves the branch's commits out of the base)."""
    ok, out, _ = gh("pr", "list", "--repo", repo, "--head", task["branch"], "--state", "merged",
                    "--json", "number,url,isCrossRepository,baseRefName,headRefOid,mergeCommit")
    try:
        return next((p for p in json.loads(out) if not p.get("isCrossRepository")
                     and p.get("baseRefName") == (task.get("base") or "main")), None) if ok and out else None
    except (ValueError, TypeError, AttributeError):
        return None


def landed(s, task):
    """Its own work is in its base branch, though not as its commits (squash-merged, SHEP-59):
    merging its tip into the base, here or on its remote, would change nothing. Only a branch with
    work of its own (own_work()): one that just caught up with its base is never merged."""
    if not own_work(s, task):
        return False
    main, base = s.loc["folder"], task.get("base") or "main"
    ok, tip, _ = git(main, "rev-parse", "--verify", "--quiet", f"refs/heads/{task.get('branch')}")
    tip = tip if ok and tip else task.get("head")
    for ref in (base, f"refs/remotes/{remote_of(main)}/{base}"):
        ok, tree, _ = git(main, "merge-tree", "--write-tree", ref, tip)
        has, have, _ = git(main, "rev-parse", "--verify", "--quiet", f"{ref}^{{tree}}")
        if ok and has and tree and tree.split()[0] == have:
            return True
    return False


def already_merged(s, task):
    """SHEP-59: its work is already in its base (its pull request merged, squash too, or nothing left
    to merge): ready and the tick mark it done instead of opening a pull request. Returns the merged
    pull request ({} when merged without one), or None. Its pull request is recorded on the task."""
    if merged_here(s, task):
        return {}
    repo = github(s)
    tip = task.get("head")
    if repo:
        main = s.loc["folder"]
        git(main, "fetch", "--quiet", remote_of(main), task.get("base") or "main")
        tip = git(main, "rev-parse", "--verify", "--quiet", f"refs/heads/{task.get('branch')}")[1] or tip
        if task.get("pr"):
            v = pr_view(task)
            if v and v.get("state") == "MERGED" and v.get("headRefOid") == tip:
                return {**task["pr"], "mergeCommit": v.get("mergeCommit")}
        found = pr_merged(task, repo)
        if found and found.get("headRefOid") == tip:
            task["pr"] = {"number": found["number"], "url": found["url"], "repo": repo}
            return {**task["pr"], "mergeCommit": found.get("mergeCommit")}
    return {} if landed(s, task) else None


BAD = {"FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"}
PENDING = {"QUEUED", "IN_PROGRESS", "PENDING", "WAITING", "REQUESTED", "EXPECTED"}


VIEW = "state,mergeable,headRefOid,mergeCommit,reviewDecision,mergeStateStatus"
# SHEP-179: a token that may read a pull request but not its checks (a fine-grained one without Checks: read, as
# the exe.dev GitHub integration's) gets GitHub's "Resource not accessible" for them: a permission, never a blip.
DENIED = ("resource not accessible", "http 403", "must have", "not have permission", "insufficient scope")
CANT_READ_CHECKS = "Can't read GitHub checks here: check them on GitHub."
CHECKS_PERMISSION = "Checks: read and Commit statuses: read"


def denied(err):
    return any(x in (err or "").lower() for x in DENIED)


def pr_view(task):
    """The pull request as GitHub has it (gh pr view's fields), or None when GitHub couldn't be asked. Its checks
    (statusCheckRollup) unreadable here (SHEP-179): the rest still read, the checks asked another way (check_rows());
    neither works: "checks_unknown" set, never a wait for checks nobody can see."""
    pr = task["pr"]
    view = lambda fields: gh("pr", "view", str(pr["number"]), "--repo", pr["repo"], "--json", fields)
    ok, out, err = view(VIEW + ",statusCheckRollup")
    rest = not ok and denied(err)
    if rest:
        ok, out, _ = view(VIEW)
    try:
        v = json.loads(out) if ok else None
    except ValueError:
        return None
    if not isinstance(v, dict):
        return v
    if rest:
        rows, whole = check_rows(pr["repo"], v.get("headRefOid"))
        v["statusCheckRollup"] = rows
        if not whole:
            v["checks_unknown"] = True
    if v.get("statusCheckRollup"):
        v["statusCheckRollup"] = latest_checks(v["statusCheckRollup"])
    if v.get("state") == "OPEN" and not pr_pending(v) and runs_pending(pr["repo"], v.get("headRefOid")):
        # #1044: a workflow run at its head not finished, its jobs not all shown as checks yet (a job
        # that waits on another's needs, a run waiting for a runner): its checks still run.
        v["runs_pending"] = True
    return v


def runs_pending(repo, sha):
    """GitHub Actions has a run at commit sha not finished yet (queued, waiting, in progress). False
    when none, or GitHub couldn't say."""
    if not sha:
        return False
    ok, out, _ = gh("api", f"repos/{repo}/actions/runs?head_sha={sha}&per_page=50", "-q", "[.workflow_runs[].status]")
    try:
        states = json.loads(out) if ok else []
    except ValueError:
        return False
    return any(st != "completed" for st in states if isinstance(st, str))


def check_rows(repo, sha):
    """A commit's checks from GitHub's REST API (check runs and commit statuses), as statusCheckRollup's rows:
    (rows, whole). whole: both could be read. A token with one permission but not the other still sees part."""
    rows, whole = [], bool(sha)
    if not sha:
        return rows, False
    ok, out, _ = gh("api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100")
    try:
        for c in json.loads(out).get("check_runs") or [] if ok else []:
            rows.append({"name": c.get("name"), "status": (c.get("status") or "").upper(),
                         "conclusion": (c.get("conclusion") or "").upper(), "startedAt": c.get("started_at") or "",
                         "completedAt": c.get("completed_at") or "",
                         "workflowName": ((c.get("app") or {}).get("slug") or "")})
    except (ValueError, AttributeError):
        ok = False
    whole = whole and ok
    ok, out, _ = gh("api", f"repos/{repo}/commits/{sha}/status")
    try:
        for c in json.loads(out).get("statuses") or [] if ok else []:
            rows.append({"context": c.get("context"), "state": (c.get("state") or "").upper(),
                         "startedAt": c.get("updated_at") or c.get("created_at") or ""})
    except (ValueError, AttributeError):
        ok = False
    return rows, whole and ok


def note_checks(s, task, v):
    """Remembers on the folder's task list whether its GitHub checks could be read (`shepherdr doctor` warns while
    they can't), and on the task's pull request (the Accept card says so)."""
    pr = task.get("pr") or {}
    if v.get("checks_unknown"):
        if not pr.get("checks_unknown"):
            pr["checks_unknown"] = True
        s.data["github_checks"] = {"repo": pr.get("repo"), "at": now(), "denied": True}
        s.dirty = True
    else:
        if pr.pop("checks_unknown", None) or (s.data.get("github_checks") or {}).get("repo") == pr.get("repo"):
            s.data.pop("github_checks", None)
            s.dirty = True


def latest_checks(rows):
    """Each check by its newest run (#781): a run that a newer run of the same check superseded (a
    workflow's cancel-in-progress leaves it CANCELLED beside the one that passed) is left out."""
    newest = {}
    for i, c in enumerate(rows):
        name = c.get("name") or c.get("context")
        key = (c.get("workflowName") or "", name) if name else i
        when = c.get("startedAt") or c.get("completedAt") or ""
        if key not in newest or when >= newest[key][0]:
            newest[key] = (when, c)
    return [c for _, c in newest.values()]


BEHIND = "It is behind its base branch, which must be up to date to merge."


def pr_problem(v):
    """What keeps a pull request from merging, for the person; None when nothing does."""
    if v.get("state") == "CLOSED":
        return "The pull request was closed."
    if v.get("mergeable") == "CONFLICTING":
        return "It conflicts with the base branch."
    checks = v.get("statusCheckRollup") or []
    bad = [c.get("name") or c.get("context") or "a check" for c in checks
           if (c.get("conclusion") or c.get("state") or "").upper() in BAD]
    if bad:
        return "Checks failing: " + ", ".join(bad[:3]) + (" and more." if len(bad) > 3 else ".")
    # #743: the base requires it up to date with itself (GitHub says BEHIND only under that rule).
    if v.get("mergeStateStatus") == "BEHIND":
        return BEHIND
    return None


def pr_pending(v):
    if v.get("runs_pending"):
        return True
    return any((c.get("status") or c.get("state") or "").upper() in PENDING and not (c.get("conclusion") or "")
               for c in v.get("statusCheckRollup") or [])


def needs_approval(v):
    """#743: the base requires an approving review that hasn't landed (or changes were asked for):
    a merge can't go through yet, and that is nobody's problem to fix here; it waits calmly."""
    return v.get("reviewDecision") in ("REVIEW_REQUIRED", "CHANGES_REQUESTED")


QUEUE_QUERY = """query($owner: String!, $name: String!, $n: Int!) { repository(owner: $owner, name: $name) {
  pullRequest(number: $n) { state isInMergeQueue autoMergeRequest { enabledAt }
    timelineItems(last: 1, itemTypes: [REMOVED_FROM_MERGE_QUEUE_EVENT]) { nodes { ... on RemovedFromMergeQueueEvent { reason } } } } } }"""


def queue_entry(task):
    """Its pull request in GitHub's merge queue (#802): {"in": in the queue, "auto": set to merge by
    itself (it joins the queue once its checks pass), "reason": why the queue last removed it}, or
    None when GitHub couldn't say."""
    pr = task["pr"]
    owner, _, name = pr["repo"].partition("/")
    ok, out, _ = gh("api", "graphql", "-f", f"query={QUEUE_QUERY}", "-f", f"owner={owner}", "-f", f"name={name}",
                    "-F", f"n={pr['number']}")
    try:
        p = json.loads(out)["data"]["repository"]["pullRequest"] if ok else None
    except (ValueError, TypeError, KeyError):
        p = None
    if not isinstance(p, dict):
        return None
    removed = ((p.get("timelineItems") or {}).get("nodes") or [{}])[-1] or {}
    return {"in": bool(p.get("isInMergeQueue")), "auto": bool(p.get("autoMergeRequest")),
            "reason": removed.get("reason"), "state": p.get("state")}


def drop_branch(s, task):
    """After GitHub's merge queue merged it: its branch on GitHub goes, as --delete-branch would have
    (gh refuses that flag on a queue, #801). Already gone (the repo deletes merged branches): fine."""
    if task.get("branch"):
        main = s.loc["folder"]
        # --no-verify: a pre-push hook (a typecheck) checks what is pushed; a deletion has nothing to
        # check, and the hook would hold the task list's lock for minutes (#1007).
        git(main, "push", "--quiet", "--no-verify", remote_of(main), "--delete", task["branch"])


def queue_merge(task, head):
    """Asks GitHub to merge its pull request (squash) at exactly head: merged now, or queued in its
    merge queue. Never --delete-branch (#1045: drop_branch() once it merged). (ok, err)."""
    pr = task["pr"]
    ok, _, err = gh("pr", "merge", str(pr["number"]), "--repo", pr["repo"], "--squash", "--match-head-commit", head or "")
    return ok, err


# #1044, #1018: a pull request just pushed shows no checks until GitHub starts them, which can take
# minutes. No checks yet is never "none set up" while its repo says some will come: its workflows at
# its head run on pull requests, or GitHub blocks the merge with none there (a required check).
NO_CHECKS_MS = 30000  # no workflow of its own: this long for checks from elsewhere (another CI's statuses)
MAYBE_CHECKS_MS = 5 * 60000  # a workflow whose filters (paths, branches, a push) may leave it out: this long
CHECKS_START_MS = 20 * 60000  # one that runs on it: this long, then "they never started" (no merge by itself)
# SHEP-179: checks that can't be read here, while GitHub blocks the merge: Working this long at most, then Ready.
UNKNOWN_CHECKS_MS = 20 * 60000
CHECKS_RUNNING, GITHUB_LOOKS, BACK_TO_AGENT = "Checks running", "Waiting for GitHub", "Back to its agent to fix"
CHECKS_NEVER = "Its checks never started on GitHub."
WORKFLOWS = ".github/workflows"
PR_EVENTS = ("pull_request", "pull_request_target")


def _block(lines, i):
    """The lines nested under lines[i] (more indented), and where they end."""
    ind = len(lines[i]) - len(lines[i].lstrip())
    j = i + 1
    while j < len(lines) and len(lines[j]) - len(lines[j].lstrip()) > ind:
        j += 1
    return lines[i + 1:j], j


def _key(line):
    k, colon, rest = line.strip().partition(":")
    return (k.strip().strip("'\""), rest.strip()) if colon else (None, line.strip())


def workflow_checks(text, base="main"):
    """One workflow file's say on a task's pull request into base: "yes" (it runs on pull requests,
    unfiltered or for base), "maybe" (only on a push, or filtered by paths or other branches), or None
    (never on one). Its "on:" read by indentation (no YAML parser here)."""
    lines = [ln.split(" #")[0].rstrip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    for i, ln in enumerate(lines):
        if ln[:1].isspace() or _key(ln)[0] not in ("on", "true"):
            continue
        inline = _key(ln)[1]
        words = set(re.findall(r"[\w-]+", inline))
        if inline:
            return "yes" if words & set(PR_EVENTS) else "maybe" if "push" in words else None
        body, _ = _block(lines, i)
        say = None
        j = 0
        while j < len(body):
            k, rest = _key(body[j].lstrip("- ").rstrip()) if body[j].lstrip().startswith("-") else _key(body[j])
            sub, end = _block(body, j)
            j = end if end > j else j + 1
            if k in PR_EVENTS or rest in PR_EVENTS:
                keys = {}
                m = 0
                while m < len(sub):
                    sk, sv = _key(sub[m])
                    inner, e = _block(sub, m)
                    keys[sk] = sv + " " + " ".join(x.strip() for x in inner)
                    m = e
                if keys.keys() & {"paths", "paths-ignore", "branches-ignore"}:
                    say = say or "maybe"
                elif "branches" in keys and not re.search(rf"(?<![\w/.-]){re.escape(base)}(?![\w/.-])|\*", keys["branches"]):
                    say = say or "maybe"
                else:
                    return "yes"
            elif k == "push" or rest == "push":
                say = say or "maybe"
        return say
    return None


def expected_checks(s, task, sha):
    """Whether checks will come for its pull request at commit sha, from its repo's workflows there:
    "yes", "maybe" or None (workflow_checks()). Kept on the pull request per commit."""
    pr = task.get("pr") or {}
    seen = pr.get("expects") or {}
    if sha and seen.get("sha") == sha:
        return seen.get("is")
    main = s.loc["folder"]
    ref = sha if sha and git(main, "cat-file", "-e", f"{sha}^{{commit}}")[0] else (task.get("branch") or task.get("head"))
    ok, out, _ = git(main, "ls-tree", "--name-only", f"{ref}:{WORKFLOWS}") if ref else (False, "", "")
    found = None
    for name in out.split() if ok else []:
        if name.endswith((".yml", ".yaml")):
            said = workflow_checks(git(main, "show", f"{ref}:{WORKFLOWS}/{name}")[1], pr.get("base") or task.get("base") or "main")
            found = "yes" if "yes" in (found, said) else said or found
    if sha:
        pr["expects"] = {"sha": sha, "is": found}
        s.dirty = True
    return found


def checks_since(s, task, v):
    """Since when its pull request's head has been what it is (ms): when it said ready, or when a newer
    commit was first seen there (#1018: a push after ready, its checks start again)."""
    pr = task.get("pr") or {}
    sha = v.get("headRefOid")
    if sha and pr.get("head_sha") != sha:
        pr["head_at"] = now() if pr.get("head_sha") else (task.get("ready_at") or now())
        pr["head_sha"] = sha
        s.dirty = True
    return max(task.get("ready_at") or 0, pr.get("head_at") or 0)


def checks_missing(v, since, expect=None):
    """No checks on its pull request yet (#1044): None when it has some or none are coming; "waiting"
    while they may still start; "never" when they should have and didn't (CHECKS_START_MS)."""
    if v.get("statusCheckRollup"):
        return None
    gone = now() - (since or 0)
    if v.get("checks_unknown"):
        # Checks that can't be read here (SHEP-179): a moment for GitHub, then pr_wait() decides.
        return "waiting" if gone < NO_CHECKS_MS else None
    blocked = v.get("mergeStateStatus") == "BLOCKED" and not needs_approval(v)
    if expect == "yes" or blocked:
        return "waiting" if gone < CHECKS_START_MS else "never"
    return "waiting" if gone < (MAYBE_CHECKS_MS if expect == "maybe" else NO_CHECKS_MS) else None


# SHEP-8: GitHub says mergeable UNKNOWN for a while each time the base branch moves (it works it out again). At a head
# it already said MERGEABLE, that is no news: this long before it counts.
UNKNOWN_MERGEABLE_MS = 5 * 60000


def mergeable_known(pr, v):
    """SHEP-8: GitHub knows the pull request can merge: it says MERGEABLE, or UNKNOWN (for no longer than
    UNKNOWN_MERGEABLE_MS) at a head it said MERGEABLE before. Remembers that head (pr["mergeable_head"]) and since when
    it has been UNKNOWN there (pr["unknown_at"]); a conflict forgets the head."""
    head, said = v.get("headRefOid"), (v.get("mergeable") or "").upper()
    if said == "MERGEABLE":
        pr.pop("unknown_at", None)
        if head:
            pr["mergeable_head"] = head
        return True
    if said == "CONFLICTING" or not head or pr.get("mergeable_head") != head:
        if said == "CONFLICTING":
            pr.pop("mergeable_head", None)
        pr.pop("unknown_at", None)
        return False
    pr.setdefault("unknown_at", now())
    return now() - pr["unknown_at"] < UNKNOWN_MERGEABLE_MS


def pr_wait(v, since, expect=None, known=False):
    """SHEP-175: what a Ready task's pull request (v: pr_view's answer) still waits on before the
    person has anything to do, in a few words, or None once its checks are done and GitHub knows it
    can merge. A problem (pr_problem()) goes back to its agent: Working still, never Ready first.
    expect: expected_checks(); since: checks_since(); known: mergeable_known() (SHEP-8: a brief
    UNKNOWN at a head GitHub said MERGEABLE is no wait)."""
    if v.get("state") != "OPEN":
        return None
    if pr_problem(v):
        return BACK_TO_AGENT
    if pr_pending(v):
        return CHECKS_RUNNING
    if (v.get("mergeable") or "").upper() not in ("MERGEABLE",) and not known:
        return GITHUB_LOOKS
    if checks_missing(v, since, expect) == "waiting":
        return CHECKS_RUNNING
    if v.get("checks_unknown") and v.get("mergeStateStatus") == "BLOCKED" and not needs_approval(v) \
            and now() - (since or 0) < UNKNOWN_CHECKS_MS:
        # SHEP-179: its checks can't be read here, but GitHub blocks the merge (a required check not passed yet):
        # Working for a while, then Ready anyway (the Accept card says the checks couldn't be read; GitHub still
        # refuses a merge its checks block). CLEAN: GitHub says they passed.
        return CHECKS_RUNNING
    return None


def update_main(s, task):
    """After a merge on GitHub: the base branch here catches up when it's checked out and clean."""
    main, base = s.loc["folder"], task.get("base") or "main"
    remote = remote_of(main)
    git(main, "fetch", remote, base)
    ok, cur, _ = git(main, "symbolic-ref", "--short", "HEAD")
    if ok and cur == base and not git(main, "status", "--porcelain", "--untracked-files=no")[1]:
        git(main, "merge", "--ff-only", f"{remote}/{base}")
    elif not (ok and cur == base):
        # A base not checked out here (a task's own --base): its branch fast-forwards (git refuses
        # anything else, and a branch checked out in another worktree).
        git(main, "fetch", remote, f"{base}:{base}")


MAIN_WATCH_MS = 3 * 3600000  # how long main is watched after a task merges through its pull request


def watch_main(s, task, sha=None):
    """A task just merged through its pull request: its base branch on GitHub is watched for a few
    hours (ghnews.main_pass), so the Assistant hears once if it goes red (as Shepherdr)."""
    if not task.get("pr"):
        return
    base = task["pr"].get("base") or task.get("base") or "main"
    w = s.data.setdefault("main_watch", {}).setdefault(base, {})
    w.update(repo=task["pr"]["repo"], until=now() + MAIN_WATCH_MS, space=task.get("space") or w.get("space"))
    merged = [m for m in w.get("merged") or [] if now() - (m.get("at") or 0) < 24 * 3600000]
    merged.append({"ref": s.ref(task), "title": task["title"], "pr": task["pr"]["number"], "at": now(), **({"sha": sha} if sha else {})})
    w["merged"] = merged[-30:]
    s.dirty = True


def merged_here(s, task):
    """Its own work is in the base branch here (merged by anyone, without a PR): the newest commit
    its branch held that the base didn't (own_work()) is in the base now. A branch that only caught
    up with its base (SHEP-23: `git merge --ff-only main` mid-work, its tip the base's) has no work
    of its own, so it never counts as merged."""
    own = own_work(s, task)
    return bool(own) and git(s.loc["folder"], "merge-base", "--is-ancestor", own, task["base"])[0]


def own_work(s, task):
    """The newest commit of the task's own seen on its branch, or None: its tip whenever the branch
    holds commits its base branch doesn't, here or on its remote (kept on the task as "own"; the
    tick and ready look), else the last one kept."""
    main, br, base, start = s.loc["folder"], task.get("branch"), task.get("base"), task.get("start")
    if not (br and base and start):
        return None
    ok, tip, _ = git(main, "rev-parse", "--verify", "--quiet", f"refs/heads/{br}")
    tip = tip if ok and tip else task.get("head")
    if tip and tip != start and tip != task.get("own") and not any(
            git(main, "merge-base", "--is-ancestor", tip, ref)[0] for ref in (base, f"refs/remotes/{remote_of(main)}/{base}")):
        task["own"] = tip
        s.dirty = True
    return task.get("own")


def mid_turn(s, task):
    """Its agent, or a helper of its own, is mid-turn (working, or asking): its folder stays until the
    turn ends (SHEP-188). Even when the merge came from Herdr itself (even_if_busy)."""
    key = s.key(task)
    return bool(mid_turn_agents(live_agents(key) + live_helpers(key), detail))


def finish(s, task, even_if_busy=False):
    """Done, its branch merged: removes the worktree and branch when nothing is left uncommitted
    there and no agent still works in it: none mid-turn (mid_turn()), and (unless the person merged
    from Herdr) none running at all. Else tidy_done() removes them once its agents ended."""
    task["state"], task["done_at"] = "done", now()
    for k in ("attention", "merge_requested", "queue", "queued_at", "merge_queued", "kept_open"):
        task.pop(k, None)
    s.dirty = True
    if not task.get("worktree") or mid_turn(s, task) or (not even_if_busy and any(agent_running(k) for k in live_agents(s.key(task)))):
        return
    remove_worktree(s, task)


def remove_worktree(s, task):
    """A finished task's worktree removed when nothing is uncommitted there, then its branch. True
    once the worktree is gone."""
    wt, br, main = task.get("worktree"), task.get("branch"), s.loc["folder"]
    if os.path.isdir(wt):
        if os.path.realpath(wt) == os.path.realpath(main):
            return False
        ok, out, _ = git(wt, "status", "--porcelain", "--untracked-files=no")
        if not ok or out or not git(main, "worktree", "remove", "--force", wt)[0]:
            return False
    if br:
        git(main, "branch", "-D", br)
    return True


# A Done task's worktree left on disk (its agent was still open when it finished, SHEP-161): removed
# as finish() would have, once nothing runs in it; one that can't go yet (uncommitted work, a
# terminal there) is looked at again after TIDY_AGAIN_MS. Old leftovers go the same way on the next
# pass. A task made Done by hand with its work unmerged keeps its worktree (the person's to remove).
TIDY_AGAIN_MS = 3600000


def tidy_due(t):
    """A Done task, merged or with nothing to merge, whose worktree is still on disk and may be looked at now."""
    wt = t.get("worktree")
    return bool(t.get("state") == "done" and t.get("mode") == "worktree" and wt and (t.get("merged") or t.get("nothing_to_merge"))
                and now() - (t.get("worktree_kept") or 0) >= TIDY_AGAIN_MS and os.path.isdir(wt))


def tidy_done(s, t, report=None):
    """Removes a Done task's leftover worktree and branch (remove_worktree()) when no terminal is
    live in it (neither the task's own nor any other with its folder there) and its branch has
    nothing new since its work merged. True when removed."""
    if not tidy_due(t):
        return False
    wt, br, main = t["worktree"], t.get("branch"), s.loc["folder"]
    terms = hc_json("ls")
    real = os.path.realpath(wt)
    inside = lambda p: bool(p) and (os.path.realpath(p) + os.sep).startswith(real + os.sep)
    busy = terms is None or live_agents(s.key(t)) or live_helpers(s.key(t)) or any(
        k.get("state") == "live" and inside(k.get("cwd")) for k in terms.get("terminals") or [])
    ok, tip, _ = git(main, "rev-parse", "--verify", "--quiet", f"refs/heads/{br}") if br else (False, "", "")
    base = t.get("base") or "main"
    newer = ok and tip and tip != t.get("own") and not any(
        git(main, "merge-base", "--is-ancestor", tip, ref)[0] for ref in (base, f"refs/remotes/{remote_of(main)}/{base}"))
    if busy or newer or not remove_worktree(s, t):
        t["worktree_kept"] = now()
        s.dirty = True
        return False
    t.pop("worktree_kept", None)
    t["worktree_removed_at"] = now()
    s.dirty = True
    if report is not None:
        report.setdefault("worktrees_removed", []).append({"task": s.ref(t), "path": wt})
    return True
