"""What is never tapped, whatever the model says: checked in code, on every way to a tap."""

from pathlib import Path

import pytest
from journey_core.screen import Element, Observation
from journey_core.testing import FakeLLM

from conftest import judged
from test_recorder import FakePhone, move, runner
from thennow.limits import refused
from thennow.reach import MAX_BARRED, Explorer, Forbidden, Goal, Step


def look(*labels: str) -> Observation:
    return Observation(b"", tuple(Element(n, "Button", text=t, clickable=True,
                                          bounds=(0, n * 100, 500, n * 100 + 90))
                                  for n, t in enumerate(labels)), "app", (1080, 2400))


def why(label: str, *others: str) -> str:
    obs = look(label, *others)
    return refused(obs.elements[0], obs)


@pytest.mark.parametrize("label", [
    "I Agree", "Accept", "ACCEPT ALL", "Agree and continue", "I have read and agree to the Terms",
    "Yes, I accept", "Allow", "Allow access", "While using the app", "Grant permission",
    "USE THIS FOLDER", "Sign up", "Create an account", "Create new account", "Continue with Google",
    "Register", "Buy now", "Purchase", "Start free trial", "Donate", "Send", "Post", "Publish"])
def test_these_are_never_tapped(label: str) -> None:
    assert why(label)


@pytest.mark.parametrize("label", [
    "Don't allow", "Don\u2019t Allow", "Not now", "Skip", "Continue without an account", "Decline",
    "Settings", "Posts", "Sender", "Payments due", "Allowance", "Agreement history",
    "Sent items", "Continue", "Next", "OK", "Share", "Registered users", "Donations received"])
def test_these_are_tapped(label: str) -> None:
    assert why(label) == ""


def test_a_plain_button_is_the_consent_when_the_page_says_so() -> None:
    assert "accepts terms" in why("Continue", "By continuing you agree to our Terms of Service")
    assert "accepts terms" in why("Get started", "By tapping Get started, you accept the policy")
    assert why("Continue", "Terms of Service") == ""
    assert why("Skip", "By continuing you agree to our Terms of Service") == ""


def test_going_on_from_a_page_with_a_price_is_a_purchase() -> None:
    assert "money" in why("Continue", "$4.99 per month after the trial")
    assert why("Continue", "Your weekly overview") == ""


def test_the_words_inside_a_button_without_a_label_count() -> None:
    box = Element(0, "android.view.View", clickable=True, bounds=(0, 2000, 1080, 2150))
    text = Element(1, "android.widget.TextView", text="I agree", bounds=(400, 2030, 680, 2120))
    obs = Observation(b"", (box, text), "app", (1080, 2400))
    assert refused(box, obs)
    page = Element(0, "android.view.View", clickable=True, bounds=(0, 0, 1080, 2400))
    assert refused(page, Observation(b"", (page, text), "app", (1080, 2400))) == ""


class Terms(FakePhone):
    def elements(self) -> tuple[Element, ...]:
        return (Element(0, "Button", text="I Agree", clickable=True, bounds=(0, 0, 500, 90)),
                Element(1, "Button", text="Decline", clickable=True, bounds=(0, 100, 500, 190)))


def test_a_saved_path_and_a_spot_without_a_name_pass_the_same_check() -> None:
    phone = Terms()
    for step in (Step("tap", "I Agree"), Step("tap", point=(0.1, 0.01))):
        with pytest.raises(Forbidden, match="never taps this: it accepts terms"):
            runner(phone).run(step)
    assert runner(phone).follow([{"words": "I Agree", "fixed": True}]) == []
    assert phone.taps == []


def test_the_model_is_told_and_cannot_insist() -> None:
    phone = Terms()
    llm = FakeLLM(judged(lambda _r: move("tap", 0)))
    found = Explorer(llm, runner(phone), [30]).find(Goal("Home"), lambda: None, 10)
    assert found.steps is None
    assert "never taps this" in found.why
    assert phone.taps == []
    assert len(llm.requests) == MAX_BARRED + 1
    assert "Not made: tap “I Agree”" in llm.requests[1].prompt


def test_limits_are_read_from_one_place() -> None:
    source = Path(__file__).parent.parent / "src" / "thennow"
    taps = [f.name for f in source.rglob("*.py") if ".phone.tap(" in f.read_text()]
    assert taps == ["reach.py"]
