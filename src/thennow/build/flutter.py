"""Building a Flutter app with the Flutter tool, for Android or the iOS simulator.

thennow builds the profile mode: compiled ahead of time like a release, so it runs at
release speed and shows no debug banner, but signed with the debug key, so it installs
without the project's release keys. The flavor follows the Gradle rule (`gradle.variant`):
the demo flavor, else the default one, else the first. A flavor's own entry point
(`lib/main_<flavor>.dart`) is used when there is one.

The Flutter version is the one the project pins (`pinned`), as Gradle builds use the
project's own wrapper: a newer Flutter often cannot build an app made for an older one.
thennow does not download Flutter; it names the command that installs the missing one.

Flutter picks its own JDK (Android Studio's first, whatever its version), which an older
Gradle cannot run on. thennow gives Flutter a config folder of its own (`XDG_CONFIG_HOME`)
that names the JDK the Gradle builds use, so the user's Flutter settings are not touched.

For the iOS simulator Flutter builds only the debug mode (profile and release are for
devices), so iOS recordings show Flutter's "DEBUG" banner in a corner, the same before and
after. Flutter runs `pod install` itself. A flavor is the Android one when the Xcode project
has a scheme of that name.

All of this runs in thennow's own copy of the repository, never in the user's checkout.
"""

import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path

from mobile_screen_graph import SetupError

from thennow.build import gradle, xcode
from thennow.build.env import environment as environment_of_builds
from thennow.build.gradle import Apk

BUILD_TIMEOUT = 45 * 60
CONFIG = Path.home() / ".thennow" / "flutter-config"
SDKS = Path.home() / ".thennow" / "flutter"       # Flutter SDKs by version
_VERSION = re.compile(r"^\d+\.\d+\.\d+(?:[-+.][\w.]+)?$")
_CI_PIN = re.compile(r"""flutter[-_]version\s*:\s*['"]?(\d+\.\d+\.\d+)""", re.I)
# `environment:` ... `flutter: 3.50.2`, an exact version (a range like ^3.41.0 pins nothing)
_PUBSPEC_PIN = re.compile(r"""^environment:\s*\n(?:[ \t]+.*\n)*?[ \t]+flutter:\s*['"]?"""
                          r"""(\d+\.\d+\.\d+)['"]?\s*$""", re.M)
_KNOWN = ("~/development/flutter/bin/flutter", "~/flutter/bin/flutter",
          "~/fvm/default/bin/flutter")


def pinned(root: Path) -> tuple[str, str]:
    """The Flutter version the project builds with, and where it says so: its fvm config, a
    version file, an exact version in its pubspec, or the `flutter-version` its CI asks
    for. Looked for in the app's folder, then in those above it up to the top of the
    repository. ("", "") when it pins none."""
    for folder in (root, *root.parents):
        found = _pinned_in(folder)
        if found[0] or (folder / ".git").exists():
            return found
    return "", ""


def _pinned_in(root: Path) -> tuple[str, str]:
    for name, key in ((".fvmrc", "flutter"), (".fvm/fvm_config.json", "flutterSdkVersion")):
        path = root / name
        if path.is_file():
            try:
                value = json.loads(path.read_text(encoding="utf-8")).get(key, "")
            except (ValueError, AttributeError):
                value = ""
            if isinstance(value, str) and _VERSION.match(value):
                return value, name
    for name in (".flutter-version", "flutter-version.txt", ".github/flutter-version"):
        path = root / name
        if path.is_file():
            value = path.read_text(encoding="utf-8").strip().removeprefix("v")
            if _VERSION.match(value):
                return value, name
    pubspec = root / "pubspec.yaml"
    if pubspec.is_file():
        m = _PUBSPEC_PIN.search(pubspec.read_text(encoding="utf-8", errors="ignore"))
        if m is not None:
            return m.group(1), "pubspec.yaml"
    for path in sorted((root / ".github" / "workflows").glob("*.y*ml")):
        m = _CI_PIN.search(path.read_text(encoding="utf-8", errors="ignore"))
        if m is not None:
            return m.group(1), path.relative_to(root).as_posix()
    return "", ""


def version_of(flutter: Path) -> str:
    """The version of the Flutter SDK whose `flutter` command is `flutter`."""
    sdk = flutter.parent.parent
    if sdk.parent == SDKS:
        return sdk.name
    stamp = sdk / "bin" / "cache" / "flutter.version.json"
    try:
        return str(json.loads(stamp.read_text(encoding="utf-8")).get("frameworkVersion", ""))
    except (OSError, ValueError):
        return ""


def tool(want: str = "", where: str = "") -> str:
    """The `flutter` command to build with: one of version `want` when the project pins
    one (from thennow's own SDKs, PATH, FLUTTER_ROOT, fvm or a usual folder), else the first
    found."""
    paths: list[Path] = []
    if found := shutil.which("flutter"):
        paths.append(Path(found).resolve())
    if os.environ.get("FLUTTER_ROOT"):
        paths.append(Path(os.environ["FLUTTER_ROOT"]) / "bin" / "flutter")
    paths += [Path(p).expanduser() for p in _KNOWN]
    paths += sorted(Path.home().glob("fvm/versions/*/bin/flutter"))
    paths += sorted(SDKS.glob("*/bin/flutter"))
    paths = [p for p in paths if p.is_file()]
    if not want:
        if not paths:
            raise SetupError("Flutter was not found: put `flutter` on PATH or set FLUTTER_ROOT")
        return str(paths[0])
    for path in paths:
        if version_of(path) == want:
            return str(path)
    raise SetupError(
        f"this app builds with Flutter {want} ({where}), which is not installed. Install it "
        f"with: git clone --depth 1 -b {want} https://github.com/flutter/flutter.git "
        f"{SDKS / want}")


def flavor(root: Path) -> str:
    """The flavor to build, "" when the app has none."""
    android = root / "android"
    if not android.is_dir():
        raise SetupError("this Flutter app has no android folder")
    name = gradle.variant(android, ":app")
    return name.removesuffix("Debug") if name != "debug" else ""


def command(root: Path, flutter: str, chosen: str) -> list[str]:
    # The project pins its own Gradle, often older than the newest Flutter asks for; the
    # check is skipped so a build that would work is not refused. Icon tree shaking fails
    # on apps that build icons at run time; without it the APK is only larger.
    cmd = [flutter, "build", "apk", "--profile", "--android-skip-build-dependency-validation",
           "--no-tree-shake-icons"]
    if chosen:
        cmd += ["--flavor", chosen]
        if (root / "lib" / f"main_{chosen}.dart").is_file():
            cmd += ["-t", f"lib/main_{chosen}.dart"]
    return cmd


def environment(flutter: str, sdk: Path | None = None) -> dict[str, str]:
    """What Flutter runs with: thennow's own config folder naming the JDK, that JDK, and
    the chosen Flutter (and its `dart`) first on PATH, also for the project's setup."""
    jdk = gradle.java_home()
    settings = CONFIG / "settings"         # Flutter reads $XDG_CONFIG_HOME/settings
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({"jdk-dir": jdk, "cli-animations": False}, indent=2))
    path = f"{Path(flutter).parent}{os.pathsep}{os.environ.get('PATH', '')}"
    env = {**environment_of_builds(), "JAVA_HOME": jdk, "CI": "true",
           "XDG_CONFIG_HOME": str(CONFIG), "PATH": path}
    if sdk is not None:
        env["ANDROID_HOME"] = str(sdk)
    return env


def ios_flavor(root: Path) -> str:
    """The flavor to build for iOS: the Android one when a scheme has its name."""
    schemes = root / "ios" / "Runner.xcodeproj" / "xcshareddata" / "xcschemes"
    chosen = flavor(root) if (root / "android").is_dir() else ""
    return chosen if chosen and (schemes / f"{chosen}.xcscheme").is_file() else ""


def ios_command(root: Path, flutter: str, chosen: str) -> list[str]:
    cmd = [flutter, "build", "ios", "--simulator", "--debug"]
    if chosen:
        cmd += ["--flavor", chosen]
        if (root / "lib" / f"main_{chosen}.dart").is_file():
            cmd += ["-t", f"lib/main_{chosen}.dart"]
    return cmd


def build(root: Path, sdk: Path, log: Path, extra: Sequence[str] = (),
          chosen: str | None = None) -> Apk:
    """Fetch the packages and build the profile APK of the app at `root`. `extra`: more
    arguments for `flutter build`, such as a --dart-define. `chosen`: the flavor, when the
    user named one."""
    flutter = tool(*pinned(root))
    chosen = flavor(root) if chosen is None else chosen
    seconds = _run_clean(root, flutter, [[flutter, "pub", "get"],
                                         [*command(root, flutter, chosen), *extra]],
                         environment(flutter, sdk), log)
    name = f"{chosen}Profile" if chosen else "profile"
    return gradle.apk_in(root / "build" / "app" / "outputs" / "apk", name, seconds)


def build_ios(root: Path, log: Path, extra: Sequence[str] = (),
              chosen: str | None = None) -> xcode.App:
    """Fetch the packages and build the debug app of the app at `root` for the simulator."""
    if not (root / "ios").is_dir():
        raise SetupError("this Flutter app has no ios folder")
    flutter = tool(*pinned(root))
    chosen = ios_flavor(root) if chosen is None else chosen
    seconds = _run_clean(root, flutter, [[flutter, "pub", "get"],
                                         [*ios_command(root, flutter, chosen), *extra]],
                         environment(flutter), log)
    return xcode.app_in(root / "build" / "ios" / "iphonesimulator", "Runner", seconds)


def _run_clean(root: Path, flutter: str, cmds: list[list[str]], env: dict[str, str],
               log: Path) -> float:
    """Build on what the last build left, which is fast; if that fails, once more from
    clean: files from a build of another commit (another plugin version) can break it."""
    try:
        return _run(root, cmds, env, log)
    except TookTooLong:
        raise
    except SetupError:
        return _run(root, [[flutter, "clean"], *cmds], env, log)


class TookTooLong(SetupError):
    """A build step ran past BUILD_TIMEOUT; building again would take as long."""


def _run(root: Path, cmds: list[list[str]], env: dict[str, str], log: Path) -> float:
    started = time.monotonic()
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w", encoding="utf-8") as out:
        for cmd in cmds:
            out.write(f"$ {' '.join(cmd)}\n")
            out.flush()
            try:
                done = subprocess.run(cmd, cwd=root, env=env, stdout=out,
                                      stderr=subprocess.STDOUT, timeout=BUILD_TIMEOUT,
                                      check=False)
            except subprocess.TimeoutExpired:
                raise TookTooLong(f"{' '.join(cmd[1:])} took longer than "
                                 f"{BUILD_TIMEOUT // 60} min") from None
            if done.returncode:
                tail = log.read_text(encoding="utf-8", errors="ignore").strip().splitlines()
                raise SetupError(f"`flutter {' '.join(cmd[1:])}` failed. Last lines of "
                                 f"{log}:\n" + "\n".join(tail[-15:]))
    return time.monotonic() - started
