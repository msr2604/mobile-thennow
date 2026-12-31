"""A run outlives what goes wrong on the device: a hiccup is tried again, a screen that is
lost is said to be lost, and everything else is kept."""

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from journey_core.errors import ConfigError, DeviceError
from journey_core.screen import Element, Observation
from journey_core.testing import FakeLLM
from mobile_screen_graph import SetupError

from thennow import cli, finder, media, publish, regions
from thennow.options import Options
from thennow.reach import Explorer, Goal, Runner, Step, StepFailed
from thennow.run import Recorder
from thennow.session import GIVE_UP, Session, Take, reason
from thennow.verdict import (
    AFTER_ONLY,
    CHANGED,
    CONTROL,
    NOT_COMPARED,
    NOT_REACHED,
    SAME,
    UNVERIFIED,
    Journey,
    Run,
    outcome,
)


class Device:
    """A phone with one app of three pages. `fail` is asked before every job, by name and
    how many times it was asked for that job, and may raise."""

    status_bar = 0.0

    def __init__(self, fail: Callable[[str, int], None] = lambda _j, _n: None) -> None:
        self.fail, self.asked = fail, {}                          # type: ignore[var-annotated]
        self.page, self.build, self.now, self.done = "home", "", 0.0, list[str]()
        self.phone = self
        self.looks = {"base.apk": "old", "head.apk": "old"}

    def _do(self, job: str) -> None:
        self.asked[job] = self.asked.get(job, 0) + 1
        self.done.append(job)
        self.fail(job, self.asked[job])

    def start(self) -> None:
        self._do("start")

    def prepare(self) -> None: ...

    def shutdown(self) -> None:
        self._do("shutdown")

    def install(self, app: Path) -> None:
        self._do(f"install {app.name}")
        self.build = app.name

    def uninstall(self, _app: str) -> None:
        self._do("uninstall")

    def fresh(self, _app: str) -> None:
        self._do("fresh")

    def launch(self, _app: str) -> None:
        self._do("launch")
        self.page = "home"

    def start_recording(self) -> None:
        self._do("start_recording")

    def stop_recording(self, dest: Path) -> Path:
        self._do("stop_recording")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"video")
        return dest

    def open_url(self, _url: str, _app: str) -> None: ...

    # what a runner needs
    def observe(self, screenshot: bool = True) -> Observation:
        self._do(f"look {self.page}")
        words = ["Saved", "Search"] if self.page == "home" else [f"{self.page} page"]
        elements = tuple(Element(n, "Button", text=w, clickable=True,
                                 bounds=(0, n * 10, 10, n * 10 + 10))
                         for n, w in enumerate(words))
        return Observation(f"{self.page} {self.looks[self.build]}".encode() if screenshot
                           else b"", elements, "pkg", (10, 20))

    def tap(self, _x: int, y: int) -> None:
        self._do("tap")
        self.page = "Saved" if y < 10 else "Search"


SAVED = Journey("Saved")
NO_ANSWER = DeviceError("adb shell: no answer in 30 s")


def once(job: str, at: int = 1) -> Callable[[str, int], None]:
    def fail(asked: str, n: int) -> None:
        if asked == job and n == at:
            raise NO_ANSWER
    return fail


def always(job: str) -> Callable[[str, int], None]:
    def fail(asked: str, _n: int) -> None:
        if asked == job:
            raise NO_ANSWER
    return fail


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """No real waiting, and no ffmpeg: every byte of a screenshot is one block."""
    now = [0.0]

    def nap(seconds: float) -> None:
        now[0] += seconds

    init = Runner.__init__
    monkeypatch.setattr(Runner, "__init__", lambda self, phone, **how: init(
        self, phone, sleep=nap, clock=lambda: now[0], opener=how.get("opener")))
    monkeypatch.setattr(regions, "grid", lambda a, b: (a, b))
    monkeypatch.setattr(regions, "mask", lambda g: {0} if g[0] != g[1] else set())
    monkeypatch.setattr(regions, "share", lambda _b, _g: 0.1)
    monkeypatch.setattr(regions, "boxes", lambda g, _top=0.0, ignore=frozenset():
                        [] if g[0] == g[1] or ignore else [(0, 0, 1, 1)])


def recorded(tmp_path: Path, device: Device, *journeys: Journey,
             noise: bool = True) -> tuple[Run, list[str]]:
    said: list[str] = []
    rec = Recorder(tmp_path / "home", tmp_path, log=said.append,
                   options=Options(noise=noise))
    for name in ("Saved", "Search"):
        rec.ws.save_path("pkg", name, [Step("tap", name).to_dict()])
        rec.ws.note_checked("pkg", name)
    run = Run("r", "/app", "a" * 40, "b" * 40, "android", "x", app="pkg",
              journeys=list(journeys))
    rec._both(run, device, Path("base.apk"), Path("head.apk"), tmp_path)
    return run, said


def two() -> tuple[Journey, Journey]:
    return Journey("Saved"), Journey("Search")


# ---- a hiccup costs a second try and nothing else ---------------------------------------------
@pytest.mark.parametrize(("job", "at"), [
    ("install base.apk", 1), ("install head.apk", 1), ("install base.apk", 2),
    ("fresh", 1), ("fresh", 3), ("launch", 2), ("launch", 4), ("look Saved", 1),
    ("look Saved", 5), ("look home", 2), ("tap", 1), ("tap", 3), ("uninstall", 2),
])
def test_one_hiccup_anywhere_changes_no_verdict(tmp_path: Path, job: str, at: int) -> None:
    run, _ = recorded(tmp_path, Device(once(job, at)), *two())
    assert [(j.status, j.detail) for j in run.journeys] == [(SAME, ""), (SAME, "")]
    device = Device(once(job, at))
    device.looks["head.apk"] = "new"
    run, _ = recorded(tmp_path, device, *two())
    assert [j.status for j in run.journeys] == [CHANGED, CHANGED]


def test_a_hiccup_does_not_count_against_a_saved_path(tmp_path: Path) -> None:
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    rec.ws.save_path("pkg", "Saved", [Step("tap", "Saved").to_dict()])
    rec.ws.note_checked("pkg", "Saved")

    device = Device(always("launch"))
    device.build = "base.apk"
    here = Session(device, "pkg", tmp_path, lambda _m: None)       # type: ignore[arg-type]
    with pytest.raises(DeviceError):
        rec.ways.replay(here, "Saved", [Step("tap", "Saved")])
    device.fail = always("tap")
    with pytest.raises(DeviceError):
        rec.ways.replay(here, "Saved", [Step("tap", "Saved")])
    assert rec.ws.stale() == {}
    device.fail = lambda _j, _n: None
    assert rec.ways.replay(here, "Saved", [Step("tap", "Gone")])
    assert rec.ws.stale() == {"pkg": {"Saved": 1}}         # a tap that is not there does


# ---- what is lost is said, the rest is kept ------------------------------------------------------
def test_a_screen_the_device_fails_on_does_not_take_the_others_with_it(tmp_path: Path) -> None:
    run, _ = recorded(tmp_path, Device(always("look Saved")), *two())
    saved, search = run.journeys
    assert saved.status == NOT_COMPARED
    assert saved.detail == "the device failed while recording it: no answer in 30 s"
    assert search.status == SAME
    assert outcome(run) == UNVERIFIED                              # never "no change"


def test_a_device_failure_on_head_is_not_called_a_change(tmp_path: Path) -> None:
    def fail(job: str, _n: int) -> None:
        if job == "tap" and device.build == "head.apk":
            raise NO_ANSWER

    device = Device(fail)
    run, _ = recorded(tmp_path, device, Journey("Saved"))
    assert run.journeys[0].status == NOT_COMPARED                  # not "a step failed on head"
    assert "device failed" in run.journeys[0].detail


def test_a_button_that_is_gone_on_head_is_still_a_finding(tmp_path: Path) -> None:
    device = Device()
    look = device.observe

    def observe(screenshot: bool = True) -> Observation:
        obs = look(screenshot)
        return Observation(obs.png, (), "pkg", obs.size) if device.build == "head.apk" else obs

    device.observe = observe                                       # type: ignore[method-assign]
    run, _ = recorded(tmp_path, device, Journey("Saved"))
    assert run.journeys[0].status == CHANGED
    assert "worked on base failed on head: step 1" in run.journeys[0].detail


@pytest.mark.parametrize("build", ["base.apk", "head.apk"])
def test_a_build_that_does_not_install_marks_every_screen(tmp_path: Path, build: str) -> None:
    run, _ = recorded(tmp_path, Device(always(f"install {build}")), *two())
    assert [j.status for j in run.journeys] == [NOT_COMPARED, NOT_COMPARED]
    assert all("device failed" in j.detail for j in run.journeys)


def test_a_dead_device_is_given_up_on_soon(tmp_path: Path) -> None:
    """Each try on a dead device can cost minutes of waiting."""
    def fail(job: str, _n: int) -> None:
        if device.done.count("tap") >= 3 and job != "shutdown":    # dies in the second journey
            raise NO_ANSWER

    device = Device(fail)
    names = [Journey("Saved"), Journey("Search"), *[Journey(f"S{n}") for n in range(8)]]
    run, said = recorded(tmp_path, device, *names)
    at = next(i for i, n in enumerate(device.done) if device.done[:i + 1].count("tap") == 3)
    assert len(device.done) - at < 2 * GIVE_UP + 4
    assert any("keeps failing" in s for s in said)
    assert all(j.status == NOT_COMPARED for j in run.journeys)


# ---- a difference that could not be recorded again ----------------------------------------------
def fails_after_head(device: Device) -> Callable[[str, int], None]:
    def fail(job: str, _n: int) -> None:
        if device.done.count("install head.apk") == 1 and job == "install base.apk":
            raise NO_ANSWER
    return fail


def test_an_unconfirmed_difference_is_neither_a_change_nor_an_alarm(tmp_path: Path) -> None:
    device = Device()
    device.fail = fails_after_head(device)
    device.looks["head.apk"] = "new"
    run, _ = recorded(tmp_path, device, Journey("Saved"), Journey("Search", CONTROL, how="saved"))
    for journey in run.journeys:
        assert journey.status == NOT_COMPARED
        assert "looks different, but it could not be recorded again" in journey.detail
        assert "shot_after" not in journey.files
    device = Device()
    device.fail = fails_after_head(device)
    run, _ = recorded(tmp_path, device, Journey("Saved"))
    assert run.journeys[0].status == SAME                          # the same needs no second look


def test_a_device_lost_at_the_last_check_leaves_the_change_unconfirmed(tmp_path: Path) -> None:
    device = Device()
    device.looks["head.apk"] = "new"

    def fail(job: str, n: int) -> None:
        if job == "install head.apk" and n > 1:
            raise NO_ANSWER

    device.fail = fail
    run, _ = recorded(tmp_path, device, Journey("Saved"))
    assert run.journeys[0].status == NOT_COMPARED
    assert "recorded again" in run.journeys[0].detail


def test_a_screen_found_on_head_only_is_not_new_when_base_could_not_be_tried(
        tmp_path: Path) -> None:
    device = Device()
    device.fail = fails_after_head(device)
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    journey = Journey("Deep", status=NOT_REACHED, detail="on base: not reached in 4 moves")
    device.build = "head.apk"
    device.asked["install head.apk"], device.done = 1, ["install head.apk"]
    here = Session(device, "pkg", tmp_path, lambda _m: None)       # type: ignore[arg-type]
    rec._finish(here, (Path("base.apk"), Path("head.apk")), [journey], {}, {},
                {"Deep": [(b"x", True)]})
    assert journey.status == NOT_COMPARED
    assert "launch" not in device.done                     # head is still on the device


# ---- videos ----------------------------------------------------------------------------------
@pytest.mark.parametrize("job", ["start_recording", "stop_recording"])
def test_no_video_is_no_reason_to_lose_the_screenshots(tmp_path: Path, job: str) -> None:
    device = Device(always(job))
    device.looks["head.apk"] = "new"
    run, said = recorded(tmp_path, device, Journey("Saved"))
    assert run.journeys[0].status == CHANGED
    assert {"before_raw", "after_raw"} & set(run.journeys[0].files) == set()
    assert any("no video" in s for s in said)


def clips(tmp_path: Path, name: str = "Saved", status: str = CHANGED) -> Journey:
    journey = Journey(name, status=status)
    for side in ("before", "after"):
        raw = tmp_path / name.lower() / f"{side}-raw.mp4"
        raw.parent.mkdir(exist_ok=True)
        raw.write_bytes(b"x")
        journey.files[f"{side}_raw"] = str(raw)
    return journey


def test_a_video_that_cannot_be_made_costs_only_itself(tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    def normalise(raw: Path, out: Path) -> Path:
        if raw.name.startswith("before") and raw.parent.name == "saved":
            raise SetupError("moov atom not found")
        return out

    monkeypatch.setattr(media, "normalise", normalise)
    monkeypatch.setattr(media, "gif", lambda _v, out: out)
    monkeypatch.setattr(media, "side_by_side", lambda *_a: None)
    run = Run("r", "/app", "a", "b", "android", "x",
              journeys=[clips(tmp_path), clips(tmp_path, "Search")])
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    rec._wrap_up(run, tmp_path, time.monotonic())
    saved, search = run.journeys
    assert set(saved.files) == {"after", "after_gif"}              # the half that is there
    assert set(search.files) == {"before", "after", "side", "gif"}
    assert run.notes == ["the before video of Saved could not be made: moov atom not found"]
    report = json.loads((tmp_path / "report.json").read_text())
    assert [j["status"] for j in report["journeys"]] == [CHANGED, CHANGED]
    assert not list(tmp_path.rglob("*-raw.mp4"))


def test_the_report_is_saved_before_the_videos_are_made(tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(media, "normalise", lambda *_a: (_ for _ in ()).throw(MemoryError()))
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    run = Run("r", "/app", "a", "b", "android", "x", journeys=[clips(tmp_path)])
    with pytest.raises(MemoryError):
        rec._wrap_up(run, tmp_path, time.monotonic())
    assert json.loads((tmp_path / "report.json").read_text())["journeys"][0]["status"] == CHANGED


# ---- the end of a run ----------------------------------------------------------------------------
@pytest.mark.parametrize("error", [DeviceError("gone"), ConfigError("gone"), OSError("gone")])
def test_trouble_while_cleaning_up_is_said_not_raised(tmp_path: Path, error: Exception) -> None:
    def fail(job: str, _n: int) -> None:
        if job == "uninstall":
            raise error

    said: list[str] = []
    device = Device(fail)
    Recorder(tmp_path / "home", tmp_path, log=said.append)._put_away(
        device, "pkg")
    assert said == ["cleaning up: gone"]
    assert device.done == ["uninstall", "shutdown"]               # the second job still runs


def test_the_changed_app_alone_may_fail_to_record(tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    device = Device(always("launch"))
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    monkeypatch.setattr(rec, "_kind", lambda _r: type("K", (), {"device": lambda _s: device})())
    monkeypatch.setattr(rec.builds, "get", lambda *_a: [Path("head.apk")])
    run = Run("r", "/app", "a" * 40, "b" * 40, "android", "x", app="pkg")
    rec._after_only(run, None, "", tmp_path, time.monotonic())     # type: ignore[arg-type]
    assert run.journeys[0].status == AFTER_ONLY
    assert run.notes == ["the app could not be recorded: no answer in 30 s"]
    assert device.done[-1] == "shutdown"
    assert (tmp_path / "report.json").exists()


def test_a_post_that_fails_leaves_the_recording(tmp_path: Path, capsys: Any,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    run = Run("r", "/app", "a" * 40, "b" * 40, "android", "x",
              journeys=[Journey("Saved", status=SAME)])
    monkeypatch.setattr(finder, "HOME", tmp_path / "home")
    monkeypatch.setattr(cli, "_commits", lambda *_a: ("a", "b", ""))
    monkeypatch.setattr(cli, "_target", lambda *_a: ("me/app", 7))
    monkeypatch.setattr(cli.gitio, "from_fork", lambda *_a: False)
    monkeypatch.setattr(Recorder, "record", lambda *_a, **_k: (run, tmp_path))

    def refuse(*_a: object) -> None:
        raise SetupError("no permission to push")

    monkeypatch.setattr(publish, "upload", refuse)
    assert cli.main(["run", "--repo", str(tmp_path), "--pr", "7"]) == 2
    said = capsys.readouterr().err
    assert "no permission to push" in said
    assert str(tmp_path / "report.html") in said
    assert (tmp_path / "report.html").exists()


def test_the_two_kinds_of_failure_are_told_apart() -> None:
    device = Device()
    device.build = "base.apk"
    runner = Runner(device)                                        # type: ignore[arg-type]
    with pytest.raises(StepFailed):
        runner.run(Step("tap", "Nowhere"))
    with pytest.raises(StepFailed):
        runner.run(Step("dance"))
    device.fail = always("look home")
    with pytest.raises(DeviceError) as trouble:
        runner.run(Step("tap", "Saved"))
    assert not isinstance(trouble.value, StepFailed)
    assert Take(None, []).failed == ""


def test_only_losses_in_a_row_end_the_run(tmp_path: Path) -> None:
    here = Session(Device(), "pkg", tmp_path, lambda _m: None)     # type: ignore[arg-type]

    def fail() -> str:
        raise NO_ANSWER

    for _ in range(3 * GIVE_UP):                           # a loss, then something that works
        assert here.safely("a", fail) is None
        assert here.safely("b", lambda: "done") == "done"
    for _ in range(GIVE_UP):
        assert here.safely("a", fail) is None
    assert here.safely("b", lambda: "done") is None        # gone: not even tried


def test_a_search_passes_device_trouble_on(tmp_path: Path) -> None:
    """Hidden, it would be reported as a screen that cannot be reached."""
    device = Device(always("tap"))
    device.build = "base.apk"
    runner = Runner(device)                                        # type: ignore[arg-type]
    with pytest.raises(DeviceError):
        runner.follow([{"words": "Saved", "fixed": True}])
    llm = FakeLLM(lambda _r: {"move": "tap", "element": 0, "needs_sign_in": False, "reason": ""})
    with pytest.raises(DeviceError):
        Explorer(llm, runner, [9]).find(Goal("Saved"), lambda: None)
    run, _ = recorded(tmp_path, Device(always("tap")), Journey("Saved"))
    assert run.journeys[0].status == NOT_COMPARED


@pytest.mark.parametrize(("error", "said"), [
    ("adb install -r -t -g /Users/me/.thennow/a.apk: adb: device offline", "device offline"),
    ("adb shell dumpsys package com.x: ", "it gave no reason"),
    ("adb shell ls: no answer in 30 s", "no answer in 30 s"),
    ("iOS runner, tap: not hittable", "not hittable"),
    (f"could not open {Path.home()}/x", "could not open ~/x"),
])
def test_the_reason_holds_nothing_of_this_machine(error: str, said: str) -> None:
    assert reason(DeviceError(error)) == said


# ---- a picture of something else is not a picture of the app ------------------------------------
class Closing(Device):
    """The app closes right after it starts, on the builds named: the home screen shows."""

    def __init__(self, *builds: str) -> None:
        super().__init__()
        self.closes = builds

    def observe(self, screenshot: bool = True) -> Observation:
        if self.build not in self.closes:
            return super().observe(screenshot)
        return Observation(b"home screen" if screenshot else b"", (),
                           "com.android.launcher3", (10, 20))


def test_an_app_that_closes_on_both_builds_is_not_called_the_same(tmp_path: Path) -> None:
    start = Journey("App start", how="launch")
    run, _ = recorded(tmp_path, Closing("base.apk", "head.apk"), start)
    assert start.status == NOT_REACHED
    assert "the app is not on screen" in start.detail
    assert outcome(run) == UNVERIFIED


def test_an_app_that_closes_only_after_the_change_is_a_finding(tmp_path: Path) -> None:
    start = Journey("App start", how="launch")
    recorded(tmp_path, Closing("head.apk"), start)
    assert start.status == CHANGED
    assert "worked on base failed on head: at launch: the app is not on screen" in start.detail


def test_the_device_is_asked_for_its_driver_only_once_an_app_is_on_it(tmp_path: Path) -> None:
    """A simulator has nothing to drive before the first install."""
    class Bare(Device):
        @property
        def phone(self) -> "Bare":                                  # type: ignore[override]
            if not self.build:
                raise DeviceError("no app is installed yet, so there is nothing to drive")
            return self

        @phone.setter
        def phone(self, _value: object) -> None: ...

    run, _ = recorded(tmp_path, Bare(), *two())
    assert [j.status for j in run.journeys] == [SAME, SAME]


class ClosedOnce(Device):
    """The system closes the app once, during the first recording, and never again."""

    def __init__(self) -> None:
        super().__init__()
        self.launches = 0

    def launch(self, app: str) -> None:
        self.launches += 1
        super().launch(app)

    def observe(self, screenshot: bool = True) -> Observation:
        if self.launches != 2:           # launch 1 looks at how the app starts
            return super().observe(screenshot)
        return Observation(b"home screen" if screenshot else b"", (),
                           "com.android.launcher3", (10, 20))


def test_an_app_the_system_closed_once_is_recorded_again(tmp_path: Path) -> None:
    start = Journey("App start", how="launch")
    device = ClosedOnce()
    _, said = recorded(tmp_path, device, start)
    assert any("recording once more" in line for line in said)
    assert start.status == SAME
    assert "not on screen" not in start.detail
