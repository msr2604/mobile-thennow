"""What to record: the finder's report turned into journeys, and the control screens.

Nothing here touches a device. A journey is one screen to get to and record; a control is
a screen the change should not touch, replayed as an alarm.
"""

from collections.abc import Callable

from thennow import finder, verdict
from thennow.report import Pick, PrClass, Report
from thennow.verdict import CONTROL, Journey, Run
from thennow.workspace import Workspace

# scopes a signed-out recording cannot show
_LATER = {"sign_in": "needs sign-in", "internal": "developer screen",
          "safety": "behind a step a test never takes"}


def plan(report: Report, run: Run) -> list[Journey]:
    """The screens to record for `report`. What is left out or could not be judged is
    written into `run`, so it is said and never dropped."""
    journeys = []
    for pick in report.picks:
        journey = Journey(pick.name, pick.kind, _why(pick), pick.chain, pick.file)
        if pick.scope in _LATER:
            verdict.out_of_reach(journey, _LATER[pick.scope], pick.scope == "sign_in")
        else:
            journey.openers, journey.route = pick.openers, pick.route
            journey.change = pick.why
        journeys.append(journey)
    if not journeys and report.pr_class in (PrClass.SHELL, PrClass.NO_SOURCE):
        why = ("the change is in the app shell" if report.pr_class is PrClass.SHELL
               else "a dependency or resource changed")
        journeys.append(Journey("App start", "screen", why, how="launch"))
    if report.others:
        # screens the change reaches that are not recorded: never dropped silently
        names = ", ".join(p.name for p in report.others)
        run.skipped.append(f"{len(report.others)} more screen"
                           f"{'s' if len(report.others) > 1 else ''} past the limit of "
                           f"{finder.CAP} a run: {names}")
    if journeys:
        # what was compared is said about those screens only; the rest is noted
        run.notes += [f"not judged: {why}" for why in report.unjudged]
    else:
        # no screen was named, and the finder could not read everything: that is
        # "could not tell", not "no screen changes"
        run.skipped += report.unjudged
    run.notes += report.hints + [n for n in report.notes if n != finder.NO_SCREENS]
    return journeys


def controls(report: Report, run: Run, ws: Workspace, count: int,
             log: Callable[[str], None]) -> list[Journey]:
    """Screens to replay that the PR should not change: saved paths of screens the finder
    did not name, shortest first, so no model call is spent. A control that changes is an
    alarm, and the alarm rests on "the finder says this change does not reach it". So
    there are none when that cannot be said: the change is (also) in the app shell, a
    dependency or a resource, where every screen may change, or part of it could not be
    read."""
    if (count <= 0 or report.pr_class in (PrClass.SHELL, PrClass.NO_SOURCE)
            or report.shell or report.possible or report.unjudged):
        return []
    named = {p.name for p in report.picks + report.others} | {j.name for j in run.journeys}
    saved = ws.saved_paths().get(run.app, {})
    shaky = ws.stale().get(run.app, {})     # replays that failed lately
    free = sorted((name in shaky, len(steps), name) for name, steps in saved.items()
                  if name not in named)
    why = "the finder says this change does not reach it"
    chosen = [Journey(name, CONTROL, why, how="saved") for _, _, name in free[:count]]
    if chosen:
        log(f"controls: {', '.join(j.name for j in chosen)}")
    return chosen


def openers_first(journeys: list[Journey]) -> list[Journey]:
    """The screen that opens the most of the others goes first: once it is reached, they
    start from it. Counting, not just "opens one", also orders screens that open each
    other (a hub and its tabs): the hub, which opens all of them, is searched first."""
    opens = {j.name: sum(1 for o in journeys if o is not j and j.name in o.openers)
             for j in journeys}
    return sorted(journeys, key=lambda j: -opens[j.name])


def _why(pick: Pick) -> str:
    if pick.why:
        return pick.why
    if pick.relation == "direct":
        return "its own code changed"
    via = pick.chain[0] if pick.chain else "shared code"
    return f"uses {via}, which changed ({pick.hops} step{'s' if pick.hops != 1 else ''} away)"
