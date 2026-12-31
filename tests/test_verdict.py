"""What a run may claim. No device, no ffmpeg: screenshots are byte strings whose every
byte stands for one block of the screen, and `regions` is replaced by a tiny stand-in."""

from pathlib import Path
from typing import Any

import pytest

from thennow import journeys as planning
from thennow import publish, regions, verdict
from thennow.options import Options
from thennow.reach import Found, Step
from thennow.report import Pick, PrClass, Report
from thennow.run import Recorder
from thennow.session import Session
from thennow.session import Take as Recording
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


@pytest.fixture(autouse=True)
def blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ten blocks a screen, one byte each: two screens differ in the blocks whose bytes
    differ. A mask is exactly the blocks that differ (no growing)."""

    def grid(a: bytes, b: bytes) -> tuple[int, set[int]]:
        if len(a) != len(b):
            raise ValueError("the screenshots are not the same size")
        return len(a), {i for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y}

    monkeypatch.setattr(regions, "grid", grid)
    monkeypatch.setattr(regions, "mask", lambda g: set(g[1]))
    monkeypatch.setattr(regions, "share", lambda blocks, g: len(blocks) / g[0])
    monkeypatch.setattr(regions, "boxes", lambda g, top=0.0, ignore=frozenset():
                        [(i, 0, i + 1, 1) for i in sorted(g[1] - set(ignore))])


def still(*screens: bytes) -> Shots:
    return [(s, True) for s in screens]


BASE = b"aaaaaaaaaa"


def compared(before: Shots, after: Shots, **more: Any) -> Journey:
    journey = Journey("Home", more.pop("kind", "screen"))
    verdict.compare(journey, before, after, **more)
    return journey


# ---- one journey --------------------------------------------------------------------------------
def test_the_same_pictures_are_the_same_and_different_ones_changed(tmp_path: Path) -> None:
    assert compared(still(BASE), still(BASE)).status == SAME
    head = b"aaaXaaaaaa"
    journey = compared(still(BASE), still(head), here=tmp_path)
    assert (journey.status, journey.differ) == (CHANGED, [0])
    assert journey.boxes == {"0": [[3, 0, 4, 1]]}
    assert Path(journey.files["shot_before"]).read_bytes() == BASE      # plain: no frames
    assert Path(journey.files["shot_after"]).read_bytes() == head


@pytest.mark.parametrize(("before", "after"), [
    ([], []),                                              # nothing was recorded
    (still(BASE), still(BASE, BASE)),                      # the two runs went different ways
])
def test_recordings_that_cannot_be_paired_are_not_called_the_same(before: Shots,
                                                                  after: Shots) -> None:
    journey = compared(before, after)
    assert journey.status == NOT_COMPARED
    assert "different numbers" in journey.detail


def test_pictures_that_cannot_be_compared_are_not_called_the_same() -> None:
    journey = compared(still(BASE), still(b"short"))
    assert journey.status == NOT_COMPARED
    assert "not the same size" in journey.detail


@pytest.mark.parametrize(("base_settled", "head_settled"), [(False, True), (True, False),
                                                           (False, False)])
def test_a_screen_that_kept_moving_on_either_build_is_not_judged(base_settled: bool,
                                                                 head_settled: bool) -> None:
    journey = compared([(BASE, base_settled)], [(b"aaaXaaaaaa", head_settled)])
    assert journey.status == NOT_COMPARED
    assert journey.moving == [0]
    assert "kept moving" in journey.detail
    assert journey.differ == []                            # and it is not compared at all


def test_a_moving_step_on_the_way_does_not_stop_the_screen_itself_being_judged() -> None:
    before = [(BASE, False), (BASE, True)]
    assert compared(before, [(b"Xaaaaaaaaa", True), (BASE, True)]).status == SAME
    assert compared(before, [(BASE, True), (b"aXaaaaaaaa", True)]).status == CHANGED


def test_what_changes_by_itself_on_base_is_left_out() -> None:
    clock1, clock2, clock3 = b"1aaaaaaaaa", b"2aaaaaaaaa", b"3aaaaaaaaa"
    journey = compared(still(clock1), still(clock3), noise=[(still(clock1), still(clock2))])
    assert journey.status == SAME
    assert journey.masked == {"0": 0.1}
    # "the same" is about what was compared, and says how much was not
    assert journey.detail == "10% of the screen changes by itself and was left out"
    # a real change next to the clock still shows
    journey = compared(still(clock1), still(b"3aaaXaaaaa"),
                       noise=[(still(clock1), still(clock2))])
    assert (journey.status, journey.boxes) == (CHANGED, {"0": [[4, 0, 5, 1]]})
    # without the second base recording the clock is a change
    assert compared(still(clock1), still(clock3)).status == CHANGED


def test_a_screen_that_is_mostly_noise_is_not_judged_even_where_it_holds_still() -> None:
    feed1, feed2 = b"111111aaaa", b"222222aaaa"
    journey = compared(still(feed1), still(b"333333aaaX"), noise=[(still(feed1), still(feed2))])
    assert journey.status == NOT_COMPARED
    assert journey.noisy == [0]
    assert journey.differ == []
    assert "changes by itself" in journey.detail


def test_a_part_that_moves_only_on_head_is_neither_a_change_nor_the_same() -> None:
    """A banner that is new on head and animates: the two head recordings differ there,
    the base ones do not. It may be new, it may be chance: not judged, never "the same"."""
    head, head2 = b"aaaaaBaaaa", b"aaaaaCaaaa"
    base_pairs = [(still(BASE), still(BASE))]
    head_pairs = [(still(head), still(head2))]
    journey = compared(still(BASE), still(head), noise=base_pairs, head_noise=head_pairs)
    assert journey.status == NOT_COMPARED
    assert journey.unsure == [0]
    assert "cannot be told whether it is new" in journey.detail
    # the same part moving on base too is plain noise
    moving_base = [(still(b"aaaaaDaaaa"), still(b"aaaaaEaaaa"))]
    journey = compared(still(b"aaaaaDaaaa"), still(head), noise=moving_base,
                       head_noise=head_pairs)
    assert journey.status == SAME
    # and a change that holds still elsewhere is still a change
    journey = compared(still(BASE), still(b"aXaaaBaaaa"), noise=base_pairs,
                       head_noise=[(still(b"aXaaaBaaaa"), still(b"aXaaaCaaaa"))])
    assert (journey.status, journey.differ, journey.unsure) == (CHANGED, [0], [])


def test_a_control_is_judged_on_its_own_screen_only(tmp_path: Path) -> None:
    before = still(BASE, BASE)
    on_the_way = compared(before, still(b"Xaaaaaaaaa", BASE), kind=CONTROL, own_only=True,
                          here=tmp_path)
    assert (on_the_way.status, on_the_way.differ, on_the_way.on_the_way) == (SAME, [], [0])
    assert "on the way" in on_the_way.detail
    assert "shot_after" not in on_the_way.files
    itself = compared(before, still(BASE, b"Xaaaaaaaaa"), kind=CONTROL, own_only=True)
    assert (itself.status, itself.differ) == (CHANGED, [1])
    # a part on the way that cannot be judged says nothing about the control either
    unsure = compared(before, still(b"aaaaaBaaaa", BASE), kind=CONTROL, own_only=True,
                      noise=[(before, before)],
                      head_noise=[(still(b"aaaaaBaaaa", BASE), still(b"aaaaaCaaaa", BASE))])
    assert (unsure.status, unsure.unsure) == (SAME, [])


def test_a_failed_step_on_head_is_a_finding_for_a_pick_and_nothing_for_a_control() -> None:
    pick, control = Journey("Saved"), Journey("Home", CONTROL)
    verdict.head_failed(pick, "step 1 (tap “Saved”): not on screen")
    verdict.head_failed(control, "step 1 (tap “Saved”): not on screen")
    assert pick.status == CHANGED
    assert pick.detail.startswith("a step that worked on base failed on head: step 1")
    assert control.status == NOT_COMPARED
    assert control.detail.startswith("head did not get to it")


def test_only_a_control_that_changed_is_an_alarm() -> None:
    journeys = [Journey("A", CONTROL, status=CHANGED), Journey("B", CONTROL, status=SAME),
                Journey("C", CONTROL, status=NOT_COMPARED), Journey("D", status=CHANGED)]
    verdict.raise_alarms(journeys)
    assert [j.status for j in journeys] == [UNEXPECTED, SAME, NOT_COMPARED, CHANGED]


# ---- the run, in one word -----------------------------------------------------------------------
def run_of(*journeys: Journey, skipped: tuple[str, ...] = ()) -> Run:
    return Run("r1", "/app", "a" * 40, "b" * 40, "android", "native",
               journeys=list(journeys), skipped=list(skipped))


SEEN = Journey("Home", status=SAME)


@pytest.mark.parametrize(("run", "result"), [
    (run_of(SEEN), SAME),
    (run_of(SEEN, Journey("Saved", status=CHANGED)), CHANGED),
    (run_of(Journey("Topic", status=NEW)), CHANGED),
    # one screen compared says nothing about the ones that were not
    (run_of(SEEN, Journey("Deep", status=NOT_REACHED)), UNVERIFIED),
    (run_of(SEEN, Journey("Account", status=NEEDS_SIGN_IN)), UNVERIFIED),
    (run_of(SEEN, Journey("Feed", status=NOT_COMPARED)), UNVERIFIED),
    (run_of(SEEN, skipped=("3 more screens past the limit",)), UNVERIFIED),
    # a change that was seen is a change, whatever else was missed
    (run_of(Journey("Saved", status=CHANGED), Journey("Deep", status=NOT_REACHED),
            skipped=("x",)), CHANGED),
    # a control proves nothing about the screens the change reaches, but its alarm wins
    (run_of(Journey("Account", status=NEEDS_SIGN_IN), Journey("S", CONTROL, status=SAME)),
     UNVERIFIED),
    (run_of(SEEN, Journey("S", CONTROL, status=UNEXPECTED)), UNEXPECTED),
    (run_of(Journey("Saved", status=CHANGED), Journey("S", CONTROL, status=UNEXPECTED)),
     UNEXPECTED),
    # no screen named
    (run_of(), NO_SCREEN),
    (run_of(Journey("App start", AFTER, status=AFTER_ONLY)), NO_SCREEN),
    (run_of(Journey("App start", AFTER, status=AFTER_ONLY),
            skipped=("changed code thennow could not read: A.java",)), UNVERIFIED),
    (run_of(skipped=("x",)), UNVERIFIED),
])
def test_the_result_fails_closed(run: Run, result: str) -> None:
    assert outcome(run) == result


# ---- the recorder uses these rules -------------------------------------------------------------
class Device:
    phone, status_bar = None, 0.035

    def __init__(self) -> None:
        self.installed = ""

    def uninstall(self, _app: str) -> None: ...

    def install(self, apk: Path) -> None:
        self.installed = apk.name

    def open_url(self, _url: str, _app: str) -> None: ...


Take = tuple[Path | None, Shots, str]


def recorder(tmp_path: Path, takes: dict[str, list[Take]], journeys: list[Journey],
             paths: dict[tuple[str, str], Found] | None = None, noise: bool = True
             ) -> tuple[list[Journey], list[str]]:
    """Run `_both` on a fake device. `takes`: for each journey, what each recording of it
    gives, in order. `paths`: what the search for (journey, side) finds; by default a
    path with no steps."""
    order: list[str] = []
    device = Device()
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None,
                   options=Options(noise=noise))

    def path(_session: object, journey: Journey, side: str = "", _moves: int = 0) -> Found:
        return (paths or {}).get((journey.name, side), Found([], "launch"))

    class Quiet(Session):
        def find_boot(self) -> None: ...

        def take(self, _steps: list[Step], screen: str, _tag: str,
                 record: bool = True) -> Recording:
            order.append(f"{device.installed}:{screen}")
            return Recording(*takes[screen].pop(0))

    rec._session = Quiet                          # type: ignore[method-assign]
    rec.ways.path = path                          # type: ignore[method-assign]
    run = type("R", (), {"journeys": journeys, "platform": "android", "framework": "x",
                         "app": "pkg"})()
    rec._both(run, device, Path("base.apk"), Path("head.apk"), tmp_path)  # type: ignore[arg-type]
    return journeys, order


def ok(screen: bytes) -> Take:
    return None, still(screen), ""


def test_a_control_that_changes_raises_the_alarm_and_a_pick_that_changes_does_not(
        tmp_path: Path) -> None:
    head = b"aaaXaaaaaa"
    takes = {"Home": [ok(BASE), ok(head), ok(BASE), ok(BASE), ok(head)],
             "Saved": [ok(BASE), ok(head), ok(BASE), ok(BASE), ok(head)]}
    journeys, _ = recorder(tmp_path, takes, [Journey("Home", CONTROL, how="saved"),
                                             Journey("Saved", how="launch")])
    assert [j.status for j in journeys] == [UNEXPECTED, CHANGED]


def test_a_change_on_the_way_to_a_control_is_not_an_alarm(tmp_path: Path) -> None:
    """The launch screen changed (the PR's own screen); the control behind it did not."""
    way, new_way = (None, still(BASE, BASE), ""), (None, still(b"Xaaaaaaaaa", BASE), "")
    takes: dict[str, list[Take]] = {"Search": [way, new_way, way]}
    journeys, _ = recorder(tmp_path, takes, [Journey("Search", CONTROL, how="saved")])
    assert journeys[0].status == SAME
    assert journeys[0].on_the_way == [0]


def test_a_control_head_cannot_get_to_is_not_an_alarm(tmp_path: Path) -> None:
    broken: Take = (None, still(BASE), "step 1 (tap “Saved”): not on screen after 10 s")
    takes: dict[str, list[Take]] = {"Home": [ok(BASE), broken], "Saved": [ok(BASE), broken]}
    journeys, _ = recorder(tmp_path, takes, [Journey("Home", CONTROL, how="saved"),
                                             Journey("Saved", how="launch")])
    control, pick = journeys
    assert control.status == NOT_COMPARED
    assert "head did not get to it" in control.detail
    assert pick.status == CHANGED
    assert "worked on base failed on head" in pick.detail


def test_a_recording_that_broke_on_base_is_not_reached(tmp_path: Path) -> None:
    broke: Take = (None, still(BASE), "step 1 (tap “x”): not on screen")
    takes = {"Home": [broke]}
    journeys, order = recorder(tmp_path, takes, [Journey("Home", how="launch")])
    assert journeys[0].status == NOT_REACHED
    assert journeys[0].detail.startswith("on base, step 1")
    assert order == ["base.apk:Home"]                      # and head is not recorded for it


NOT_FOUND = Found(None, "explorer", "not reached in 4 moves")
FOUND = Found([Step("tap", "Deep")], "explorer")


def test_a_screen_found_only_on_head_is_tried_on_base_before_it_is_called_new(
        tmp_path: Path) -> None:
    paths = {("Deep", "base"): NOT_FOUND, ("Deep", "head"): FOUND}
    # the head's path works on base too, and the screens match: the base search just failed
    takes = {"Deep": [ok(BASE), ok(BASE), ok(BASE)]}
    journeys, order = recorder(tmp_path, takes, [Journey("Deep")], paths)
    assert order == ["head.apk:Deep", "base.apk:Deep", "base.apk:Deep"]
    assert journeys[0].status == SAME
    assert journeys[0].detail == ""
    # the path does not work on base: now it is new
    takes = {"Deep": [ok(BASE), (None, [], "step 1 (tap “Deep”): not on screen after 10 s")]}
    journeys, _ = recorder(tmp_path, takes, [Journey("Deep")], paths)
    assert journeys[0].status == NEW
    assert "does not work on the base build: step 1" in journeys[0].detail
    # the path broke on head itself: nothing was reached
    takes = {"Deep": [(None, still(BASE), "step 1 (tap “Deep”): not on screen")]}
    journeys, order = recorder(tmp_path, takes, [Journey("Deep")], paths)
    assert journeys[0].status == NOT_REACHED
    assert journeys[0].detail.startswith("on head, step 1")
    assert order == ["head.apk:Deep"]


def test_a_screen_found_on_neither_build_stays_unreached(tmp_path: Path) -> None:
    paths = {("Deep", "base"): NOT_FOUND, ("Deep", "head"): NOT_FOUND}
    journeys, order = recorder(tmp_path, {"Deep": []}, [Journey("Deep")], paths)
    assert journeys[0].status == NOT_REACHED
    assert journeys[0].detail == "on base: not reached in 4 moves"
    assert order == []


def test_a_sign_in_wall_is_said_as_such(tmp_path: Path) -> None:
    wall = Found(None, "explorer", "account page", needs_sign_in=True)
    journeys, _ = recorder(tmp_path, {"Deep": []}, [Journey("Deep")],
                           {("Deep", "base"): wall, ("Deep", "head"): wall})
    assert journeys[0].status == NEEDS_SIGN_IN


def test_without_the_noise_check_base_is_recorded_once(tmp_path: Path) -> None:
    takes = {"Home": [ok(b"1aaaaaaaaa"), ok(b"2aaaaaaaaa")]}
    journeys, order = recorder(tmp_path, takes, [Journey("Home", how="launch")], noise=False)
    assert order == ["base.apk:Home", "head.apk:Home"]
    assert journeys[0].status == CHANGED                   # a clock counts as a change then


def test_a_part_that_moves_only_on_head_is_not_compared_end_to_end(tmp_path: Path) -> None:
    # base, head, base again, then base once more and head once more: head differs from itself
    takes = {"Home": [ok(BASE), ok(b"aaaaaBaaaa"), ok(BASE), ok(BASE), ok(b"aaaaaCaaaa")]}
    journeys, order = recorder(tmp_path, takes, [Journey("Home", how="launch")])
    assert [o.split(":")[0] for o in order] == ["base.apk", "head.apk", "base.apk",
                                                "base.apk", "head.apk"]
    assert journeys[0].status == NOT_COMPARED
    assert journeys[0].unsure == [0]


def test_the_status_bar_is_left_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tops: list[float] = []
    real = regions.boxes

    def boxes(g: Any, top: float = 0.0, ignore: Any = frozenset()) -> Any:
        tops.append(top)
        return real(g, top, ignore)

    monkeypatch.setattr(regions, "boxes", boxes)
    takes = {"Home": [ok(BASE), ok(b"Xaaaaaaaaa"), ok(BASE), ok(BASE), ok(b"Xaaaaaaaaa")]}
    recorder(tmp_path, takes, [Journey("Home", how="launch")])
    assert tops
    assert all(top > 0 for top in tops)


# ---- what is planned, and what is said about what was not -------------------------------------
def pick(name: str, scope: str = "in") -> Pick:
    return Pick(name, "screen", "direct", 0, scope, f"{name}.kt", 1, [name], [name])


def planned(tmp_path: Path, report: Report) -> tuple[list[Journey], Run]:
    run = run_of()
    return planning.plan(report, run), run


def test_screens_past_the_limit_are_named_not_dropped(tmp_path: Path) -> None:
    report = Report("a", "b", "android", "x", PrClass.DIRECT, picks=[pick("Home")],
                    others=[pick("Deep"), pick("Deeper")])
    journeys, run = planned(tmp_path, report)
    assert [j.name for j in journeys] == ["Home"]
    assert run.skipped == ["2 more screens past the limit of 5 a run: Deep, Deeper"]
    journeys[0].status = SAME
    run.journeys = journeys
    assert outcome(run) == UNVERIFIED


def test_what_the_finder_could_not_judge_blocks_the_claim_only_when_no_screen_is_named(
        tmp_path: Path) -> None:
    why = "changed code thennow could not read: Search.java"
    alone = Report("a", "b", "android", "x", PrClass.NONE, unjudged=[why])
    journeys, run = planned(tmp_path, alone)
    assert journeys == []
    assert run.skipped == [why]
    beside = Report("a", "b", "android", "x", PrClass.DIRECT, picks=[pick("Home")],
                    unjudged=[why], hints=["2 screenshot test images changed, for: Home"])
    journeys, run = planned(tmp_path, beside)
    assert run.skipped == []
    assert run.notes == [f"not judged: {why}", "2 screenshot test images changed, for: Home"]


def test_scopes_a_signed_out_run_cannot_show_are_said_so(tmp_path: Path) -> None:
    report = Report("a", "b", "android", "x", PrClass.DIRECT,
                    picks=[pick("Account", "sign_in"), pick("Debug", "internal")])
    journeys, _ = planned(tmp_path, report)
    assert [(j.status, j.detail) for j in journeys] == [
        (NEEDS_SIGN_IN, "needs sign-in"), (NOT_REACHED, "developer screen")]


@pytest.mark.parametrize("cls", [PrClass.SHELL, PrClass.NO_SOURCE])
def test_a_change_with_no_screen_of_its_own_compares_the_app_start(tmp_path: Path,
                                                                    cls: PrClass) -> None:
    journeys, _ = planned(tmp_path, Report("a", "b", "android", "x", cls))
    assert [(j.name, j.how, j.status) for j in journeys] == [("App start", "launch",
                                                              NOT_COMPARED)]


def controls(tmp_path: Path, report: Report) -> list[str]:
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    for name in ("Home", "Search", "Deep"):
        rec.ws.save_path("pkg", name, [Step("tap", name).to_dict()])
        rec.ws.note_checked("pkg", name)
    run = run_of()
    run.app = "pkg"
    return [j.name for j in planning.controls(report, run, rec.ws, 2, rec.log)]


def test_there_is_no_alarm_where_the_finder_cannot_vouch_for_a_screen(tmp_path: Path) -> None:
    direct = Report("a", "b", "android", "x", PrClass.DIRECT, picks=[pick("Saved")])
    assert controls(tmp_path, direct) == ["Deep", "Home"]
    # a screen past the limit is reached by the change: never a control
    direct.others = [pick("Deep")]
    assert controls(tmp_path, direct) == ["Home", "Search"]
    for more in ({"shell": [["TopBar", "AppShell"]]},
                 {"possible": [{"file": "res/values/colors.xml", "why": "x"}]},
                 {"unjudged": ["changed code no screen was linked to: Repo"]}):
        report = Report("a", "b", "android", "x", PrClass.DIRECT, picks=[pick("Saved")],
                        **more)
        assert controls(tmp_path, report) == []
    for cls in (PrClass.SHELL, PrClass.NO_SOURCE):
        assert controls(tmp_path, Report("a", "b", "android", "x", cls)) == []


# ---- the comment ---------------------------------------------------------------------------------
def row(name: str, status: str, **more: Any) -> dict[str, Any]:
    return {"name": name, "why": "its own code changed", "status": status, "steps": [],
            "detail": "", "files": {}, **more}


def comment(*journeys: dict[str, Any], places: dict[str, str] | None = None,
            **more: Any) -> str:
    run = {"id": "r1", "base": "a" * 40, "head": "b" * 40, "platform": "android",
           "pr_class": "direct", "version": "0.1", "seconds": {}, "journeys": list(journeys),
           **more}
    return publish.render(Run.from_dict(run), lambda rel, raw: rel, places or {})


AFTER_ROW = row("App start", "after only", kind="after")


def test_no_change_expected_is_said_only_when_the_finder_read_everything() -> None:
    body = comment(AFTER_ROW, places={"App start/after_gif": "x/after.gif"})
    assert "✅ **No UI or experience change expected.**" in body
    assert "nothing was compared" in body
    assert '<img src="x/after.gif"' in body
    assert "Could not check" not in body
    why = "changed code thennow could not read: Search.java"
    body = comment(AFTER_ROW, skipped=[why], places={"App start/after_gif": "x/after.gif"})
    assert "✅" not in body
    assert "⚠️ **thennow could not tell whether this PR changes a screen.**" in body
    assert f"- {why}" in body
    assert '<img src="x/after.gif"' in body                # the changed app is still shown


def test_no_visible_change_is_said_only_when_every_screen_was_compared() -> None:
    home, saved = row("Home", "no visible change"), row("Saved", "no visible change")
    body = comment(home, saved)
    assert "✅ **No visible change** on the 2 screens this PR reaches." in body
    for other in (row("Deep", "could not reach", detail="on base: not reached in 4 moves"),
                  row("Account", "needs sign-in"), row("Feed", "not compared")):
        body = comment(home, other)
        assert "✅" not in body
        assert "⚠️ **Not everything could be checked**" in body
        assert f"- {publish.title(other['name'])}: {other['status']}" in body
        # the screen that was compared is still there
        assert "Look the same (1)" in body
        assert body.index("Look the same (1)") < body.index("#### Home")
    body = comment(home, skipped=["2 more screens past the limit of 5 a run: Deep, Deeper"])
    assert "✅" not in body
    assert "- 2 more screens past the limit of 5 a run: Deep, Deeper" in body
    assert "on base: not reached in 4 moves" in comment(home, row(
        "Deep", "could not reach", detail="on base: not reached in 4 moves"))


def test_an_alarm_or_a_change_is_never_softened_by_a_tick() -> None:
    home = row("Home", "no visible change")
    body = comment(home, row("Search", "unexpected change", kind="control"))
    assert "🚨 **Unexpected change:**" in body
    assert "✅" not in body
    assert "⚠️" not in body
    assert "Look the same (1)" in body                     # the compared screen is listed
    body = comment(home, row("Saved", "changed", differ=[0]))
    assert "**1 screen changed**" in body
    assert "changed at launch" in body
    assert "✅" not in body
    assert "Look the same (1)" in body


def test_a_screen_new_on_head_counts_as_changed_and_shows_the_changed_app() -> None:
    new = row("Topic", "new on head", detail="its path does not work on the base build: x")
    body = comment(new, places={"Topic/after_gif": "x/topic/after.gif"})
    assert "**1 screen changed**" in body
    assert "Watch it after this PR" in body
    assert 'src="x/topic/after.gif"' in body
    assert "| Before | After |" not in body


def test_notes_are_shown() -> None:
    body = comment(row("Home", "no visible change"),
                   notes=["not judged: changed code no screen was linked to: Repo"])
    assert "Notes (1)" in body
    assert "- not judged: changed code no screen was linked to: Repo" in body
    assert "✅ **No visible change**" in body               # a note blocks nothing


def test_words_from_the_app_or_the_change_cannot_rewrite_the_comment() -> None:
    hostile = 'x <!-- [free](http://evil) @org/team **bold** | <img src=y> `c`'
    body = comment(row("Home", "could not reach", detail=hostile,
                       steps=[{"action": "tap", "label": hostile}], why=hostile),
                   skipped=[hostile], notes=[hostile])
    assert "<!--" not in body.replace(publish.MARKER, "")
    assert "[free](" not in body
    assert "@org" not in body
    assert "**bold**" not in body
    assert "<img src=y>" not in body
    assert " | <" not in body
    assert "evil" in body                                  # said, as plain words


def test_the_claim_in_one_sentence() -> None:
    def claim(*journeys: dict[str, Any], **more: Any) -> str:
        return publish.claim(Run.from_dict({"journeys": list(journeys), **more}))

    assert claim(row("S", "unexpected change", kind="control")).startswith(
        "Unexpected change on 1 screen")
    assert claim(row("A", "changed"), row("B", "new on head")) == "2 screens changed."
    assert claim(row("A", "no visible change")) == (
        "No visible change on the 1 screen this PR reaches.")
    assert claim(AFTER_ROW).startswith("No UI or experience change expected.")
    assert claim(AFTER_ROW, skipped=["x"]).startswith("thennow could not tell")
    assert claim(row("A", "no visible change"), row("B", "could not reach")).startswith(
        "Not everything could be checked")


def test_the_local_page_says_the_claim_and_what_was_not_checked(tmp_path: Path) -> None:
    run = {"id": "r1", "base": "a" * 40, "head": "b" * 40, "platform": "android",
           "pr_class": "none", "journeys": [AFTER_ROW],
           "skipped": ["changed code thennow could not read: <b>Search</b>.java"],
           "notes": ["a note"]}
    text = publish.page(Run.from_dict(run), tmp_path).read_text(encoding="utf-8")
    assert "<b>thennow could not tell whether this PR changes a screen." in text
    assert "&lt;b&gt;Search&lt;/b&gt;.java" in text
    assert "<li>a note</li>" in text


def test_a_change_whose_second_recording_broke_is_not_called_a_change(tmp_path: Path) -> None:
    """A change must show twice. When the second look could not be taken, it is unknown."""
    new = b"Xaaaaaaaaa"
    broken: Take = (None, still(BASE), "step 1 (tap “x”): not on screen")
    takes: dict[str, list[Take]] = {"Home": [ok(BASE), ok(new), ok(BASE), broken, ok(new)]}
    journeys, _ = recorder(tmp_path, takes, [Journey("Home", how="launch")])
    assert journeys[0].status == NOT_COMPARED
    assert "could not be recorded again" in journeys[0].detail
