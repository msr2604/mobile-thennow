"""How to build and record, as the user gave it: one value from the command line to the
recorder, and back to a command line for a background job."""

import argparse
import hashlib
from dataclasses import dataclass
from pathlib import Path

from mobile_screen_graph import SetupError

from thennow import apps

CONTROLS = 2                              # control screens per run, by default


@dataclass(frozen=True, slots=True)
class Options:
    avd: str = ""                         # the emulator to start; "": thennow's own
    setup: str = ""                       # the project's command that prepares a fresh copy
    build_args: tuple[str, ...] = ()      # more arguments for the build tool
    choice: apps.Choice = apps.GUESS      # module, variant or scheme the user named
    noise: bool = True                    # record base twice to find what moves by itself
    controls: int = CONTROLS              # screens the change should not touch, to replay
    apks: tuple[Path, Path] | None = None   # built elsewhere (CI): base, head; no builds
    state: Path | None = None             # sample data put into the app before each recording

    def build_tag(self, subdir: str = "") -> str:
        """What tells one build of a commit from another, for the cache: its arguments, the
        module, variant or scheme, the app's folder (a repository may hold two apps) and
        the setup command. Nothing when all are the defaults."""
        named = [*self.build_args, "", self.choice.tag(), subdir.strip("/"), self.setup]
        if not any(named):
            return ""
        return "-" + hashlib.sha256("\0".join(named).encode()).hexdigest()[:8]

    def argv(self) -> list[str]:
        """These options as command-line flags."""
        out = ["--avd", self.avd] if self.avd else []
        out += ["--setup", self.setup] if self.setup else []
        out += [f"--build-arg={a}" for a in self.build_args]
        for flag in ("module", "variant", "scheme"):
            value = getattr(self.choice, flag)
            out += [f"--{flag}", value] if value else []
        out += [] if self.noise else ["--no-noise-check"]
        out += [f"--controls={self.controls}"] if self.controls != CONTROLS else []
        out += ["--state", str(self.state.resolve())] if self.state is not None else []
        if self.apks is not None:
            out += ["--base-apk", str(self.apks[0].resolve()),
                    "--head-apk", str(self.apks[1].resolve())]
        return out


def from_args(args: argparse.Namespace) -> Options:
    """The options a command was given. A command with fewer flags gets the defaults."""
    def given[T](name: str, default: T) -> T:
        value: T = getattr(args, name, default)
        return value

    return Options(given("avd", ""), given("setup", ""), tuple(given("build_arg", [])),
                   apps.Choice(given("module", ""), given("variant", ""), given("scheme", "")),
                   not given("no_noise_check", False), given("controls", CONTROLS),
                   _apks(args), given("state", None))


def _apks(args: argparse.Namespace) -> tuple[Path, Path] | None:
    base, head = getattr(args, "base_apk", None), getattr(args, "head_apk", None)
    if base is None and head is None:
        return None
    if base is None or head is None:
        raise SetupError("give both --base-apk and --head-apk, or neither")
    if getattr(args, "platform", "") == "ios":
        raise SetupError("--base-apk and --head-apk are for Android")
    return base, head


def add_app_flags(cmd: argparse.ArgumentParser) -> None:
    """Which app, and how it is built: for every command that builds."""
    cmd.add_argument("--repo", type=Path, default=Path(), help="the app's repository "
                     "(default: the current folder)")
    cmd.add_argument("--platform", choices=["android", "ios"],
                     help="default: the one the folder has an app for")
    cmd.add_argument("--framework", help=FRAMEWORKS)
    cmd.add_argument("--subdir", default="", help="where the app sits in the repository")
    cmd.add_argument("--setup", default="", metavar="COMMAND",
                     help="the project's own command that prepares a fresh copy for "
                          "building, run in thennow's copy (for example scripts/setup ci)")
    cmd.add_argument("--build-arg", action="append", default=[], metavar="ARG",
                     help="one more argument for the build tool (flutter build, Gradle or "
                          "xcodebuild); repeat for more. Give it as --build-arg=ARG, for "
                          "example --build-arg=--dart-define=LICHESS_HOST=lichess.org")
    cmd.add_argument("--module", default="", metavar="NAME",
                     help="Android: the app's Gradle module, such as :app (default: guessed)")
    cmd.add_argument("--variant", default="", metavar="NAME",
                     help="Android: the Gradle variant to build, such as prodDebug; Flutter: "
                          "the flavor (default: a demo flavor, else the default one)")
    cmd.add_argument("--scheme", default="", metavar="NAME",
                     help="iOS: the Xcode scheme; Flutter: the flavor (default: guessed)")


def add_record_flags(cmd: argparse.ArgumentParser) -> None:
    """The flags `run` and `verify` share."""
    add_app_flags(cmd)
    cmd.add_argument("--avd", default="", help="the emulator (AVD) to start; thennow runs its "
                     "own copy and changes nothing in it (default: `thennow`, else the first). "
                     "iOS: the simulator, made when there is none of that name")
    cmd.add_argument("--state", type=Path, metavar="FOLDER",
                     help="sample data: the app's own files as saved by `thennow state save`, "
                          "put back before every recording on both builds")
    cmd.add_argument("--no-noise-check", action="store_true",
                     help="record the base build once, not twice (faster; a clock or a live "
                          "feed then counts as a change)")
    cmd.add_argument("--controls", type=int, default=CONTROLS, metavar="N",
                     help="also replay N screens the change should not touch, as an alarm "
                          "(only screens with a saved path; 0 turns it off)")
    cmd.add_argument("--no-post", action="store_true",
                     help="write a local page instead of posting")
    cmd.add_argument("--base-apk", type=Path, metavar="FILE",
                     help="Android: the base app, already built (with --head-apk): "
                          "nothing is built, so no JDK or build setup is needed")
    cmd.add_argument("--head-apk", type=Path, metavar="FILE",
                     help="Android: the changed app, already built (with --base-apk)")
    cmd.add_argument("--keep", action="store_true",
                     help="keep the local videos after a confirmed upload")


def add_verify_flags(cmd: argparse.ArgumentParser) -> None:
    """The flags of `verify`, also taken by `start` and `hook`."""
    cmd.add_argument("--base", default="", metavar="BRANCH",
                     help="compare with where the branch left this one (default: the "
                          "remote's default branch)")
    add_record_flags(cmd)
    cmd.add_argument("--committed", action="store_true",
                     help="record the last commit only, not uncommitted work")


def verify_argv(args: argparse.Namespace) -> list[str]:
    """The flags of a `verify`, `start` or `hook` command back as `thennow verify` flags,
    without --repo: what a background job is started with."""
    out = ["--platform", args.platform] if args.platform else []
    out += ["--base", args.base] if args.base else []
    out += ["--framework", args.framework] if args.framework else []
    out += ["--subdir", args.subdir] if args.subdir else []
    out += from_args(args).argv()
    out += ["--no-post"] if args.no_post else []
    out += ["--committed"] if args.committed else []
    out += ["--keep"] if args.keep else []
    return out


FRAMEWORKS = ("native, native-compose, native-views, swiftui, uikit, react-native or flutter "
              "(default: read from the folder)")
