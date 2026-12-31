"""Everything thennow asks of git and GitHub: what a diff changed, the files of one
commit, and the two commits of a pull request. Nothing here changes the user's checkout:
a commit's files are written to a folder of thennow's own."""

import contextlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mobile_screen_graph import SetupError

_SECONDS = 300
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_GIT_LINE = re.compile(r"^diff --git a/(.+?) b/(.+)$")


@dataclass(slots=True)
class FileChange:
    """One file of a diff. `lines`: the lines of the new version that changed; where lines
    were only removed, the line they were removed after."""

    path: str                       # in the new version; a removed file's old path
    status: str = "M"               # A added, M changed, D removed, R renamed
    lines: list[int] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)


def gh() -> str:
    """The GitHub CLI: on PATH, else where its own installer puts it."""
    return shutil.which("gh") or str(Path.home() / ".local" / "bin" / "gh")


def run(tool: str, *args: str, cwd: Path) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1"}
    try:
        done = subprocess.run([tool, *args], cwd=cwd, capture_output=True, text=True,
                              check=False, env=env, timeout=_SECONDS, errors="replace")
    except subprocess.TimeoutExpired as err:
        raise SetupError(f"{tool} {args[0]}: no answer after {_SECONDS} s") from err
    except OSError as err:
        raise SetupError(f"{tool} could not be run ({err.strerror or err})") from err
    if done.returncode:
        raise SetupError(f"{tool} {' '.join(args[:3])}: {done.stderr.strip()[:300]}")
    return done.stdout


def diff(repo: Path, base: str, head: str) -> list[FileChange]:
    """What changed from commit `base` to commit `head`, file by file."""
    text = run("git", "-c", "core.quotePath=false", "diff", "-U0", "--no-color",
               "--no-ext-diff", "-M", base, head, cwd=repo)
    return parse_diff(text)


def parse_diff(text: str) -> list[FileChange]:
    """Read `git diff -U0` output."""
    found: list[FileChange] = []
    current: FileChange | None = None
    in_hunk = False
    for line in text.split("\n"):
        if (m := _GIT_LINE.match(line)) is not None:
            current = FileChange(m.group(2))
            found.append(current)
            in_hunk = False
        elif current is None:
            continue
        elif in_hunk and line.startswith("+"):
            current.added.append(line[1:])
        elif in_hunk and line.startswith("-"):
            current.removed.append(line[1:])
        elif (m := _HUNK.match(line)) is not None:
            in_hunk = True
            first, count = int(m.group(1)), int(m.group(2) or "1")
            current.lines += range(first, first + count) if count else [max(first, 1)]
        elif in_hunk:
            continue                                  # "\ No newline at end of file"
        elif line.startswith("new file"):
            current.status = "A"
        elif line.startswith("deleted file"):
            current.status = "D"
        elif line.startswith("rename to "):
            current.status, current.path = "R", line[len("rename to "):]
        elif line.startswith("+++ b/"):               # git ends a path with a space in a tab
            current.path = line[len("+++ b/"):].removesuffix("\t")
        elif line.startswith("--- a/") and current.status == "D":
            current.path = line[len("--- a/"):].removesuffix("\t")
    return found


def write_commit(repo: Path, commit: str, dest: Path) -> None:
    """Write the files of `commit` into the empty folder `dest`."""
    try:
        with subprocess.Popen(["git", "archive", "--format=tar", commit], cwd=repo,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as archive:
            if archive.stdout is None or archive.stderr is None:
                raise SetupError("git archive gave no output")
            with tarfile.open(fileobj=archive.stdout, mode="r|") as tar:
                tar.extractall(dest, filter="data")
            problem = archive.stderr.read().decode(errors="replace").strip()
        if archive.returncode:
            raise SetupError(f"git archive {commit}: {problem[:300]}")
    except (OSError, tarfile.TarError) as err:
        raise SetupError(f"could not read the files of {commit}: {err}") from err


def resolve(repo: Path, name: str) -> str:
    """The full id of commit `name`. A name git does not know is said in plain words:
    it is the first thing a new user gets wrong."""
    if not repo.is_dir():
        raise SetupError(f"{repo} is not a folder")
    try:
        return run("git", "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}",
                   cwd=repo).strip()
    except SetupError as err:
        if "not a git repository" in str(err):
            raise SetupError(f"{repo} is not a git repository: run thennow in the app's "
                             "repository, or give --repo") from err
        raise SetupError(f"there is no commit, branch or tag named {name!r} in {repo} "
                         "(if it is a branch on GitHub, run `git fetch` first)") from err


def has_commit(repo: Path, name: str) -> bool:
    try:
        resolve(repo, name)
    except SetupError:
        return False
    return True


def pull_request(repo: Path, number: int) -> tuple[str, str, str]:
    """(base, head, title) of pull request `number` of the repository in `repo`, asked of
    GitHub through `gh`. For a merged one: the merge commit and the commit before the pull
    request's first (`_before`). For an open one: its head and where it left the base
    branch. A commit the clone does not have is fetched; nothing is checked out."""
    raw = run(gh(), "pr", "view", str(number), "--json",
              "baseRefOid,headRefOid,mergeCommit,title,commits,files", cwd=repo)
    data = json.loads(raw)
    title = str(data.get("title") or "")
    merged = (data.get("mergeCommit") or {}).get("oid")
    if merged:
        _need(repo, merged, number, parent=True)
        return _before(repo, merged, number, data), merged, title
    head, base = str(data["headRefOid"]), str(data["baseRefOid"])
    _need(repo, head, number)
    _need(repo, base, number)
    fork = run("git", "merge-base", base, head, cwd=repo).strip()
    return fork, head, title


def _before(repo: Path, merged: str, number: int, data: dict[str, Any]) -> str:
    """The commit a merged pull request started from. A merge commit and a squashed one have
    it as their first parent. A rebased pull request left all its commits on the branch, and
    the last one's parent is the pull request's own second-last commit: then it is as many
    commits back as the pull request has. The two are told apart by the files: what lies
    between the base and the merge must hold every file the pull request changed."""
    base = resolve(repo, f"{merged}^1")
    count = len(data.get("commits") or [])
    wanted = {str(f.get("path")) for f in data.get("files") or []}
    if count < 2 or not wanted or has_commit(repo, f"{merged}^2"):
        return base

    def holds(commit: str) -> bool:
        changed = run("git", "diff", "--name-only", "--no-renames", commit, merged, cwd=repo)
        return wanted <= set(changed.splitlines())

    if holds(base):
        return base
    if not has_commit(repo, f"{merged}~{count}"):
        run("git", "fetch", "--quiet", f"--depth={count + 1}", "origin", merged, cwd=repo)
    if has_commit(repo, f"{merged}~{count}") and holds(f"{merged}~{count}"):
        return resolve(repo, f"{merged}~{count}")
    return base


def from_fork(repo: Path, number: int) -> bool:
    """Whether open pull request `number` comes from another repository (a fork), so its
    code is a stranger's until someone merges it."""
    data = json.loads(run(gh(), "pr", "view", str(number), "--json", "isCrossRepository,state",
                          cwd=repo))
    return bool(data.get("isCrossRepository")) and data.get("state") != "MERGED"


def _need(repo: Path, commit: str, number: int, parent: bool = False) -> None:
    """Fetch `commit` if the clone lacks it, and with `parent` its first parent too: in a
    shallow clone a commit can be at the cut, there without the commit before it."""
    want = f"{commit}^1" if parent else commit
    if has_commit(repo, want):
        return
    # a clone that is already shallow stays shallow; a full one is never cut short
    shallow = run("git", "rev-parse", "--is-shallow-repository", cwd=repo).strip() == "true"
    depth = ["--depth=2"] if shallow else []
    for ref in (commit, f"pull/{number}/head"):
        try:
            run("git", "fetch", "--quiet", "--no-tags", *depth, "origin", ref, cwd=repo)
        except SetupError:
            continue
        if has_commit(repo, want):
            return
    raise SetupError(f"commit {commit[:10]} of pull request {number} is not in this clone "
                     "and could not be fetched from origin")


# ---- the work in a checkout, for `thennow verify` --------------------------------------
SNAPSHOT_REF = "refs/thennow/verify"
_NOBODY = {"GIT_AUTHOR_NAME": "thennow", "GIT_AUTHOR_EMAIL": "thennow@localhost",
           "GIT_COMMITTER_NAME": "thennow", "GIT_COMMITTER_EMAIL": "thennow@localhost"}


def snapshot(repo: Path) -> str:
    """A commit of the checkout as it is: committed work, changes not committed, and new
    files git does not ignore. Made with an index of its own, so the working tree, the
    index and every branch stay as they are. HEAD itself when nothing is uncommitted. The
    commit is kept under SNAPSHOT_REF, so a copy of the repository can fetch it."""
    head = resolve(repo, "HEAD")
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index"), **_NOBODY}

        def git(*args: str) -> str:
            done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                                  check=False, env=env, timeout=_SECONDS)
            if done.returncode:
                raise SetupError(f"git {args[0]}: {done.stderr.strip()[:300]}")
            return done.stdout.strip()

        git("read-tree", head)
        git("add", "--all")
        tree = git("write-tree")
        if tree == git("rev-parse", f"{head}^{{tree}}"):
            return head
        commit = git("commit-tree", tree, "-p", head, "-m", "thennow verify: the checkout")
    run("git", "update-ref", SNAPSHOT_REF, commit, cwd=repo)
    return commit


def fork_point(repo: Path, base: str = "") -> str:
    """Where the checked-out branch left `base`, by default the remote's default branch
    (or main, master, develop, whichever exists)."""
    names = [base] if base else []
    if not base:
        with contextlib.suppress(SetupError):
            names.append(run("git", "symbolic-ref", "--quiet", "--short",
                             "refs/remotes/origin/HEAD", cwd=repo).strip())
        names += [f"origin/{b}" for b in ("main", "master", "develop")] + [
            "main", "master", "develop"]
    for name in names:
        if name and has_commit(repo, name):
            return run("git", "merge-base", "HEAD", name, cwd=repo).strip()
    raise SetupError("could not tell the default branch: give --base BRANCH")


def branch_pull_request(repo: Path) -> int | None:
    """The open pull request of the checked-out branch, if GitHub has one."""
    try:
        raw = run(gh(), "pr", "view", "--json", "number,state", cwd=repo)
    except SetupError:
        return None
    data = json.loads(raw)
    return int(data["number"]) if data.get("state") == "OPEN" else None
