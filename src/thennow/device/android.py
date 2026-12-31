"""The Android emulator: start it headless, make both builds start the same way, install,
open, record, shut down.

Reading the screen and touching it come from `journey_walker`'s `AndroidDevice`; this module
adds what a recording run needs on top: the emulator's life, app installs, deep links and
screen recording. Only emulators are driven, never a phone.
"""

import contextlib
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from journey_core.errors import DeviceError
from journey_walker.device.android import AndroidDevice
from journey_walker.device.android.adb import Adb
from mobile_screen_graph import SetupError

from thennow import sample, slow

BOOT_SECONDS = round(slow.wait(240))
_REMOTE_VIDEO = "/sdcard/thennow.mp4"
_REMOTE_STATE = "/data/local/tmp/thennow-state.tar"
_DEMO = "com.android.systemui.demo"
# a Linux server has no graphics card: draw in software, as it would choose itself on most
_GPU = ("-gpu", "swiftshader_indirect") if platform.system() == "Linux" else ()
OWN = "thennow"               # the AVD `thennow setup` makes


def sdk_root() -> Path | None:
    """The Android SDK: ANDROID_HOME, ANDROID_SDK_ROOT, or the usual place on a Mac."""
    for name in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(name):
            return Path(os.environ[name])
    for usual in (Path.home() / "Library" / "Android" / "sdk", Path.home() / "Android" / "Sdk"):
        if usual.is_dir():
            return usual
    return None


def tool(name: str) -> str | None:
    """`adb` or `emulator`, from the SDK first, then from PATH."""
    root = sdk_root()
    sub = {"adb": "platform-tools", "emulator": "emulator"}[name]
    if root is not None and (root / sub / name).exists():
        return str(root / sub / name)
    return shutil.which(name)


def avds() -> list[str]:
    exe = tool("emulator")
    if exe is None:
        return []
    out = subprocess.run([exe, "-list-avds"], capture_output=True, text=True, check=False)
    return [line.strip() for line in out.stdout.splitlines()
            if line.strip() and not line.startswith(("INFO", "WARNING", "ERROR"))]


class Emulator:
    """One emulator for one run: always one this object started, never one that was already
    running, and never a phone. It runs without a window and read-only: what a run changes
    (settings, the installed app) is thrown away with it, so the AVD it was started from
    stays as its owner left it. Every adb command names this emulator, and there is none
    before it is known to be ours."""

    status_bar = 0.035

    def __init__(self, avd: str = "", sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic) -> None:
        exe = tool("adb")
        if exe is None:
            raise SetupError("adb was not found: install the Android SDK platform-tools, or "
                             "set ANDROID_HOME")
        self.adb_exe = exe
        self.avd = avd
        self.serial = ""
        self._process: subprocess.Popen[bytes] | None = None
        self._room: Path | None = None       # its temporary files, and what it prints
        self._recording: subprocess.Popen[bytes] | None = None
        self._sleep = sleep
        self._clock = clock
        self._phone: AndroidDevice | None = None

    # ---- life ----------------------------------------------------------------------
    def start(self) -> None:
        self.avd = choose(avds(), self.avd, {self._avd_of(s) for s in self._emulators()})
        self._launch()
        self._wait_boot()

    def _avd_of(self, serial: str) -> str:
        try:
            out = subprocess.run([self.adb_exe, "-s", serial, "emu", "avd", "name"],
                                 capture_output=True, text=True, timeout=10, check=False)
        except subprocess.TimeoutExpired:
            return ""
        return out.stdout.splitlines()[0].strip() if out.stdout else ""

    def shutdown(self) -> None:
        self.stop_recording_quietly()
        if self._phone is not None:
            with contextlib.suppress(DeviceError):
                self._phone.close()
            self._phone = None
        if self._process is not None:
            asked = False
            if self.serial:
                with contextlib.suppress(DeviceError):
                    self._adb("emu", "kill", timeout=20)
                    asked = True
            self._end(self._process, 60 if asked else 0)
            self._process = None
        if self._room is not None:
            shutil.rmtree(self._room, ignore_errors=True)
            self._room = None
        self.serial = ""

    @staticmethod
    def _end(process: subprocess.Popen[bytes], wait: float) -> None:
        """Let the emulator stop by itself for `wait` seconds, then end it and what it
        started (it runs in a process group of its own)."""
        for signal_, seconds in ((None, wait), (signal.SIGTERM, 15), (signal.SIGKILL, 15)):
            if signal_ is not None:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(process.pid, signal_)
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=seconds)
                return

    def _emulators(self) -> list[str]:
        out = subprocess.run([self.adb_exe, "devices"], capture_output=True, text=True,
                             check=False).stdout
        return [line.split()[0] for line in out.splitlines()[1:]
                if line.startswith("emulator-") and line.split()[-1] == "device"]

    def _launch(self) -> None:
        exe = tool("emulator")
        if exe is None:
            raise SetupError("the Android emulator was not found: install it with the SDK "
                             "manager, or set ANDROID_HOME")
        sweep()
        port = free_port()
        serial = f"emulator-{port}"
        # a read-only emulator keeps its changes in temporary files, hundreds of MB that one
        # that is killed leaves behind: in a folder of this run they go with it
        self._room = Path(tempfile.mkdtemp(prefix=ROOM))
        with (self._room / "said.txt").open("wb") as said:
            self._process = subprocess.Popen(
                [exe, "-avd", self.avd, "-port", str(port), "-read-only", "-no-window",
                 "-no-audio", "-no-boot-anim", "-no-snapshot-save", "-netdelay", "none",
                 "-netspeed", "full", *_GPU],
                stdout=said, stderr=subprocess.STDOUT, start_new_session=True,
                env=os.environ | {"ANDROID_TMP": str(self._room)})
        # who started it: a later run ends an emulator whose run is gone (`sweep`)
        (self._room / "owner").write_text(f"{os.getpid()} {self._process.pid}\n")
        deadline = self._clock() + BOOT_SECONDS
        while self._clock() < deadline:
            if self._process.poll() is not None:
                raise DeviceError(f"the emulator {self.avd} stopped while starting. "
                                  f"{self._last_words()}")
            if self._avd_of(serial) == self.avd:     # it answers, and it is the one started
                self.serial = serial
                return
            self._sleep(1)
        raise DeviceError(f"the emulator {self.avd} did not appear in {BOOT_SECONDS} s. "
                          f"{self._last_words()}")

    def _last_words(self) -> str:
        """Why the emulator stopped, from what it printed."""
        if self._room is None:
            return ""
        said = (self._room / "said.txt").read_text(encoding="utf-8", errors="ignore")
        if "-read-only" in said or "Running multiple emulators" in said:
            return (f"It is already open: close it, or name another with --avd "
                    f"({', '.join(avds())}).")
        lines = [line.strip() for line in said.splitlines() if line.strip()]
        loud = [line for line in lines if re.search(r"error|fatal|panic|fail", line, re.I)]
        return "It said: " + " / ".join((loud or lines)[-3:])[:400] if lines else ""

    def _wait_boot(self) -> None:
        deadline = self._clock() + BOOT_SECONDS
        while self._clock() < deadline:
            try:
                if self._shell("getprop sys.boot_completed", timeout=10).strip() == "1":
                    return
            except DeviceError:
                pass
            self._sleep(1)
        raise DeviceError(f"{self.serial} did not finish booting in {BOOT_SECONDS} s")

    # ---- the same start for both builds --------------------------------------------------
    def prepare(self) -> None:
        """Animations off, screen awake and unlocked, a fixed clean status bar, no error
        dialogs, and the home screen in front (a cold boot is busy for a while)."""
        self._shell("settings put global hide_error_dialogs 1")
        self._settled()
        for key in ("window_animation_scale", "transition_animation_scale",
                    "animator_duration_scale"):
            self._shell(f"settings put global {key} 0")
        self._shell("svc power stayon true")
        self._shell("input keyevent KEYCODE_WAKEUP")
        self._shell("wm dismiss-keyguard")
        self._shell("settings put global sysui_demo_allowed 1")
        for extras in ("-e command enter", "-e command clock -e hhmm 1200",
                       "-e command battery -e level 100 -e plugged false",
                       "-e command network -e wifi show -e level 4 -e mobile hide",
                       "-e command notifications -e visible false"):
            self._shell(f"am broadcast -a {_DEMO} {extras}")

    def _settled(self, seconds: float = 90.0) -> None:
        """Wait until a home screen is the resumed activity and no "isn't responding"
        dialog is up; tap Wait on one if it is."""
        deadline = self._clock() + seconds
        while self._clock() < deadline:
            self._shell("input keyevent KEYCODE_HOME")
            # all of it: `dumpsys window windows` no longer says what is in front
            windows = self._shell("dumpsys window | grep -E 'mCurrentFocus|Application "
                                  "Not Responding' || true")
            if "Not Responding" in windows or "aerr" in windows:
                self._shell("input keyevent KEYCODE_ENTER")     # "Wait" has focus
            elif "launcher" in windows.lower() or "home" in windows.lower():
                return
            self._sleep(2.0)

    # ---- apps ---------------------------------------------------------------------
    def install(self, apk: Path) -> None:
        self._adb("install", "-r", "-t", "-g", str(apk), timeout=300)

    def uninstall(self, package: str) -> None:
        with contextlib.suppress(DeviceError):        # not installed
            self._adb("uninstall", package, timeout=60)

    def fresh(self, package: str) -> None:
        """Stop the app and wipe its data, so every journey starts from first launch."""
        self._shell(f"am force-stop {package}")
        self._shell(f"pm clear {package}")
        self.grant(package)

    # ---- sample data (sample.py) ----------------------------------------------------------
    def _as_app(self, package: str) -> str:
        """How to run a command on the app's own files: as the app when it is a debug build,
        else as root, which an emulator image without the Play Store gives."""
        if "yes" in self._shell(f"run-as {package} echo yes 2>/dev/null || true"):
            return f"run-as {package} "
        if self._shell("id -u").strip() != "0":
            with contextlib.suppress(DeviceError):
                self._adb("root", timeout=30)
                self._adb("wait-for-device", timeout=60)
            if self._shell("id -u").strip() != "0":
                raise DeviceError(f"the files of {package} cannot be reached: it is not a debug "
                                  "build, and this emulator image gives no root")
        return ""

    def restore(self, package: str, state: Path) -> None:
        """Put saved files into the app that was just wiped, before it starts."""
        sample.check(state, "android", package)
        how, home = self._as_app(package), f"/data/data/{package}"
        tar = state / "data.tar"
        if tar.is_file():
            self._adb("push", str(tar), _REMOTE_STATE, timeout=300)
            self._shell(f"chmod 644 {_REMOTE_STATE}")
            self._shell(f"{how}tar -xf {_REMOTE_STATE} -C {home}", timeout=120)
            if not how:                      # as root: the files must belong to the app
                owner = self._shell(f"stat -c %u:%g {home}").strip()
                self._shell(f"chown -R {owner} {home} && restorecon -R {home}", timeout=120)
            self._shell(f"rm -f {_REMOTE_STATE}")
        shared = state / "shared"
        if shared.is_dir():
            self._adb("push", f"{shared}/.", "/sdcard/", timeout=300)

    def save(self, package: str, state: Path) -> None:
        """Save the app's files as they are now. The app is stopped first, so nothing is
        half written."""
        state.mkdir(parents=True, exist_ok=True)
        self._shell("input keyevent KEYCODE_HOME")
        self._sleep(2.0)
        self._shell(f"am force-stop {package}")
        how, home = self._as_app(package), f"/data/data/{package}"
        leave = " ".join(f"--exclude='./{s}'" for s in sample.SKIP_ANDROID)
        done = self._adb_bytes("exec-out", f"{how}tar -cf - -C {home} {leave} .", timeout=300)
        (state / "data.tar").write_bytes(done)

    def grant(self, package: str) -> None:
        """Grant every permission the app asks for. `pm clear` takes back what `install -g`
        gave, and a system prompt would cover the first screen of both builds."""
        dump = self._shell(f"dumpsys package {package}")
        wanted, inside = [], False
        for line in dump.splitlines():
            text = line.strip()
            if text.startswith("requested permissions:"):
                inside = True
                continue
            if inside:
                if not text.startswith("android.permission.") and ":" in text:
                    break
                name = text.split(":")[0].strip()
                if re.fullmatch(r"[\w.]+", name):
                    wanted.append(name)
        for name in dict.fromkeys(wanted):
            with contextlib.suppress(DeviceError):       # normal permissions refuse a grant
                self._shell(f"pm grant {package} {name} 2>/dev/null || true")

    def launch(self, package: str) -> None:
        """Start the app as the home screen does: its launcher activity, with the MAIN
        action and LAUNCHER category (some apps act on a bare start differently)."""
        main = "-a android.intent.action.MAIN -c android.intent.category.LAUNCHER"
        component = launcher(package, self._shell(
            f"cmd package query-activities --brief {main} {package}"))
        if not component:
            raise DeviceError(f"{package} has no launcher activity")
        self._shell(f"am start -W {main} -n {component}", timeout=60)

    def open_url(self, url: str, package: str) -> None:
        if not re.fullmatch(r"[\w+.-]+://[^\s'\"`$\\]+", url):
            raise DeviceError(f"refusing an odd link: {url!r}")
        self._shell(f"am start -W -a android.intent.action.VIEW -d '{url}' {package}",
                    timeout=60)

    # ---- looking and touching -------------------------------------------------------
    @property
    def phone(self) -> AndroidDevice:
        if self._phone is None:
            self._phone = AndroidDevice(Adb(self.serial, self.adb_exe), self.serial)
            self._phone.claim()
        return self._phone

    def drag(self, x: int, y1: int, y2: int) -> None:
        """Move the page by exactly this much: the finger stops before it lifts, so nothing
        glides on. A plain swipe ends in a fling, which lands elsewhere every time, and two
        recordings of one screen could then not be compared."""
        path = [y1 + (y2 - y1) * n // 6 for n in range(1, 7)]
        moves = [f"input motionevent MOVE {x} {y}" for y in [*path, y2]]
        self._shell(" && ".join([f"input motionevent DOWN {x} {y1}", *moves, "sleep 0.3",
                                 f"input motionevent UP {x} {y2}"]))

    # ---- recording ------------------------------------------------------------------
    def start_recording(self) -> None:
        self._shell(f"rm -f {_REMOTE_VIDEO}")
        self._recording = subprocess.Popen(
            [self.adb_exe, "-s", self.serial, "shell", "screenrecord", "--bit-rate", "4000000",
             _REMOTE_VIDEO], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        deadline = self._clock() + 10
        while self._clock() < deadline:           # wait until the file exists: frames flow
            if self._shell(f"ls {_REMOTE_VIDEO} 2>/dev/null || true").strip():
                return
            self._sleep(0.2)
        raise DeviceError("screen recording did not start")

    def stop_recording(self, dest: Path) -> Path:
        if self._recording is None:
            raise DeviceError("no recording is running")
        self._shell("pkill -INT screenrecord || true")
        try:
            self._recording.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self._recording.kill()
        self._recording = None
        last, deadline = -1, self._clock() + 10
        while self._clock() < deadline:           # the file is closed once it stops growing
            size = self._shell(f"stat -c %s {_REMOTE_VIDEO} 2>/dev/null || echo 0").strip()
            if size == str(last) and last > 0:
                break
            last = int(size) if size.isdigit() else 0
            self._sleep(0.3)
        dest.parent.mkdir(parents=True, exist_ok=True)
        self._adb("pull", _REMOTE_VIDEO, str(dest), timeout=120)
        self._shell(f"rm -f {_REMOTE_VIDEO}")
        return dest

    def stop_recording_quietly(self) -> None:
        if self._recording is not None:
            with contextlib.suppress(DeviceError):
                self._shell("pkill -INT screenrecord || true")
            self._recording.kill()
            self._recording = None

    # ---- adb ------------------------------------------------------------------------
    def _adb_bytes(self, *args: str, timeout: float = 60) -> bytes:
        if not self.serial:
            # without a name adb takes whatever one device is attached: somebody's phone
            raise DeviceError("no emulator of this run is up")
        return Adb(self.serial, self.adb_exe).run(*args, timeout=timeout)

    def _adb(self, *args: str, timeout: float = 60) -> str:
        return self._adb_bytes(*args, timeout=timeout).decode(errors="ignore")

    def _shell(self, command: str, timeout: float = 30) -> str:
        return self._adb("shell", command, timeout=timeout)


ROOM = "thennow-emulator-"


def sweep(temp: Path | None = None) -> list[int]:
    """End the emulators of runs that are gone. A run that is killed outright (kill -9, a
    closed laptop lid, a CI job that timed out) cannot stop its emulator, which would then
    hold memory and a port until the machine restarts. Each emulator's folder says which
    run started it: when that run no longer exists, its emulator and its folder go.
    Returns the emulators ended."""
    ended = []
    for room in sorted((temp or Path(tempfile.gettempdir())).glob(f"{ROOM}*")):
        try:
            owner, emulator = (int(n) for n in (room / "owner").read_text().split())
        except (OSError, ValueError):
            continue                      # not started yet, or not ours to judge
        if _alive(owner):
            continue
        if _alive(emulator) and _is_emulator(emulator):
            for sig in (signal.SIGTERM, signal.SIGKILL):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(emulator, sig)
                for _ in range(20):
                    if not _alive(emulator):
                        break
                    time.sleep(0.25)
            ended.append(emulator)
        shutil.rmtree(room, ignore_errors=True)
    return ended


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _is_emulator(pid: int) -> bool:
    """A process id is given to a new process once its old one is gone: only a process
    that still looks like the emulator thennow starts is ended."""
    # -ww: the whole command line, which Linux otherwise cuts at the width of a screen
    said = subprocess.run(["ps", "-ww", "-o", "args=", "-p", str(pid)], capture_output=True,
                          text=True, check=False).stdout
    return "-read-only" in said and "-no-window" in said


def choose(names: list[str], wanted: str, running: set[str]) -> str:
    """The AVD to start: the one asked for, else thennow's own, else the first that is not
    open already, else the first."""
    if wanted:
        if wanted not in names:
            raise SetupError(f"there is no emulator named {wanted}; there are: "
                             f"{', '.join(names) or 'none'}")
        return wanted
    if not names:
        raise SetupError("there is no emulator (AVD) yet: run `thennow setup` to make one")
    free = [n for n in names if n not in running]
    return OWN if OWN in free else (free or names)[0]


def free_port() -> int:
    """A port pair for an emulator (an even port and the next one) that nothing holds. adb
    sees emulators on 5554 to 5682; `emulator-PORT` is then this emulator's name."""
    for port in range(5554, 5684, 2):
        try:
            for taken in (port, port + 1):
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", taken))
        except OSError:
            continue
        return port
    raise SetupError("every emulator port is taken: close some emulators")


def launcher(package: str, listing: str) -> str:
    """The app's own launcher activity from `cmd package query-activities --brief`.
    Debug builds often add a second one for a tool (LeakCanary, Chucker), and then
    `resolve-activity` answers with the system chooser; the tool's is skipped."""
    found = [w for w in listing.split() if w.startswith(f"{package}/")]
    own = [c for c in found if not _DEBUG_TOOL.search(c)]
    return (own or found or [""])[0]


_DEBUG_TOOL = re.compile(r"/(?:leakcanary|com\.chuckerteam|com\.facebook\.flipper|"
                         r"com\.readystatesoftware\.chuck)\.", re.I)
