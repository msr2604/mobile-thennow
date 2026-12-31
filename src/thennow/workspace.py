"""thennow's own folder (`~/.thennow`): a copy of the repository to build in, the cache of
base builds, and saved paths to screens.

The copy is a `git clone --shared` of the user's repository: it borrows the objects, so it
costs little disk, and it never changes the user's checkout or their build folders.
Base and head are built in the same copy one after the other, so the second build is
incremental.
"""

import fcntl
import hashlib
import json
import os
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from mobile_screen_graph import SetupError

from thennow import gitio

STALE_RUNS = 2       # runs in a row a saved path may fail before it is forgotten


def key(repo: Path) -> str:
    """A short name for a repository: its folder name and a hash of its path."""
    path = str(repo.resolve())
    return f"{repo.resolve().name}-{hashlib.sha256(path.encode()).hexdigest()[:8]}"


class Workspace:
    def __init__(self, home: Path, repo: Path) -> None:
        self.home = home
        self.repo = repo.resolve()
        self.key = key(repo)
        self.work = home / "work" / self.key
        self.src = self.work / "src"
        self.builds = home / "cache" / "builds" / self.key
        self.on("android")

    def on(self, platform: str) -> None:
        """Keep the saved paths of `platform`. An app often has one id on both, but its
        buttons and first-launch pages differ, so a path of one is no path of the other."""
        name = self.key if platform == "android" else f"{self.key}.{platform}"
        paths = self.home / "cache" / "paths"
        self.paths_file = paths / f"{name}.json"
        self.sign_in_file = paths / f"{name}.sign-in.json"
        self.stale_file = paths / f"{name}.stale.json"
        self.checked_file = paths / f"{name}.checked.json"

    # ---- the copy ------------------------------------------------------------------
    @contextmanager
    def lock(self, wait: bool = True) -> Iterator[None]:
        """Hold the copy of this repository: one run, or one prepare, at a time. With
        `wait` False, a held copy is a SetupError at once."""
        self.work.mkdir(parents=True, exist_ok=True)
        with (self.work / "lock").open("w") as held:
            try:
                fcntl.flock(held, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError:
                raise SetupError("another thennow run is using this repository's copy") \
                    from None
            try:
                yield
            finally:
                fcntl.flock(held, fcntl.LOCK_UN)

    def checkout(self, commit: str) -> Path:
        """The source at `commit`, in thennow's copy. Files git ignores (build folders)
        are kept between checkouts so builds stay incremental."""
        if not (self.src / ".git").exists():
            self.work.mkdir(parents=True, exist_ok=True)
            gitio.run("git", "clone", "--quiet", "--shared", "--no-checkout", str(self.repo),
                      str(self.src), cwd=self.work)
        if not gitio.has_commit(self.src, f"{commit}^{{commit}}"):
            # A copy of a shallow repository is a plain clone, not one that borrows the
            # repository's objects, so commits made since it was copied must be fetched.
            gitio.run("git", "fetch", "--quiet", "--update-shallow", "origin",
                      "+refs/heads/*:refs/remotes/origin/*", "HEAD", cwd=self.src)
        if not gitio.has_commit(self.src, f"{commit}^{{commit}}"):
            # a pull request's commit is on no branch of the repository: ask for it by id
            gitio.run("git", "fetch", "--quiet", "--update-shallow", "origin", commit,
                      cwd=self.src)
        gitio.run("git", "checkout", "--quiet", "--force", "--detach", commit, cwd=self.src)
        gitio.run("git", "clean", "-fdq", cwd=self.src)
        return self.src

    # ---- built apps -----------------------------------------------------------------
    def cached(self, commit: str, variant: str, ext: str = ".apk"
               ) -> tuple[Path, dict[str, Any]] | None:
        """A build kept from an earlier run: an APK file, or an iOS .app folder."""
        built = self.builds / f"{commit}-{variant}{ext}"
        meta = self.builds / f"{commit}-{variant}.json"
        if built.exists() and meta.exists():
            for kept in (built, meta):
                os.utime(kept)                # used now: what clears old builds goes by age
            return built, json.loads(meta.read_text(encoding="utf-8"))
        return None

    def keep(self, commit: str, variant: str, built: Path, meta: dict[str, Any],
             finish: Callable[[Path], object] | None = None) -> Path:
        """Keep a build for later runs. `finish`: work still to do on the kept copy. The
        facts file is written last: a build without it does not count as kept, so one that
        was cut short or not finished is built again."""
        self.builds.mkdir(parents=True, exist_ok=True)
        dest = self.builds / f"{commit}-{variant}{built.suffix}"
        facts = self.builds / f"{commit}-{variant}.json"
        facts.unlink(missing_ok=True)
        if built.is_dir():
            shutil.rmtree(dest, ignore_errors=True)
            shutil.copytree(built, dest, symlinks=True)
        else:
            shutil.copy2(built, dest)
        if finish is not None:
            finish(dest)
        facts.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        return dest

    # ---- saved paths -------------------------------------------------------------------
    def saved_paths(self) -> dict[str, Any]:
        return _read(self.paths_file)

    def save_path(self, app: str, screen: str, steps: list[dict[str, Any]]) -> None:
        data = self.saved_paths()
        data.setdefault(app, {})[screen] = steps
        _write(self.paths_file, data)
        self._drop(self.sign_in_file, app, screen)
        self._drop(self.stale_file, app, screen)
        self._drop(self.checked_file, app, screen)     # another way: not looked at yet

    def forget_path(self, app: str, screen: str) -> None:
        self._drop(self.paths_file, app, screen)
        self._drop(self.sign_in_file, app, screen)
        self._drop(self.stale_file, app, screen)
        self._drop(self.checked_file, app, screen)

    # Screens whose saved path was seen to lead to them (arrival.py), or that the user gave.
    def checked(self, app: str, screen: str) -> bool:
        return screen in _read(self.checked_file).get(app, {})

    def note_checked(self, app: str, screen: str) -> None:
        data = _read(self.checked_file)
        data.setdefault(app, {})[screen] = True
        _write(self.checked_file, data)

    # A saved path can go stale: it taps what the app showed that day (a live event, a
    # dated card), which is gone later. Each failed replay is counted; a path that fails
    # in STALE_RUNS runs in a row is forgotten, and one replay that works clears the count,
    # so a slow network on one day does not lose a good path.
    def stale(self) -> dict[str, dict[str, int]]:
        return _read(self.stale_file)

    def path_failed(self, app: str, screen: str) -> int:
        """Count a failed replay; forget the path once it has failed STALE_RUNS times."""
        data = self.stale()
        count = int(data.setdefault(app, {}).get(screen, 0)) + 1
        if count >= STALE_RUNS:
            self.forget_path(app, screen)
            return count
        data[app][screen] = count
        _write(self.stale_file, data)
        return count

    def path_worked(self, app: str, screen: str) -> None:
        self._drop(self.stale_file, app, screen)

    # Screens the explorer found need an account, so a later run spends no model calls on
    # them. A saved path, or `thennow path --forget`, clears the note.
    def needs_sign_in(self) -> dict[str, dict[str, str]]:
        return _read(self.sign_in_file)

    def note_sign_in(self, app: str, screen: str, why: str) -> None:
        data = self.needs_sign_in()
        data.setdefault(app, {})[screen] = why
        _write(self.sign_in_file, data)

    @staticmethod
    def _drop(file: Path, app: str, screen: str) -> None:
        data = _read(file)
        if data.get(app, {}).pop(screen, None) is not None:
            _write(file, data)


def _read(file: Path) -> dict[str, Any]:
    if file.exists():
        data: dict[str, Any] = json.loads(file.read_text(encoding="utf-8"))
        return data
    return {}


def _write(file: Path, data: dict[str, Any]) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
