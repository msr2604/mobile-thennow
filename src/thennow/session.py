"""One device with one app on it, for the length of a run: put a build on it, start the
app, record a journey.

What the device fails on (adb that does not answer, a hiccup) is tried once more and then
costs that one thing, never the run: `safely` gives None and `trouble` says why.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from journey_core.errors import DeviceError

from thennow import words
from thennow.device import Device
from thennow.reach import GONE, Runner, Step, StepFailed, away
from thennow.verdict import Motion, Shots, slug

LAUNCH_EXTRA = 10.0       # more seconds the first screen may take to stop moving
GIVE_UP = 2               # things lost in a row before the device is taken for gone
BOOT_SECONDS = 20.0       # seconds an app may take to get past its launch screen


@dataclass(slots=True)
class Take:
    """One recording of a journey."""

    video: Path | None            # None: not asked for, or it could not be made
    shots: Shots
    failed: str = ""              # the step that does not work in this build, if one does not
    motion: Motion = field(default_factory=dict)   # what kept moving on a step's screen


class Session:
    """`app`: its package or bundle id. `folder`: the run's, where recordings go.
    `code`: the app's source folder, for the words its screens show."""

    def __init__(self, device: Device, app: str, folder: Path,
                 log: Callable[[str], None] = print, code: Path | None = None,
                 runner: Runner | None = None, strings: dict[str, str] | None = None,
                 state: Path | None = None) -> None:
        self.device, self.app, self.folder, self.log = device, app, folder, log
        self.code = code
        self.state = state                    # sample data put back at every fresh start
        self._runner = runner
        self._strings = strings
        self.boot = 0.0           # seconds a recording gives the app to pass its launch screen
        self.lost = 0             # things the device failed on, in a row
        self.trouble = ""         # what it said the last time
        self.motions: dict[tuple[str, str], Motion] = {}   # screen and side: what kept moving

    @property
    def runner(self) -> Runner:
        """What looks at the screen and taps. Made when first used, which is after the
        first install: a simulator has nothing to drive before an app is on it."""
        if self._runner is None:
            self._runner = Runner(self.device.phone,
                                  opener=lambda url: self.device.open_url(url, self.app),
                                  drag=lambda x, y1, y2: self.device.drag(x, y1, y2))  # noqa: PLW0108
        return self._runner

    @property
    def strings(self) -> dict[str, str]:
        """The app's string table: what its keys say in English."""
        if self._strings is None:
            self._strings = words.table(self.code) if self.code is not None else {}
        return self._strings

    def safely[T](self, what: str, job: Callable[[], T]) -> T | None:
        """Do one thing on the device, and once more when the device fails. None when it
        fails twice: that one thing is lost, the run goes on, and `trouble` says why.
        After GIVE_UP things lost in a row the device is taken for gone, and nothing more
        is tried on it: each try can cost minutes."""
        for last in (False, True):
            if self.lost >= GIVE_UP:
                return None
            try:
                done = job()
            except DeviceError as err:
                self.trouble = reason(err)
                self.log(f"{what}: the device failed ({err})"
                         + ("" if last else "; trying once more"))
            else:
                self.lost = 0
                return done
        self.lost += 1
        if self.lost == GIVE_UP:
            self.log("the device keeps failing: finishing with what is recorded")
        return None

    def swap(self, build: Path) -> bool:
        """Put `build` on the device in place of the other one. False when the device
        fails: what is on it is then unknown, so nothing may be recorded."""
        def job() -> bool:
            self.device.uninstall(self.app)
            self.device.install(build)
            return True

        return self.safely(f"installing {build.name}", job) is not None

    def launch(self) -> None:
        """Start the app as if it was just installed, with its sample data if there is any."""
        self.fresh()
        self.device.launch(self.app)

    def fresh(self) -> None:
        """Nothing left from an earlier start; then the sample data, if there is any."""
        self.device.fresh(self.app)
        if self.state is not None:
            self.device.restore(self.app, self.state)

    def find_boot(self) -> None:
        """Set `boot` by starting the app once. The same rule for every toolkit: most apps
        need none."""
        def job() -> bool:
            self.launch()
            return self.runner.starts_slowly(BOOT_SECONDS)

        self.boot = BOOT_SECONDS if self.safely("starting the app", job) else 0.0

    def take(self, steps: list[Step], screen: str, tag: str,
             record: bool = True) -> Take | None:
        """Record one journey, again if the device fails or the app leaves the screen; None
        when the device fails twice.
        `tag`: which recording of the screen this is (before, after, base2...)."""
        dest = self.folder / slug(screen) / f"{tag}-raw.mp4"

        def job() -> Take:
            took = self._take_once(steps, dest, record)
            if took.failed.endswith(GONE):
                # the system can close an app that did nothing wrong: an emulator with the
                # Play Store updates WebView after it starts, which ends every app using it.
                # A build that really closes there closes again
                self.log(f"{dest.parent.name}: the app left the screen; recording once more")
                took = self._take_once(steps, dest, record)
            self._note_motion(screen, "base" if tag.startswith(("base", "before")) else "head",
                              took.motion)
            return took

        return self.safely(f"recording {dest.parent.name}", job)

    def _note_motion(self, screen: str, side: str, seen: Motion) -> None:
        """Add up what moved on a screen over all recordings of one build."""
        known = self.motions.setdefault((screen, side), {})
        for step, blocks in seen.items():
            known[step] = known.get(step, set()) | blocks

    def motion(self, screen: str) -> tuple[Motion, Motion]:
        return (self.motions.get((screen, "base"), {}), self.motions.get((screen, "head"), {}))

    def _take_once(self, steps: list[Step], dest: Path, record: bool) -> Take:
        """Launch from fresh, every step, a screenshot after each, and whether the screen
        had stopped moving when it was taken. `record`: False takes the screenshots only.
        The verdict rests on the screenshots: a video that cannot be made is gone, not a
        reason to lose them. A screenshot of something that is not the app (it closed, the
        home screen shows) ends the journey there, as a step that failed."""
        device, runner = self.device, self.runner
        self.fresh()
        if record:
            try:
                device.start_recording()
            except DeviceError as err:
                self.log(f"{dest.parent.name}: no video ({err})")
                record = False
        failed = ""
        shots: Shots = []
        motion: Motion = {}

        def took(png: bytes) -> None:
            if not runner.settled:                  # what moves, to leave only that out
                png, moves = runner.motion(png)
                if moves is not None:
                    motion[len(shots)] = moves
            shots.append((png, runner.settled))

        video: Path | None = None
        try:
            device.launch(self.app)
            # the first screen that holds still is the launch screen of a slow app
            first = runner.settle() if self.boot else b""
            # the first screen often loads its data over the network: give it longer
            took(runner.settle(first, self.boot or LAUNCH_EXTRA))
            gone = away(runner.seen, self.app)
            failed = f"at launch: {gone}" if gone else ""
            for n, step in enumerate(steps, 1):
                if failed:
                    break
                try:
                    runner.run(step)
                except StepFailed as err:
                    failed = f"step {n} ({step.says()}): {err}"
                    break
                took(runner.settle())
                gone = away(runner.seen, self.app)
                if gone:
                    failed = f"after step {n} ({step.says()}): {gone}"
        finally:
            if record:
                try:
                    video = device.stop_recording(dest)
                except DeviceError as err:
                    self.log(f"{dest.parent.name}: no video ({err})")
        dest.parent.mkdir(parents=True, exist_ok=True)
        for n, (png, _) in enumerate(shots):
            dest.with_name(f"{dest.stem.split('-')[0]}-{n}.png").write_bytes(png)
        return Take(video, shots, failed, motion)


def reason(err: DeviceError) -> str:
    """What went wrong, for the report and the comment: "adb install -r /Users/me/a.apk: adb:
    device offline" is "device offline". The command, and the paths in it, are this machine's
    and stay in the log."""
    said = str(err).rsplit(": ", 1)[-1].strip().rstrip(":")
    if said.startswith(("adb ", "simctl ", "xcrun ")) or not said:
        return "it gave no reason"                    # a command that failed without a word
    return said.replace(str(Path.home()), "~")
