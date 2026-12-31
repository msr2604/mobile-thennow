"""The Phase 1 pieces that need no device: steps, the explorer, screenshot compare, the
comment, saved paths and the run's plan."""

import json
import plistlib
import shutil
import struct
import zlib
from pathlib import Path

import pytest
from journey_core.errors import ConfigError, DeviceError
from journey_core.llm import Request
from journey_core.screen import Element, Observation
from journey_core.testing import FakeLLM

from conftest import judged
from thennow import journeys, media, publish, regions, verdict
from thennow.build import xcode
from thennow.device import ios
from thennow.journeys import openers_first
from thennow.reach import (
    BUSY_SECONDS,
    GONE,
    LOADING_SECONDS,
    MAX_STEPS,
    MAX_WAITS,
    MIN_STEPS,
    SETTLE_SECONDS,
    Explorer,
    Goal,
    Runner,
    Step,
    away,
    loading,
    matching,
)
from thennow.report import Pick, PrClass, Report
from thennow.run import Recorder
from thennow.session import Session
from thennow.verdict import (
    CHANGED,
    CONTROL,
    NEEDS_SIGN_IN,
    NOT_COMPARED,
    SAME,
    Journey,
    Run,
)
from thennow.workspace import STALE_RUNS, Workspace


class FakePhone:
    """A two-screen app: Home with a "Saved" tab; tapping it shows Saved."""

    def __init__(self) -> None:
        self.screen = "home"
        self.taps: list[tuple[int, int]] = []

    def elements(self) -> tuple[Element, ...]:
        if self.screen == "home":
            return (Element(0, "android.widget.FrameLayout", bounds=(0, 0, 1080, 2400)),
                    Element(1, "android.view.View", text="For you", clickable=True,
                            bounds=(0, 2200, 540, 2400)),
                    Element(2, "android.view.View", desc="Saved", clickable=True,
                            bounds=(540, 2200, 1080, 2400)))
        return (Element(0, "android.widget.TextView", text="No saved updates",
                        bounds=(0, 1000, 1080, 1100)),)

    def observe(self, screenshot: bool = True) -> Observation:
        return Observation(self.screen.encode() if screenshot else b"", self.elements(),
                           "app", (1080, 2400))

    def tap(self, x: int, y: int) -> None:
        self.taps.append((x, y))
        if self.screen == "home" and x > 540 and y > 2200:
            self.screen = "saved"

    def press_back(self) -> None:
        self.screen = "home"

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 400) -> None:
        pass


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def runner(phone: FakePhone) -> Runner:
    clock = Clock()
    return Runner(phone, sleep=clock.sleep, clock=clock)


def at(device: object, runner: Runner, folder: Path = Path("/nowhere")) -> Session:
    """A session on a stand-in device, with no string table to read."""
    return Session(device, "pkg", folder, lambda _m: None,        # type: ignore[arg-type]
                   runner=runner, strings={})


# ---- steps -------------------------------------------------------------------------------
def test_a_step_finds_its_element_by_label_and_taps_its_center() -> None:
    phone = FakePhone()
    runner(phone).run(Step("tap", "Saved"))
    assert phone.taps == [(810, 2300)]
    assert phone.screen == "saved"


def test_a_missing_element_fails_after_the_wait() -> None:
    with pytest.raises(DeviceError, match="not on screen"):
        runner(FakePhone()).run(Step("tap", "Settings"))


def test_labels_match_without_case_and_a_renamed_id_falls_back_to_the_label() -> None:
    els = (Element(0, "V", text="Saved", resource_id="app:id/tab", bounds=(0, 0, 10, 10)),)
    assert matching(els, Step("tap", "saved")) is els[0]
    assert matching(els, Step("tap", "Saved", "other")) is els[0]
    assert matching(els, Step("tap", "Bookmarks", "tab")) is None


def test_a_long_label_saved_cut_short_still_finds_its_element() -> None:
    long = "<i>Rugrats: Search for Reptar</i> Rugrats: Search for Reptar 1998 video game Rugrats"
    els = (Element(0, "V", desc=long, clickable=True, bounds=(0, 0, 10, 10)),)
    obs = Observation(b"", els, "app", (1080, 2400))
    step = Explorer._step("tap", 0, obs)
    assert step is not None
    assert len(step.label) == 80
    assert matching(els, step) is els[0]
    assert matching(els, Step("tap", "<i>Rugrats")) is None     # a short label must be whole


def test_settle_waits_out_a_frozen_spinner() -> None:
    phone = FakePhone()
    looks = iter([True, True, True, False])
    real = phone.elements

    def elements() -> tuple[Element, ...]:
        spin = (Element(9, "android.widget.ProgressBar", bounds=(0, 0, 50, 50)),)
        return real() + (spin if next(looks, False) else ())

    phone.elements = elements  # type: ignore[method-assign]
    clock = Clock()
    runner = Runner(phone, sleep=clock.sleep, clock=clock)
    runner.settle()
    assert runner.settled
    assert clock.now == pytest.approx(1.8)        # last spinner at 0.6, then 1 s still


class LoadingPhone(FakePhone):
    """A first screen that fetches its data: it changes every look, with a busy indicator,
    until `loaded_at` seconds pass (never, when None); `spinner`: False moves with no sign."""

    def __init__(self, clock: Clock, loaded_at: float | None, spinner: bool = True) -> None:
        super().__init__()
        self.clock, self.loaded_at, self.spinner, self.looks = clock, loaded_at, spinner, 0

    def loaded(self) -> bool:
        return self.loaded_at is not None and self.clock.now >= self.loaded_at

    def elements(self) -> tuple[Element, ...]:
        wheel = (Element(9, "android.widget.ProgressBar", bounds=(0, 0, 50, 50)),)
        return super().elements() + (() if self.loaded() or not self.spinner else wheel)

    def observe(self, screenshot: bool = True) -> Observation:
        self.looks += 1
        self.screen = "home" if self.loaded() else f"frame{self.looks}"
        return super().observe(screenshot)


def test_settle_waits_for_a_first_screen_that_loads_past_the_limit() -> None:
    clock = Clock()
    runner = Runner(LoadingPhone(clock, loaded_at=17.0), sleep=clock.sleep, clock=clock)
    assert runner.settle(b"", 10.0) == b"home"    # limit 16 s, loads at 17 s
    assert runner.settled


def test_settle_gives_a_screen_that_never_loads_a_bounded_wait() -> None:
    clock = Clock()
    runner = Runner(LoadingPhone(clock, loaded_at=None), sleep=clock.sleep, clock=clock)
    runner.settle(b"", 10.0)
    assert not runner.settled
    assert clock.now == pytest.approx(10.0 + SETTLE_SECONDS + BUSY_SECONDS, abs=0.31)


def test_settle_does_not_wait_longer_for_a_loop_with_no_busy_sign() -> None:
    clock = Clock()
    phone = LoadingPhone(clock, loaded_at=None, spinner=False)
    runner = Runner(phone, sleep=clock.sleep, clock=clock)
    runner.settle(b"", 10.0)
    assert not runner.settled
    assert clock.now == pytest.approx(10.0 + SETTLE_SECONDS, abs=0.31)


def test_steps_survive_a_round_trip() -> None:
    step = Step("tap", point=(0.5, 0.25))
    assert Step.from_dict(step.to_dict()) == step


# ---- the explorer ---------------------------------------------------------------------------
class SlowPhone(FakePhone):
    """Tapping Saved shows a spinner with only Back, until `loads_after` seconds pass
    (never, when None)."""

    def __init__(self, clock: Clock, loads_after: float | None) -> None:
        super().__init__()
        self.clock, self.loads_after, self.opened = clock, loads_after, 0.0

    def tap(self, x: int, y: int) -> None:
        super().tap(x, y)
        self.opened = self.clock.now

    def elements(self) -> tuple[Element, ...]:
        loaded = (self.loads_after is not None
                  and self.clock.now - self.opened >= self.loads_after)
        if self.screen == "saved" and not loaded:
            return (Element(0, "android.view.View", desc="Back", clickable=True,
                            bounds=(0, 0, 100, 100)),)
        return super().elements()

    def observe(self, screenshot: bool = True) -> Observation:
        obs = super().observe(screenshot)
        names = ",".join(e.label for e in self.elements()).encode()
        return Observation(names if screenshot else b"", obs.elements, "app", obs.size)


def move(name: str, element: int = -1) -> dict[str, object]:
    return {"move": name, "element": element, "needs_sign_in": False, "reason": "-"}


def test_a_wait_lets_a_slow_screen_load_and_is_kept_in_the_path() -> None:
    clock = Clock()
    phone = SlowPhone(clock, loads_after=12)
    answers = iter([move("tap", 2), move("wait"), move("done")])
    llm = FakeLLM(lambda _r: next(answers))
    found = Explorer(llm, Runner(phone, sleep=clock.sleep, clock=clock), [10]).find(
        Goal("Saved"), lambda: None)
    assert found.steps == [Step("tap", "Saved"), Step("wait")]
    assert "No saved updates" in llm.requests[2].prompt
    assert "did not change" not in llm.requests[2].prompt


def test_a_screen_that_never_loads_is_told_to_the_model_and_waits_run_out() -> None:
    clock = Clock()
    phone = SlowPhone(clock, loads_after=None)
    answers = iter([move("tap", 2)] + [move("wait")] * MAX_WAITS + [move("back")]
                   + [move("give_up")])
    llm = FakeLLM(lambda _r: next(answers))
    found = Explorer(llm, Runner(phone, sleep=clock.sleep, clock=clock), [10]).find(
        Goal("Saved"), lambda: None, moves=4)
    assert found.steps is None
    after = llm.requests[1 + MAX_WAITS].prompt
    assert f"You waited {LOADING_SECONDS:g} s and the screen did not change." in after
    assert "No waits left" in after
    assert "wait" not in llm.requests[1 + MAX_WAITS].schema["properties"]["move"]["enum"]
    assert "wait" in llm.requests[0].schema["properties"]["move"]["enum"]
    assert clock.now >= MAX_WAITS * LOADING_SECONDS


def test_waits_do_not_use_up_moves() -> None:
    clock = Clock()
    phone = SlowPhone(clock, loads_after=None)
    answers = iter([move("wait")] * MAX_WAITS + [move("back")] * 5)
    llm = FakeLLM(lambda _r: next(answers))
    found = Explorer(llm, Runner(phone, sleep=clock.sleep, clock=clock), [40]).find(
        Goal("X"), lambda: None, moves=2)
    assert found.why == "not reached in 2 moves"
    assert found.calls == MAX_WAITS + 3


def test_a_saved_wait_replays_by_waiting_for_the_screen() -> None:
    clock = Clock()
    phone = SlowPhone(clock, loads_after=5)
    run = Runner(phone, sleep=clock.sleep, clock=clock)
    run.run(Step("tap", "Saved"))
    assert [e.label for e in phone.elements()] == ["Back"]
    run.run(Step.from_dict(Step("wait").to_dict()))
    assert run.changed
    assert 5 <= clock.now < LOADING_SECONDS            # it waited for the load, not longer
    assert [e.label for e in phone.elements()] == ["No saved updates"]


def test_a_wait_on_a_screen_that_never_loads_gives_up_at_the_limit() -> None:
    clock = Clock()
    phone = SlowPhone(clock, loads_after=None)
    run = Runner(phone, sleep=clock.sleep, clock=clock)
    run.run(Step("tap", "Saved"))
    run.run(Step("wait"))
    assert not run.changed
    assert clock.now == pytest.approx(LOADING_SECONDS, abs=1)


def test_a_wait_that_changed_nothing_is_not_kept_in_the_path() -> None:
    """Saved, it would hold up every replay for the whole wait."""
    clock = Clock()
    phone = SlowPhone(clock, loads_after=None)
    answers = iter([move("tap", 2), move("wait"), move("done")])
    llm = FakeLLM(lambda _r: next(answers))
    found = Explorer(llm, Runner(phone, sleep=clock.sleep, clock=clock), [10]).find(
        Goal("Saved"), lambda: None)
    assert found.steps == [Step("tap", "Saved")]
    assert [t.get("move") for t in found.tried] == ["tap", "wait", "done"]   # but it is logged


def test_the_explorer_taps_what_the_model_picks_and_stops_when_done() -> None:
    phone = FakePhone()
    answers = iter([{"move": "tap", "element": 2, "needs_sign_in": False, "reason": "tab"},
                    {"move": "done", "element": -1, "needs_sign_in": False, "reason": "here"}])
    llm = FakeLLM(lambda _r: next(answers))
    budget = [10]
    found = Explorer(llm, runner(phone), budget).find(Goal("BookmarksNavKey"), lambda: None)
    assert found.steps == [Step("tap", "Saved")]
    assert budget == [8]
    assert found.calls == 2
    assert "Saved" in llm.requests[0].prompt
    assert "BookmarksNavKey" in llm.requests[0].prefix


def test_a_screen_behind_sign_in_is_reported_as_such() -> None:
    llm = FakeLLM(lambda _r: {"move": "give_up", "element": -1, "needs_sign_in": True,
                              "reason": "account page"})
    found = Explorer(llm, runner(FakePhone()), [5]).find(Goal("Profile"), lambda: None)
    assert found.steps is None
    assert found.needs_sign_in


def test_no_model_login_stops_all_asking() -> None:
    llm = FakeLLM(lambda _r: ConfigError("Claude Code is not signed in"))
    budget = [5]
    found = Explorer(llm, runner(FakePhone()), budget).find(Goal("X"), lambda: None)
    assert found.steps is None
    assert "signed in" in found.why
    assert budget == [0]


def test_an_empty_budget_asks_nothing() -> None:
    llm = FakeLLM(lambda _r: {})
    found = Explorer(llm, runner(FakePhone()), [0]).find(Goal("X"), lambda: None)
    assert found.steps is None
    assert not llm.requests


# ---- screenshots ------------------------------------------------------------------------------
def png(width: int, height: int, pixel: bytes, changed: int = 0) -> bytes:
    rows = b""
    for y in range(height):
        row = bytearray(pixel * width)
        if y < changed:
            row[0:3] = b"\xff\x00\x00"
        rows += b"\x00" + bytes(row)

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body)))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(rows))
            + chunk(b"IEND", b""))


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_screenshots_match_unless_enough_pixels_differ() -> None:
    a = png(100, 100, b"\x10\x20\x30")
    assert media.same(a, png(100, 100, b"\x10\x20\x30"))
    assert media.same(a, png(100, 100, b"\x10\x20\x30", changed=5))     # 5 px: noise
    assert not media.same(a, png(100, 100, b"\x10\x20\x30", changed=60))
    assert not media.same(a, png(100, 50, b"\x10\x20\x30"))


# ---- the comment ------------------------------------------------------------------------------
def test_the_comment_shows_plain_pictures_of_the_change_and_folds_the_rest() -> None:
    run = {"id": "r1", "base": "a" * 40, "head": "b" * 40, "platform": "android",
           "variant": "demoDebug", "pr_class": "direct", "version": "0.1", "seconds": {},
           "journeys": [
               {"name": "Home", "why": "uses X", "status": "no visible change", "steps": [],
                "detail": "", "files": {}},
               {"name": "Saved", "why": "its own code changed", "status": "changed",
                "differ": [1], "shots": 2, "detail": "",
                "steps": [{"action": "tap", "label": "Saved"}], "files": {}}]}
    places = {f"Saved/{k}": f"diff/r1/saved/{k}.png"
              for k in ("shot_before", "shot_after")}
    places |= {"Saved/gif": "diff/r1/saved/side-by-side.gif",
               "Home/after_gif": "diff/r1/home/after.gif"}
    body = publish.render(Run.from_dict(run),
                          lambda rel, raw: f"U/{rel}{'?raw' if raw else ''}", places)
    assert body.startswith(publish.MARKER)
    assert "**1 screen changed**" in body
    assert body.index("#### Saved") < body.index("Look the same (1)") < body.index("#### Home")
    assert "| Before | After |\n" in body
    assert body.count("hspace=") == 2                   # the pictures stand apart
    assert body.index("shot_before.png") < body.index("shot_after.png")
    assert "changed after step 1" in body
    assert 'src="U/diff/r1/saved/side-by-side.gif?raw"' in body
    assert "Watch before and after" in body
    assert 'src="U/diff/r1/home/after.gif?raw"' in body          # the same: after only
    assert "tap “Saved”" in body
    assert "No UI or experience change" not in body
    assert publish.title("BookmarksNavKey") == "Bookmarks"
    assert publish.title("TopicDetailRoute") == "Topic detail"


# ---- saved paths and the plan ------------------------------------------------------------------
def test_paths_are_saved_per_app_and_screen(tmp_path: Path) -> None:
    repo = tmp_path / "app"
    repo.mkdir()
    ws = Workspace(tmp_path / "home", repo)
    ws.save_path("pkg", "Saved", [{"action": "tap", "label": "Saved"}])
    ws.save_path("pkg", "Topic", [{"action": "back"}])
    assert ws.saved_paths()["pkg"]["Saved"] == [{"action": "tap", "label": "Saved"}]
    assert set(ws.saved_paths()["pkg"]) == {"Saved", "Topic"}


def test_the_plan_lists_sign_in_screens_without_recording_them(tmp_path: Path) -> None:
    repo = tmp_path / "app"
    repo.mkdir()
    report = Report("a", "b", "android", "native-compose", PrClass.DIRECT, picks=[
        Pick("Saved", "screen", "direct", 1, "", "Saved.kt", 3, ["Saved"], ["Saved"]),
        Pick("Account", "screen", "shared", 2, "sign_in", "Acc.kt", 1, ["X", "Account"], ["X"])])
    run = type("R", (), {"notes": []})()
    plan = journeys.plan(report, run)
    assert [(j.name, j.status) for j in plan] == [("Saved", NOT_COMPARED),
                                                  ("Account", NEEDS_SIGN_IN)]
    assert plan[0].file == "Saved.kt"


def test_a_shell_change_records_app_start(tmp_path: Path) -> None:
    repo = tmp_path / "app"
    repo.mkdir()
    run = type("R", (), {"notes": []})()
    plan = journeys.plan(Report("a", "b", "android", "x", PrClass.SHELL), run)
    assert [(j.name, j.how) for j in plan] == [("App start", "launch")]


def test_matching_screenshots_mean_no_visible_change() -> None:
    journey = Journey("Saved")
    verdict.compare(journey, [(b"x", True), (b"y", True)], [(b"x", True), (b"y", True)])
    assert journey.status == SAME
    assert journey.shots == 2
    assert journey.differ == []


def test_the_two_platforms_of_one_app_keep_their_own_paths(tmp_path: Path) -> None:
    ws = Workspace(tmp_path / "home", tmp_path)
    ws.save_path("io.app", "About", [{"action": "tap", "label": "Settings"}])
    ws.note_sign_in("io.app", "Lists", "wall")
    ws.on("ios")
    assert (ws.saved_paths(), ws.needs_sign_in()) == ({}, {})
    ws.save_path("io.app", "About", [{"action": "tap", "label": "More"}])
    assert ws.path_failed("io.app", "About") == 1
    ws.on("android")
    assert ws.saved_paths()["io.app"]["About"][0]["label"] == "Settings"
    assert ws.stale() == {}


# ---- iOS and links -----------------------------------------------------------------------
class AskingPhone(FakePhone):
    """After a link, iOS asks "Open in …?" before the app comes forward."""

    def __init__(self) -> None:
        super().__init__()
        self.asking = False

    def elements(self) -> tuple[Element, ...]:
        if self.asking:
            return (Element(0, "Alert", text="Open in “App”?", bounds=(100, 1000, 980, 1200)),
                    Element(1, "Button", text="Cancel", clickable=True,
                            bounds=(100, 1200, 540, 1300)),
                    Element(2, "Button", text="Open", clickable=True,
                            bounds=(540, 1200, 980, 1300)))
        return super().elements()

    def tap(self, x: int, y: int) -> None:
        if self.asking and x > 540:
            self.asking = False
            self.screen = "saved"
            return
        super().tap(x, y)


def test_an_open_step_answers_the_ios_question() -> None:
    phone = AskingPhone()
    opened: list[str] = []

    def opener(url: str) -> None:
        opened.append(url)
        phone.asking = True

    clock = Clock()
    Runner(phone, sleep=clock.sleep, clock=clock, opener=opener).run(
        Step("open", url="app://saved"))
    assert opened == ["app://saved"]
    assert phone.screen == "saved"
    assert not phone.asking


def test_an_open_step_needs_a_device_that_opens_links() -> None:
    with pytest.raises(DeviceError, match="cannot open links"):
        runner(FakePhone()).run(Step("open", url="app://x"))


def test_the_newest_iphone_comes_from_the_newest_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    listed = {"runtimes": [
        {"identifier": "rt.26", "version": "26.5", "platform": "iOS",
         "supportedDeviceTypes": [{"name": "iPhone 17", "identifier": "dt.17"}]},
        {"identifier": "rt.27", "version": "27.2", "platform": "iOS",
         "supportedDeviceTypes": [{"name": "iPhone 18 Pro", "identifier": "dt.18p"},
                                  {"name": "iPhone 18", "identifier": "dt.18"},
                                  {"name": "iPhone Air", "identifier": "dt.air"}]}]}
    monkeypatch.setattr(ios, "simctl", lambda *a, **k: json.dumps(listed).encode())
    assert ios.newest() == ("rt.27", "dt.18p")


def test_ios_builds_find_the_app_scheme_and_bundle(tmp_path: Path) -> None:
    products = tmp_path / "Build/Products/Debug-iphonesimulator"
    for name, kind in (("Wiki", "APPL"), ("WikiTests", "BNDL")):
        app = products / f"{name}.app"
        app.mkdir(parents=True)
        (app / "Info.plist").write_bytes(plistlib.dumps(
            {"CFBundleIdentifier": f"org.{name}", "CFBundlePackageType": kind,
             "CFBundleURLTypes": [{"CFBundleURLSchemes": ["wiki"]}]}))
    built = xcode._app(tmp_path, "Wiki", 1.0)
    assert (built.bundle_id, built.path.name) == ("org.Wiki", "Wiki.app")



def test_settle_waits_past_the_launch_screen_of_a_slow_app() -> None:
    phone = FakePhone()
    clock = Clock()
    phone.screen = "splash"
    real = phone.observe

    def observe(screenshot: bool = True) -> Observation:
        if clock.now >= 4.0:
            phone.screen = "home"
        return real(screenshot)

    phone.observe = observe  # type: ignore[method-assign]
    runner = Runner(phone, sleep=clock.sleep, clock=clock)
    assert runner.settle(b"splash", 30.0) == b"home"
    assert runner.settled
    assert clock.now == pytest.approx(5.4)        # home at 4.2, then 1 s still


def test_settle_still_settles_when_the_app_was_already_up() -> None:
    clock = Clock()
    runner = Runner(FakePhone(), sleep=clock.sleep, clock=clock)
    assert runner.settle(b"home", 5.0) == b"home"
    assert runner.settled


# ---- control screens ----------------------------------------------------------------------------
def test_controls_are_saved_screens_the_change_does_not_reach(tmp_path: Path) -> None:
    repo = tmp_path / "app"
    repo.mkdir()
    rec = Recorder(tmp_path / "home", repo, log=lambda _m: None)
    rec.ws.save_path("pkg", "Saved", [{"action": "tap", "label": "Saved"}])
    rec.ws.save_path("pkg", "Topic", [{"action": "tap", "label": "A"},
                                      {"action": "tap", "label": "B"}])
    rec.ws.save_path("pkg", "Home", [])
    rec.ws.save_path("pkg", "Search", [{"action": "tap", "label": "Search"}])
    report = Report("a", "b", "android", "x", PrClass.DIRECT, picks=[
        Pick("Saved", "screen", "direct", 0, "", "Saved.kt", 3, ["Saved"], ["Saved"])])
    run = type("R", (), {"notes": [], "app": "pkg", "journeys": journeys.plan(report, type(
        "R", (), {"notes": []})())})()
    chosen = journeys.controls(report, run, rec.ws, 2, rec.log)
    assert [(j.name, j.kind) for j in chosen] == [("Home", CONTROL), ("Search", CONTROL)]
    shell = Report("a", "b", "android", "x", PrClass.SHELL)
    assert journeys.controls(shell, run, rec.ws, 2, rec.log) == []
    assert journeys.controls(report, run, rec.ws, 0, rec.log) == []


def test_an_unexpected_change_leads_the_comment() -> None:
    run = {"id": "r1", "base": "a" * 40, "head": "b" * 40, "platform": "android",
           "pr_class": "direct", "version": "0.1", "seconds": {},
           "journeys": [
               {"name": "Saved", "why": "its own code changed", "status": "changed",
                "differ": [1], "detail": "", "steps": [], "files": {}},
               {"name": "Home", "kind": "control", "why": "not reached", "steps": [],
                "status": "unexpected change", "detail": "", "files": {}},
               {"name": "Search", "kind": "control", "why": "not reached", "steps": [],
                "status": "no visible change", "detail": "", "files": {}}]}
    body = publish.render(Run.from_dict(run), lambda rel, raw: rel, {})
    assert body.index("**Unexpected change:**") < body.index("#### Home") < body.index("#### Saved")
    assert "expected unchanged: Search (no visible change)" in body
    assert "<details>" not in body


def test_a_screen_found_to_need_sign_in_costs_no_model_call_the_next_time(
        tmp_path: Path) -> None:
    repo = tmp_path / "app"
    repo.mkdir()
    asked: list[object] = []

    def answer(r: object) -> dict[str, object]:
        asked.append(r)
        return {"move": "give_up", "element": -1, "needs_sign_in": True,
                "reason": "needs a wallet"}

    rec = Recorder(tmp_path / "home", repo, log=lambda _m: None)
    rec.ways.llm = FakeLLM(judged(answer))
    device = type("D", (), {"fresh": lambda self, app: None,
                            "launch": lambda self, app: None})()
    wallet = Journey("WalletDetails")
    first = rec.ways.path(at(device, runner(FakePhone())), wallet)
    again = rec.ways.path(at(device, runner(FakePhone())), wallet)
    assert first.needs_sign_in
    assert again.needs_sign_in
    assert len(asked) == 1
    assert "earlier run" in again.why
    rec.ws.save_path("pkg", "WalletDetails", [])      # a saved path clears the note
    assert rec.ws.needs_sign_in() == {"pkg": {}}


# ---- getting nearer before searching -------------------------------------------------------
def test_the_search_starts_on_a_saved_opener_and_keeps_the_way_there(tmp_path: Path) -> None:
    phone = FakePhone()
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    rec.ws.save_path("pkg", "SavedScreen", [Step("tap", "Saved").to_dict()])
    seen: list[str] = []

    def answer(r: object) -> dict[str, object]:
        seen.append(phone.screen)
        return {"move": "done", "element": -1, "needs_sign_in": False, "reason": "here"}

    rec.ways.llm = FakeLLM(judged(answer))
    device = type("D", (), {"fresh": lambda self, app: setattr(phone, "screen", "home"),
                            "launch": lambda self, app: None})()
    detail = Journey("SavedDetail", openers=["Elsewhere", "SavedScreen"])
    found = rec.ways.path(at(device, runner(phone), tmp_path / "run"), detail, "base", 5)
    assert seen == ["saved"]                              # asked once the opener was open
    assert found.steps == [Step("tap", "Saved")]          # the way there is part of the path
    prefix = rec.ways.llm.requests[0].prefix                   # type: ignore[attr-defined]
    assert "Elsewhere, SavedScreen" in prefix
    assert "starts on `SavedScreen`" in prefix
    log = json.loads((tmp_path / "run" / "saveddetail" / "explore-base.json").read_text())
    assert log["started_on"] == "SavedScreen"
    assert log["moves_allowed"] == 5
    assert log["tried"][0]["move"] == "done"
    assert "No saved updates" in log["tried"][0]["on_screen"]
    assert rec.ws.saved_paths()["pkg"]["SavedDetail"] == [Step("tap", "Saved").to_dict()]


def test_every_move_is_kept_when_a_search_fails() -> None:
    llm = FakeLLM(lambda _r: {"move": "back", "element": -1, "needs_sign_in": False,
                              "reason": "wrong place"})
    found = Explorer(llm, runner(FakePhone()), [40]).find(Goal("X"), lambda: None, moves=2)
    assert found.steps is None
    assert found.why == "not reached in 2 moves"
    assert [t.get("step") for t in found.tried[:-1]] == ["back"] * found.calls
    assert found.tried[-1] == {"end": "not reached in 2 moves"}


def test_the_budget_is_shared_over_the_screens_left_to_search(tmp_path: Path) -> None:
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    rec.ws.save_path("pkg", "Known", [])
    five = [Journey(f"S{n}") for n in range(5)]
    assert rec.ways.share("pkg", five) == 8                     # 40 calls over 5 searches
    assert rec.ways.share("pkg", [*five[:1], Journey("Known")]) == MAX_STEPS   # a saved one is free
    rec.budget[0] = 6
    assert rec.ways.share("pkg", five) == MIN_STEPS             # never below a useful search


def test_a_screen_that_opens_another_is_searched_first() -> None:
    order = openers_first([Journey("Detail", openers=["List"]), Journey("Other"),
                           Journey("List", openers=["Home"])])
    assert [j.name for j in order] == ["List", "Detail", "Other"]


def test_screens_that_open_each_other_start_with_the_one_that_opens_the_most() -> None:
    # a hub and its tabs: every screen opens another, so "opens one" orders nothing
    order = openers_first([
        Journey("Results", openers=["Game", "Team", "Round"]),
        Journey("Team", openers=["Results", "Standings", "Round"]),
        Journey("Standings", openers=["Round"]),
        Journey("Game", openers=["Results", "Round"]),
        Journey("Round", openers=["Calendar", "List"])])
    assert order[0].name == "Round"                       # it opens all four others
    assert [j.name for j in order[1:3]] == ["Results", "Team"]   # each opens two


def fake_regions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Any two different screenshots differ in one box; no ffmpeg needed."""
    monkeypatch.setattr(regions, "grid", lambda a, b: (a, b))
    monkeypatch.setattr(regions, "boxes", lambda g, top=0.0, ignore=(): [(0, 0, 10, 10)])


def test_a_control_is_judged_on_its_own_screen_not_the_screens_on_the_way(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake_regions(monkeypatch, tmp_path)
    before = [(b"home", True), (b"saved", True)]
    on_the_way = [(b"home, new title", True), (b"saved", True)]   # the launch screen changed
    control = Journey("Saved", CONTROL)
    verdict.compare(control, before, on_the_way, here=tmp_path, own_only=True)
    assert control.status == SAME
    assert control.differ == []
    assert control.on_the_way == [0]
    assert "shot_after" not in control.files              # no pictures of a screen on the way
    assert "on the way" in control.detail
    target = Journey("Home")                              # a screen the PR changes: every step
    verdict.compare(target, before, on_the_way, here=tmp_path)
    assert target.status == CHANGED
    assert target.differ == [0]
    itself = Journey("Saved", CONTROL)                    # the control screen itself changed
    verdict.compare(itself, before, [(b"home", True), (b"saved, moved", True)],
                      here=tmp_path, own_only=True)
    assert itself.status == CHANGED
    assert itself.differ == [1]


def test_a_saved_path_is_forgotten_after_failing_in_two_runs_in_a_row(tmp_path: Path) -> None:
    ws = Workspace(tmp_path / "home", tmp_path)
    ws.save_path("pkg", "Round", [{"action": "tap", "label": "Round 3, 2 hours ago"}])
    assert ws.path_failed("pkg", "Round") == 1
    assert "Round" in ws.saved_paths()["pkg"]             # one bad day keeps it
    ws.path_worked("pkg", "Round")                        # a replay that works clears the count
    assert ws.path_failed("pkg", "Round") == 1
    assert ws.path_failed("pkg", "Round") == STALE_RUNS
    assert "Round" not in ws.saved_paths()["pkg"]         # stale: forgotten
    assert ws.stale().get("pkg", {}) == {}
    ws.save_path("pkg", "Round", [])                      # found again: a fresh start
    assert "Round" not in ws.stale().get("pkg", {})


def test_a_stale_opener_is_skipped_for_the_next_one_and_not_tried_again(tmp_path: Path) -> None:
    phone = FakePhone()
    logs: list[str] = []
    rec = Recorder(tmp_path / "home", tmp_path, log=logs.append)
    rec.ws.save_path("pkg", "Gone", [Step("tap", "Live event, 2 hours ago").to_dict()])
    rec.ws.save_path("pkg", "SavedScreen", [Step("tap", "Saved").to_dict(),
                                            Step("back").to_dict(), Step("tap", "Saved").to_dict()])
    rec.ways.llm = FakeLLM(judged(lambda _r: {"move": "done", "element": -1,
                                              "needs_sign_in": False, "reason": "here"}))
    launches: list[str] = []
    device = type("D", (), {"fresh": lambda self, app: setattr(phone, "screen", "home"),
                            "launch": lambda self, app: launches.append(app)})()
    first = Journey("A", openers=["Gone", "SavedScreen"])  # Gone is nearer, but stale
    found = rec.ways.path(at(device, runner(phone), tmp_path / "run"), first, "base", 5)
    assert found.steps is not None
    assert found.steps[0] == Step("tap", "Saved")
    assert rec.ways.broken == {"Gone"}
    assert rec.ws.stale()["pkg"] == {"Gone": 1}
    assert any("could not start on Gone" in line for line in logs)
    logs.clear()
    second = Journey("B", openers=["Gone", "SavedScreen"])
    rec.ways.path(at(device, runner(phone), tmp_path / "run"), second, "base", 5)
    assert not any("Gone" in line for line in logs)       # not tried again in this run
    assert rec.ws.stale()["pkg"] == {"Gone": 1}           # counted once per run


def test_a_saved_path_that_failed_counts_as_a_search_in_the_budget(tmp_path: Path) -> None:
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    for name in ("Fresh", "Broken", "Shaky"):
        rec.ws.save_path("pkg", name, [])
    rec.ways.broken.add("Broken")                              # failed in this run
    rec.ws.path_failed("pkg", "Shaky")                    # failed in the last run
    rec.budget[0] = 24
    left = [Journey("Fresh"), Journey("Broken"), Journey("Shaky"), Journey("New")]
    assert rec.ways.share("pkg", left) == 8           # 24 over 3: all but Fresh may search


def test_controls_prefer_saved_paths_that_have_not_failed_lately(tmp_path: Path) -> None:
    repo = tmp_path / "app"
    repo.mkdir()
    rec = Recorder(tmp_path / "home", repo, log=lambda _m: None)
    rec.ws.save_path("pkg", "Short", [])
    rec.ws.save_path("pkg", "Long", [{"action": "tap", "label": "A"}])
    rec.ws.save_path("pkg", "Longer", [{"action": "tap", "label": "A"},
                                       {"action": "tap", "label": "B"}])
    rec.ws.path_failed("pkg", "Short")
    report = Report("a", "b", "android", "x", PrClass.DIRECT)
    run = type("R", (), {"notes": [], "app": "pkg", "journeys": []})()
    chosen = journeys.controls(report, run, rec.ws, 2, rec.log)
    assert [j.name for j in chosen] == ["Long", "Longer"]


def test_no_launches_are_spent_once_the_model_budget_is_gone(tmp_path: Path) -> None:
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    rec.ws.save_path("pkg", "Opener", [])
    rec.budget[0] = 0
    launches: list[str] = []
    device = type("D", (), {"fresh": lambda self, app: None,
                            "launch": lambda self, app: launches.append(app)})()
    found = rec.ways.path(at(device, runner(FakePhone())), Journey("X", openers=["Opener"]))
    assert found.steps is None
    assert "budget" in found.why
    assert launches == []


# ---- is it the app, and is it ready ------------------------------------------------------
def _look(front: str, *elements: Element) -> Observation:
    return Observation(b"", elements, front, (1080, 2400))


def test_the_home_screen_in_front_is_not_the_app() -> None:
    icon = Element(0, "android.widget.TextView", text="Clock", bounds=(0, 0, 90, 90))
    assert away(_look("com.acme"), "com.acme") == ""
    assert away(_look("com.google.android.apps.nexuslauncher", icon), "com.acme") == GONE
    assert away(_look("com.apple.springboard"), "com.acme") == GONE
    assert away(None, "com.acme") == ""                # nothing was looked at: not known


def test_a_question_over_the_app_is_part_of_using_it() -> None:
    allow = Element(0, "Button", text="Allow", clickable=True, bounds=(0, 0, 90, 90))
    assert away(_look("com.apple.springboard", allow), "com.acme") == ""
    assert away(_look("com.google.android.permissioncontroller", allow), "com.acme") == ""


def test_the_system_saying_the_app_stopped_is_not_the_app() -> None:
    said = Element(0, "android.widget.TextView", text="Acme keeps stopping",
                   bounds=(0, 0, 900, 90))
    assert away(_look("android", said), "com.acme") == "the app stopped"


@pytest.mark.parametrize(("element", "busy"), [
    (Element(0, "android.widget.ProgressBar", bounds=(0, 0, 50, 50)), True),
    (Element(0, "android.widget.TextView", text="Loading…", bounds=(0, 0, 50, 50)), True),
    # a bar that says how far it is, and words that only sound like waiting
    (Element(0, "android.widget.ProgressBar", desc="40%", bounds=(0, 0, 900, 8)), False),
    (Element(0, "android.widget.TextView", text="In progress", bounds=(0, 0, 50, 50)), False),
    (Element(0, "android.widget.TextView", text="Downloading maps", bounds=(0, 0, 50, 50)),
     False),
])
def test_what_counts_as_still_loading(element: Element, busy: bool) -> None:
    assert loading(_look("app", element)) is busy


def test_the_explorer_never_acts_on_the_home_screen() -> None:
    """When the app closes during a search, it is started again. A tap on its icon would
    be saved as part of the way to the screen."""
    phone = FakePhone()
    looks = iter(["launcher", "app", "app"])
    real = phone.observe

    def observe(screenshot: bool = True) -> Observation:
        seen = real(screenshot)
        if not screenshot:
            return seen
        front = next(looks, "app")
        if front == "launcher":
            icon = Element(0, "android.widget.TextView", text="Predicted app: Acme",
                           clickable=True, bounds=(0, 0, 90, 90))
            return Observation(b"home", (icon,), "com.android.launcher3", (1080, 2400))
        return seen

    phone.observe = observe  # type: ignore[method-assign]
    asked: list[Request] = []

    def answer(request: Request) -> dict[str, object]:
        asked.append(request)
        return {"move": "done", "element": -1, "needs_sign_in": False, "reason": "here"}

    starts: list[int] = []
    clock = Clock()
    quiet = Runner(phone, sleep=clock.sleep, clock=clock)
    quiet.settle = lambda *_a, **_k: b""                    # type: ignore[method-assign]
    found = Explorer(FakeLLM(answer), quiet, [40], "app").find(
        Goal("Saved"), lambda: starts.append(1), moves=4)
    assert found.steps == []
    assert len(starts) == 2                                 # the first start, and once more
    assert len(asked) == 1
    assert "Predicted app" not in asked[0].prompt           # the home screen was never shown
    assert found.tried[0]["left"].startswith("the app is not on screen")
