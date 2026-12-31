"""What a run may claim: every rule that turns recordings into a status, in one place.

Nothing here touches a device, a build or the network. The recorder (run.py) hands over
screenshots and failures; this module decides. The rules fail closed:

- "no visible change" is said about a screen only when its pictures were compared and
  match. Anything else (not reached, kept moving, mostly noise, a part that cannot be
  judged) is "not compared" or "could not reach", never "the same".
  The same goes for a screen that was compared without the part the change is about in the
  picture: that is "change not in view", and it proves nothing about the change.
- "changed" needs a difference that is not explained by what changes by itself.
- "unexpected change" is only for a screen the finder said the change does not reach,
  judged on that screen itself.
- A run's one-word result is "no visible change" only when every screen the change
  reaches was compared, and nothing was left out.
"""

from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from mobile_screen_graph import SetupError

from thennow import __version__, regions
from thennow.report import PrClass

SCHEMA = 1
Motion = dict[int, set[int]]       # step: the blocks (regions.py) that kept moving on it
Shots = list[tuple[bytes, bool]]   # a recording's screenshots, and whether each settled

# journey statuses
CHANGED, SAME, NOT_COMPARED = "changed", "no visible change", "not compared"
NEEDS_SIGN_IN, NOT_REACHED, NEW = "needs sign-in", "could not reach", "new on head"
UNEXPECTED = "unexpected change"          # a control screen changed
NOT_SHOWN = "change not in view"          # compared and the same, without the part that changes
CONTROL = "control"                       # a journey's kind: a screen the PR should not touch
AFTER = "after"                           # a journey's kind: the changed app only, no compare
AFTER_ONLY = "after only"                 # its status: recorded on head, nothing to compare

SAY_LEFT_OUT = 0.05                       # of a screen: from here on a "same" says so

# a run's result, in one word
NO_SCREEN = "no screen affected"
UNVERIFIED = "could not verify"


@dataclass(slots=True)
class Journey:
    name: str
    kind: str = "screen"
    why: str = ""                         # why it was picked, in words
    chain: list[str] = field(default_factory=list)
    file: str = ""                        # where the screen is defined
    status: str = NOT_COMPARED
    how: str = ""                         # launch, saved, explorer
    steps: list[dict[str, Any]] = field(default_factory=list)
    detail: str = ""                      # what failed, or the state a change may need
    shots: int = 0                        # screenshot pairs compared
    differ: list[int] = field(default_factory=list)   # steps whose screenshots differ
    moving: list[int] = field(default_factory=list)   # steps whose screen never settled
    noisy: list[int] = field(default_factory=list)    # steps that change by themselves
    unsure: list[int] = field(default_factory=list)   # steps with a part that cannot be judged
    boxes: dict[str, list[list[int]]] = field(default_factory=dict)   # step: x0 y0 x1 y1
    masked: dict[str, float] = field(default_factory=dict)   # step: share left out as noise
    files: dict[str, str] = field(default_factory=dict)
    openers: list[str] = field(default_factory=list)   # screens whose code opens it
    route: list[dict[str, Any]] = field(default_factory=list)   # taps Claude read in the code
    on_the_way: list[int] = field(default_factory=list)   # control: earlier steps that differ
    change: str = ""                      # what a user should see change, as Claude read it
    in_view: str = ""                     # was the part that changes in the picture: yes, no
    missing: str = ""                     # what of it was not
    unfound: bool = False                 # the search on base did not find it: head is tried

    @staticmethod
    def from_dict(data: dict[str, Any]) -> "Journey":
        known = {f.name for f in fields(Journey)}
        return Journey(**{k: v for k, v in data.items() if k in known})


@dataclass(slots=True)
class Run:
    id: str
    repo: str
    base: str
    head: str
    platform: str
    framework: str
    pr: int | None = None
    title: str = ""
    pr_class: str = PrClass.NONE.value
    journeys: list[Journey] = field(default_factory=list)
    # what the run left unchecked, in words: screens past the limit, and, when no screen
    # was named, why that does not mean "no screen changes". Any entry here means the run
    # cannot say "no change".
    skipped: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)          # shown, but they block nothing
    local: bool = False          # head is the checkout with uncommitted work (thennow verify)
    app: str = ""
    variant: str = ""
    seconds: dict[str, float] = field(default_factory=dict)
    model_calls: int = 0
    version: str = __version__

    def to_dict(self) -> dict[str, Any]:
        return {"schema": SCHEMA, **asdict(self)}

    @staticmethod
    def from_dict(data: dict[str, Any]) -> "Run":
        """A run read back from its report.json. Keys this version does not know are left."""
        known = {f.name for f in fields(Run)} - {"journeys"}
        blank = dict.fromkeys(("id", "repo", "base", "head", "platform", "framework"), "")
        run = Run(**{**blank, **{k: v for k, v in data.items() if k in known}})
        run.journeys = [Journey.from_dict(j) for j in data.get("journeys") or []]
        return run


# ---- one journey: base against head -------------------------------------------------------
def compare(journey: Journey, before: Shots, after: Shots, skip_top: float = 0.0,
            noise: list[tuple[Shots, Shots]] | None = None,
            here: Path | None = None, own_only: bool = False,
            head_noise: list[tuple[Shots, Shots]] | None = None,
            motion: tuple[Motion, Motion] = ({}, {})) -> None:
    """Compare the screenshots step by step and set the journey's status.

    A step whose screen never stopped moving on either build is left out: pixels cannot
    judge it. Unless it is known what moved (`motion`, on base and on head: a looping
    picture, a running clock) and it was a part of the screen: then that part is left out
    like noise, and the rest is judged.

    `noise`: pairs of recordings of the BASE build. The blocks that differ within a pair
    change by themselves (a clock, a feed, an ad): they are left out, and a step where
    most of the screen does so is left out whole.

    `head_noise`: pairs of recordings of the HEAD build. Their blocks are left out too,
    but with care: a part that holds still on base and changes by itself on head may be
    new in this change (an animated banner) or may be chance (an ad the base recordings
    happened to agree on). It is not counted as a change and not as the same: the step is
    `unsure`, and a screen whose only difference is such a part is "not compared".

    `here`: where to write plain pictures of the step that changed. `own_only`: judge the
    last screenshot only, the screen the journey goes to; the ones before it show the
    screens on the way (often the launch screen), which the change may touch. A control
    screen is judged this way: what differs on the way is kept, not judged."""
    if not before or len(before) != len(after):
        journey.status = NOT_COMPARED
        journey.detail = "the two runs took different numbers of screenshots"
        return
    pairs = list(zip(before, after, strict=True))
    last = len(pairs) - 1
    journey.moving = [n for n, ((_, sa), (_, sb)) in enumerate(pairs)
                      if not (sa or n in motion[0]) or not (sb or n in motion[1])]
    try:
        for n, ((a, _), (b, _)) in enumerate(pairs):
            if n in journey.moving or a == b:
                continue
            g = regions.grid(a, b)
            on_base = _masks(n, noise) | motion[0].get(n, set())
            on_head = _masks(n, head_noise) | motion[1].get(n, set())
            ignore = on_base | on_head
            if ignore:
                journey.masked[str(n)] = round(regions.share(ignore, g), 3)
                if regions.share(ignore, g) > regions.NOISY:
                    journey.noisy.append(n)
                    continue
            found = regions.boxes(g, skip_top, ignore)
            if found:
                journey.differ.append(n)
                journey.boxes[str(n)] = [list(box) for box in found]
                if here is not None and not (own_only and n < last):
                    _pictures(journey, a, b, here)
            elif on_head - on_base and regions.boxes(g, skip_top, on_base):
                journey.unsure.append(n)
    except (ValueError, SetupError) as err:
        journey.status, journey.detail = NOT_COMPARED, str(err)
        return
    journey.shots = len(pairs)
    _decide(journey, last, own_only)


def _decide(journey: Journey, last: int, own_only: bool) -> None:
    """The status of a journey whose steps are compared. `last`: its own screen's step."""
    if own_only:
        journey.on_the_way = [n for n in journey.differ if n < last]
        journey.differ = [n for n in journey.differ if n == last]
        journey.unsure = [n for n in journey.unsure if n == last]
    if journey.differ:
        journey.status = CHANGED
    elif last in journey.moving:
        journey.status = NOT_COMPARED
        journey.detail = "the screen kept moving, so its pictures cannot be compared"
    elif last in journey.noisy:
        journey.status = NOT_COMPARED
        journey.detail = ("most of the screen changes by itself between two recordings "
                          "of the same build, so its pictures cannot be compared")
    elif journey.unsure:
        journey.status = NOT_COMPARED
        journey.detail = ("a part that differs from the base also changes by itself in the "
                          "changed app, so it cannot be told whether it is new")
    else:
        journey.status = SAME
        said = []
        if journey.on_the_way:
            steps = ", ".join(str(n) for n in journey.on_the_way)
            said.append(f"screens on the way to it differ (step {steps}); "
                        "only the screen itself is judged")
        left_out = max((share for n, share in journey.masked.items()
                        if not own_only or n == str(last)), default=0.0)
        if left_out >= SAY_LEFT_OUT:
            # "the same" is said about what was compared: say how much was not
            said.append(f"{left_out:.0%} of the screen changes by itself and was left out")
        journey.detail = "; ".join(said)


def _masks(n: int, pairs: list[tuple[Shots, Shots]] | None) -> set[int]:
    """The blocks of step `n` that differ within any pair of same-build recordings."""
    out: set[int] = set()
    for one, two in pairs or []:
        if n < min(len(one), len(two)) and one[n][0] != two[n][0]:
            out |= regions.mask(regions.grid(one[n][0], two[n][0]))
    return out


def _pictures(journey: Journey, a: bytes, b: bytes, here: Path) -> None:
    """Plain pictures of the step that changed. The last step that changed wins: the screen
    the journey goes to rather than one on the way."""
    here.mkdir(parents=True, exist_ok=True)
    for side, png in (("before", a), ("after", b)):
        shot = here / f"changed-{side}.png"
        shot.write_bytes(png)
        journey.files[f"shot_{side}"] = str(shot)


def not_shown(journey: Journey) -> None:
    """The same on both builds, but the part the change is about was not in the picture."""
    if journey.status == SAME and journey.in_view == "no":
        journey.status = NOT_SHOWN
        journey.detail = "; ".join(filter(None, (
            "the screen looks the same, but the part this change touches was not in the "
            "picture" + (f": {journey.missing}" if journey.missing else ""), journey.detail)))


def clear(journey: Journey) -> None:
    """Forget a comparison, to make it again."""
    journey.differ, journey.moving, journey.noisy, journey.on_the_way = [], [], [], []
    journey.unsure = []
    journey.boxes, journey.masked = {}, {}
    for key in ("shot_before", "shot_after"):
        journey.files.pop(key, None)


# ---- what the search and the recording found -------------------------------------------------
def out_of_reach(journey: Journey, why: str, sign_in: bool) -> None:
    """A screen a signed-out recording cannot show, known before anything runs."""
    journey.status = NEEDS_SIGN_IN if sign_in else NOT_REACHED
    journey.detail = why


def not_found(journey: Journey, why: str, needs_sign_in: bool) -> None:
    """The search on base did not get to the screen. That proves nothing about the base
    build, so the screen is looked for on head too (`find_on_head`)."""
    journey.status = NEEDS_SIGN_IN if needs_sign_in else NOT_REACHED
    journey.detail = f"on base: {why}"
    journey.unfound = True


def find_on_head(journey: Journey) -> bool:
    """Is this a screen to look for again on head? Not a control: it has a saved path."""
    return journey.unfound and journey.status == NOT_REACHED and journey.kind != CONTROL


def broke(journey: Journey, side: str, failed: str) -> None:
    """A step of the way failed while it was recorded on `side`, where nothing was known
    to work before: the screen was not reached."""
    journey.status, journey.detail = NOT_REACHED, f"on {side}, {failed}"


def found_on_head(journey: Journey) -> None:
    """Found on head after the search failed on base: new, until the path is tried there."""
    journey.status, journey.detail = NEW, "not reached on the base build"
    journey.unfound = False


def to_compare(journey: Journey) -> None:
    """Both builds were recorded: the pictures decide."""
    journey.status, journey.detail = NOT_COMPARED, ""


# ---- when the device fails -------------------------------------------------------------------
def device_failed(journey: Journey, why: str) -> None:
    """The device, not the app, failed while this screen was recorded: nothing is known
    about the screen."""
    clear(journey)
    journey.status = NOT_COMPARED
    journey.detail = f"the device failed while recording it: {why}"


def unconfirmed(journey: Journey, why: str) -> None:
    """A difference that could not be recorded again: it may be something that changes by
    itself, so it is neither a change nor an alarm. "The same" needs no second look."""
    if journey.status == CHANGED:
        clear(journey)
        journey.status = NOT_COMPARED
        journey.detail = ("it looks different, but it could not be recorded again to make "
                          f"sure: {why}")


# ---- what a failure on head means ------------------------------------------------------------
def head_failed(journey: Journey, failed: str) -> None:
    """A step that worked on base failed on head. On a screen the change reaches that is a
    finding: the way to it changed. On a control it is not: the way goes through other
    screens, which the change may touch, and a control is judged on its own screen only,
    which head did not get to."""
    if journey.kind == CONTROL:
        journey.status = NOT_COMPARED
        journey.detail = f"head did not get to it: {failed}"
    else:
        journey.status = CHANGED
        journey.detail = f"a step that worked on base failed on head: {failed}"


def new_on_head(journey: Journey, failed_on_base: str) -> None:
    """The path found on head was tried on the base build and does not work there: only
    then is a screen called new."""
    journey.status = NEW
    journey.detail = f"its path does not work on the base build: {failed_on_base}"


def raise_alarms(journeys: list[Journey]) -> None:
    """A control that changed, judged on its own screen, is the alarm."""
    for journey in journeys:
        if journey.kind == CONTROL and journey.status == CHANGED:
            journey.status = UNEXPECTED


# ---- the whole run, in one word ---------------------------------------------------------------
def unchecked(run: Run) -> list[Journey]:
    """The screens the change reaches whose pictures were not compared."""
    return [j for j in run.journeys if j.kind not in (CONTROL, AFTER)
            and j.status not in (SAME, CHANGED, NEW)]


def outcome(run: Run) -> str:
    """Fail closed. A control that changed outranks everything; a change that was seen is a
    change whatever else was missed; "no visible change" needs every screen the change
    reaches compared and nothing left out; "no screen affected" needs the finder to have
    read everything."""
    if any(j.status == UNEXPECTED for j in run.journeys):
        return UNEXPECTED
    picks = [j for j in run.journeys if j.kind not in (CONTROL, AFTER)]
    if any(j.status in (CHANGED, NEW) for j in picks):
        return CHANGED
    if run.skipped or unchecked(run):
        return UNVERIFIED
    return SAME if picks else NO_SCREEN


@dataclass(slots=True)
class Shown:
    """A run's journeys by what they showed, for whoever writes it up."""

    alarms: list[Journey]          # controls that changed
    controls: list[Journey]        # the other controls
    changed: list[Journey]         # screens the change reaches that changed or are new
    same: list[Journey]            # ... that look the same
    after_only: list[Journey]      # the changed app alone, nothing compared
    unchecked: list[Journey]       # ... that could not be compared


_ORDER = {UNEXPECTED: -1, CHANGED: 0, NEW: 1, NOT_SHOWN: 2, NOT_COMPARED: 2, NOT_REACHED: 3,
          NEEDS_SIGN_IN: 4, SAME: 5, AFTER_ONLY: 6}


def by_status(journeys: list[Journey]) -> list[Journey]:
    """What needs a reader's eye first comes first."""
    return sorted(journeys, key=lambda j: _ORDER.get(j.status, 9))


def shown(run: Run) -> Shown:
    every = by_status(run.journeys)
    alarms = [j for j in every if j.status == UNEXPECTED]
    picks = [j for j in every if j.kind != CONTROL]
    return Shown(alarms, [j for j in every if j.kind == CONTROL and j not in alarms],
                 [j for j in picks if j.status in (CHANGED, NEW)],
                 [j for j in picks if j.status == SAME],
                 [j for j in picks if j.status == AFTER_ONLY], by_status(unchecked(run)))


def slug(name: str) -> str:
    """A screen's folder name in a run: what the recorder writes and the post reads."""
    return "".join(c if c.isalnum() else "-" for c in name).strip("-").lower() or "journey"
