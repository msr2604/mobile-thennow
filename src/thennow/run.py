"""One whole run: find the screens, build both versions, record each journey on both,
compare, make the videos. The result is one JSON report, which the PR comment and the local
page are written from.

The recorder only puts the steps in order. What to record is in `journeys`, the builds in
`builds`, the device in `session`, the way to a screen in `ways`, and every rule about what
a run may claim in `verdict`.
"""

import json
import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from journey_core.errors import ConfigError, JourneyError, LLMError
from journey_core.llm import LLM
from mobile_screen_graph import SetupError

from thennow import apps, finder, gitio, journeys, plan, sample, verdict, videos
from thennow.builds import Builds
from thennow.claude import Claude
from thennow.device import Device
from thennow.options import Options
from thennow.reach import MAX_CALLS, Step
from thennow.report import Report
from thennow.session import Session
from thennow.verdict import AFTER, AFTER_ONLY, CONTROL, NOT_COMPARED, Journey, Run, Shots
from thennow.ways import Ways
from thennow.workspace import Workspace

MODEL = os.environ.get("THENNOW_MODEL", "claude-sonnet-5-5")
DEFAULTS = Options()
Noise = dict[str, list[tuple[Shots, Shots]]]   # per screen: pairs of same-build recordings


def run_id(head: str) -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + head[:7]


class Recorder:
    """Runs the pipeline for one diff, on an Android emulator or an iOS simulator.
    `llm` drives a search for a screen and `reader` reads the change; each is made only
    when needed (tests give fakes), so a run with saved paths and nothing to read uses no
    model at all."""

    def __init__(self, home: Path, repo: Path, log: Callable[[str], None] = print,
                 llm: LLM | None = None, reader: LLM | None = None,
                 options: Options = DEFAULTS) -> None:
        self.home = home
        self.options = options
        self.ws = Workspace(home, repo)
        self.log = log
        self._reader = reader
        self.budget = [MAX_CALLS]             # model calls left in this run
        self.read_calls = 0                   # those made to read the change
        self.builds = Builds(self.ws, options, log)
        self.ways = Ways(self.ws, log, lambda: Claude(MODEL, "low"), self.budget, llm)
        self.code = self.ws.src               # the app's folder in the copy (subdir)

    @property
    def calls(self) -> int:
        """Model calls made in this run."""
        return self.read_calls + self.ways.calls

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
        run.journeys = journeys.plan(report, run)
        self.log(f"{report.pr_class.value}: {len(run.journeys)} journeys to record")
        if not run.journeys:
            return self._after_only(run, report, subdir, folder, started)
        if not any(j.status == NOT_COMPARED for j in run.journeys):
            self._save(run, folder)
            return run, folder
        kind = self._kind(report)
        base_apk, head_apk = self._built(run, kind, subdir, folder)
        if self.options.state is not None:
            sample.check(self.options.state, report.platform, run.app)
        self.ways.older = self._as_on(report.base, subdir)
        device = kind.device()
        run.journeys += journeys.controls(report, run, self.ws, self.options.controls,
                                          self.log)
        try:
            t = time.monotonic()
            device.start()
            device.prepare()
            run.seconds["device"] = round(time.monotonic() - t, 1)
            t = time.monotonic()
            self._both(run, device, base_apk, head_apk, folder)
            run.seconds["record"] = round(time.monotonic() - t, 1)
            if device.status_bar and any(j.shots for j in run.journeys):
                run.notes.append(f"the status bar (the top {device.status_bar:.0%} of the "
                                 "screen) is not compared: its clock and icons change by "
                                 "themselves")
        finally:
            self._put_away(device, run.app)
            run.model_calls = self.calls
            self._save(run, folder)          # whatever went wrong: what is known is kept
        return self._wrap_up(run, folder, started)

    def _built(self, run: Run, kind: apps.Kind, subdir: str, folder: Path) -> list[Path]:
        """Both builds. When one fails the run ends, with a report that says which screens
        nothing is known about, and why."""
        try:
            return self.builds.get(run, kind, subdir, folder)
        except SetupError as err:
            why = str(err).strip().splitlines()[0][:300]
            for journey in run.journeys:
                if journey.status == NOT_COMPARED:
                    journey.detail = "the app could not be built"
            run.skipped.append(f"the app could not be built: {why}")
            run.model_calls = self.calls
            self._save(run, folder)
            raise

    def _as_on(self, commit: str, subdir: str) -> Callable[[str], str]:
        """Reads a file as it is at `commit`; "" when it is not there."""
        prefix = f"{subdir.strip('/')}/" if subdir else ""

        def text(file: str) -> str:
            try:
                return gitio.run("git", "show", f"{commit}:{prefix}{file}", cwd=self.ws.src)
            except SetupError:
                return ""

        return text

    def _wrap_up(self, run: Run, folder: Path, started: float) -> tuple[Run, Path]:
        """Save what the run found before making its videos, and again with them: a video
        that cannot be made costs that video and nothing else."""
        self._save(run, folder)
        t = time.monotonic()
        for journey in run.journeys:
            run.notes += videos.stitch(journey, folder)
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
        head_apk = self.builds.get(run, kind, subdir, folder, ("head",))[0]
        device = kind.device()
        self.log("no screen should change: recording the changed app only")
        try:
            device.start()
            device.prepare()
            session = self._session(device, run.app, folder)
            taken = None
            if session.swap(head_apk):
                session.find_boot()
                taken = session.take([], journey.name, "after")
            if taken is None:
                run.notes.append(f"the app could not be recorded: {session.trouble}")
            else:
                _keep(journey, "after_raw", taken.video)
                if taken.failed:
                    # the changed app does not open: that is not "nothing changes"
                    run.skipped.append(f"the changed app did not stay open ({taken.failed})")
        finally:
            self._put_away(device, run.app)
        run.model_calls = self.calls
        return self._wrap_up(run, folder, started)

    def _second_reading(self, report: Report, subdir: str) -> None:
        """Claude reads the change too (plan.py): the screens, and the way to each."""
        if not finder.worth_reading(report):
            return
        root = self.ws.checkout(report.head)
        links = plan.outside_links(root)
        if links:
            self.log(f"Claude is not given the change: {links[0]} links out of the repository")
            plan.missing(report, f"{links[0]} links to a file outside the repository")
            return
        self.budget[0] -= 1
        try:
            reading = plan.read(self._reader or plan.CodeLLM(MODEL, root), report, self.ws.repo,
                                subdir, filled=self.options.state is not None)
        except (ConfigError, LLMError) as err:
            self.log(f"Claude did not read the change: {err}")
            plan.missing(report, str(err))
            return
        self.read_calls += 1
        plan.merge(report, reading, finder.CAP)
        named = ", ".join(s.name + (" (needs an account)" if s.scope == "sign_in" else "")
                          for s in reading.screens)
        self.log(f"Claude read the change: {named or 'no screen changes'}")

    def prepare(self, base: str, platform: str = "", framework: str = "",
                subdir: str = "") -> Path:
        """Build `base` ahead of time (watch mode), so the next run of a change on top of it
        finds the build in the cache and builds only the change."""
        with self.ws.lock(wait=False):
            report = finder.find_in_repo(self.ws.repo, base, base, platform, framework,
                                         subdir)
            run = Run(run_id(report.base), str(self.ws.repo), report.base, report.base,
                      report.platform, report.framework)
            folder = self.home / "runs" / f"prepare-{run.id}"
            folder.mkdir(parents=True, exist_ok=True)
            return self.builds.get(run, self._kind(report), subdir, folder, ("base",))[0]

    def _session(self, device: Device, app: str, folder: Path) -> Session:
        return Session(device, app, folder, self.log, self.code, state=self.options.state)

    def _kind(self, report: Report) -> apps.Kind:
        return apps.kind(report.platform, report.framework, self.options.avd,
                         self.ws.work / "derived", self.options.choice)

    # ---- recording: base, head, then the comparison --------------------------------------
    def _both(self, run: Run, device: Device, base_apk: Path, head_apk: Path,
              folder: Path) -> None:
        """Every journey on base, then every journey on head, then the comparison. What the
        device fails on is marked so; the rest goes on."""
        todo = journeys.openers_first([j for j in run.journeys if j.status == NOT_COMPARED])
        self.ways.broken = set()
        session = self._session(device, run.app, folder)
        if not session.swap(base_apk):
            for journey in todo:
                verdict.device_failed(journey, session.trouble)
            return
        session.find_boot()
        shots, left = self._on_base(session, todo)
        if left and not session.swap(head_apk):
            for journey in left:
                if journey.status == NOT_COMPARED:
                    verdict.device_failed(journey, session.trouble)
            return
        after, fresh = self._on_head(session, left)
        self._finish(session, (base_apk, head_apk), left, shots, after, fresh)

    def _on_base(self, session: Session,
                 todo: list[Journey]) -> tuple[dict[str, Shots], list[Journey]]:
        """Find and record every journey on base. Gives the screenshots, and the journeys to
        go on with: not those the device failed on."""
        shots: dict[str, Shots] = {}
        left = []
        for n, journey in enumerate(todo):
            found = self.ways.search(session, journey, "base", todo[n:])
            if found is None:
                verdict.device_failed(journey, session.trouble)
                continue
            if found.steps is None:
                verdict.not_found(journey, found.why, found.needs_sign_in)
                left.append(journey)
                continue
            journey.steps = [s.to_dict() for s in found.steps]
            journey.how = journey.how or found.how
            journey.in_view, journey.missing = found.in_view, found.missing
            take = session.take(found.steps, journey.name, "before")
            if take is None:
                verdict.device_failed(journey, session.trouble)
                continue
            left.append(journey)
            _keep(journey, "before_raw", take.video)
            shots[journey.name] = take.shots
            if take.failed:
                verdict.broke(journey, "base", take.failed)
        return shots, left

    def _on_head(self, session: Session,
                 todo: list[Journey]) -> tuple[dict[str, Shots], dict[str, Shots]]:
        """Record every journey on head. Gives the screenshots, and apart those of screens
        reached on head only so far, which are still to be tried on base."""
        after: dict[str, Shots] = {}
        fresh: dict[str, Shots] = {}
        again = [j for j in todo if verdict.find_on_head(j)]
        for journey in todo:
            if journey in again:
                found = self.ways.search(session, journey, "head",
                                         again[again.index(journey):])
                if found is None or found.steps is None:
                    continue              # it stays as base left it: not reached
                journey.steps = [s.to_dict() for s in found.steps]
                journey.how = found.how
                journey.in_view, journey.missing = found.in_view, found.missing
                verdict.found_on_head(journey)
            elif journey.status != NOT_COMPARED:
                continue
            take = session.take(_steps(journey), journey.name, "after")
            if take is None:
                verdict.device_failed(journey, session.trouble)
                continue
            _keep(journey, "after_raw", take.video)
            if journey in again and take.failed:
                verdict.broke(journey, "head", take.failed)
            elif journey in again:
                fresh[journey.name] = take.shots
            elif take.failed:
                verdict.head_failed(journey, take.failed)
            else:
                after[journey.name] = take.shots
        return after, fresh

    def _finish(self, session: Session, apks: tuple[Path, Path], todo: list[Journey],
                shots: dict[str, Shots], after: dict[str, Shots],
                fresh: dict[str, Shots] | None = None) -> None:
        """Compare base and head. With the noise check, base is recorded once more, after
        head: what changes by itself during the run (a live feed, a date that rolls over)
        then differs between the two base recordings too, and is left out. A change must
        then show again: base and head are recorded once more each for the screens that
        differ, and what differs between recordings of the same build is left out."""
        check = self.options.noise
        base_is_on = bool(fresh or (check and after)) and session.swap(apks[0])
        self._try_on_base(session, todo, shots, after, fresh or {}, base_is_on)
        noise: Noise = {}
        if check and base_is_on:
            for journey in todo:
                if journey.name in after:
                    take = session.take(_steps(journey), journey.name, "base2", record=False)
                    if take is not None:
                        noise[journey.name] = [(shots.get(journey.name, []), take.shots)]
        compared = [j for j in todo if j.name in after]
        for journey in compared:
            self._compare(session, journey, shots, after, noise)
            if check and journey.name not in noise:
                verdict.unconfirmed(journey, session.trouble)
        suspects = [j for j in compared if j.differ]
        if check and suspects:
            more = self._again(session, suspects, apks[1])
            for journey in suspects:
                base3, head2 = more.get(journey.name, ([], []))
                if journey.name not in more:
                    verdict.unconfirmed(journey, session.trouble)
                elif not base3 or not head2:
                    verdict.unconfirmed(journey, "its steps failed the second time")
                else:
                    noise.setdefault(journey.name, []).append((shots[journey.name], base3))
                    verdict.clear(journey)
                    self._compare(session, journey, shots, after, noise,
                                  [(after[journey.name], head2)])
        for journey in compared:
            verdict.not_shown(journey)
        verdict.raise_alarms(todo)

    @staticmethod
    def _try_on_base(session: Session, todo: list[Journey], shots: dict[str, Shots],
                     after: dict[str, Shots], fresh: dict[str, Shots],
                     base_is_on: bool) -> None:
        """Screens the search found on head after failing on base. A failed search proves
        nothing about the base build, so the path found on head is tried there first: if
        it works, the screen is compared like any other; only if it does not is the screen
        called new."""
        for journey in todo:
            if journey.name not in fresh:
                continue
            take = (session.take(_steps(journey), journey.name, "before")
                    if base_is_on else None)
            if take is None:
                verdict.device_failed(journey, session.trouble)
            elif take.failed:
                if take.video is not None:
                    take.video.unlink(missing_ok=True)
                verdict.new_on_head(journey, take.failed)
            else:
                _keep(journey, "before_raw", take.video)
                verdict.to_compare(journey)
                shots[journey.name], after[journey.name] = take.shots, fresh[journey.name]

    @staticmethod
    def _compare(session: Session, journey: Journey, shots: dict[str, Shots],
                 after: dict[str, Shots], noise: Noise,
                 head_noise: list[tuple[Shots, Shots]] | None = None) -> None:
        name = journey.name
        verdict.compare(journey, shots.get(name, []), after[name], session.device.status_bar,
                        noise.get(name), session.folder / verdict.slug(name),
                        own_only=journey.kind == CONTROL, head_noise=head_noise,
                        motion=session.motion(name))

    @staticmethod
    def _again(session: Session, suspects: list[Journey],
               head_apk: Path) -> dict[str, tuple[Shots, Shots]]:
        """Record each journey once more on base (still installed) and on head, without
        video. A recording whose steps fail gives no pictures. A journey the device fails
        on is left out of the answer."""
        got: dict[str, list[Shots]] = {j.name: [] for j in suspects}
        for tag in ("base3", "head2"):
            if tag == "head2" and not session.swap(head_apk):
                return {}
            for journey in suspects:
                take = session.take(_steps(journey), journey.name, tag, record=False)
                if take is not None:
                    got[journey.name].append([] if take.failed else take.shots)
        return {name: (two[0], two[1]) for name, two in got.items() if len(two) == 2}

    @staticmethod
    def _save(run: Run, folder: Path) -> None:
        (folder / "report.json").write_text(json.dumps(run.to_dict(), indent=2) + "\n",
                                            encoding="utf-8")


def _steps(journey: Journey) -> list[Step]:
    return [Step.from_dict(s) for s in journey.steps]


def _keep(journey: Journey, key: str, video: Path | None) -> None:
    if video is not None:
        journey.files[key] = str(video)
