"""What the first study of real pull requests found wrong, one test or more for each."""

import json
import platform
import plistlib
import subprocess
from pathlib import Path

import pytest
from journey_core.screen import Element
from journey_core.testing import FakeLLM
from mobile_screen_graph import SetupError

from conftest import YES
from test_recorder import Clock, FakePhone, LoadingPhone, move, runner
from thennow import cli, gitio, regions, sample, verdict
from thennow.arrival import Judge, code_of
from thennow.build import flutter, gradle, xcode
from thennow.device import ios
from thennow.reach import Explorer, Goal, Runner, Step, StepFailed
from thennow.run import Recorder
from thennow.session import Session
from thennow.verdict import NOT_COMPARED, NOT_SHOWN, SAME, Journey, Run, outcome


# ---- the base of a pull request that was merged by rebasing ------------------------------
class Repo:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.git("init", "-qb", "main")
        self.commit("first.txt")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              cwd=self.root, check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, *files: str) -> str:
        for f in files:
            (self.root / f).write_text(f + self.git("rev-list", "--all", "--count"))
        self.git("add", "-A")
        self.git("commit", "-qm", files[0])
        return self.git("rev-parse", "HEAD")


def pr(monkeypatch: pytest.MonkeyPatch, merged: str, commits: int, *files: str) -> None:
    real = gitio.run

    def run(tool: str, *args: str, cwd: Path) -> str:
        if args[:2] == ("pr", "view"):
            return json.dumps({"mergeCommit": {"oid": merged}, "title": "t",
                               "commits": [{}] * commits, "files": [{"path": f} for f in files]})
        return real(tool, *args, cwd=cwd)

    monkeypatch.setattr(gitio, "run", run)


def test_a_rebased_pull_request_starts_before_its_first_commit(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = Repo(tmp_path)
    before = repo.commit("other.txt")
    repo.commit("a.txt")
    repo.commit("b.txt")
    last = repo.commit("c.txt")
    pr(monkeypatch, last, 3, "a.txt", "b.txt", "c.txt")
    assert gitio.pull_request(tmp_path, 1)[0] == before


def test_a_squashed_one_starts_at_the_commit_before_it(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = Repo(tmp_path)
    repo.commit("other.txt")
    before = repo.commit("more.txt")
    pr(monkeypatch, repo.commit("a.txt", "b.txt"), 3, "a.txt", "b.txt")
    assert gitio.pull_request(tmp_path, 1)[0] == before


# ---- builds ---------------------------------------------------------------------------------
def element(name: str, abi: str = "") -> dict[str, object]:
    return {"outputFile": name,
            "filters": [{"filterType": "ABI", "value": abi}] if abi else []}


def test_the_apk_for_this_machine_is_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    each = [element("v7.apk", "armeabi-v7a"), element("v8.apk", "arm64-v8a")]
    assert gradle._for_this_machine(each) == "v8.apk"
    assert gradle._for_this_machine([*each, element("all.apk")]) == "all.apk"
    with pytest.raises(SetupError, match="processor type"):
        gradle._for_this_machine(each[:1])
    assert gradle._for_this_machine([]) == ""


def write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return root


LAUNCHER = '<category android:name="android.intent.category.LAUNCHER"/>'


def test_a_module_named_through_the_version_catalog_is_found(tmp_path: Path) -> None:
    root = write(tmp_path, {
        "gradle/libs.versions.toml": '[plugins]\nandroid-app = { id = "com.android.application",'
                                     ' version = "9" }\n',
        "settings.gradle.kts": 'include(":mobile", ":core")',
        "mobile/build.gradle.kts": "plugins { alias(libs.plugins.android.app) }",
        "core/build.gradle.kts": "plugins { alias(libs.plugins.android.app.helper) }"})
    assert gradle.app_module(root) == ":mobile"


def test_of_a_phone_and_a_watch_app_the_phone_one_is_taken(tmp_path: Path) -> None:
    plugin = 'plugins { id("com.android.application") }'
    root = write(tmp_path, {
        "handheld/build.gradle.kts": plugin, "wear/build.gradle.kts": plugin,
        "handheld/src/main/AndroidManifest.xml": LAUNCHER,
        "wear/src/main/AndroidManifest.xml": LAUNCHER})
    assert gradle.app_module(root) == ":handheld"


def test_another_variant_comes_from_the_tasks_gradle_lists() -> None:
    said = ("assembleDebug\nassembleGplayDebug - x\nassembleFossDebug - y\n"
            "assembleFossDebugAndroidTest")
    assert gradle.other_variant(said) == "fossDebug"
    assert gradle.other_variant("assembleBlueDebug\nassembleRedDebug") == "blueDebug"
    assert gradle.other_variant("nothing") == ""


def test_the_scheme_is_the_one_that_makes_an_iphone_app(tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    listed = json.dumps({"project": {"schemes": ["Reader iOS", "Reader Mac", "Tools"]}})
    monkeypatch.setattr(xcode.subprocess, "run",
                        lambda *_a, **_k: subprocess.CompletedProcess([], 0, listed, ""))
    monkeypatch.setattr(xcode, "_makes_an_app", lambda _w, _f, name: name == "Reader iOS")
    assert xcode.scheme(tmp_path / "App.xcodeproj") == "Reader iOS"
    monkeypatch.setattr(xcode, "_makes_an_app", lambda _w, _f, name: name != "Tools")
    with pytest.raises(SetupError, match="Name it with --scheme"):
        xcode.scheme(tmp_path / "App.xcodeproj")


def test_a_project_two_folders_down_is_found_and_not_the_workspace_inside_it(
        tmp_path: Path) -> None:
    for name in ("app/ios/Reader.xcodeproj/project.xcworkspace", "app/Example/Demo.xcodeproj"):
        (tmp_path / name).mkdir(parents=True)
    assert xcode.container(tmp_path).name == "Reader.xcodeproj"


# ---- the judge sees the code of the build that is on the device -----------------------------
def test_the_older_build_is_judged_by_its_own_code(tmp_path: Path) -> None:
    (tmp_path / "Home.kt").write_text("fun Home() { NewCard() }")
    assert "OldCard" in code_of(tmp_path, "Home.kt", "Home", lambda _f: "fun Home() { OldCard() }")
    new = code_of(tmp_path, "Home.kt", "Home", lambda _f: "")
    assert "NewCard" in new
    assert "lacks this file" in new
    assert "lacks" not in code_of(tmp_path, "Home.kt", "Home")


# ---- is the part that changes in the picture? ----------------------------------------------
def search(looks: list[dict[str, object]], moves: list[dict[str, object]]) -> object:
    said, moved = iter(looks), iter(moves)
    llm = FakeLLM(lambda r: next(said if "is_goal" in r.schema["properties"] else moved))
    budget = [30]
    return Explorer(llm, runner(FakePhone()), budget, judge=Judge(lambda: llm, budget)).find(
        Goal("Saved", change="a bigger footer"), lambda: None, 10), llm


HIDDEN = {**YES, "part_in_view": "no", "missing": "the footer, further down"}


def test_the_search_goes_on_until_the_part_that_changes_is_in_view() -> None:
    found, llm = search([HIDDEN, {**YES, "part_in_view": "yes", "missing": ""}],
                        [move("done"), move("scroll"), move("done")])
    assert [s.action for s in found.steps] == ["scroll"]
    assert found.in_view == "yes"
    assert "a bigger footer" in llm.requests[0].prefix
    assert "the footer, further down" in llm.requests[2].prompt


def test_a_screen_whose_part_never_shows_is_still_reached() -> None:
    found, _ = search([HIDDEN], [move("done"), move("scroll"), move("give_up")])
    assert found.steps == []                     # the way to the screen, without the detour
    assert found.in_view == "no"


def test_the_same_without_the_part_in_view_is_no_all_clear() -> None:
    run = Run("i", "r", "b", "h", "ios", "uikit")
    journey = Journey("Saved", status=SAME, in_view="no", missing="the footer")
    run.journeys = [journey]
    verdict.not_shown(journey)
    assert journey.status == NOT_SHOWN
    assert "the footer" in journey.detail
    assert outcome(run) == verdict.UNVERIFIED
    seen = Journey("Home", status=SAME, in_view="yes")
    verdict.not_shown(seen)
    assert seen.status == SAME


# ---- sample data -----------------------------------------------------------------------------
def test_a_state_is_only_for_its_own_app(tmp_path: Path) -> None:
    with pytest.raises(SetupError, match="holds no sample data"):
        sample.facts(tmp_path)
    sample.note(tmp_path, "android", "org.app.debug", "three notes")
    sample.check(tmp_path, "android", "org.app")
    for platform_, app in (("ios", "org.app"), ("android", "org.other")):
        with pytest.raises(SetupError, match=r"is for org\.app\.debug on android"):
            sample.check(tmp_path, platform_, app)


def test_saving_a_state_never_replaces_other_files(tmp_path: Path) -> None:
    mine = tmp_path / "project"
    (mine / "data").mkdir(parents=True)
    (mine / "data" / "keep.txt").write_text("mine")
    with pytest.raises(SetupError, match="holds other files"):
        sample.may_save(mine)
    assert cli.main(["state", str(mine), "--platform", "ios", "--device", "X",
                     "--app", "org.app"]) != 0
    assert (mine / "data" / "keep.txt").read_text() == "mine"
    with pytest.raises(SetupError, match="holds other files"):
        sample.may_save(mine / "data" / "keep.txt")
    sample.may_save(tmp_path / "new")
    (tmp_path / "empty").mkdir()
    sample.may_save(tmp_path / "empty")
    sample.note(mine, "ios", "org.app", "")             # saved before: may be saved again
    sample.may_save(mine)


def test_not_compared_stays_so_whatever_is_in_view() -> None:
    journey = Journey("Saved", status=NOT_COMPARED, in_view="no")
    verdict.not_shown(journey)
    assert journey.status == NOT_COMPARED


# ---- a screen that keeps moving in one place ---------------------------------------------------
def test_a_looping_part_is_left_out_and_the_rest_is_judged(monkeypatch: pytest.MonkeyPatch
                                                           ) -> None:
    def grid(a: bytes, b: bytes) -> tuple[int, set[int]]:
        return len(a), {i for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y}

    monkeypatch.setattr(regions, "grid", grid)
    monkeypatch.setattr(regions, "share", lambda blocks, g: len(blocks) / g[0])
    monkeypatch.setattr(regions, "boxes", lambda g, _top=0.0, ignore=frozenset():
                        [(i, 0, i + 1, 1) for i in sorted(g[1] - set(ignore))])

    def said(head: bytes, base_moves: set[int] | None, head_moves: set[int] | None) -> Journey:
        journey = Journey("Home")
        verdict.compare(journey, [(b"1aaaaaaaaa", False)], [(head, False)], motion=(
            {} if base_moves is None else {0: base_moves},
            {} if head_moves is None else {0: head_moves}))
        return journey

    assert said(b"2aaaaaaaaa", {0}, {0}).status == SAME
    assert "10% of the screen" in said(b"2aaaaaaaaa", {0}, {0}).detail
    assert said(b"2aaaXaaaaa", {0}, {0}).status == verdict.CHANGED
    assert said(b"2aaaaaaaaa", {0}, None).status == NOT_COMPARED      # not known on head
    assert said(b"2aaaaaaaaa", set(range(6)), {0}).status == NOT_COMPARED    # mostly moving
    # what moves on head only may be new: not a change, and not "the same" either
    assert said(b"2aaaaaaaaa", set(), {0}).status == NOT_COMPARED


def test_what_moves_is_seen_by_looking_on_and_not_while_loading(monkeypatch: pytest.MonkeyPatch
                                                                ) -> None:
    monkeypatch.setattr(regions, "grid", lambda a, b: (a, b))
    monkeypatch.setattr(regions, "mask", lambda _g: {7})
    clock = Clock()
    phone = LoadingPhone(clock, loaded_at=None, spinner=False)
    assert Runner(phone, sleep=clock.sleep, clock=clock).motion(b"home")[1] == {7}
    busy = LoadingPhone(clock, loaded_at=None)
    assert Runner(busy, sleep=clock.sleep, clock=clock).motion(b"home")[1] is None


# ---- a build that fails leaves a report ----------------------------------------------------------
def test_a_failed_build_is_reported_before_the_run_ends(tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)

    def fails(*_a: object) -> list[Path]:
        raise SetupError("the debug build failed (/x.log):\nno SDK 99")

    monkeypatch.setattr(rec.builds, "get", fails)
    run = Run("i", "r", "b", "h", "android", "native", journeys=[Journey("Home")])
    with pytest.raises(SetupError, match="no SDK 99"):
        rec._built(run, None, "", tmp_path)                       # type: ignore[arg-type]
    said = json.loads((tmp_path / "report.json").read_text())
    assert said["journeys"][0]["detail"] == "the app could not be built"
    assert said["skipped"] == ["the app could not be built: the debug build failed (/x.log):"]


# ---- sample data goes back after every fresh start -----------------------------------------------
def test_sample_data_is_put_back_after_every_wipe_and_before_the_start(tmp_path: Path) -> None:
    did: list[str] = []

    class Phone(FakePhone):
        pass

    class Device:
        phone, status_bar = Phone(), 0.0

        def __getattr__(self, name: str) -> object:
            return lambda *_a: did.append(name)

    def session(state: Path | None) -> Session:
        return Session(Device(), "pkg", tmp_path, lambda _m: None,       # type: ignore[arg-type]
                       runner=runner(Phone()), strings={}, state=state)

    session(tmp_path).launch()
    session(tmp_path).take([], "Home", "before", record=False)
    assert did == ["fresh", "restore", "launch"] * 2
    did.clear()
    session(None).launch()
    assert did == ["fresh", "launch"]


def test_an_ios_state_leaves_out_what_the_system_makes(tmp_path: Path) -> None:
    leave = ios._left_out(tmp_path)
    assert leave(str(tmp_path / "Library"), ["Caches", "Preferences"]) == {"Caches"}
    assert leave(str(tmp_path), ["tmp", "Documents"]) == {"tmp"}


def test_a_scroll_stops_where_it_is_told_to() -> None:
    did: list[tuple[int, int, int]] = []
    clock = Clock()
    Runner(FakePhone(), sleep=clock.sleep, clock=clock,
           drag=lambda *a: did.append(a)).run(Step("scroll"))
    assert did == [(540, 1800, 600)]


def test_the_flutter_version_is_read_from_the_top_of_the_repository_too(tmp_path: Path) -> None:
    root = write(tmp_path, {"ui/flutter/pubspec.yaml": "name: app\n", ".git/HEAD": "x",
                            ".github/workflows/b.yml": 'env:\n  FLUTTER_VERSION: "3.41.6"\n'})
    assert flutter.pinned(root / "ui/flutter")[0] == "3.41.6"
    write(tmp_path, {".github/flutter-version": "3.47.2\n"})
    assert flutter.pinned(root / "ui/flutter")[0] == "3.47.2"


def test_the_watch_app_inside_is_not_built_for_the_phone(tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []

    def run(cmd: list[str], **_k: object) -> subprocess.CompletedProcess[str]:
        ran.append(cmd)
        return subprocess.CompletedProcess(cmd, 1)

    (tmp_path / "App.xcodeproj").mkdir()
    monkeypatch.setattr(xcode.subprocess, "run", run)
    with pytest.raises(SetupError, match="build failed"):
        xcode.build(tmp_path, tmp_path / "d", tmp_path / "log", "App")
    assert "-sdk" not in ran[0]
    assert "generic/platform=iOS Simulator" in ran[0]


def test_an_app_clip_or_watch_app_beside_the_app_is_not_taken_for_it(tmp_path: Path) -> None:
    for name, more in (("Clip", {"NSAppClip": {}}), ("Phone", {}),
                       ("Watch", {"WKApplication": True})):
        app = tmp_path / f"{name}.app"
        app.mkdir()
        (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": name, **more}))
    assert xcode.app_in(tmp_path, "scheme", 1.0).bundle_id == "Phone"


class Boxed(FakePhone):
    """A message box comes over the home screen, late."""

    def __init__(self, *buttons: str) -> None:
        super().__init__()
        self.box = buttons

    def elements(self) -> tuple[Element, ...]:
        return tuple(Element(n, "Button", text=t, clickable=True,
                             bounds=(0, 100 * n, 500, 100 * n + 90))
                     for n, t in enumerate(self.box)) or super().elements()

    def tap(self, x: int, y: int) -> None:
        if self.box:
            self.taps.append((x, y))
            self.box = ()
        else:
            super().tap(x, y)


def test_a_box_that_comes_late_is_put_away_once() -> None:
    clock, phone = Clock(), Boxed("OK")
    Runner(phone, sleep=clock.sleep, clock=clock).run(Step("tap", "Saved"))
    assert phone.screen == "saved"


@pytest.mark.parametrize("buttons", [("OK", "Cancel"), ("I agree",), ("Allow",), ("Delete all",),
                                     ("OK", "a", "b", "c")])
def test_a_box_that_asks_something_is_left_alone(buttons: tuple[str, ...]) -> None:
    clock, phone = Clock(), Boxed(*buttons)
    with pytest.raises(StepFailed):
        Runner(phone, sleep=clock.sleep, clock=clock).run(Step("tap", "Saved"))
    assert not phone.taps
