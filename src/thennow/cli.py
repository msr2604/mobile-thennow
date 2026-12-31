"""The `thennow` command.

- `thennow screens` names the screens a pull request or a diff may change.
- `thennow run` records them before and after, and posts one PR comment.
- `thennow verify` does the same for the work in a checkout, committed or not.
- `thennow start`, `status`, `hook`, `prepare` and `watch` run it in the background
  (the `agent` package).
- `thennow state` saves an app's files as sample data, for `--state`.
- `thennow doctor` says what the machine still needs.
- `thennow clean` removes what thennow keeps in ~/.thennow.
"""

import argparse
import contextlib
import json
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from journey_core.errors import JourneyError
from mobile_screen_graph import SetupError

from thennow import __version__, finder, gitio, options, publish, sample, videos
from thennow import setup as machine
from thennow.agent import commands as agent_commands
from thennow.build.gradle import java_home
from thennow.device.android import Emulator, avds, sdk_root, tool
from thennow.device.ios import Simulator
from thennow.reach import Step
from thennow.report import render
from thennow.run import Recorder
from thennow.verdict import CONTROL, UNEXPECTED, UNVERIFIED, Run, outcome
from thennow.workspace import Workspace


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    _stop_cleanly()
    try:
        return _command(args)
    except (SetupError, JourneyError) as err:
        print(f"thennow: {err}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("thennow: stopped", file=sys.stderr)
        return 130


def _stop_cleanly() -> None:
    """Being told to stop (a CI job cancelled, a terminal closed) ends a run the way
    Ctrl-C does: what is running unwinds, so the emulator it started is shut down and the
    report so far is saved. Only an outright kill skips this; the next run then cleans up."""
    def stop(_signal: int, _frame: object) -> None:
        raise KeyboardInterrupt

    for name in ("SIGTERM", "SIGHUP"):
        with contextlib.suppress(ValueError, OSError):      # not the main thread; Windows
            signal.signal(getattr(signal, name), stop)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="thennow",
        description="Before and after videos of the mobile screens a pull request changes.")
    parser.add_argument("--version", action="version", version=f"thennow {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    screens = commands.add_parser(
        "screens", help="name the screens a pull request or a diff may change",
        description="Read a diff and name the screens that run the changed code, ranked, "
                    "each with the chain of code that leads there. Reads files only.")
    what = screens.add_mutually_exclusive_group(required=True)
    what.add_argument("--pr", type=int, metavar="NUMBER",
                      help="a pull request of this repository on GitHub (needs gh)")
    what.add_argument("--diff", metavar="BASE..HEAD", help="two commits of this repository")
    screens.add_argument("--repo", type=Path, default=Path(),
                         help="the app's repository (default: the current folder)")
    screens.add_argument("--platform", choices=["android", "ios"],
                         help="default: the one the folder has an app for")
    screens.add_argument("--framework", help=options.FRAMEWORKS)
    screens.add_argument("--subdir", default="", help="where the app sits in the repository")
    screens.add_argument("--json", type=Path, metavar="FILE", help="also write the report here")
    screens.add_argument("--all", action="store_true",
                         help="list every candidate, not only the top few")

    run = commands.add_parser(
        "run", help="record the changed screens before and after, and post them on the PR",
        description="Find the screens, build both versions, record each screen on a headless "
                    "device, then post one comment on the pull request (or write a local page).")
    what = run.add_mutually_exclusive_group(required=True)
    what.add_argument("--pr", type=int, metavar="NUMBER", help="a pull request (needs gh)")
    what.add_argument("--diff", metavar="BASE..HEAD", help="two commits of this repository")
    options.add_record_flags(run)
    run.add_argument("--comment-on", metavar="OWNER/REPO#N",
                     help="post on this pull request instead of the one recorded")
    run.add_argument("--json", type=Path, metavar="FILE",
                     help="also write a summary here (for CI)")
    run.add_argument("--fail-on-alarm", action="store_true",
                     help="exit with 3 when a screen the change should not touch changed")
    run.add_argument("--trust-pr", action="store_true",
                     help="build a pull request from a fork anyway: its build scripts run on "
                          "this machine, as you")

    verify = commands.add_parser(
        "verify", help="record the work in this checkout, committed or not, before and after",
        description="For a coding agent or a developer: compare the checkout as it is "
                    "(uncommitted and new files too) with where the branch left the default "
                    "branch. Posts on the branch's open pull request, or writes a local page. "
                    "Exit code: 0 done, 3 unexpected change, 4 could not verify, 2 error.")
    options.add_verify_flags(verify)
    verify.add_argument("--json", type=Path, metavar="FILE",
                        help="also write a summary here, for an agent to read")
    agent_commands.add(commands)

    path = commands.add_parser(
        "path", help="show the saved paths to screens, or save one by hand",
        description="Paths are found by the explorer and saved per app and screen. Save one "
                    "by hand when a screen needs a deep link, or to fix a path.")
    path.add_argument("--repo", type=Path, default=Path())
    path.add_argument("--platform", choices=["android", "ios"], default="android",
                      help="whose paths (default android)")
    path.add_argument("--app", help="the app's package or bundle id")
    path.add_argument("--screen", help="the screen's name, as `thennow screens` shows it")
    path.add_argument("--open", metavar="URL", help="first open this deep link")
    path.add_argument("--tap", action="append", default=[], metavar="LABEL",
                      help="then tap the element with this label (repeat for more steps)")
    path.add_argument("--steps", metavar="LIST",
                      help='steps in order, comma-separated: "tap:Next,open:app://saved,back"')
    path.add_argument("--start", action="store_true",
                      help="the screen is the one the app opens on: no steps")
    path.add_argument("--forget", action="store_true", help="remove the saved path")

    state = commands.add_parser(
        "state", help="save an app's files as sample data for --state",
        description="Fill the app by hand or through its own import, on an emulator or a "
                    "simulator, then save its files. Use invented content. Save with the "
                    "oldest build that will be recorded.")
    state.add_argument("folder", type=Path, help="where to save")
    state.add_argument("--platform", choices=["android", "ios"], default="android")
    state.add_argument("--device", required=True, metavar="ID",
                       help="emulator-PORT, or a simulator's UDID")
    state.add_argument("--app", required=True, help="the app's package or bundle id")
    state.add_argument("--about", default="", help="what was put in, and how")

    commands.add_parser("doctor", help="check the tools a run needs")
    setup = commands.add_parser("setup", help="install what an Android run needs (Mac or "
                                              "Linux): shows the plan, asks first")
    setup.add_argument("--yes", action="store_true", help="do not ask (CI)")
    setup.add_argument("--dry-run", action="store_true", help="only show the plan")
    clean = commands.add_parser("clean", help="remove what thennow keeps in ~/.thennow")
    clean.add_argument("--days", type=int, default=7,
                       help="remove runs older than this (default 7)")
    clean.add_argument("--all", action="store_true",
                       help="also remove copies of repositories, builds and saved paths")
    return parser


def _command(args: argparse.Namespace) -> int:
    if args.command == "run":
        return _run(args)
    if args.command == "verify":
        return _verify(args)
    done = agent_commands.run(args)
    if done is not None:
        return done
    if args.command == "doctor":
        return _doctor()
    if args.command == "setup":
        return machine.main(yes=args.yes, dry_run=args.dry_run)
    if args.command == "path":
        return _path(args)
    if args.command == "state":
        return _state(args)
    if args.command == "clean":
        return _clean(args.days, args.all)
    return _screens(args)


def _commits(args: argparse.Namespace, repo: Path) -> tuple[str, str, str]:
    if args.pr is not None:
        return gitio.pull_request(repo, args.pr)
    base, dots, head = args.diff.partition("..")
    if not dots or not base or not head or head.startswith("."):
        raise SetupError(f"{args.diff!r} is not two commits: give them as BASE..HEAD")
    return base, head, ""


def _screens(args: argparse.Namespace) -> int:
    repo: Path = args.repo.resolve()
    base, head, title = _commits(args, repo)
    report = finder.find_in_repo(repo, base, head, args.platform or "", args.framework or "",
                                 args.subdir)
    if title:
        _say(f"#{args.pr}: {title}")
    _say(render(report, args.all))
    if args.json is not None:
        args.json.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    return 0


def _run(args: argparse.Namespace) -> int:
    repo: Path = args.repo.resolve()
    _refuse_strangers(args, repo)
    base, head, title = _commits(args, repo)
    target = _target(args, repo)
    if target is None and not args.no_post:
        print("thennow: no pull request to post on: writing a local page "
              "(give --pr or --comment-on to post)")
    run, where = _record(args, repo, base, head, title, args.pr, target)
    result = outcome(run)
    print(f"result: {result}")
    _summary(args.json, run, result, args.pr, where, posted=target is not None
             and not args.no_post)
    return 3 if args.fail_on_alarm and result == UNEXPECTED else 0


def _refuse_strangers(args: argparse.Namespace, repo: Path) -> None:
    """Building runs the pull request's own build scripts here, with this user's files and
    keys: not for a stranger's fork unless asked. Given APKs, nothing of it is built."""
    if args.pr is None or args.trust_pr or args.base_apk is not None:
        return
    if gitio.from_fork(repo, args.pr):
        raise SetupError(f"pull request #{args.pr} comes from a fork, and building it runs its "
                         "code on this machine. Read it first, then give --trust-pr, or give "
                         "--base-apk and --head-apk")


def _verify(args: argparse.Namespace) -> int:
    repo: Path = args.repo.resolve()
    base = gitio.fork_point(repo, args.base)
    head = gitio.resolve(repo, "HEAD") if args.committed else gitio.snapshot(repo)
    pr = None if args.no_post else gitio.branch_pull_request(repo)
    target = (publish.repo_name(repo), pr) if pr is not None else None
    print(f"thennow verify: {base[:10]}..{head[:10]}"
          + (f", posting on #{pr}" if pr is not None else ", writing a local page"))
    local = head != gitio.resolve(repo, "HEAD")
    run, where = _record(args, repo, base, head, "", pr, target, local)
    result = outcome(run)
    print(f"result: {result}")
    _summary(args.json, run, result, pr, where, posted=target is not None)
    return {UNEXPECTED: 3, UNVERIFIED: 4}.get(result, 0)


def _summary(path: Path | None, run: Run, result: str, pr: int | None, where: str,
             *, posted: bool) -> None:
    """A short JSON summary for an agent or a CI job to read."""
    if path is None:
        return
    summary = {"result": result, "base": run.base, "head": run.head, "pr": pr,
               "comment" if posted else "report": where,
               "screens": [{"name": j.name, "control": j.kind == CONTROL,
                            "status": j.status, "detail": j.detail}
                           for j in run.journeys],
               "skipped": run.skipped, "notes": run.notes}
    path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


def _say(text: str) -> None:
    """Print a line that may hold words from the app or the change (a screen's name, a
    label). GitHub reads a line that starts with `::` as a command to the job: such a line
    is printed so that it is none."""
    print("\n".join(line.replace("::", ": :", 1) if line.lstrip().startswith("::") else line
                    for line in text.split("\n")))


def _record(args: argparse.Namespace, repo: Path, base: str, head: str, title: str,
            pr: int | None, target: tuple[str, int] | None,
            local: bool = False) -> tuple[Run, str]:
    """Record, then post on `target` or write a local page: the comment's or page's place."""
    recorder = Recorder(finder.HOME, repo, log=_say, options=options.from_args(args))
    run, folder = recorder.record(base, head, args.platform or "", args.framework or "",
                                  args.subdir, pr, title)
    run.local = local
    for j in run.journeys:
        tag = " [control]" if j.kind == CONTROL else ""
        _say(f"  {j.name}{tag}: {j.status}" + (f" ({j.detail})" if j.detail else ""))
    if target is None or args.no_post:
        page = publish.page(run, folder)
        print(f"report: {page}")
        return run, str(page)
    name, number = target
    work = finder.HOME / "upload" / run.id   # its own folder: two repositories may post at once
    try:
        places = publish.upload(run, folder, name, work)
        url = publish.comment(run, places, name, number)
    except SetupError as err:               # the recording took minutes: never lose it
        raise SetupError(f"{err}\nIt was recorded but not posted. See it here: "
                         f"{publish.page(run, folder)}") from err
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"posted: {url}")
    if not args.keep:
        videos.remove(folder)               # the upload is confirmed
        print(f"local videos removed; the report stays in {folder}")
    return run, str(url)


def _target(args: argparse.Namespace, repo: Path) -> tuple[str, int] | None:
    if args.no_post:
        return None
    if args.comment_on:
        m = re.fullmatch(r"([\w.-]+/[\w.-]+)#(\d+)", args.comment_on)
        if m is None:
            raise SetupError("--comment-on wants OWNER/REPO#NUMBER")
        return m.group(1), int(m.group(2))
    if args.pr is not None:
        return publish.repo_name(repo), args.pr
    return None


def _has_java() -> bool:
    try:
        return bool(java_home())
    except (SetupError, OSError):       # none, or no /usr/libexec/java_home (Linux)
        return False


def _doctor() -> int:
    def check(name: str, ok: bool, fix: str) -> bool:
        print(f"  {'ok  ' if ok else 'MISSING'} {name}" + ("" if ok else f": {fix}"))
        return ok

    print("thennow doctor")
    good = [check("git", shutil.which("git") is not None, "install git")]
    gh = gitio.gh()
    authed = Path(gh).exists() and subprocess.run(
        [gh, "auth", "status"], capture_output=True, check=False).returncode == 0
    good.append(check("GitHub CLI, signed in", authed, "install gh, then gh auth login"))
    good.append(check("ffmpeg", shutil.which("ffmpeg") is not None, "run `thennow setup`"))
    signed_in = False
    if shutil.which("claude"):
        status = subprocess.run(["claude", "auth", "status"], capture_output=True, text=True,
                                check=False).stdout
        signed_in = '"loggedIn": true' in status
    good.append(check("Claude Code, signed in (finds paths no run saved)", signed_in,
                      "install Claude Code, then run `claude auth login`; runs whose paths "
                      "are saved work without it"))
    print("Android")
    sdk = sdk_root()
    good.append(check("Android SDK", sdk is not None,
                      "run `thennow setup`, or set ANDROID_HOME"))
    if sdk is not None:
        good.append(check("adb", tool("adb") is not None, "sdkmanager platform-tools"))
        good.append(check("emulator", tool("emulator") is not None, "sdkmanager emulator"))
        good.append(check("an emulator image (AVD)", bool(avds()),
                          "run `thennow setup`"))
    good.append(check("Java 17 or newer (not needed with --base-apk/--head-apk)", _has_java(),
                      "install a JDK 17, or run `thennow setup`"))
    print("iOS (optional)")
    xcode_ok = shutil.which("xcrun") is not None and subprocess.run(
        ["xcrun", "simctl", "help"], capture_output=True, check=False).returncode == 0
    check("Xcode and simctl", xcode_ok, "install Xcode, then xcode-select -s")
    if xcode_ok:
        runtimes = subprocess.run(["xcrun", "simctl", "list", "runtimes", "available"],
                                  capture_output=True, text=True, check=False).stdout
        check("an iOS simulator runtime", "iOS" in runtimes, "add one in Xcode > Components")
    return 0 if all(good) else 1


def _path(args: argparse.Namespace) -> int:
    ws = Workspace(finder.HOME, args.repo.resolve())
    ws.on(args.platform)
    saved = ws.saved_paths()
    sign_in = ws.needs_sign_in()
    if not (args.app and args.screen):
        if not saved and not sign_in:
            print("no saved paths for this repository")
        for app in sorted(saved.keys() | sign_in.keys()):
            print(app)
            for screen, steps in saved.get(app, {}).items():
                print(f"  {screen}: " + (" -> ".join(Step.from_dict(s).says() for s in steps)
                                          or "app start"))
            for screen, why in sign_in.get(app, {}).items():
                print(f"  {screen}: needs sign-in ({why})")
        return 0
    if args.forget:
        ws.forget_path(args.app, args.screen)
        print(f"forgot the path to {args.screen}")
        return 0
    steps = ([Step("open", url=args.open)] if args.open else []) + [
        Step("tap", label) for label in args.tap]
    for item in (args.steps or "").split(","):
        action, _, value = item.strip().partition(":")
        if not action:
            continue
        if action == "tap" and value:
            steps.append(Step("tap", value))
        elif action == "open" and value:
            steps.append(Step("open", url=value))
        elif action in ("back", "scroll") and not value:
            steps.append(Step(action))
        else:
            raise SetupError(f"not a step: {item!r} (tap:LABEL, open:URL, back or scroll)")
    if not steps and not args.start:
        raise SetupError("give --steps, --open URL, --tap LABEL or --start")
    ws.save_path(args.app, args.screen, [s.to_dict() for s in steps])
    ws.note_checked(args.app, args.screen)       # the user's own word for it
    print(f"saved: {args.screen}: " + (" -> ".join(s.says() for s in steps) or "app start"))
    return 0


def _state(args: argparse.Namespace) -> int:
    """Save the files of an app that runs now on an emulator or simulator, as sample data."""
    sample.may_save(args.folder)
    if args.platform == "ios":
        sim = Simulator()
        sim.udid = args.device
        sim.save(args.app, args.folder)
    else:
        if not args.device.startswith("emulator-"):
            raise SetupError("only an emulator is read, never a phone: give emulator-PORT")
        emu = Emulator()
        emu.serial = args.device
        emu.save(args.app, args.folder)
    sample.note(args.folder, args.platform, args.app, args.about)
    print(f"saved to {args.folder}: use it with --state {args.folder}")
    return 0


def _clean(days: int, everything: bool) -> int:
    home = finder.HOME
    cutoff = time.time() - days * 86400
    removed = 0
    runs = home / "runs"
    for folder in sorted(runs.iterdir()) if runs.is_dir() else []:
        if everything or folder.stat().st_mtime < cutoff:
            shutil.rmtree(folder, ignore_errors=True)
            removed += 1
    shutil.rmtree(home / "upload", ignore_errors=True)
    if everything:
        for name in ("work", "cache"):
            shutil.rmtree(home / name, ignore_errors=True)
    print(f"removed {removed} runs" + (", copies, builds and saved paths" if everything else ""))
    return 0
