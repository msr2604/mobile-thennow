"""`thennow setup`: get a Mac or a Linux machine (a laptop, or a CI runner) ready for
Android runs with one command.

It works out what is missing, shows the plan, and runs it once you say yes:
the tools a run needs (ffmpeg, the GitHub CLI, a JDK, Google's Android command-line tools)
come from Homebrew on a Mac and from apt on Linux; the emulator, adb and one system image
come from Google's `sdkmanager`; one emulator (AVD) named `thennow` is created if none
exists. Nothing is removed or replaced. Android SDK licenses are never accepted for you:
`sdkmanager` asks, unless they were accepted on this machine before (GitHub's runners
come with them accepted).
"""

from __future__ import annotations

import os
import platform as host
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from mobile_screen_graph import SetupError

from thennow.build.gradle import java_home
from thennow.device.android import OWN, avds, sdk_root, tool

API = "34"                                  # the system image's Android version
AVD = OWN
DEVICE = "pixel_6"


@dataclass(slots=True)
class Machine:
    """What `plan` needs to know, so it can be tested without touching the machine."""

    system: str                             # Darwin or Linux
    arm: bool                               # Apple silicon or an arm64 Linux
    sdk: Path | None                        # the Android SDK, if one is set or found
    have: set[str] = field(default_factory=set)   # tools found: ffmpeg, gh, java, brew, ...
    sdk_has: set[str] = field(default_factory=set)  # SDK parts: platform-tools, emulator, image
    avds: list[str] = field(default_factory=list)
    kvm: bool = True                        # Linux: can this user open /dev/kvm?


@dataclass(frozen=True, slots=True)
class Step:
    why: str
    cmd: tuple[str, ...]


def image(arm: bool) -> str:
    return f"system-images;android-{API};google_apis;{'arm64-v8a' if arm else 'x86_64'}"


def default_sdk(system: str) -> Path:
    home = Path.home()
    return home / "Library/Android/sdk" if system == "Darwin" else home / "Android/Sdk"


def plan(m: Machine) -> tuple[list[Step], list[str]]:
    """The commands to run, and problems a command cannot fix (said in words)."""
    steps: list[Step] = []
    problems: list[str] = []
    mac = m.system == "Darwin"
    if m.system not in ("Darwin", "Linux"):
        return [], [f"thennow runs on macOS and Linux, not {m.system}"]
    missing = [t for t in ("ffmpeg", "gh", "java") if t not in m.have]
    # the system image only matters for a new emulator: one that exists has its own
    wanted = ["platform-tools", "emulator"] + ([] if m.avds else [image(m.arm)])
    parts = [p for p in wanted if p not in m.sdk_has]
    need_sdkmanager = bool(parts) and "sdkmanager" not in m.have
    if mac:
        if "brew" not in m.have and (missing or need_sdkmanager):
            problems.append("Homebrew is needed to install the rest: see https://brew.sh")
        else:
            tools = [t for t in missing if t != "java"]
            if tools:
                steps.append(Step("tools a run needs: " + ", ".join(tools),
                                  ("brew", "install", *tools)))
            if "java" in missing:     # the cask, not the formula: builds find it by themselves
                steps.append(Step("a JDK 17 to build with",
                                  ("brew", "install", "--cask", "temurin@17")))
            if need_sdkmanager:
                steps.append(Step("Google's Android command-line tools (sdkmanager)",
                                  ("brew", "install", "--cask", "android-commandlinetools")))
    else:
        apt = {"ffmpeg": "ffmpeg", "gh": "gh", "java": "openjdk-17-jdk-headless"}
        if missing:
            steps.append(Step("tools a run needs: " + ", ".join(missing),
                              ("sudo", "apt-get", "install", "-y",
                               *[apt[t] for t in missing])))
        if need_sdkmanager:
            problems.append("Google's Android command-line tools are missing: install them "
                            "from https://developer.android.com/studio#command-line-tools-only"
                            " and set ANDROID_HOME")
        if not m.kvm:
            problems.append("this user cannot open /dev/kvm, so the emulator would be very "
                            "slow: add the user to the kvm group (on GitHub's runners the "
                            "thennow action does this)")
    sdk = m.sdk or default_sdk(m.system)
    sdkmanager = ("sdkmanager", f"--sdk_root={sdk}")
    if parts:
        steps.append(Step("the Android emulator, adb and one system image (about 1.5 GB)",
                          (*sdkmanager, *parts)))
    if not m.avds:
        steps.append(Step(f"one emulator named {AVD}",
                          ("avdmanager", "create", "avd", "-n", AVD, "-k", image(m.arm),
                           "-d", DEVICE)))
    return steps, problems


def look(env: dict[str, str] | None = None) -> Machine:
    """This machine, as `plan` needs it."""
    env = dict(os.environ) if env is None else env
    system = host.system()
    sdk = sdk_root()
    have = {t for t in ("ffmpeg", "gh", "brew", "sdkmanager", "avdmanager")
            if shutil.which(t) or (sdk is not None and _sdk_tool(sdk, t))}
    try:
        if java_home():
            have.add("java")
    except SetupError:                  # none a build could use (macOS always has a `java`
        pass                            # command, which only offers to install one)
    sdk_has: set[str] = set()
    if sdk is not None:
        sdk_has = {p for p, rel in (("platform-tools", "platform-tools/adb"),
                                    ("emulator", "emulator/emulator"))
                   if (sdk / rel).exists()}
        arm = host.machine().lower() in ("arm64", "aarch64")
        if (sdk / image(arm).replace(";", "/")).is_dir():
            sdk_has.add(image(arm))
    kvm = system != "Linux" or os.access("/dev/kvm", os.R_OK | os.W_OK)
    return Machine(system, host.machine().lower() in ("arm64", "aarch64"), sdk, have,
                   sdk_has, avds() if tool("emulator") else [], kvm)


def _sdk_tool(sdk: Path, name: str) -> Path | None:
    exe = sdk / "cmdline-tools" / "latest" / "bin" / name
    return exe if exe.exists() else None


def main(yes: bool = False, dry_run: bool = False,
         ask: Callable[[str], str] = input,
         runner: Callable[[Sequence[str]], int] | None = None,
         seen: Callable[[], list[str]] = avds) -> int:
    m = look()
    steps, problems = plan(m)
    for p in problems:
        print(f"  ! {p}")
    if not steps:
        print("Nothing to install." + ("" if problems else " Run `thennow doctor` to check."))
        return 1 if problems else 0
    print("thennow setup will:")
    for n, s in enumerate(steps, 1):
        print(f"  {n}. {s.why}\n     $ {' '.join(s.cmd)}")
    if dry_run:
        return 0
    if not yes and ask("Go ahead? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing was changed.")
        return 1
    sdk = m.sdk or default_sdk(m.system)
    run = runner or (lambda cmd: _run(cmd, sdk))
    for s in steps:
        print(f"\n== {s.why}")
        if run(_resolve(s.cmd, sdk)) != 0:
            print(f"thennow setup: this step failed: {' '.join(s.cmd)}", file=sys.stderr)
            return 1
    if not m.avds:
        shrink(_avd_home() / f"{AVD}.avd" / "config.ini")
    if not m.avds and AVD not in seen():
        print(f"thennow setup: the emulator {AVD} was made, but the emulator tool does not see "
              f"it: set ANDROID_AVD_HOME to the folder it is in (usually {_avd_home()})",
              file=sys.stderr)
        return 1
    if m.sdk is None:
        print(f"\nAdd this to your shell profile so thennow finds the SDK:\n"
              f"  export ANDROID_HOME={sdk}")
    print("\nDone. Run `thennow doctor` to check.")
    return 1 if problems else 0


def _resolve(cmd: tuple[str, ...], sdk: Path) -> list[str]:
    """sdkmanager and avdmanager from the SDK's own command-line tools when it has them."""
    exe = cmd[0]
    if exe in ("sdkmanager", "avdmanager"):
        found = _sdk_tool(sdk, exe) or shutil.which(exe)
        exe = str(found) if found else exe
    return [exe, *cmd[1:]]


def _avd_home() -> Path:
    return Path(os.environ.get("ANDROID_AVD_HOME") or Path.home() / ".android" / "avd")


DISK = "4G"            # of storage for the emulator; a phone profile asks for 6 GB or more, and
                       # the emulator will not start with less than that and a fifth free


def shrink(config: Path) -> None:
    """Give a new emulator DISK of storage. A CI machine has little free by the time the app
    is built, and one app under test needs far less than a phone's owner."""
    if not config.is_file():
        return
    kept = [line for line in config.read_text(encoding="utf-8").splitlines()
            if not line.replace(" ", "").startswith("disk.dataPartition.size=")]
    config.write_text("\n".join([*kept, f"disk.dataPartition.size={DISK}"]) + "\n",
                      encoding="utf-8")


def _run(cmd: Sequence[str], sdk: Path) -> int:
    # avdmanager follows XDG_CONFIG_HOME where the emulator does not (GitHub's Linux machines
    # set it), and an emulator made there is never found: name the place both use
    _avd_home().mkdir(parents=True, exist_ok=True)
    env = {"ANDROID_HOME": str(sdk), "ANDROID_AVD_HOME": str(_avd_home())} | dict(os.environ)
    if cmd and cmd[0].endswith("avdmanager"):
        return subprocess.run(cmd, input="no\n", text=True, env=env, check=False).returncode
    return subprocess.run(cmd, env=env, check=False).returncode
