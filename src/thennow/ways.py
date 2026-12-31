"""The way to each screen: a saved path that still works, else a search by the explorer.

Code decides what to record and replays do the driving. The model is asked only for a way
that no earlier run saved, and what it finds is saved for the next run.
"""

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from journey_core.llm import LLM

from thennow import words
from thennow.arrival import Judge, Judged, code_of
from thennow.reach import (
    MAX_STEPS,
    MIN_STEPS,
    Explorer,
    Found,
    Goal,
    Step,
    StepFailed,
    describe,
    listing,
)
from thennow.session import Session
from thennow.verdict import CONTROL, Journey, slug
from thennow.workspace import STALE_RUNS, Workspace


class Ways:
    """`model`: makes the model, called only when a search needs it, so a run whose paths
    are all saved uses none. `budget`: the model calls left in the run, shared with whoever
    else calls the model."""

    def __init__(self, ws: Workspace, log: Callable[[str], None], model: Callable[[], LLM],
                 budget: list[int], llm: LLM | None = None) -> None:
        self.ws, self.log, self.budget = ws, log, budget
        self._model = model
        self.llm = llm
        self.searched = 0                     # model calls made by searches
        self.judge = Judge(self._llm, budget)
        self.broken: set[str] = set()         # screens whose saved path failed in this run
        self.older: Callable[[str], str] | None = None    # a file as the build on base has it

    @property
    def calls(self) -> int:
        """Model calls made to find screens and to check that they were found."""
        return self.searched + self.judge.calls

    def _llm(self) -> LLM:
        if self.llm is None:
            self.llm = self._model()
        return self.llm

    def search(self, session: Session, journey: Journey, side: str,
               left: list[Journey]) -> Found | None:
        """The way to a screen; None when the device fails. `left`: the screens still to
        look for, this one first, which share the model calls."""
        return session.safely(journey.name, lambda: self.path(
            session, journey, side, self.share(session.app, left)))

    def share(self, app: str, left: list[Journey]) -> int:
        """Explorer moves for the next screen: the budget split over the screens still to
        look for, so the first hard one cannot use it all."""
        saved = self.ws.saved_paths().get(app, {})
        shaky = self.ws.stale().get(app, {})
        # a saved path that failed (in this run or lately) will likely need a search too
        searches = sum(1 for j in left if j.how != "launch" and (
            j.name not in saved or j.name in self.broken or j.name in shaky)) or 1
        return max(MIN_STEPS, min(MAX_STEPS, self.budget[0] // searches))

    def path(self, session: Session, journey: Journey, side: str = "",
             moves: int = MAX_STEPS) -> Found:
        if journey.how == "launch":
            return Found([], "launch")
        app = session.app
        known = self.ws.saved_paths().get(app, {})
        if journey.name in known:
            steps = [Step.from_dict(s) for s in known[journey.name]]
            failed = self.replay(session, journey.name, steps)
            judged = None if failed else self._look(session, journey, side)
            if judged is not None and (judged.arrived or not judged.asked):
                self.log(f"{journey.name}: saved path")
                return Found(steps, "saved", in_view=judged.in_view, missing=judged.missing)
            if failed:
                self.log(f"{journey.name}: saved path failed ({failed})")
                if journey.kind == CONTROL:
                    # a control is an extra check on a screen known already: not worth a search
                    return Found(None, "saved", f"its saved path failed: {failed}")
        why = self.ws.needs_sign_in().get(app, {}).get(journey.name)
        if why is not None:
            self.log(f"{journey.name}: needs sign-in (found earlier)")
            return Found(None, "remembered", f"{why} (found in an earlier run)",
                         needs_sign_in=True)
        goal = self._goal(session, journey, side)
        # start on the nearest screen that opens it whose saved path still works
        lead: list[Step] = []

        def start() -> None:
            nonlocal lead
            lead, goal.start, goal.done = [], "", 0
            paths = self.ws.saved_paths().get(app, {})       # one found just now counts
            near = sorted((len(paths[o]), o) for o in journey.openers
                          if o in paths and o not in self.broken)
            for _, opener in near:
                way = [Step.from_dict(s) for s in paths[opener]]
                failed = self.replay(session, opener, way)
                if not failed:
                    lead, goal.start = way, opener
                    return
                self.log(f"{journey.name}: could not start on {opener} ({failed})")
            session.launch()
            lead = session.runner.follow(journey.route)
            goal.done = len(lead)

        if self.budget[0] <= 0:      # nothing to search with: skip the launches too
            self.log(f"{journey.name}: not reached (the run's model budget is used up)")
            return Found(None, "explorer", "the run's model budget is used up")
        usable = [o for o in journey.openers if o in known and o not in self.broken]
        self.log(f"{journey.name}: exploring"
                 + (f", may start on {', '.join(usable)}" if usable else "")
                 + f", up to {moves} moves")
        found = Explorer(self._llm(), session.runner, self.budget, session.app,
                         self.judge).find(goal, start, moves)
        self.searched += found.calls
        if found.steps is not None:
            found.steps = [*lead, *found.steps]
        if side:
            self._keep_search(session.folder, journey, goal, side, moves, found)
        if found.steps is not None:
            self.ws.save_path(app, journey.name, [s.to_dict() for s in found.steps])
            self.ws.note_checked(app, journey.name)
            self.broken.discard(journey.name)
            self.log(f"{journey.name}: reached in {len(found.steps)} steps, path saved")
        else:
            self.log(f"{journey.name}: not reached ({found.why})")
            if found.needs_sign_in:
                self.ws.note_sign_in(app, journey.name, found.why)
        return found

    def _look(self, session: Session, journey: Journey, side: str = "base") -> Judged:
        """What a saved path that ran leads to. A path that was never checked is looked at
        once, and forgotten when it leads elsewhere. A screen with a known change is looked at
        in every run: the path does not say whether the part that changes is in the picture.
        When nobody can look, the path stands, as it did, but the part counts as not seen. A
        control is not asked about: it only has to be a screen the change leaves alone,
        whichever it is."""
        if journey.kind == CONTROL or (
                not journey.change and self.ws.checked(session.app, journey.name)):
            return Judged(True, asked=False)
        session.runner.settle()
        obs = session.runner.phone.observe(screenshot=True)
        goal = self._goal(session, journey, side)
        judged = self.judge(describe(goal), goal.code, obs, listing(obs))
        if judged.arrived:
            self.ws.note_checked(session.app, journey.name)
        elif judged.asked:
            self.log(f"{journey.name}: saved path forgotten (it leads to another screen: "
                     f"{judged.shows})")
            self.ws.forget_path(session.app, journey.name)
        elif journey.change:
            return replace(judged, in_view="no", missing="nobody could look for it in this run")
        return judged

    def _goal(self, session: Session, journey: Journey, side: str = "base") -> Goal:
        """The screen in words the model can match to what it sees: what its code shows."""
        texts: list[str] = []
        if session.code is not None:
            files = [journey.file] if journey.file else []
            texts = words.shown(session.code,
                                files + words.files_named(session.code, journey.name),
                                session.strings)
        return Goal(journey.name, journey.kind, journey.file, texts, journey.chain,
                    journey.openers, route=[str(t["words"]) for t in journey.route],
                    code=code_of(session.code, journey.file, journey.name,
                                 self.older if side != "head" else None),
                    change=journey.change, filled=session.state is not None)

    @staticmethod
    def _keep_search(folder: Path, journey: Journey, goal: Goal, side: str, moves: int,
                     found: Found) -> None:
        """Every move of a search, next to the screen's recordings, for whoever asks why."""
        log = folder / slug(journey.name) / f"explore-{side}.json"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(json.dumps({"screen": journey.name, "started_on": goal.start,
                                   "openers": journey.openers, "moves_allowed": moves,
                                   "reached": found.steps is not None, "why": found.why,
                                   "tried": found.tried}, indent=1))

    def replay(self, session: Session, screen: str, steps: list[Step]) -> str:
        """Replay a saved path from a fresh launch; what failed, or "" when it worked. A
        path that fails is not used again in this run (as a start for another search, or
        counted on in the budget), and the failure counts toward forgetting it."""
        session.launch()
        try:
            for step in steps:
                session.runner.run(step)
        except StepFailed as err:
            if screen not in self.broken:
                self.broken.add(screen)
                if self.ws.path_failed(session.app, screen) >= STALE_RUNS:
                    self.log(f"{screen}: saved path forgotten (it failed in {STALE_RUNS} runs)")
            return str(err)
        self.broken.discard(screen)
        self.ws.path_worked(session.app, screen)
        return ""
