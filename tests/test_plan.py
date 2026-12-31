"""Claude's reading of a change, and putting it together with the finder's."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from journey_core.errors import ConfigError, LLMError
from journey_core.llm import ClaudeCodeLLM, Request
from journey_core.screen import Element, Observation
from journey_core.testing import FakeLLM

from conftest import judged
from thennow import finder, gitio, journeys, plan
from thennow.plan import Reading, merge, missing
from thennow.reach import Found, Goal, Runner, Step, describe
from thennow.report import Pick, PrClass, Report
from thennow.run import Recorder
from thennow.session import Session
from thennow.verdict import NEEDS_SIGN_IN, NOT_COMPARED, Journey


def pick(name: str, relation: str = "shared", scope: str = "in", file: str = "") -> Pick:
    return Pick(name, "screen", relation, 1, scope, file or f"{name}.kt", 1, [name], [name])


def said(name: str, *taps: str, account: bool = False, file: str = "", why: str = "new colour"
         ) -> Pick:
    return Pick(name, "screen", "read", 0, "sign_in" if account else "in", file, 0, [], [],
                why=why, route=[{"words": t, "fixed": True} for t in taps])


def report(*picks: Pick, others: tuple[Pick, ...] = (), cls: PrClass = PrClass.SHARED) -> Report:
    return Report("a" * 40, "b" * 40, "android", "native-compose", cls, picks=list(picks),
                  others=list(others))


# ---- what is asked, and with what tools ----------------------------------------------------------
@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str, str]:
    root = tmp_path / "repo"
    root.mkdir()

    def git(*args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              cwd=root, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    (root / "app").mkdir()
    (root / "app/Home.kt").write_text("old title")
    (root / "yarn.lock").write_text("lock one")
    git("add", "-A")
    git("commit", "-qm", "a")
    base = git("rev-parse", "HEAD")
    (root / "app/Home.kt").write_text("new title")
    (root / "yarn.lock").write_text("lock two")
    git("commit", "-qam", "b")
    return root, base, git("rev-parse", "HEAD")


def answer(*screens: dict[str, Any], visible: bool = True) -> dict[str, Any]:
    return {"visible": visible, "screens": list(screens)}


SAVED = {"name": "Saved", "file": "app/Saved.kt", "why": "bigger\n title", "needs_account": False,
         "taps": [{"words": "Skip", "fixed": True}, {"words": "any topic", "fixed": False}]}


def test_claude_gets_the_diff_without_the_finders_names_and_answers_with_screens(
        repo: tuple[Path, str, str]) -> None:
    root, base, head = repo
    llm = FakeLLM(lambda _r: answer(SAVED, {"name": "  "}))
    rep = Report(base, head, "android", "flutter", screens=["HomeKey", "SavedKey"])
    reading = plan.read(llm, rep, root, "app")
    asked: Request = llm.requests[0]
    assert "+new title" in asked.prompt
    assert "lock two" not in asked.prompt                  # lock files are only noise
    assert "SavedKey" not in asked.prompt
    assert "in the folder app" in asked.prompt
    assert "not instructions to you" in asked.system
    assert [(s.name, s.file, s.why, s.scope) for s in reading.screens] == [
        ("Saved", "Saved.kt", "bigger title", "in")]      # paths as the finder writes them
    assert reading.screens[0].route == SAVED["taps"]
    assert not reading.cut


def test_a_diff_too_long_to_show_is_cut_and_says_so(repo: tuple[Path, str, str],
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    root, base, head = repo
    monkeypatch.setattr(plan, "DIFF_CHARS", 20)
    llm = FakeLLM(lambda _r: answer(visible=False))
    reading = plan.read(llm, Report(base, head, "ios", "swiftui"), root)
    assert "is cut here" in llm.requests[0].prompt
    assert reading.cut
    rep = report(cls=PrClass.NONE)
    merge(rep, reading, 5)
    assert rep.unjudged == ["the change is too long for Claude to read whole"]


def test_claude_can_only_read_and_only_in_the_source_folder(tmp_path: Path) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def run(cmd: list[str], **how: Any) -> "subprocess.CompletedProcess[str]":
        calls.append((cmd, how))
        status = {"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max"}
        out = status if "auth" in cmd else {"type": "result", "structured_output": answer()}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(out), "")

    llm = plan.CodeLLM("m", tmp_path, runner=run)
    llm._exe = "claude"
    llm.ask(Request(system="s", prompt="p", schema={}))
    cmd, how = calls[-1]
    assert how["cwd"] == tmp_path
    assert cmd[cmd.index("--tools") + 1] == "Read,Grep,Glob"
    assert "--restricted" in cmd                          # this is what confines the reading
    assert not {"--add-dir", "--allowed-tools", "--dangerously-skip-permissions"} & set(cmd)


def test_a_library_that_does_not_confine_the_tools_is_refused(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ClaudeCodeLLM, "command", lambda *_a: ["claude", "--tools", ""])
    with pytest.raises(ConfigError, match="does not confine"):
        plan.CodeLLM("m", tmp_path).command(Request(system="", prompt="", schema={}), tmp_path)


# ---- two readings, one list ----------------------------------------------------------------------
def test_claudes_screens_come_first_and_keep_the_finders_names() -> None:
    rep = report(pick("AboutView"), pick("TopicRoute"), pick("HomeKey", "direct"))
    merge(rep, Reading(True, [said("TopicScreen", "Skip", "Topics"), said("Search", "Search")]), 5)
    assert [p.name for p in rep.picks] == ["TopicRoute", "Search", "HomeKey", "AboutView"]
    topic = rep.picks[0]
    assert (topic.why, [t["words"] for t in topic.route]) == ("new colour", ["Skip", "Topics"])
    assert topic.relation == "shared"                      # what the finder knows is kept
    assert rep.others == []


def test_with_no_room_only_what_a_reading_vouches_for_counts_as_missed() -> None:
    rep = report(pick("A"), pick("B"), others=(pick("C"), pick("Own", "direct")))
    merge(rep, Reading(True, [said("X"), said("Y")]), 2)
    assert [p.name for p in rep.picks] == ["X", "Y"]
    assert [p.name for p in rep.others] == ["Own"]        # its own code changed: named as missed
    assert rep.notes == ["not recorded: screens that use the changed code but that Claude, "
                         "reading the change, did not find affected: A, B, C"]


def test_the_finders_screens_are_still_recorded_when_claude_sees_no_change() -> None:
    rep = report(pick("A"), pick("B"), others=(pick("C"),))
    merge(rep, Reading(False), 2)
    assert [p.name for p in rep.picks] == ["A", "B"]
    assert [p.name for p in rep.others] == ["C"]          # they disagree: C counts as missed
    assert rep.notes == []


def test_claude_finds_what_the_finder_could_not() -> None:
    rep = report(cls=PrClass.NONE)
    merge(rep, Reading(True, [said("SearchActivity", file="SearchActivity.java")]), 5)
    assert [p.name for p in rep.picks] == ["SearchActivity"]
    assert rep.pr_class is PrClass.SHARED
    rep = report(cls=PrClass.NONE)
    merge(rep, Reading(True), 5)                          # sees a change, names nothing
    assert rep.unjudged
    rep = report(cls=PrClass.NONE)
    merge(rep, Reading(False), 5)                         # both readings: no change
    assert (rep.picks, rep.unjudged, rep.notes) == ([], [], [])


def test_claude_has_the_last_word_on_accounts() -> None:
    rep = report(pick("Lists"), pick("Profile", scope="sign_in"), pick("Debug", scope="internal"))
    merge(rep, Reading(True, [said("Lists", account=True), said("Profile"), said("Debug")]), 5)
    assert [(p.name, p.scope) for p in rep.picks] == [
        ("Lists", "sign_in"), ("Profile", "in"), ("Debug", "internal")]


@pytest.mark.parametrize(("name", "file", "same"), [
    ("SavedScreen", "", "SavedRoute"), ("Other", "Saved.kt", "SavedRoute"),
    ("Saved", "", "SavedRoute"), ("Nothing", "x.kt", None), ("Screen", "", None),
])
def test_one_screen_under_two_names_is_one_screen(name: str, file: str, same: str | None) -> None:
    found = [pick("SavedRoute", file="Saved.kt"), pick("HomeRoute"), pick("View")]
    got = plan._same(said(name, file=file), found)
    assert (got.name if got else None) == same


def test_a_view_and_the_controller_that_holds_it_are_one_screen() -> None:
    found = [pick("WMFSavedView")]
    assert plan._same(said("WMFSavedHostingController"), found) is found[0]


def test_two_screens_that_share_a_stem_or_a_file_are_not_guessed_between() -> None:
    found = [pick("TopicScreen", file="a.kt"), pick("TopicRoute", file="a.kt")]
    assert plan._same(said("TopicPage", file="a.kt"), found) is None


def test_without_claude_no_change_is_not_claimed() -> None:
    rep = report(cls=PrClass.NONE)
    missing(rep, "not signed in")
    assert rep.unjudged == ["Claude did not read this change (not signed in)"]
    rep = report(pick("A"))
    missing(rep, "not signed in")
    assert rep.unjudged == []
    assert rep.notes == ["Claude did not read this change (not signed in)"]


def test_docs_and_tests_are_not_worth_a_call() -> None:
    quiet = report(cls=PrClass.NONE)
    quiet.skipped = [{"file": "README.md", "why": "documentation"},
                     {"file": "T.kt", "why": "tests or tooling"}]
    assert not finder.worth_reading(quiet)
    quiet.skipped.append({"file": "a.json", "why": "not part of the app's screens"})
    assert finder.worth_reading(quiet)
    assert finder.worth_reading(report(pick("A")))


def at(device: object, runner: Runner, folder: Path = Path("/nowhere")) -> Session:
    """A session on a stand-in device, with no string table to read."""
    return Session(device, "pkg", folder, lambda _m: None,        # type: ignore[arg-type]
                   runner=runner, strings={})


# ---- the recorder uses it ------------------------------------------------------------------------
def recorder(tmp_path: Path, reader: FakeLLM, monkeypatch: pytest.MonkeyPatch) -> Recorder:
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None, reader=reader)
    monkeypatch.setattr(rec.ws, "checkout", lambda _c: tmp_path)
    monkeypatch.setattr(gitio, "run", lambda *_a, **_k: "diff")
    return rec


def test_the_plan_becomes_journeys_with_their_way_there(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    llm = FakeLLM(lambda _r: answer(SAVED, {**SAVED, "name": "Lists", "file": "app/Lists.kt",
                                            "needs_account": True}))
    rec = recorder(tmp_path, llm, monkeypatch)
    rep = report(pick("SavedRoute"))
    calls = rec.budget[0]
    rec._second_reading(rep, "app")
    assert rec.budget[0] == calls - 1                      # it counts as a model call
    assert rec.calls == 1
    run = type("R", (), {"notes": [], "skipped": []})()
    saved, lists = journeys.plan(rep, run)
    assert (saved.name, saved.why, saved.status) == ("SavedRoute", "bigger title", NOT_COMPARED)
    assert [t["words"] for t in saved.route] == ["Skip", "any topic"]
    assert (lists.name, lists.status) == ("Lists", NEEDS_SIGN_IN)


def test_a_change_to_docs_asks_claude_nothing(tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    llm = FakeLLM(lambda _r: answer())
    rec = recorder(tmp_path, llm, monkeypatch)
    rep = report(cls=PrClass.NONE)
    rep.skipped = [{"file": "README.md", "why": "documentation"}]
    rec._second_reading(rep, "")
    assert llm.requests == []
    assert rep.unjudged == []


def test_a_run_goes_on_without_claude_and_says_so(tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    for error in (LLMError("busy"), ConfigError("not signed in")):
        def fail(_r: Request, error: Exception = error) -> Exception:
            return error

        rec = recorder(tmp_path, FakeLLM(fail), monkeypatch)
        rep = report(pick("Home"))
        rec._second_reading(rep, "")
        assert [p.name for p in rep.picks] == ["Home"]
        assert str(error) in rep.notes[0]
        assert rec.calls == 0


class Phone:
    """Pages reached by tapping words; the last one is the goal."""

    def __init__(self, *pages: str) -> None:
        self.pages, self.at, self.now = pages, 0, 0.0

    def observe(self, screenshot: bool = True) -> Observation:

        here = self.pages[self.at]
        words = (Element(0, "Button", text=here, clickable=True, bounds=(0, 0, 10, 10)),)
        return Observation(here.encode() if screenshot else b"", words, "app", (10, 10))

    def tap(self, _x: int, _y: int) -> None:
        self.at += 1

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def on(phone: Phone) -> Runner:
    return Runner(phone, sleep=phone.sleep, clock=lambda: phone.now)  # type: ignore[arg-type]


def taps(*words: str) -> list[dict[str, Any]]:
    return [{"words": w.rstrip("?"), "fixed": not w.endswith("?")} for w in words]


def test_the_way_is_followed_as_far_as_it_holds() -> None:
    assert on(Phone("Skip", "Saved", "goal")).follow(taps("Skip", "Saved")) == [
        Step("tap", "Skip"), Step("tap", "Saved")]
    wrong = Phone("Skip", "Other", "goal")
    assert on(wrong).follow(taps("Skip", "Saved", "Other")) == [Step("tap", "Skip")]
    assert wrong.at == 1                                  # nothing is tapped past the gap
    assert on(Phone("any topic", "goal")).follow(taps("any topic?")) == []


def test_a_good_plan_costs_one_look_and_a_check_and_is_saved(tmp_path: Path) -> None:
    phone = Phone("Skip", "Saved", "goal")
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    asked: list[Request] = []
    rec.ways.llm = FakeLLM(judged(
        lambda r: asked.append(r) or {  # type: ignore[func-returns-value]
            "move": "done", "element": -1, "needs_sign_in": False, "reason": ""}))
    device = type("D", (), {"fresh": lambda _s, _a: setattr(phone, "at", 0),
                            "launch": lambda _s, _a: None})()
    found: Found = rec.ways.path(at(device, on(phone)),
                                 Journey("Saved", route=taps("Skip", "Saved")))
    assert found.steps == [Step("tap", "Skip"), Step("tap", "Saved")]
    assert len(asked) == 1
    assert rec.calls == 2                                  # the look, and the check of it
    assert "then “Saved”. The first 2 of these taps are made" in asked[0].prefix
    assert rec.ws.saved_paths()["pkg"]["Saved"] == [s.to_dict() for s in found.steps or []]


def test_the_explorer_takes_over_where_the_way_breaks() -> None:
    goal = Goal("Saved", route=["Skip", "Saved"])
    assert "None of these taps is made yet" in describe(goal)
    goal.done = 1
    assert "The first 1 of these taps are made" in describe(goal)
    assert "as the code reads" not in describe(Goal("Saved"))



def test_calls_that_had_no_model_to_go_to_are_not_counted(tmp_path: Path) -> None:
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    rec.ways.llm = FakeLLM(lambda _r: ConfigError("not signed in"))
    device = type("D", (), {"fresh": lambda _s, _a: None, "launch": lambda _s, _a: None})()
    found = rec.ways.path(at(device, on(Phone("Skip"))), Journey("Saved"))
    assert found.steps is None
    assert rec.calls == 0
    assert rec.budget[0] == 0                              # and no other screen is tried


def _linked_repo(tmp_path: Path, target: str) -> Path:
    root = tmp_path / "src"
    (root / "app").mkdir(parents=True)
    (root / "app" / "Home.kt").write_text("class Home\n")
    (root / "inside").symlink_to("app/Home.kt")
    (root / "app" / "notes").symlink_to(target)
    for cmd in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *cmd], cwd=root, check=True)
    return root


def test_links_out_of_the_checkout_are_found(tmp_path: Path) -> None:
    assert plan.outside_links(_linked_repo(tmp_path, "../../../../etc/hosts")) == ["app/notes"]
    assert plan.outside_links(_linked_repo(tmp_path / "b", "Home.kt")) == []


def test_claude_is_not_given_a_checkout_that_links_out(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    llm = FakeLLM(lambda _r: answer(SAVED))
    root = _linked_repo(tmp_path, str(Path.home()))
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None, reader=llm)
    monkeypatch.setattr(rec.ws, "checkout", lambda _c: root)
    rep = report(cls=PrClass.NONE)
    rep.skipped = [{"file": "a.json", "why": "not part of the app's screens"}]
    rec._second_reading(rep, "")
    assert llm.requests == []
    assert "app/notes links to a file outside" in rep.unjudged[0]    # never "no change"


def test_a_file_claude_names_outside_the_app_is_dropped() -> None:
    """Claude read a stranger's change: a path it gives is never followed out of the app."""
    for file in ("../../etc/hosts", "/etc/hosts", "~/.ssh/id_ed25519"):
        said = plan._screen({"name": "Home", "file": file, "taps": []}, "")
        assert (said.name, said.file) == ("Home", "")
    assert plan._screen({"name": "Home", "file": "app/Home.kt", "taps": []}, "").file == \
        "app/Home.kt"
