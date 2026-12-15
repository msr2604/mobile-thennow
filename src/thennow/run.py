"""One whole run: find the screens, build both versions, record each journey on both,
compare, stitch, then hand the result to a publisher (section 2).

Code decides what to record; replays do the driving; the model only finds a path that no
earlier run saved (section 12). Everything the run learns goes into one JSON report, and the
PR comment and the local HTML page are rendered from it.
"""

import hashlib
import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from journey_core.errors import ConfigError, DeviceError, JourneyError, LLMError
from journey_core.llm import LLM
from mobile_screen_graph import SetupError

from thennow import apps, finder, media, plan, verdict, words
from thennow.build.env import environment
from thennow.claude import Claude
from thennow.device import Device
from thennow.reach import (
    MAX_CALLS,
    MAX_STEPS,
    MIN_STEPS,
    Explorer,
    Found,
    Goal,
    Runner,
    Step,
    StepFailed,
)
from thennow.report import Pick, PrClass, Report
from thennow.verdict import (
    AFTER,
    AFTER_ONLY,
    CHANGED,
    CONTROL,
    NEEDS_SIGN_IN,
    NEW,
    NO_SCREEN,
    NOT_COMPARED,
    NOT_REACHED,
    SAME,
    UNEXPECTED,
    UNVERIFIED,
    Journey,
    Run,
    Shots,
    outcome,
)
from thennow.workspace import STALE_RUNS, Workspace

LAUNCH_EXTRA = 10.0       # more seconds the first screen may take to stop moving
GIVE_UP = 2               # things lost in a row before the device is taken for gone
BOOT_SECONDS = 20.0       # seconds an app may take to get past its launch screen
MODEL = os.environ.get("THENNOW_MODEL", "claude-sonnet-5-5")
_LATER = {"sign_in": "needs sign-in", "internal": "developer screen",
          "safety": "behind a step a test never takes"}

CONTROLS = 2                              # control screens per run, by default


def run_id(head: str) -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + head[:7]


class Recorder:
    """Runs the pipeline for one diff, on an Android emulator or an iOS simulator. `llm`
    is made only when a path is missing, so a run with saved paths uses no model at all.
    `setup`: the project's own command that prepares a fresh copy for building.
    `noise`: record the base build a second time; what differs between the two base
    recordings (a clock, a live feed) is left out of the comparison. `controls`: how many
    screens the finder says the PR does not touch are replayed too, as an alarm for
    changes the finder did not expect (only screens with a saved path, so no model calls)."""

    def __init__(self, home: Path, repo: Path, log: Callable[[str], None] = print,
                 llm: LLM | None = None, avd: str = "", setup: str = "",
                 noise: bool = True, controls: int = CONTROLS,
                 build_args: Sequence[str] = (),
                 apks: tuple[Path, Path] | None = None, reader: LLM | None = None) -> None:
        self.home = home
        self.apks = apks                      # built elsewhere (CI): base, head; no builds
        self.ws = Workspace(home, repo)
        self.log = log
        self._llm = llm
        self._reader = reader                 # reads the change (tests give a fake)
        self.avd = avd
        self.setup = setup
        self.noise = noise                    # record base twice to find what moves alone
        self.controls = controls              # screens the PR should not touch, to replay
        self.build_args = list(build_args)    # more arguments for the build tool
        # a build made with other arguments is another build: cache it apart
        digest = hashlib.sha256("\0".join(self.build_args).encode()).hexdigest()
        self.build_tag = f"-{digest[:8]}" if self.build_args else ""
        self.budget = [MAX_CALLS]             # model calls left in this run
        self.calls = 0                        # and those made
        self.lost = 0                         # things the device failed on, in a row
        self.trouble = ""                     # what it said the last time
        self.broken: set[str] = set()         # screens whose saved path failed in this run
        self.code = self.ws.src               # the app's folder in the copy (subdir)

    @property
    def llm(self) -> LLM:
        if self._llm is None:
            self._llm = Claude(MODEL, "low")
        return self._llm

    def record(self, base: str, head: str, platform: str = "", framework: str = "",
               subdir: str = "", pr: int | None = None, title: str = "") -> tuple[Run, Path]:
        with self.ws.lock():
            return self._record(base, head, platform, framework, subdir, pr, title)

    def _record(self, base: str, head: str, platform: str, framework: str, subdir: str,
                pr: int | None, title: str) -> tuple[Run, Path]:
        started = time.monotonic()
        report = finder.find_in_repo(self.ws.repo, base, head, platform, framework, subdir)
        run = Run(run_id(report.head), str(self.ws.repo), report.base, report.head,
                  report.platform, report.framework, pr, title, report.pr_class.value)
        folder = self.home / "runs" / run.id
        folder.mkdir(parents=True, exist_ok=True)
        run.seconds["find"] = report.seconds
        self.code = self.ws.src / subdir if subdir else self.ws.src
        self.ws.on(report.platform)
        self._second_reading(report, subdir)
        run.pr_class = report.pr_class.value
        run.seconds["read"] = round(time.monotonic() - started - report.seconds, 1)
        run.journeys = self._plan(report, run)
        self.log(f"{report.pr_class.value}: {len(run.journeys)} journeys to record")
        if not run.journeys:
            return self._after_only(run, report, subdir, folder, started)
        if not any(j.status == NOT_COMPARED for j in run.journeys):
            self._save(run, folder)
            return run, folder
        kind = self._kind(report)
        base_apk, head_apk = self._build(run, kind, subdir, folder)
        device = kind.device()
        run.journeys += self._controls(report, run)
        try:
            t = time.monotonic()
            device.start()
            device.prepare()
            run.seconds["device"] = round(time.monotonic() - t, 1)
            t = time.monotonic()
            self._both(run, device, base_apk, head_apk, folder)
            run.seconds["record"] = round(time.monotonic() - t, 1)
        finally:
            self._put_away(device, run.app)
        run.model_calls = self.calls
        return self._wrap_up(run, folder, started)

    def _wrap_up(self, run: Run, folder: Path, started: float) -> tuple[Run, Path]:
        """Save what the run found before making its videos, and again with them: a video
        that cannot be made costs that video and nothing else."""
        self._save(run, folder)
        t = time.monotonic()
        for journey in run.journeys:
            run.notes += self._stitch(journey, folder)
        run.seconds["stitch"] = round(time.monotonic() - t, 1)
        run.seconds["total"] = round(time.monotonic() - started, 1)
        self._save(run, folder)
        return run, folder

    def _put_away(self, device: Device, app: str) -> None:
        """Remove the app and stop the device. What goes wrong here is said, never raised:
        the recordings are already made."""
        def remove() -> None:
            device.uninstall(app)

        for job in (remove, device.shutdown):
            try:
                job()
            except (JourneyError, OSError, subprocess.SubprocessError) as err:
                self.log(f"cleaning up: {err}")

    def _after_only(self, run: Run, report: Report, subdir: str, folder: Path,
                    started: float) -> tuple[Run, Path]:
        """No screen should change: build and record only the changed app, from its start,
        so the PR still shows what using it looks like. Nothing is compared."""
        why = ("thennow could not tell which screens this change reaches" if run.skipped
               else "nothing this change touches is used by a screen")
        journey = Journey("App start", AFTER, why, status=AFTER_ONLY, how="launch")
        run.journeys = [journey]
        kind = self._kind(report)
        head_apk = self._build(run, kind, subdir, folder, ("head",))[0]
        device = kind.device()
        self.log("no screen should change: recording the changed app only")
        try:
            device.start()
            device.prepare()
            self.lost, self.trouble = 0, ""
            self._swap(device, run.app, head_apk)
            runner = Runner(device.phone, opener=lambda url: device.open_url(url, run.app))
            boot = self._boot(device, runner, run.app)
            taken = self._take(device, runner, run.app, [],
                               folder / _slug(journey.name) / "after-raw.mp4", boot)
            if taken is None:
                run.notes.append(f"the app could not be recorded: {self.trouble}")
            else:
                _keep(journey, "after_raw", taken.video)
        finally:
            self._put_away(device, run.app)
        run.model_calls = self.calls
        return self._wrap_up(run, folder, started)

    # ---- what to record --------------------------------------------------------------
    def _second_reading(self, report: Report, subdir: str) -> None:
        """Claude reads the change too (plan.py): the screens, and the way to each."""
        if not finder.worth_reading(report):
            return
        root = self.ws.checkout(report.head)
        self.budget[0] -= 1
        try:
            reading = plan.read(self._reader or plan.CodeLLM(MODEL, root), report, self.ws.repo,
                                subdir)
        except (ConfigError, LLMError) as err:
            self.log(f"Claude did not read the change: {err}")
            plan.missing(report, str(err))
            return
        self.calls += 1
        plan.merge(report, reading, finder.CAP)
        named = ", ".join(s.name + (" (needs an account)" if s.scope == "sign_in" else "")
                          for s in reading.screens)
        self.log(f"Claude read the change: {named or 'no screen changes'}")

    def _plan(self, report: Report, run: Run) -> list[Journey]:
        journeys = []
        for pick in report.picks:
            why = _why(pick)
            if pick.scope in _LATER:
                status = NEEDS_SIGN_IN if pick.scope == "sign_in" else NOT_REACHED
                journeys.append(Journey(pick.name, pick.kind, why, pick.chain, pick.file,
                                        status, detail=_LATER[pick.scope]))
                continue
            journeys.append(Journey(pick.name, pick.kind, why, pick.chain, pick.file,
                                    openers=pick.openers, route=pick.route))
        if not journeys and report.pr_class in (PrClass.SHELL, PrClass.NO_SOURCE):
            why = ("the change is in the app shell" if report.pr_class is PrClass.SHELL
                   else "a dependency or resource changed")
            journeys.append(Journey("App start", "screen", why, how="launch"))
        if report.others:
            # screens the change reaches that are not recorded: never dropped silently
            names = ", ".join(p.name for p in report.others)
            run.skipped.append(f"{len(report.others)} more screen"
                               f"{'s' if len(report.others) > 1 else ''} past the limit of "
                               f"{finder.CAP} a run: {names}")
        if journeys:
            # what was compared is said about those screens only; the rest is noted
            run.notes += [f"not judged: {why}" for why in report.unjudged]
        else:
            # no screen was named, and the finder could not read everything: that is
            # "could not tell", not "no screen changes"
            run.skipped += report.unjudged
        run.notes += report.hints + [n for n in report.notes if n != finder.NO_SCREENS]
        return journeys

    def _controls(self, report: Report, run: Run) -> list[Journey]:
        """Screens to replay that the PR should not change: saved paths of screens the
        finder did not name, shortest first. A control that changes is an alarm, and the
        alarm rests on "the finder says this change does not reach it". So there are none
        when that cannot be said: the change is (also) in the app shell, a dependency or a
        resource, where every screen may change, or part of it could not be read."""
        if (self.controls <= 0 or report.pr_class in (PrClass.SHELL, PrClass.NO_SOURCE)
                or report.shell or report.possible or report.unjudged):
            return []
        named = {p.name for p in report.picks + report.others} | {j.name for j in run.journeys}
        saved = self.ws.saved_paths().get(run.app, {})
        shaky = self.ws.stale().get(run.app, {})     # replays that failed lately
        free = sorted((name in shaky, len(steps), name) for name, steps in saved.items()
                      if name not in named)
        why = "the finder says this change does not reach it"
        chosen = [Journey(name, CONTROL, why, how="saved") for _, _, name in free[:self.controls]]
        if chosen:
            self.log(f"controls: {', '.join(j.name for j in chosen)}")
        return chosen

    def prepare(self, base: str, platform: str = "", framework: str = "",
                subdir: str = "") -> Path:
        """Build `base` ahead of time (watch mode), so the next run of a change on top of it
        finds the build in the cache and builds only the change."""
        with self.ws.lock(wait=False):
            return self._prepare(base, platform, framework, subdir)

    def _prepare(self, base: str, platform: str, framework: str, subdir: str) -> Path:
        report = finder.find_in_repo(self.ws.repo, base, base, platform, framework, subdir)
        run = Run(run_id(report.base), str(self.ws.repo), report.base, report.base,
                  report.platform, report.framework)
        folder = self.home / "runs" / f"prepare-{run.id}"
        folder.mkdir(parents=True, exist_ok=True)
        self.code = self.ws.src / subdir if subdir else self.ws.src
        return self._build(run, self._kind(report), subdir, folder, ("base",))[0]

    # ---- builds ------------------------------------------------------------------------
    def _kind(self, report: Report) -> apps.Kind:
        return apps.kind(report.platform, report.framework, self.avd, self.ws.work / "derived")

    def _build(self, run: Run, kind: apps.Kind, subdir: str, folder: Path,
               sides: tuple[str, ...] = ("base", "head")) -> list[Path]:
        """The app at each commit: given, kept from an earlier run, or built. The source is
        checked out even when nothing is built, so thennow's copy ends at the last side (the
        explorer reads the screens' words from it)."""
        if self.apks is not None:
            return self._given(run, kind, sides)
        out = []
        slot = kind.slot + self.build_tag
        for side in sides:
            commit = run.base if side == "base" else run.head
            src = self.ws.checkout(commit)
            root = src / subdir if subdir else src
            kept = self.ws.cached(commit, slot, kind.ext)
            if kept is not None:
                path, meta = kept
                self.log(f"{side}: cached build of {commit[:10]}")
                run.seconds[f"build_{side}"] = 0.0
            else:
                self._run_setup(src, kind.env(root) if self.setup else None)
                self.log(f"{side}: building the app at {commit[:10]}")
                built = kind.build(root, folder / f"build-{side}.log", self.build_args)
                meta = {"package": built.app, "variant": built.variant}
                began = time.monotonic()
                path = self.ws.keep(commit, slot, built.path, meta, built.finish)
                run.seconds[f"build_{side}"] = round(
                    built.seconds + time.monotonic() - began, 1)
            run.app, run.variant = meta["package"], meta["variant"]
            out.append(path)
        return out

    def _given(self, run: Run, kind: apps.Kind, sides: tuple[str, ...]) -> list[Path]:
        """Apps built elsewhere, for example by the project's own CI job: nothing is built,
        so neither a JDK nor the project's build tools are needed."""
        given = dict(zip(("base", "head"), self.apks or (), strict=False))
        out, names = [], []
        for side in sides:
            path = given[side].resolve()
            if not path.is_file():
                raise SetupError(f"the {side} APK {path} does not exist")
            names.append(kind.app_of(path))
            run.seconds[f"build_{side}"] = 0.0
            self.log(f"{side}: given APK {path.name}")
            out.append(path)
        if len(set(names)) > 1:
            raise SetupError(f"the two APKs are different apps: {names[0]} and {names[1]}")
        run.app, run.variant = names[-1], "given"
        self.ws.checkout(run.head)          # the explorer reads the screens' words from it
        return out

    def _run_setup(self, src: Path, env: dict[str, str] | None) -> None:
        """The project's own command that prepares a fresh copy for building."""
        if not self.setup:
            return
        done = subprocess.run(["/bin/sh", "-c", self.setup], cwd=src, capture_output=True,
                              text=True, timeout=1200, check=False,
                              env=env or environment())
        if done.returncode:
            tail = (done.stdout + done.stderr).strip()[-600:]
            raise SetupError(f"the setup command failed: {tail}")

    # ---- the device part -----------------------------------------------------------------
    def _safely[T](self, what: str, job: Callable[[], T]) -> T | None:
        """Do one thing on the device, and once more when the device fails (adb that does
        not answer, a hiccup). None when it fails twice: that one thing is lost, the run
        goes on, and `trouble` says why. After GIVE_UP things lost in a row the device is
        taken for gone, and nothing more is tried on it: each try can cost minutes."""
        for last in (False, True):
            if self.lost >= GIVE_UP:
                return None
            try:
                done = job()
            except DeviceError as err:
                self.trouble = _reason(err)
                self.log(f"{what}: the device failed ({err})"
                         + ("" if last else "; trying once more"))
            else:
                self.lost = 0
                return done
        self.lost += 1
        if self.lost == GIVE_UP:
            self.log("the device keeps failing: finishing with what is recorded")
        return None

    def _swap(self, device: Device, app: str, build: Path) -> bool:
        """Put `build` on the device in place of the other one. False when the device fails:
        what is on it is then unknown, so nothing may be recorded."""
        def job() -> bool:
            device.uninstall(app)
            device.install(build)
            return True

        return self._safely(f"installing {build.name}", job) is not None

    def _boot(self, device: Device, runner: Runner, app: str) -> float:
        """Seconds a recording gives this app to get past its launch screen, found by
        starting it once. The same rule for every toolkit: most apps need none."""
        def job() -> bool:
            device.fresh(app)
            device.launch(app)
            return runner.starts_slowly(BOOT_SECONDS)

        return BOOT_SECONDS if self._safely("starting the app", job) else 0.0

    def _both(self, run: Run, device: Device, base_apk: Path, head_apk: Path,
              folder: Path) -> None:
        """Every journey on base, then every journey on head, then the comparison. What the
        device fails on is marked so; the rest goes on."""
        todo = openers_first([j for j in run.journeys if j.status == NOT_COMPARED])
        self.broken = set()
        self.lost, self.trouble = 0, ""
        if not self._swap(device, run.app, base_apk):
            for journey in todo:
                verdict.device_failed(journey, self.trouble)
            return
        runner = Runner(device.phone, opener=lambda url: device.open_url(url, run.app))
        strings = words.table(self.code)
        boot = self._boot(device, runner, run.app)
        shots, left = self._on_base(run, device, runner, strings, folder, todo, boot)
        if left and not self._swap(device, run.app, head_apk):
            for journey in left:
                if journey.status == NOT_COMPARED:
                    verdict.device_failed(journey, self.trouble)
            return
        after, fresh = self._on_head(run, device, runner, strings, folder, left, boot)
        self._finish(run, device, runner, (base_apk, head_apk), folder, left, boot, shots,
                     after, fresh)

    def _search(self, run: Run, journey: Journey, device: Device, runner: Runner,
                strings: dict[str, str], folder: Path, side: str,
                left: list[Journey]) -> Found | None:
        """The way to a screen; None when the device fails. `left`: the screens still to
        look for, this one first, which share the model calls."""
        return self._safely(journey.name, lambda: self._path(
            run, journey, device, runner, strings, folder, side, self._share(run, left)))

    def _on_base(self, run: Run, device: Device, runner: Runner, strings: dict[str, str],
                 folder: Path, todo: list[Journey], boot: float
                 ) -> tuple[dict[str, Shots], list[Journey]]:
        """Find and record every journey on base. Gives the screenshots, and the journeys to
        go on with: not those the device failed on."""
        shots: dict[str, Shots] = {}
        left = []
        for n, journey in enumerate(todo):
            found = self._search(run, journey, device, runner, strings, folder, "base", todo[n:])
            if found is None:
                verdict.device_failed(journey, self.trouble)
                continue
            if found.steps is None:
                journey.status = NEEDS_SIGN_IN if found.needs_sign_in else NOT_REACHED
                journey.detail = f"on base: {found.why}"
                left.append(journey)
                continue
            journey.steps = [s.to_dict() for s in found.steps]
            journey.how = journey.how or found.how
            take = self._take(device, runner, run.app, found.steps,
                              folder / _slug(journey.name) / "before-raw.mp4", boot)
            if take is None:
                verdict.device_failed(journey, self.trouble)
                continue
            left.append(journey)
            _keep(journey, "before_raw", take.video)
            shots[journey.name] = take.shots
            if take.failed:
                journey.status, journey.detail = NOT_REACHED, f"on base, {take.failed}"
        return shots, left

    def _on_head(self, run: Run, device: Device, runner: Runner, strings: dict[str, str],
                 folder: Path, todo: list[Journey], boot: float
                 ) -> tuple[dict[str, Shots], dict[str, Shots]]:
        """Record every journey on head. Gives the screenshots, and apart those of screens
        reached on head only so far, which are still to be tried on base."""
        after: dict[str, Shots] = {}
        fresh: dict[str, Shots] = {}
        again = [j for j in todo if j.status == NOT_REACHED and j.kind != CONTROL
                 and j.detail.startswith("on base:")]
        for journey in todo:
            if journey in again:
                found = self._search(run, journey, device, runner, strings, folder, "head",
                                     again[again.index(journey):])
                if found is None or found.steps is None:
                    continue              # it stays as base left it: not reached
                journey.steps = [s.to_dict() for s in found.steps]
                journey.how = found.how
                journey.status, journey.detail = NEW, "not reached on the base build"
            elif journey.status != NOT_COMPARED:
                continue
            steps = [Step.from_dict(s) for s in journey.steps]
            take = self._take(device, runner, run.app, steps,
                              folder / _slug(journey.name) / "after-raw.mp4", boot)
            if take is None:
                verdict.device_failed(journey, self.trouble)
                continue
            _keep(journey, "after_raw", take.video)
            if journey.status == NEW and take.failed:
                journey.status, journey.detail = NOT_REACHED, f"on head, {take.failed}"
            elif journey.status == NEW:
                fresh[journey.name] = take.shots
            elif take.failed:
                verdict.head_failed(journey, take.failed)
            else:
                after[journey.name] = take.shots
        return after, fresh

    def _finish(self, run: Run, device: Device, runner: Runner, apks: tuple[Path, Path],
                folder: Path, todo: list[Journey], boot: float,
                shots: dict[str, Shots], after: dict[str, Shots],
                fresh: dict[str, Shots] | None = None) -> None:
        """Compare base and head. With the noise check, base is recorded once more, after
        head: what changes by itself during the run (a live feed, a date that rolls over)
        then differs between the two base recordings too, and is left out.

        `fresh`: screens the search found on head after failing on base. A failed search
        proves nothing about the base build, so the path found on head is tried there
        first: if it works, the screen is compared like any other; only if it does not is
        the screen called new."""
        fresh = fresh or {}
        noise: dict[str, Shots] = {}
        base_is_on = bool(fresh or (self.noise and after)) and self._swap(
            device, run.app, apks[0])
        for journey in todo:
            if journey.name not in fresh:
                continue
            steps = [Step.from_dict(s) for s in journey.steps]
            take = self._take(device, runner, run.app, steps,
                              folder / _slug(journey.name) / "before-raw.mp4",
                              boot) if base_is_on else None
            if take is None:
                verdict.device_failed(journey, self.trouble)
                continue
            if take.failed:
                if take.video is not None:
                    take.video.unlink(missing_ok=True)
                verdict.new_on_head(journey, take.failed)
                continue
            _keep(journey, "before_raw", take.video)
            journey.status, journey.detail = NOT_COMPARED, ""
            shots[journey.name], after[journey.name] = take.shots, fresh[journey.name]
        if self.noise and base_is_on:
            for journey in todo:
                if journey.name in after:
                    steps = [Step.from_dict(s) for s in journey.steps]
                    take = self._take(device, runner, run.app, steps,
                                      folder / _slug(journey.name) / "base2-raw.mp4",
                                      boot, record=False)
                    if take is not None:
                        noise[journey.name] = take.shots
        top = device.status_bar
        pairs: dict[str, list[tuple[Shots, Shots]]] = {
            name: [(shots.get(name, []), again)] for name, again in noise.items()}
        for journey in todo:
            if journey.name in after:
                verdict.compare(journey, shots.get(journey.name, []), after[journey.name],
                                top, pairs.get(journey.name), folder / _slug(journey.name),
                                own_only=journey.kind == CONTROL)
                if self.noise and journey.name not in noise:
                    verdict.unconfirmed(journey, self.trouble)
        # a change must show again: base and head once more each, for the steps that differ;
        # what differs between recordings of the same build (an engine's pick, an ad) is left out
        suspects = [j for j in todo if j.name in after and j.differ]
        if self.noise and suspects:
            more = self._again(run, device, runner, folder, suspects, boot, apks[1])
            for journey in suspects:
                name = journey.name
                if name not in more:
                    verdict.unconfirmed(journey, self.trouble)
                    continue
                base3, head2 = more[name]
                pairs[name] = [*pairs.get(name, []), (shots[name], base3)]
                verdict.clear(journey)
                verdict.compare(journey, shots[name], after[name], top, pairs[name],
                                folder / _slug(name), own_only=journey.kind == CONTROL,
                                head_noise=[(after[name], head2)])
        verdict.raise_alarms(todo)

    def _again(self, run: Run, device: Device, runner: Runner, folder: Path,
               journeys: list[Journey], boot: float,
               head_apk: Path) -> dict[str, tuple[Shots, Shots]]:
        """Record each journey once more on base (still installed) and on head, without
        video. A recording whose steps fail gives no pictures. A journey the device fails
        on is left out of the answer."""
        got: dict[str, list[Shots]] = {j.name: [] for j in journeys}
        for tag in ("base3", "head2"):
            if tag == "head2" and not self._swap(device, run.app, head_apk):
                return {}
            for journey in journeys:
                steps = [Step.from_dict(s) for s in journey.steps]
                take = self._take(device, runner, run.app, steps,
                                  folder / _slug(journey.name) / f"{tag}-raw.mp4",
                                  boot, record=False)
                if take is not None:
                    got[journey.name].append([] if take.failed else take.shots)
        return {name: (two[0], two[1]) for name, two in got.items() if len(two) == 2}

    def _share(self, run: Run, left: list[Journey]) -> int:
        """Explorer moves for the next screen: the budget split over the screens still to
        look for, so the first hard one cannot use it all."""
        saved = self.ws.saved_paths().get(run.app, {})
        shaky = self.ws.stale().get(run.app, {})
        # a saved path that failed (in this run or lately) will likely need a search too
        searches = sum(1 for j in left if j.how != "launch" and (
            j.name not in saved or j.name in self.broken or j.name in shaky)) or 1
        return max(MIN_STEPS, min(MAX_STEPS, self.budget[0] // searches))

    def _path(self, run: Run, journey: Journey, device: Device, runner: Runner,
              strings: dict[str, str], folder: Path | None = None, side: str = "",
              moves: int = MAX_STEPS) -> Found:
        if journey.how == "launch":
            return Found([], "launch")

        def launch() -> None:
            device.fresh(run.app)
            device.launch(run.app)

        known = self.ws.saved_paths().get(run.app, {})
        if journey.name in known:
            steps = [Step.from_dict(s) for s in known[journey.name]]
            failed = self._replay(run, journey.name, steps, launch, runner)
            if not failed:
                self.log(f"{journey.name}: saved path")
                return Found(steps, "saved")
            self.log(f"{journey.name}: saved path failed ({failed})")
        why = self.ws.needs_sign_in().get(run.app, {}).get(journey.name)
        if why is not None:
            self.log(f"{journey.name}: needs sign-in (found earlier)")
            return Found(None, "remembered", f"{why} (found in an earlier run)",
                         needs_sign_in=True)
        files = [journey.file] if journey.file else []
        goal = Goal(journey.name, journey.kind, journey.file,
                    words.shown(self.code, files + words.files_named(self.code, journey.name),
                                strings), journey.chain, journey.openers,
                    route=[str(t["words"]) for t in journey.route])
        # start on the nearest screen that opens it whose saved path still works
        lead: list[Step] = []

        def start() -> None:
            nonlocal lead
            lead, goal.start, goal.done = [], "", 0
            paths = self.ws.saved_paths().get(run.app, {})   # one found just now counts
            near = sorted((len(paths[o]), o) for o in journey.openers
                          if o in paths and o not in self.broken)
            for _, opener in near:
                way = [Step.from_dict(s) for s in paths[opener]]
                failed = self._replay(run, opener, way, launch, runner)
                if not failed:
                    lead, goal.start = way, opener
                    return
                self.log(f"{journey.name}: could not start on {opener} ({failed})")
            launch()
            lead = runner.follow(journey.route)
            goal.done = len(lead)

        if self.budget[0] <= 0:      # nothing to search with: skip the launches too
            self.log(f"{journey.name}: not reached (the run's model budget is used up)")
            return Found(None, "explorer", "the run's model budget is used up")
        usable = [o for o in journey.openers if o in known and o not in self.broken]
        self.log(f"{journey.name}: exploring"
                 + (f", may start on {', '.join(usable)}" if usable else "")
                 + f", up to {moves} moves")
        found = Explorer(self.llm, runner, self.budget).find(goal, start, moves)
        self.calls += found.calls
        if found.steps is not None:
            found.steps = [*lead, *found.steps]
        if folder is not None:
            log = folder / _slug(journey.name) / f"explore-{side or 'run'}.json"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(json.dumps({"screen": journey.name, "started_on": goal.start,
                                       "openers": journey.openers, "moves_allowed": moves,
                                       "reached": found.steps is not None, "why": found.why,
                                       "tried": found.tried}, indent=1))
        if found.steps is not None:
            self.ws.save_path(run.app, journey.name, [s.to_dict() for s in found.steps])
            self.broken.discard(journey.name)
            self.log(f"{journey.name}: reached in {len(found.steps)} steps, path saved")
        else:
            self.log(f"{journey.name}: not reached ({found.why})")
            if found.needs_sign_in:
                self.ws.note_sign_in(run.app, journey.name, found.why)
        return found

    def _replay(self, run: Run, screen: str, steps: list[Step], launch: Callable[[], None],
                runner: Runner) -> str:
        """Replay a saved path from a fresh launch; what failed, or "" when it worked. A
        path that fails is not used again in this run (as a start for another search, or
        counted on in the budget), and the failure counts toward forgetting it."""
        launch()
        try:
            for step in steps:
                runner.run(step)
        except StepFailed as err:
            if screen not in self.broken:
                self.broken.add(screen)
                if self.ws.path_failed(run.app, screen) >= STALE_RUNS:
                    self.log(f"{screen}: saved path forgotten (it failed in {STALE_RUNS} runs)")
            return str(err)
        self.broken.discard(screen)
        self.ws.path_worked(run.app, screen)
        return ""

    def _take(self, device: Device, runner: Runner, app: str, steps: list[Step],
              dest: Path, boot: float = 0.0, record: bool = True) -> "Take | None":
        """Record one journey, again if the device fails; None when it fails twice."""
        return self._safely(f"recording {dest.parent.name}", lambda: self._take_once(
            device, runner, app, steps, dest, boot, record))

    def _take_once(self, device: Device, runner: Runner, app: str, steps: list[Step],
                   dest: Path, boot: float, record: bool) -> "Take":
        """Record one journey: launch from fresh, every step, a screenshot after each, and
        whether the screen had stopped moving when it was taken. `boot`: seconds a slow
        starting app may stay on its launch screen. `record`: False takes the screenshots
        only. The verdict rests on the screenshots: a video that cannot be made is gone, not
        a reason to lose them."""
        device.fresh(app)
        if record:
            try:
                device.start_recording()
            except DeviceError as err:
                self.log(f"{dest.parent.name}: no video ({err})")
                record = False
        failed = ""
        shots: Shots = []
        video: Path | None = None
        try:
            device.launch(app)
            # the first screen that holds still is the launch screen of a slow app
            first = runner.settle() if boot else b""
            # the first screen often loads its data over the network: give it longer
            shots.append((runner.settle(first, boot or LAUNCH_EXTRA), runner.settled))
            for n, step in enumerate(steps, 1):
                try:
                    runner.run(step)
                except StepFailed as err:
                    failed = f"step {n} ({step.says()}): {err}"
                    break
                shots.append((runner.settle(), runner.settled))
        finally:
            if record:
                try:
                    video = device.stop_recording(dest)
                except DeviceError as err:
                    self.log(f"{dest.parent.name}: no video ({err})")
        dest.parent.mkdir(parents=True, exist_ok=True)
        for n, (png, _) in enumerate(shots):
            dest.with_name(f"{dest.stem.split('-')[0]}-{n}.png").write_bytes(png)
        return Take(video, shots, failed)

    @staticmethod
    def _stitch(journey: Journey, folder: Path) -> list[str]:
        """Make the videos of one journey. What could not be made is returned in words."""
        here = folder / _slug(journey.name)
        lost = []
        for side in ("before", "after"):
            raw = journey.files.pop(f"{side}_raw", None)
            if raw is None:
                continue
            try:
                journey.files[side] = str(media.normalise(Path(raw), here / f"{side}.mp4"))
            except (SetupError, OSError) as err:
                lost.append(f"the {side} video of {journey.name} could not be made: {err}")
            Path(raw).unlink(missing_ok=True)
        before, after = journey.files.get("before"), journey.files.get("after")
        try:
            if after and (not before or journey.status in (SAME, AFTER_ONLY)):
                # nothing to compare, or nothing changed: the changed app alone tells it
                journey.files["after_gif"] = str(media.gif(Path(after), here / "after.gif"))
            elif after and before:
                media.side_by_side(Path(before), Path(after), here / "side-by-side.mp4",
                                   here / "side-by-side.gif")
                journey.files["side"] = str(here / "side-by-side.mp4")
                journey.files["gif"] = str(here / "side-by-side.gif")
        except (SetupError, OSError) as err:
            lost.append(f"the video of {journey.name} could not be made: {err}")
        return lost

    @staticmethod
    def _save(run: Run, folder: Path) -> None:
        (folder / "report.json").write_text(json.dumps(run.to_dict(), indent=2) + "\n",
                                            encoding="utf-8")


@dataclass(slots=True)
class Take:
    """One recording of a journey."""

    video: Path | None            # None: not asked for, or it could not be made
    shots: Shots
    failed: str = ""              # the step that does not work in this build, if one does not


def _reason(err: DeviceError) -> str:
    """What went wrong, for the report and the comment: "adb install -r /Users/me/a.apk: adb:
    device offline" is "device offline". The command, and the paths in it, are this machine's
    and stay in the log."""
    said = str(err).rsplit(": ", 1)[-1].strip().rstrip(":")
    if said.startswith(("adb ", "simctl ", "xcrun ")) or not said:
        return "it gave no reason"                    # a command that failed without a word
    return said.replace(str(Path.home()), "~")


def _keep(journey: Journey, key: str, video: Path | None) -> None:
    if video is not None:
        journey.files[key] = str(video)


def openers_first(journeys: list[Journey]) -> list[Journey]:
    """The screen that opens the most of the others goes first: once it is reached, they
    start from it. Counting, not just "opens one", also orders screens that open each
    other (a hub and its tabs): the hub, which opens all of them, is searched first."""
    opens = {j.name: sum(1 for o in journeys if o is not j and j.name in o.openers)
             for j in journeys}
    return sorted(journeys, key=lambda j: -opens[j.name])


def _why(pick: Pick) -> str:
    if pick.why:
        return pick.why
    if pick.relation == "direct":
        return "its own code changed"
    via = pick.chain[0] if pick.chain else "shared code"
    return f"uses {via}, which changed ({pick.hops} step{'s' if pick.hops != 1 else ''} away)"


def _slug(name: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in name).strip("-").lower() or "journey"


def remove_media(folder: Path) -> None:
    """After a confirmed upload: drop the videos and screenshots, keep report.json."""
    for child in folder.iterdir():
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)
        elif child.name != "report.json":
            child.unlink(missing_ok=True)


__all__ = [
    "AFTER",
    "AFTER_ONLY",
    "CHANGED",
    "CONTROL",
    "CONTROLS",
    "NEEDS_SIGN_IN",
    "NEW",
    "NOT_COMPARED",
    "NOT_REACHED",
    "NO_SCREEN",
    "SAME",
    "UNEXPECTED",
    "UNVERIFIED",
    "Journey",
    "Recorder",
    "Run",
    "openers_first",
    "outcome",
    "remove_media",
    "run_id",
]
