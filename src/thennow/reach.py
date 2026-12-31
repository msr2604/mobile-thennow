"""Getting from the app's first screen to a picked screen, and doing it again.

A path is a list of steps that name what to touch by its label or id, never by position, so
the same path runs on the base build and the head build. Paths come, in this order,
from an earlier run, from a deep link found in source, or from the explorer: the
model looks at the screen and picks one thing to touch at a time. Every path that works is
saved for the next run.

The explorer never signs in. It stops when the goal needs an account, and says so.
"""

import re
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from journey_core.errors import ConfigError, DeviceError, LLMError
from journey_core.llm import LLM, Request, ask_with_retry
from journey_core.screen import Element, Observation
from mobile_screen_graph import SetupError

from thennow import limits, media, regions, slow
from thennow.arrival import Judge

WAIT_SECONDS = slow.wait(10.0)  # for an element to appear (wait, never sleep)
SETTLE_SECONDS = slow.wait(6.0)  # for the screen to stop changing
BUSY_SECONDS = slow.wait(20.0)   # ... and this much more while a busy indicator still shows
STILL_SECONDS = 1.0             # unchanged this long counts as settled (late cards load)
POPUP_SECONDS = 4.0             # a step's target is missing for this long: is a box over it?
POPUP_BUTTONS = 3               # at most, on a message box
_SEEN = re.compile(r"ok(?:ay)?|got it|close|dismiss|not now|(?:maybe )?later|skip|no,? thanks|"
                   r"cancel", re.I)
OPEN_ASK_SECONDS = 3.0          # for iOS to ask "Open in …?" after a link
MAX_STEPS = 10                  # explorer moves for one screen, at most
MIN_STEPS = 4                   # ... and at least, while the run's budget lasts
LOADING_SECONDS = slow.wait(20.0)  # a "wait" move gives a loading screen this long to change
MAX_WAITS = 2                   # "wait" moves in one search; they do not use up moves
MOTION_LOOKS = 5                # more looks at a screen that keeps moving, to see what moves
MAX_BARRED = 3                  # taps refused (limits.py) before a search is given up
LOOK_MOVES = 4                  # on the right screen: moves to bring the changed part into view
MAX_CALLS = 40                  # model calls for one run: the hard cap on what a run costs
LABEL_CHARS = 80                # a saved label keeps this much of a long one


class Phone(Protocol):
    def observe(self, screenshot: bool = True) -> Observation: ...
    def tap(self, x: int, y: int) -> None: ...
    def press_back(self) -> None: ...
    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 400) -> None: ...


@dataclass(frozen=True, slots=True)
class Step:
    action: str                          # tap, back, scroll, open, wait
    label: str = ""                      # what the element says (text or description)
    rid: str = ""                        # its resource id, short form
    url: str = ""                        # for open
    point: tuple[float, float] | None = None   # share of the screen, when nothing names it

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v not in ("", None)}

    @staticmethod
    def from_dict(data: dict[str, Any]) -> "Step":
        point = data.get("point")
        return Step(data["action"], data.get("label", ""), data.get("rid", ""),
                    data.get("url", ""), tuple(point) if point else None)

    def says(self) -> str:
        if self.action == "tap":
            # one line, whatever the app wrote: GitHub reads commands from a log's lines
            return f"tap “{' '.join(self.label.split()) or self.rid or 'a spot'}”"
        if self.action == "open":
            return f"open {self.url}"
        return self.action


@dataclass(slots=True)
class Goal:
    """The screen to reach, in words the model can match to what it sees."""

    name: str
    kind: str = "screen"
    file: str = ""
    texts: list[str] = field(default_factory=list)
    chain: list[str] = field(default_factory=list)
    openers: list[str] = field(default_factory=list)   # screens whose code opens it
    start: str = ""                    # the screen the search starts on, when not the first
    route: list[str] = field(default_factory=list)     # taps to it, as read in the code
    code: str = ""                     # part of the source that draws it, for the judge
    change: str = ""                   # what a user sees change there, as read in the diff
    filled: bool = False               # the app starts with sample data in it
    done: int = 0                      # how many of them are already made


@dataclass(slots=True)
class Found:
    steps: list[Step] | None             # None: not reached
    how: str = ""                        # saved, deep link, explorer
    why: str = ""                        # why it was not reached
    needs_sign_in: bool = False
    calls: int = 0
    tried: list[dict[str, Any]] = field(default_factory=list)   # every explorer move
    in_view: str = ""                    # is the part that changes in the picture: yes, no...
    missing: str = ""                    # what is not in it


class StepFailed(DeviceError):
    """A step of a path does not work in this app: what it names is not on screen. That says
    something about the app. Any other DeviceError is trouble with the device (adb does not
    answer, the emulator stopped) and says nothing about it."""


class Forbidden(StepFailed):
    """The step works, and thennow does not make it (limits.py)."""


# ---- running steps ---------------------------------------------------------------------
def matching(elements: tuple[Element, ...], step: Step) -> Element | None:
    """The element a step names: same id, or same label, clickable ones first."""
    want = step.label.lower()

    def same(label: str) -> bool:
        have = label.strip().lower()
        # a long label is saved cut short (Explorer._step), so its start is what it says
        return have == want or (len(want) >= LABEL_CHARS and have.startswith(want))

    def fits(e: Element) -> bool:
        if step.rid and e.short_id == step.rid:
            return not step.label or same(e.label)
        return bool(step.label) and same(e.label)

    found = [e for e in elements if fits(e) and e.area > 0]
    found.sort(key=lambda e: (not e.clickable, e.area))
    return found[0] if found else None


def in_the_way(obs: Observation) -> Element | None:
    """The button that puts away a message box, when one covers the screen. Some come a
    moment after the start (a hint, "you are offline"), so the search did not meet them and
    a recording does. Only a box with few buttons counts, and only a button that says no
    more than "seen" or "no"."""
    buttons = [e for e in obs.elements if e.clickable and e.area > 0]
    if len(buttons) > POPUP_BUTTONS:
        return None
    seen = [e for e in buttons if _SEEN.fullmatch(e.label.strip()) and not limits.refused(e, obs)]
    return seen[0] if len(seen) == 1 else None


def _at(obs: Observation, point: tuple[float, float]) -> Element | None:
    """The smallest element at a point given as a share of the screen."""
    x, y = point[0] * obs.size[0], point[1] * obs.size[1]
    here = [e for e in obs.elements if e.area > 0
            and e.bounds[0] <= x <= e.bounds[2] and e.bounds[1] <= y <= e.bounds[3]]
    return min(here, key=lambda e: e.area, default=None)


class Runner:
    """Runs steps on one phone, waiting for what each step needs."""

    def __init__(self, phone: Phone, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 opener: Callable[[str], None] | None = None,
                 drag: Callable[[int, int, int], None] | None = None) -> None:
        self.phone = phone
        self._drag = drag                   # a scroll that ends where it is told to
        self._open = opener
        self.settled = True                 # did the last `settle` see the screen stop?
        self.seen: Observation | None = None    # the last look `settle` took
        self.changed = True                 # did the last "wait" see the screen change?
        self._sleep = sleep
        self._clock = clock

    def run(self, step: Step) -> None:
        if step.action == "back":
            self.phone.press_back()
            return
        if step.action == "wait":
            self.wait_for_change()
            return
        if step.action == "open":
            if self._open is None:
                raise StepFailed("this device cannot open links")
            self._open(step.url)
            self._confirm_open()
            return
        obs = self.phone.observe(screenshot=False)
        w, h = obs.size
        if step.action == "scroll":
            if self._drag is not None:
                self._drag(w // 2, h * 3 // 4, h // 4)
            else:
                self.phone.swipe(w // 2, h * 3 // 4, w // 2, h // 4, 500)
            return
        if step.action != "tap":
            raise StepFailed(f"unknown step {step.action!r}")
        if step.point is not None and not (step.label or step.rid):
            self._may(step, _at(obs, step.point), obs)
            self.phone.tap(int(step.point[0] * w), int(step.point[1] * h))
            return
        deadline = self._clock() + WAIT_SECONDS
        patience = self._clock() + POPUP_SECONDS
        while True:
            element = matching(obs.elements, step)
            if element is not None:
                self._may(step, element, obs)
                self.phone.tap(*element.center)
                return
            if patience and self._clock() >= patience:
                button = in_the_way(obs)
                if button is not None:
                    self.phone.tap(*button.center)
                    deadline, patience = self._clock() + WAIT_SECONDS, 0.0      # only once
            if self._clock() >= deadline:
                raise StepFailed(f"{step.says()}: not on screen after {WAIT_SECONDS:g} s")
            self._sleep(0.4)
            obs = self.phone.observe(screenshot=False)

    @staticmethod
    def _may(step: Step, element: Element | None, obs: Observation) -> None:
        """Every tap passes here, the model's and a saved path's (limits.py)."""
        why = limits.refused(element, obs) if element is not None else ""
        if why:
            raise Forbidden(f"{step.says()}: thennow never taps this: {why}")

    def follow(self, route: list[dict[str, Any]]) -> list[Step]:
        """Make the taps of a way read in the code, for as long as it holds: up to the
        first whose words are not fixed or not on screen. Returns the taps made."""
        made: list[Step] = []
        for tap in route:
            if not tap.get("fixed"):
                break
            self.settle()
            step = Step("tap", str(tap["words"])[:LABEL_CHARS])
            try:
                self.run(step)
            except StepFailed:
                break
            made.append(step)
        return made

    def _confirm_open(self) -> None:
        """iOS asks "Open in “App”?" a moment after a link is sent: answer Open. Android
        asks nothing, so this waits OPEN_ASK_SECONDS for a question that does not come."""
        deadline = self._clock() + OPEN_ASK_SECONDS
        while self._clock() < deadline:
            obs = self.phone.observe(screenshot=False)
            if any(e.label.startswith("Open in ") for e in obs.elements):
                button = matching(obs.elements, Step("tap", "Open"))
                if button is not None:
                    self.phone.tap(*button.center)
                    return
            self._sleep(0.3)

    def wait_for_change(self, limit: float = LOADING_SECONDS) -> None:
        """Give a screen that is still loading up to `limit` seconds to show something new,
        then let it settle. A screen that never loads is left as it is, with `changed`
        false: the content may not exist yet, which is for the caller to judge."""
        first = self.phone.observe(screenshot=True)
        deadline = self._clock() + limit
        self.changed = False
        while self._clock() < deadline:
            self._sleep(0.5)
            obs = self.phone.observe(screenshot=True)
            if not still(first.png, obs.png) or _names(obs) != _names(first):
                self.changed = True
                self.settle()
                return

    def settle(self, past: bytes = b"", wait: float = 0.0) -> bytes:
        """A screenshot once two looks in a row are the same and nothing on screen says it
        is loading, or the last one after SETTLE_SECONDS (a screen that keeps moving).
        With animations off a spinner stands still, so the pictures alone cannot tell.
        `wait` adds seconds to the limit. With `past` (the launch screen), a screen like
        it does not count as settled during them: an app that starts slowly shows it for
        a while. A busy indicator means loading, not looping: the limit then runs from the
        last look that showed one, at most BUSY_SECONDS past the usual one (an app that
        fetches its first data on launch). Moving with no such sign stops at the limit."""
        obs = self.phone.observe(screenshot=True)
        last, since = obs.png, self._clock()
        until = since + wait
        deadline = until + SETTLE_SECONDS
        cap = deadline + BUSY_SECONDS
        self.seen, self.settled = obs, False
        while self._clock() < deadline:
            self._sleep(0.3)
            obs = self.phone.observe(screenshot=True)
            self.seen = obs
            early = past and self._clock() < until and still(past, obs.png)
            busy = loading(obs)
            if busy:                    # loading: the limit runs from the last sign of it
                deadline = min(max(deadline, self._clock() + SETTLE_SECONDS), cap)
            if not still(last, obs.png) or busy or early:
                last, since = obs.png, self._clock()
            elif self._clock() - since >= STILL_SECONDS:
                self.settled = True
                return obs.png
        return last

    def motion(self, png: bytes) -> tuple[bytes, set[int] | None]:
        """On a screen that did not settle: which blocks move by themselves, seen over
        MOTION_LOOKS more looks a second apart, and the last look. None when it is still
        loading or cannot be told: then the picture is of nothing that lasts."""
        last, blocks = png, set[int]()
        try:
            for _ in range(MOTION_LOOKS):
                self._sleep(1.0)
                obs = self.phone.observe(screenshot=True)
                if loading(obs):
                    return obs.png, None
                if obs.png != last:
                    blocks |= regions.mask(regions.grid(last, obs.png))
                last, self.seen = obs.png, obs
        except (ValueError, SetupError):
            return last, None
        return last, blocks

    def starts_slowly(self, limit: float) -> bool:
        """Does the app that was just launched sit on a launch screen? A screen with words
        on it is the app's own. One that holds still with none may be a launch screen (an
        app that draws its first frame late), so it is watched for up to `limit` seconds:
        if something else comes, it was one."""
        first = self.settle()
        if any(e.label and e.area > 0 for e in self.phone.observe(screenshot=False).elements):
            return False
        deadline = self._clock() + limit
        while self._clock() < deadline:
            self._sleep(0.5)
            if not still(first, self.phone.observe(screenshot=True).png):
                return True
        return False


_LOADING_ID = re.compile(r"loading|progress|spinner|please.?wait", re.IGNORECASE)
_LOADING_WORDS = re.compile(r"\bloading\b|\bplease wait\b", re.IGNORECASE)
# busy indicators by what they are, in any language: Android's ProgressBar and Compose's
# progress indicators, iOS's UIActivityIndicatorView and ProgressView, React Native's
# ActivityIndicator, Flutter's progress indicators, shimmer and skeleton placeholders
_BUSY = re.compile(r"Progress|ActivityIndicator|Spinner|Shimmer|Skeleton", re.IGNORECASE)
_HOME = "com.apple.springboard"
_STOPPED = re.compile(r"keeps stopping|has stopped|isn.t responding", re.IGNORECASE)
GONE = "the app is not on screen: it closed or never opened"


def away(obs: Observation | None, app: str) -> str:
    """Why what is on screen is not the app, in words; "" when it is, or cannot be told.
    The home screen in front, or the system saying the app stopped, is a picture of
    something else: comparing it would call two crashes "no visible change". Another
    app's sheet over this one (a permission question, a share sheet) is part of using it."""
    front = obs.foreground if obs is not None else ""
    if obs is None or not front or front == app:
        return ""
    if front == _HOME:
        # a question from iOS over the app is SpringBoard's too: then there is one to read
        return "" if obs.elements else GONE
    if "launcher" in front.lower():
        return GONE
    if any(_STOPPED.search(e.label) for e in obs.elements):
        return "the app stopped"
    return ""


def still(a: bytes, b: bytes) -> bool:
    """Do two screenshots show the same screen? Byte-equal, or within the comparison's
    tolerance (a blinking text cursor changes a few pixels and nothing else)."""
    if a == b:
        return True
    if not (a.startswith(media.PNG) and b.startswith(media.PNG)):
        return False
    try:
        return media.same(a, b)
    except (ValueError, SetupError):
        return False


def _names(obs: Observation) -> list[str]:
    return [e.label or e.short_id for e in obs.elements if e.area > 0]


def loading(obs: Observation) -> bool:
    """Is something on screen a busy indicator? A bar that states how far it is (a number
    in its own words: a download at 40%, a profile half filled in) is part of the screen,
    not a sign that the screen is still loading."""
    def busy(e: Element) -> bool:
        if _BUSY.search(e.kind) or _LOADING_ID.search(e.short_id):
            return not any(c.isdigit() for c in e.label)
        return _LOADING_WORDS.search(e.label) is not None

    return any(e.area > 0 and busy(e) for e in obs.elements)


# ---- finding a path ----------------------------------------------------------------------
_SYSTEM = """\
You drive a mobile app on a device to reach one screen, so it can be recorded. You get
the goal and the elements on screen now. Each turn, choose one move:
- "tap" one element by its number,
- "back",
- "scroll" (down the current list),
- "wait" when the screen is still loading (a spinner, a blank page, only a back button),
- "done" when the goal screen is the one in front now,
- "give_up" when it cannot be reached.
Never sign in, create an account, type a password, buy, send, post, delete or grant access.
Never create, add, import or restore a wallet, profile or anything else that holds keys,
money or personal data: a screen that needs one counts as needing an account.
If the goal needs an account, answer give_up with needs_sign_in true. Dismiss onboarding,
tips and permission prompts in the way, choosing the option that skips or declines. Prefer
the shortest path: tabs, menus and buttons whose words match the goal. Stay inside the app:
never go to the home screen or open another app. If the app is not in front or shows an
error it cannot get past, answer give_up and say so. If a screen is still loading after a
wait, its content may not exist yet (for example an event that has not started): go back
and pick another item, such as one that is live or already has content."""

_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "required": ["move", "element", "needs_sign_in", "reason"],
    "properties": {
        "move": {"type": "string",
                 "enum": ["tap", "back", "scroll", "wait", "done", "give_up"]},
        "element": {"type": "integer", "description": "for tap: the element's number; else -1"},
        "needs_sign_in": {"type": "boolean"},
        "reason": {"type": "string", "description": "a few words"},
    },
}


def _schema(can_wait: bool) -> dict[str, Any]:
    if can_wait:
        return _SCHEMA
    move = {**_SCHEMA["properties"]["move"],
            "enum": [m for m in _SCHEMA["properties"]["move"]["enum"] if m != "wait"]}
    return {**_SCHEMA, "properties": {**_SCHEMA["properties"], "move": move}}


def describe(goal: Goal) -> str:
    lines = [f"Goal: the {goal.kind} `{goal.name}`."]
    if goal.file:
        lines.append(f"It is defined in {goal.file}.")
    if goal.change:
        lines.append(f"What the change under review does there: {goal.change}. The part of the "
                     "screen this is about should be in the picture (scroll to it, open an "
                     "item that has it); on the older build that part looks as it did before.")
    if goal.filled:
        lines.append("The app starts with sample data in it, past its first-launch pages.")
    if goal.chain:
        lines.append("Code on the way to it: " + " -> ".join(goal.chain[:6]))
    if goal.openers:
        lines.append("Screens whose code opens it: " + ", ".join(goal.openers)
                     + ". Getting to one of them first is usually the way.")
    if goal.start:
        lines.append(f"The search starts on `{goal.start}`, one of those screens.")
    if goal.route:
        lines.append("The way there from a fresh launch, as the code reads (it may be wrong): "
                     + ", then ".join(f"“{w}”" for w in goal.route)
                     + (f". The first {goal.done} of these taps are made." if goal.done
                        else ". None of these taps is made yet."))
    if goal.texts:
        lines.append("Words its code shows (some may not be on screen): "
                     + "; ".join(f"“{t}”" for t in goal.texts[:25]))
    return "\n".join(lines)


def listing(obs: Observation) -> str:
    rows = []
    for n, e in enumerate(obs.elements):
        if e.area <= 0 or not (e.label or e.short_id or e.actionable):
            continue
        flags = "".join(f for f, on in ((" tap", e.clickable), (" scroll", e.scrollable),
                                        (" field", e.editable), (" selected", e.selected))
                        if on)
        rows.append(f"[{n}] {e.kind} “{e.label[:60]}” id={e.short_id or '-'}{flags}")
    return "\n".join(rows) or "(no elements: the screen may still be loading)"


class Explorer:
    def __init__(self, llm: LLM, runner: Runner, budget: list[int], app: str = "",
                 judge: Judge | None = None) -> None:
        self.llm = llm
        self.runner = runner
        self.budget = budget                    # model calls left in this run, shared
        self.app = app                          # its id, to tell when it is not on screen
        self.judge = judge                      # looks again at every "done"

    def find(self, goal: Goal, start: Callable[[], None],  # noqa: PLR0915
             moves: int = MAX_STEPS) -> Found:
        """Look for `goal` from where `start` leaves the app, in at most `moves` moves."""
        start()
        steps: list[Step] = []
        tried: list[dict[str, Any]] = []
        calls = 0

        def gave(why: str, *, needs_sign_in: bool = False) -> Found:
            tried.append({"end": why})
            if near is not None:            # it was reached; only a part of it was not seen
                near.calls = calls
                return near
            return Found(None, "explorer", why, needs_sign_in=needs_sign_in, calls=calls,
                         tried=tried)

        waits = taken = 0                   # waits do not use up moves
        stuck = False                       # the last move was a wait that changed nothing
        refused = ""                        # what the judge said about the last "done"
        barred: list[str] = []              # taps that thennow does not make
        near: Found | None = None           # the screen, reached without the part that changes
        looks = 0                           # times that was said
        unseen = ""                         # what was not in view, in the judge's words
        while taken <= moves:
            if self.budget[0] <= 0:
                return gave("the run's model budget is used up")
            self.runner.settle()
            obs = self.runner.phone.observe(screenshot=True)
            if self.app and away(obs, self.app):
                # the app closed, or a move left it. The model is never asked about the
                # home screen: a tap on an icon there would be saved as part of the way
                tried.append({"left": away(obs, self.app), "after": len(steps)})
                start()
                steps.clear()
                taken += 1
                continue
            so_far = "\n".join(f"{n}. {s.says()}" for n, s in enumerate(steps, 1)) or "none"
            request = Request(system=_SYSTEM, prefix=describe(goal),
                              prompt=f"Moves so far:\n{so_far}\n"
                                     f"{self._note(stuck, waits, refused, barred, unseen)}\n"
                                     f"On screen now:\n{listing(obs)}",
                              schema=_schema(waits < MAX_WAITS),
                              images=(obs.png,) if obs.png else ())
            self.budget[0] -= 1
            calls += 1
            try:
                answer = ask_with_retry(self.llm, request).data
            except LLMError as err:
                return gave(f"the model gave no answer: {err}")
            except ConfigError as err:
                calls -= 1                          # there was no model to ask
                self.budget[0] = 0                  # the same for every screen: stop asking
                return gave(str(err))
            move = answer.get("move")
            tried.append({"move": move, "element": answer.get("element", -1),
                          "reason": str(answer.get("reason", ""))[:200],
                          "on_screen": [e.label[:40] for e in obs.elements
                                        if e.label and e.area > 0][:20]})
            if move == "done":
                if self.judge is None:
                    return Found(steps, "explorer", calls=calls, tried=tried)
                judged = self.judge(describe(goal), goal.code, obs, listing(obs))
                tried.append({"judged": judged.arrived, "shows": judged.shows,
                              "why": judged.why, "in_view": judged.in_view})
                if judged.arrived:
                    here = Found(list(steps), "explorer", calls=calls, tried=tried,
                                 in_view=judged.in_view, missing=judged.missing)
                    if judged.in_view != "no" or looks >= LOOK_MOVES:
                        return here
                    # the right screen, without the part the change touches: a few moves more
                    near = near or here
                    refused = ""
                    unseen = judged.missing or judged.why
                    taken = max(taken, moves - LOOK_MOVES) if not looks else taken + 1
                    looks += 1
                    continue
                if not judged.asked:
                    return near or gave(judged.why)
                refused = f"{judged.shows}. {judged.why}"
                taken += 1
                continue
            if move == "give_up":
                return gave(str(answer.get("reason", ""))[:200],
                            needs_sign_in=bool(answer.get("needs_sign_in")))
            step = self._step(move, answer.get("element", -1), obs)
            if step is None:
                return gave(f"the model chose an element that is not there "
                            f"({answer.get('element')})")
            tried[-1]["step"] = step.says()
            try:
                self.runner.run(step)
            except Forbidden as err:
                tried[-1]["forbidden"] = str(err)
                barred.append(str(err))
                if len(barred) > MAX_BARRED:
                    return gave(str(err))
                taken += 1
                continue
            except StepFailed as err:
                return gave(str(err))
            stuck = step.action == "wait" and not self.runner.changed
            if step.action == "wait":
                waits += 1
            else:
                taken += 1
            if not stuck:
                # a wait that changed nothing is not part of the way there: saved, it would
                # hold up every replay for the whole wait
                steps.append(step)
        return gave(f"not reached in {moves} moves")

    @staticmethod
    def _note(stuck: bool, waits: int, refused: str = "", barred: Sequence[str] = (),
              unseen: str = "") -> str:
        """Facts the model cannot see in one screenshot."""
        notes = [f"Not made: {b}. Find another way, or give up." for b in barred[-1:]]
        if unseen:
            notes.append("This is the right screen, but the part that changes is not in the "
                         f"picture: {unseen} Scroll to it or open what shows it, then say "
                         "\"done\"; give up if the app has nothing that shows it.")
        if refused:
            notes.append(f"You said \"done\" earlier, but a second look said it was not the "
                         f"goal: {refused} Search on; say \"done\" only on another screen.")
        if stuck:
            notes.append(f"You waited {LOADING_SECONDS:g} s and the screen did not change.")
        if waits >= MAX_WAITS:
            notes.append("No waits left in this search.")
        return "".join(f"{n}\n" for n in notes)

    @staticmethod
    def _step(move: object, index: object, obs: Observation) -> Step | None:
        if move in ("back", "scroll", "wait"):
            return Step(str(move))
        if not isinstance(index, int) or not 0 <= index < len(obs.elements):
            return None
        e = obs.elements[index]
        if e.label or e.short_id:
            return Step("tap", e.label.strip()[:LABEL_CHARS], e.short_id)
        w, h = obs.size
        x, y = e.center
        return Step("tap", point=(round(x / w, 3), round(y / h, 3)))
