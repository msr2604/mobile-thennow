"""What thennow never taps, whatever the model says.

The explorer is told not to accept terms, grant access, sign up, buy or send. An
instruction is not a barrier: a model once tapped "I Agree" on a terms page, and allowed an
app into a folder. So every tap, the explorer's and a saved path's, is checked here, in
code, against the words on the control and the words around it.

It errs on the side of refusing: a screen lost is said in the report, a contract accepted
for the user is not undone. Only English words are known; the apps are recorded in English.
"""

import re

from journey_core.screen import Element, Observation

INSIDE = 0.25                  # of the screen: a larger element is a page, not a button

_CONSENT = re.compile(
    r"^\W*(?:yes,?\s+)?(?:i\s+)?(?:(?:have\s+)?read\s+and\s+)?(?:agree|accept|consent)\b|"
    r"\b(?:agree|accept)\s*(?:&|and|all|to|terms|cookies)|\band\s+(?:agree|accept)\b", re.I)
_ACCESS = re.compile(
    r"^\W*(?:allow|grant|authori[sz]e|enable access|give access|use this folder|"
    r"while using the app|only this time|change to always allow)\b", re.I)
_REFUSES = re.compile(r"\b(?:don.?t|do not|never|not now|deny|without)\b", re.I)
_ACCOUNT = re.compile(
    r"^\W*(?:sign\s?up|create\s+(?:an?\s+|your\s+|new\s+)*(?:account|profile|wallet)|"
    r"register|join now|(?:sign\s?in|log\s?in|continue)\s+with)\b", re.I)
_MONEY = re.compile(
    r"^\W*(?:buy|purchase|pay|checkout|place order|order now|donate|upgrade now|"
    r"start (?:my |your )?(?:free )?trial|try (?:it )?(?:for )?free|restore purchases?)\b", re.I)
_PRICE = re.compile(r"[$€£¥]\s?\d|\d\s?[$€£¥]|\bper (?:month|year)\b|/(?:mo|month|yr|year)\b", re.I)
_SUBSCRIBE = re.compile(r"^\W*(?:subscribe|continue|unlock|upgrade|get started)\b", re.I)
_SENDS = re.compile(
    r"^\W*(?:send|post|publish|tweet|submit|share (?:now|with)|delete (?:my )?account)\W*$", re.I)
# "By continuing you agree to our terms": then the harmless-looking button is the consent
_IMPLIED = re.compile(
    r"\bby\s+(?:continuing|proceeding|tapping|clicking|pressing|selecting|using|signing|"
    r"starting|downloading|creating)\b[^.]{0,120}\b(?:agree|accept|consent)|"
    r"\byou\s+(?:agree|accept|consent)\s+to\s+(?:our|the|these|its)\b", re.I)
_GOES_ON = re.compile(r"^\W*(?:continue|next|ok(?:ay)?|got it|get started|start|let.?s go|begin|"
                      r"proceed|confirm|done|finish)\b", re.I)
_ASKS = re.compile(r"\bwould like to\b|\ballow .{1,60} to\b", re.I)


def refused(element: Element, obs: Observation) -> str:
    """Why `element` may not be tapped, in words; "" when it may. A button often has no
    words of its own: they are on a text drawn inside it, so those count as its words."""
    w, h = obs.size
    says = [element.label]
    if element.area <= INSIDE * w * h:
        x0, y0, x1, y1 = element.bounds
        says += [e.label for e in obs.elements if e is not element and e.area > 0
                 and x0 <= e.center[0] <= x1 and y0 <= e.center[1] <= y1]
    for words in says:
        why = _refused(" ".join(words.split()), obs)
        if why:
            return why
    return ""


def _refused(label: str, obs: Observation) -> str:
    if not label:
        return ""
    on_screen = [" ".join(e.label.split()) for e in obs.elements if e.label and e.area > 0]
    page = " ".join(on_screen)
    if _REFUSES.search(label):
        return ""                               # "Don't Allow", "Continue without account"
    if _CONSENT.search(label) and len(label) < 60:
        return "it accepts terms"
    if _ACCESS.search(label) and len(label) < 60:
        return "it grants access"
    if _ACCOUNT.search(label):
        return "it signs up or signs in"
    if _MONEY.search(label) or (_SUBSCRIBE.search(label) and _PRICE.search(page)):
        return "it can cost money"
    if _SENDS.search(label):
        return "it sends or posts something"
    if _GOES_ON.search(label):
        if _IMPLIED.search(page):
            return "going on from this page accepts terms"
        if re.fullmatch(r"\W*ok(?:ay)?\W*", label, re.I) and _ASKS.search(page):
            return "it grants access"
    return ""
