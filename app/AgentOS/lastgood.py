"""The last version that started. HyperDesk saves its working folder here at each good start, and a start that fails
offers to put those files back. Git and the standard library only, nothing from agent_os: this has to work when
agent_os.py or config.toml is what broke (2026-11-11: Undo last update covered an applied update only, and Home Base
needs both of those files itself, so a bad edit to either left no button anywhere).

Kept as a commit object under refs/hyperdesk/last-good: HEAD, the index and every file stay as they are, and nothing
is pushed (this repo has no remote). Git's ignore rules keep state\\, logs\\ and knowledge\\ out of it.
"""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

GOOD, BEFORE = "refs/hyperdesk/last-good", "refs/hyperdesk/before-restore"
CODE = (".py", ".pyw", ".html", ".js", ".css")  # a new file of these kinds is kept even before git has ever seen it
WHO = {f"GIT_{role}_{k}": v for role in ("AUTHOR", "COMMITTER")
       for k, v in (("NAME", "HyperDesk"), ("EMAIL", "hyperdesk@localhost"))}  # Ben has no git identity set


def _git(root, *args, index=None):
    """One git command in root -> (exit code, output). index: a scratch index file, so the real one is never touched."""
    exe = shutil.which("git") or os.path.expandvars(r"%ProgramFiles%\Git\cmd\git.exe")
    env = {**os.environ, **WHO, **({"GIT_INDEX_FILE": index} if index else {})}
    try:
        p = subprocess.run([exe, "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=120, env=env, stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return p.returncode, (p.stdout if p.returncode == 0 else p.stderr or p.stdout).strip()


def _snapshot(root, ref, note):
    """The working folder as a commit under ref -> its id, or "" (no git here, or git refused)."""
    root = Path(root)
    if not (root / ".git").exists():  # the shared build is not a repo: nothing to keep, nothing to put back
        return ""
    head = _git(root, "rev-parse", "-q", "--verify", "HEAD")
    with tempfile.TemporaryDirectory() as d:
        index = str(Path(d) / "index")
        if head[0] == 0:
            _git(root, "read-tree", "HEAD", index=index)
        _git(root, "add", "-u", index=index)  # every change to a file git tracks
        new = [n for n in _git(root, "ls-files", "--others", "--exclude-standard", "-z", index=index)[1].split("\0")
               if n.lower().endswith(CODE)]
        if new:
            _git(root, "add", "--", *new, index=index)
        code, tree = _git(root, "write-tree", index=index)
    if code:
        return ""
    if _git(root, "rev-parse", "-q", "--verify", f"{ref}^{{tree}}") == (0, tree):
        return _git(root, "rev-parse", ref)[1]  # the same files as last time: no new commit for every start
    code, commit = _git(root, "commit-tree", tree, *(["-p", head[1]] if head[0] == 0 else []), "-m", note)
    return commit if code == 0 and _git(root, "update-ref", ref, commit)[0] == 0 else ""


def save(root):
    """A start has worked: remember these files. Returns the commit id, "" when there is no git here."""
    return _snapshot(root, GOOD, "HyperDesk started")


def when(root):
    """When the last good start was saved ("" if never)."""
    code, out = _git(root, "log", "-1", "--format=%cd", "--date=format:%Y-%m-%d %H:%M", GOOD, "--")
    return out if code == 0 else ""


def restore(root):
    """Write the last good start's files back over the current ones -> (how many files changed, what to tell Ben).
    The current files are saved first under BEFORE, and no file is deleted: anything added since stays."""
    if not when(root):
        return 0, "No good start has been saved yet, so there is nothing to put back."
    if not _snapshot(root, BEFORE, "before putting the last good start back"):
        return 0, "The current files could not be saved first, so nothing was changed."
    code, out = _git(root, "diff-tree", "-r", "--name-only", "-z", "--diff-filter=MD", GOOD, BEFORE)  # changed or gone
    names = [n for n in out.split("\0") if n] if code == 0 else []
    if not names:
        return 0, ("The files are the same as at the last good start, so the trouble is outside them (a setting in "
                   "state, a tool, or Windows).")
    code, out = _git(root, "restore", "--overlay", f"--source={GOOD}", "--worktree", "--", ".")
    if code:
        return 0, f"Git could not put the files back: {out[:300]}"
    return len(names), (f"Put back {len(names)} file{'s' if len(names) > 1 else ''} from the start that worked on "
                        f"{when(root)}: {', '.join(names[:6])}{' and more' if len(names) > 6 else ''}. What you had is "
                        f"kept in git as {BEFORE}.")


def offer(root, error, app="HyperDesk"):
    """The Yes/No box of a start that failed (Windows): put the last good start back? Returns what was done, or ""
    when there is nothing saved or Ben said no, so the caller shows its own box."""
    at = when(root)
    if os.name != "nt" or not at:
        return ""
    import ctypes
    box = ctypes.windll.user32.MessageBoxW
    ask = (f"{error[-900:]}\n\nPut back the files from the last start that worked ({at})?\n"
           "Your current files are saved first, and nothing is deleted.")
    if box(0, ask, f"{app} could not start", 0x14) != 6:  # MB_YESNO | MB_ICONERROR; 6 is Yes
        return ""
    changed, said = restore(root)
    box(0, said + ("\n\nOpen HyperDesk again." if changed else ""), "HyperDesk", 0x40)  # MB_ICONINFORMATION
    return said
