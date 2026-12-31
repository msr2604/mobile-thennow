"""The second look at a "done": the explorer's word alone never ends a search."""

import json
from pathlib import Path

from journey_core.errors import LLMError
from journey_core.testing import FakeLLM

from conftest import YES, judged
from test_recorder import FakePhone, at, move, runner
from thennow.arrival import CODE_CHARS, Judge, code_of
from thennow.reach import Explorer, Found, Goal, Step
from thennow.run import Recorder
from thennow.verdict import (
    CONTROL,
    NOT_REACHED,
    NOT_SHOWN,
    SAME,
    Journey,
    find_on_head,
    not_found,
    not_shown,
)

NO = {"shows": "For you, the home feed", "evidence": "no saved list", "is_goal": "no"}


def find(llm: FakeLLM, budget: list[int], phone: FakePhone, moves: int = 5) -> Found:
    judge = Judge(lambda: llm, budget)
    return Explorer(llm, runner(phone), budget, judge=judge).find(
        Goal("Saved", code="fun Saved() { Text(emptySaved) }"), lambda: None, moves)


def device(phone: FakePhone) -> object:
    return type("D", (), {"fresh": lambda _s, _a: setattr(phone, "screen", "home"),
                          "launch": lambda _s, _a: None})()


def test_a_wrong_done_is_refused_and_the_search_goes_on() -> None:
    phone = FakePhone()
    moves = iter([move("done"), move("tap", 2), move("done")])
    looks = iter([NO, YES])
    llm = FakeLLM(lambda r: next(looks if "is_goal" in r.schema["properties"] else moves))
    found = find(llm, [10], phone)
    assert found.steps == [Step("tap", "Saved")]
    assert [t["judged"] for t in found.tried if "judged" in t] == [False, True]
    told = llm.requests[2].prompt                    # the move asked for after the refusal
    assert "a second look said it was not the goal: For you, the home feed" in told


def test_the_judge_sees_the_screen_and_the_code_but_not_the_way_there() -> None:
    phone = FakePhone()
    moves = iter([move("tap", 2), move("done")])
    llm = FakeLLM(judged(lambda _r: next(moves)))
    find(llm, [10], phone)
    look = llm.requests[-1]
    assert "fun Saved()" in look.prompt
    assert "No saved updates" in look.prompt
    assert look.images == (b"saved",)
    assert "Moves so far" not in look.prompt
    assert "tap “Saved”" not in look.prompt


def test_unsure_and_nonsense_are_not_a_yes() -> None:
    for said in ({**NO, "is_goal": "unsure"}, {}):
        found = find(FakeLLM(judged(lambda _r: move("done"), said)), [20], FakePhone(), 2)
        assert found.steps is None
        assert found.why == "not reached in 2 moves"


def test_a_screen_that_cannot_be_checked_is_not_reached() -> None:
    llm = FakeLLM(judged(lambda _r: move("done"), LLMError("no answer")))
    found = find(llm, [20], FakePhone())
    assert found.steps is None
    assert "gave no answer" in found.why
    out = find(FakeLLM(judged(lambda _r: move("done"))), [1], FakePhone())
    assert out.steps is None                          # the last call went to the move
    assert "no model call was left" in out.why


def test_a_refused_path_is_not_saved(tmp_path: Path) -> None:
    phone = FakePhone()
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    rec.ways.llm = FakeLLM(judged(lambda _r: move("done"), NO))
    found = rec.ways.path(at(device(phone), runner(phone), tmp_path / "run"),
                          Journey("Saved"), "base", 2)
    assert found.steps is None
    assert rec.ws.saved_paths() == {}
    log = json.loads((tmp_path / "run" / "saved" / "explore-base.json").read_text())
    assert [t["shows"] for t in log["tried"] if "judged" in t] == [NO["shows"]] * 3


def test_a_path_saved_unchecked_is_looked_at_once(tmp_path: Path) -> None:
    phone = FakePhone()
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    rec.ws.save_path("pkg", "Saved", [Step("tap", "Saved").to_dict()])     # by an older version
    rec.ways.llm = FakeLLM(judged(lambda _r: move("give_up")))
    session = at(device(phone), runner(phone), tmp_path / "run")
    for _ in range(2):
        assert rec.ways.path(session, Journey("Saved"), "base").how == "saved"
    assert rec.calls == 1
    rec.ws.save_path("pkg", "Saved", [])                                   # another way: again
    assert not rec.ws.checked("pkg", "Saved")


def test_a_saved_path_to_another_screen_is_forgotten_and_searched_again(tmp_path: Path) -> None:
    phone = FakePhone()
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    rec.ws.save_path("pkg", "Saved", [])                                   # it stays on Home
    moves = iter([move("tap", 2), move("done")])
    looks = iter([NO, YES])
    rec.ways.llm = FakeLLM(
        lambda r: next(looks if "is_goal" in r.schema["properties"] else moves))
    found = rec.ways.path(at(device(phone), runner(phone), tmp_path / "run"), Journey("Saved"),
                          "base")
    assert found.how == "explorer"
    assert rec.ws.saved_paths()["pkg"]["Saved"] == [Step("tap", "Saved").to_dict()]
    assert rec.ws.checked("pkg", "Saved")


def test_a_saved_path_stands_when_nobody_can_look(tmp_path: Path) -> None:
    phone = FakePhone()
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    rec.ws.save_path("pkg", "Saved", [Step("tap", "Saved").to_dict()])
    rec.budget[0] = 0
    assert rec.ways.path(at(device(phone), runner(phone)), Journey("Saved")).how == "saved"


def test_a_saved_path_is_asked_every_run_whether_the_change_is_in_the_picture(
        tmp_path: Path) -> None:
    phone = FakePhone()
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    rec.ws.save_path("pkg", "Saved", [Step("tap", "Saved").to_dict()])
    hidden = {**YES, "part_in_view": "no", "missing": "the footer"}
    rec.ways.llm = FakeLLM(judged(lambda _r: move("give_up"), hidden))
    session = at(device(phone), runner(phone), tmp_path / "run")
    for _ in range(2):                                   # the second push says the same
        journey = Journey("Saved", change="the footer is blue", status=SAME)
        found = rec.ways.path(session, journey, "base")
        assert (found.how, found.in_view, found.missing) == ("saved", "no", "the footer")
        journey.in_view, journey.missing = found.in_view, found.missing
        not_shown(journey)
        assert journey.status == NOT_SHOWN
    rec.budget[0] = 0                                    # nobody can look: not an all-clear
    found = rec.ways.path(session, Journey("Saved", change="the footer is blue"), "base")
    assert (found.how, found.in_view) == ("saved", "no")


def test_a_control_costs_no_model_call_even_when_its_path_is_broken(tmp_path: Path) -> None:
    phone = FakePhone()
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    rec.ws.save_path("pkg", "Good", [])
    rec.ws.save_path("pkg", "Gone", [Step("tap", "Yesterday's card").to_dict()])
    rec.ways.llm = FakeLLM(lambda _r: move("done"))
    session = at(device(phone), runner(phone), tmp_path / "run")
    assert rec.ways.path(session, Journey("Good", CONTROL), "base").how == "saved"
    control = Journey("Gone", CONTROL)
    found = rec.ways.path(session, control, "base")
    assert found.steps is None
    assert "its saved path failed" in found.why
    assert rec.calls == 0
    not_found(control, found.why, found.needs_sign_in)
    assert control.status == NOT_REACHED
    assert not find_on_head(control)                                       # nor on head


def test_the_code_shown_is_the_screens_own_and_only_from_the_app(tmp_path: Path) -> None:
    root = tmp_path / "app"
    root.mkdir()
    (tmp_path / "secret.kt").write_text("class Saved // not the app's")
    (root / "S.kt").write_text("import x\n" * 2000 + "class Saved {}" + "y" * 2 * CODE_CHARS)
    (root / "link.kt").symlink_to(tmp_path / "secret.kt")
    assert code_of(root, "S.kt", "Saved").startswith("class Saved {}")
    assert len(code_of(root, "S.kt", "Saved")) == CODE_CHARS
    assert code_of(root, "S.kt", "Renamed").startswith("import x")
    for outside in ("../secret.kt", "link.kt", "missing.kt", ""):
        assert code_of(root, outside, "Saved") == ""
    assert code_of(None, "S.kt", "Saved") == ""
