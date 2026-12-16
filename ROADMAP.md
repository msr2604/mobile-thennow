# thennow roadmap

Four versions. Each adds one kind of value. A version ships when its exit checks pass on
the evaluation set, not on a date. Details are in [REQUIREMENTS.md](REQUIREMENTS.md).

| Version | Name | One line |
|---|---|---|
| V1 | Proof | Before and after videos of the signed-out screens a PR touches, on all six toolkits |
| V2 | Change detection | Shows where pixels changed and flags changes nobody intended |
| V3 | Agents and habits | Runs from coding agents, git hooks and the IDE |
| V4 | Team memory | Gets faster and smarter the more a team uses it |

## V1: Proof

Built in phases so the riskiest parts are proven first. V1 is released when all phases pass.

### Phase 0: Screen finder (no device)

- Symbol-level walk from a diff to candidate screens, on top of `mobile-screen-graph`
- Classes: direct, shared, shell, no source change, none
- Ranking and the cap of 5, with the chain shown for each pick
- Dialogs, sheets and shell surfaces as targets
- `thennow screens --pr 123` prints the picks and stops

**Exit:** on the 30-PR golden set, no truly affected screen is missed except the known
dependency-bump case, no result lists more than 5 screens, and every screen-file edit is a
clean hit. Under 30 s per PR.

**Status (2026-12-10):** built on branch `phase-0-screen-finder`. 0 missed, 2 false alarms on
no-visible-change PRs, slowest PR 13.5 s, 5 of 7 screen edits clean.
Details: [docs/eval/phase-0.md](docs/eval/phase-0.md).

### Phase 1: Android end to end (Compose)

- Headless emulator setup, start, stop and snapshot
- Base worktree, Gradle build of both versions, base build cache
- Reach a screen: saved path, deep link, navigation path, then AI explorer
- Record both builds, stitch, post one PR comment, clean up
- Basic change check: each journey is marked "changed" or "no visible change"
- `doctor`, `setup android`, `clean`

**Exit:** on Now in Android's demo build, every reachable picked screen is recorded on both
builds, the PRs known to have no visible change are marked that way, the comment is posted,
and nothing is left behind but the device and cache.

**Status (2026-12-13):** built on branch `phase-1-android` ([PR #1](https://github.com/msr2604/mobile-thennow/pull/1)).
On Now in Android a visible change is flagged after the right step, a code-only change is
marked "no visible change", and the comment is posted and then updated in place. Not done:
emulator snapshots, navigation-path replay (Nav3 has no paths in the graph), `setup android`.
The explorer (Claude Code CLI login) found Now in Android's Saved screen in one tap with no
saved path, and Wikipedia Android's Search screen through onboarding in seven.

### Phase 2: Flutter and React Native on Android

Same emulator, so no new device work. Adds the two builders and tests their screen readers
on real PRs.

**Exit:** the same checks on one Flutter app and one React Native app, both usable signed
out. Bluesky is behind sign-in on native, so another React Native app is needed here.

**Status (2026-12-13):** React Native on Android works. thennow installs the project's
packages with its own package manager (again only when the lock file changes), writes a
production JavaScript bundle into the app, and builds the debug variant, so no Metro server
is needed and no developer warnings show. Tested on BlueWallet (no account needed): a
bigger logo on About is flagged as changed, and a rename in Language is "no visible
change". The explorer reached each screen in 2 taps. First run about 14 minutes (9.5 min
Gradle build), later runs about 4 minutes.

React Native on iOS works the same way: packages, then `pod install` (only when the lock
files change), a Debug build for the simulator, and a production bundle written into the
kept copy of the app as `main.jsbundle`, which a debug app loads when no Metro answers; the
app is then signed again to run locally. Tested on BlueWallet: a bigger red empty-list text on the wallet list is flagged
as changed, a rename there is "no visible change". First build about 3 minutes (pods 1.5,
Xcode 1.5), later builds under 20 seconds, runs under 2 minutes.

Flutter on Android works too. thennow reads Dart (classes, functions, imports, exports and
parts) and adds one screen rule for apps that open screens through their own route helper:
a widget that builds the route to itself is a screen. It builds a profile APK (no debug
banner) with the Flutter version the project pins (fvm, version file, an exact pubspec
version, or CI) and stops with the install command when that version is missing. Flutter
is pointed at a JDK Gradle can use through thennow's own config folder, so the user's
Flutter settings are not changed. Tested on Lichess (no account needed): a bigger "Theme"
title in Settings is flagged as changed (2 taps), and a variable rename there is "no visible
change". First run about 11 minutes (6 min build), later builds about 1 minute. Habo was
tried first and cannot be built today: a plugin pulls a pre-release Android library that
needs a newer compile SDK than the app sets.

Flutter on iOS works too (2026-12-13). The simulator runs only debug builds, so both videos
show Flutter's "DEBUG" banner; it is the same before and after. A debug app takes seconds to
draw its first frame, so on iOS the recorder waits up to 20 seconds past the launch screen.
The iOS flavor is the Android one when an Xcode scheme of that name exists. Tested on Lichess
from app start: a bigger red greeting on Home is flagged as changed, and a rename there is
"no visible change". First base build about 3.5 minutes, head build under 1 minute.
Lichess asks for notification permission at launch; the alert stays in both videos until
iOS taps work.

### Phase 3: Android Views

**Exit:** the same checks on Wikipedia Android.

**Status (2026-12-13):** a changed layout, string, drawable or style is traced to the code
that uses it (`R.layout.x`, view binding, `<include>`, styles), and the walk starts there.
The build uses the default flavor (`isDefault`) when there is no demo one. On Wikipedia
Android a bigger search icon is flagged on the Search screen only, and a parameter rename is
"no visible change". The Phase 0 golden set gives the same results as before.
Not done: custom views named in XML layouts are not traced back to their layouts.

### Phase 4: iOS (SwiftUI and UIKit)

- Headless simulator setup, install, launch, record
- xcodebuild with incremental derived data
- UI tree and input on iOS (open decision 1)
- Flutter and React Native on iOS: done (taps wait for the iOS driver)

**Exit:** the same checks on Wikipedia iOS and on the signed-out part of Ice Cubes.

**Status (2026-12-13):** simulator (its own, named "thennow"), xcodebuild with local signing
and a project setup command, recording and the change check work. Taps come from
journey-walker's iOS driver (`IOSDevice`, released in 0.2.0). iOS asks "Open in …?" before a deep link, so links need the driver too.

### Signed out only

thennow never signs in to the app under test. A screen behind sign-in is listed as "needs
sign-in" and not recorded. Demo and fake-data build variants are used when a project has
them.

### V1 check (2026-12-13)

Golden set unchanged (0 missed, 2 false alarms). 16 device runs, one visible and one
code-only change for each of Compose, Views, React Native (Android and iOS), Flutter
(Android and iOS), UIKit and SwiftUI: all 16 give the expected answer, 72 to 482 s with
builds cached. Two fixes came out of it: paths with a space in the diff, and a longer
settle for a first screen that loads over the network. Details:
[docs/eval/v1-check.md](docs/eval/v1-check.md).

## V2: Change detection

- Boxes on the regions that changed between before and after
- Noise masking: run base twice and ignore regions that differ between those two runs
- Unexpected-change alarm: replay two or three journeys the PR should not affect
- Fewer wrong "changed" results than V1's basic check, because noisy regions are masked

No AI is used. No verdict on intent.

**Exit:** fewer than 1 false alarm in 20 PRs on the evaluation set.

**Status (2026-12-14): done.** Screenshots are compared in 16 px blocks (one ffmpeg call,
under 0.1 s a pair); changed blocks that touch join into a box, and boxes that overlap
merge. Each changed step gets a picture with red boxes, in the local page and linked from
the comment. Noise: base is recorded again after head (base, head, base), and when a step
differs, base and head once more each; what differs between recordings of the same build
is left out, and a change must show again. A step where more than half the screen changes
by itself is "not compared". `--no-noise-check` turns this off. The alarm: up to 2 screens
with a saved path that the finder says the PR does not reach are replayed too
(`--controls N`); if one changes, the comment opens with "Unexpected change".

Exit evaluation ([v2-check.md](docs/eval/v2-check.md)): 20 merged PRs from Lichess,
Wikipedia, BlueWallet and Now in Android, 41 screens compared (25 of them controls),
**0 false alarms** in the final run. The first runs gave 2 (a feed that changed at midnight,
a chess engine's varying arrow); both were fixed on this set, so a fresh set should confirm
it. The run also fixed `--pr` on shallow clones, a stale Flutter build, and an explorer that
created a wallet to reach a screen. Left for later: reaching more screens signed out, and
controls for PRs where the finder picks nothing.

## V3: Agents and habits

- MCP server and a Claude Code skill, so an agent can run `thennow verify` and attach proof
- Git pre-push hook
- IDE button
- Watch mode that prepares the base recording while the developer works
- Optional CI mode that reuses the same report

**Exit:** an agent can produce a posted comment with no human setup on a supported app.

Build order (plan, 2026-12-14):

1. `thennow verify`: records the work in the checkout as it is, committed or not, against
   where the branch left the default branch. It posts on the branch's open PR, or writes a
   local page. `--json` gives a summary an agent can read; the exit code says "unexpected
   change" and "could not verify" apart from success (fail closed).
2. Claude Code skill: when to run `verify`, running it in the background (a run takes
   minutes), and how to report the result without claiming more than it shows.
3. MCP server (`thennow mcp`, stdio): `verify_start` returns a run id at once,
   `verify_status` reports progress and the result, so no tool call has to wait 20 minutes.
4. Pre-push hook (`thennow hook install`): starts `verify` in the background, never blocks
   the push, and posts when the PR exists.
5. Watch mode: builds and records the base while the developer works.
6. CI mode and the IDE button, after the above has been used for a while.

Status (2026-12-14): 1 to 4 built, and the first half of 5 (`prepare` and `watch` build the
base ahead; recording the base ahead is left). A run holds a lock on thennow's copy of the
repository, so a watch build and a run never check out over each other.

Reach and alarm fixes from the V3 evals (2026-12-14), for every app:
- Each screen knows which screens open it. The search starts on one of them when a path
  to it is saved, and the screen that opens the most of the others is searched first.
- The model budget is shared over the screens left to search. A saved path that failed in
  this run, or in the last one, counts as a search.
- A saved path that fails is not used again in that run. One that fails in 2 runs in a row
  is forgotten, so paths that tap live content (an event, a dated card) heal themselves.
- A control is judged only on its own screen, the last screenshot. The screens on the way
  to it (often the launch screen, which the PR may change) are kept but not judged.
- The explorer can "wait" on a screen that is still loading: up to 20 s for it to change,
  at most 2 waits a search, and waits do not use up moves. A wait is kept in the saved path,
  so a replay waits too. If nothing changed, the model is told so and steered to another
  item (one that is live or has content). Seen on Lichess 4118: rounds that had not started
  spun forever and the model spent its moves scrolling to "wait".

### Easy to set up (2026-12-14)

- GitHub Action (`action.yml`, Android on ubuntu-latest): KVM, JDK, ffmpeg, emulator image,
  saved directions cached between runs, report kept as an artifact, alarm fails the job.
  A Claude Code token reaches only Claude Code, through a wrapper (thennow's model call
  passes no secrets on). Guide: docs/use/github-actions.md.
- `--base-apk/--head-apk`: use APKs built elsewhere; nothing is built (no JDK, no flags).
- `thennow setup` (Mac or Linux): shows the plan, asks, installs only what is missing
  (Homebrew/apt tools, sdkmanager parts, one `thennow` AVD); never accepts SDK licenses
  for you. Guide: docs/use/mac.md.
- `run --json` and `run --fail-on-alarm` for CI.
- The comment: no red boxes. A changed screen shows plain before and after pictures of the
  step that changed, and the before/after video folded. A screen that looks the same shows only the
  after video. A PR with no screen to change records only the changed app from its start
  and says "No UI or experience change".
- Not yet: tried on a real GitHub runner; published on PyPI; the repo is private, so
  other repos cannot use the action until it is public.

### Verdicts that fail closed (2026-12-14, after a full review)

- All rules that turn recordings into a status live in `verdict.py` (no device needed) and
  are tested there: 57 deliberate breaks of those rules, all caught by the tests.
- "No UI or experience change expected" only when the finder read every changed file and
  followed every changed declaration. Code it cannot read (Java, Objective-C, native code
  in a React Native or Flutter app), changed code no screen was linked to, or no screens
  found: "could not tell", result `could not verify`. An app manifest change compares the
  app's start.
- Screens past the limit of 5 are named in the comment and block "no change".
- `no visible change` needs every screen the change reaches compared; one screen that
  matched no longer speaks for the ones not reached.
- No alarm when the finder cannot vouch for a control: the change also touches the app
  shell, a dependency or a resource, or part of it could not be read.
- A part that holds still on base and changes by itself on head is not masked into "the
  same": the screen is "not compared".
- A screen found only on head is tried on base with head's path before it is called new.
- The comment lists every compared screen, shows finder notes, and escapes text that comes
  from the app or the change.
- A wait that changed nothing is not saved in a path. `start` and `hook` keep
  `--base-apk/--head-apk`.
- Still open from the review: device errors that lose a run, cleanup without a device id,
  the Action's blockers, security hardening, README. See the review notes.

### The same for every platform (2026-12-14)

- What a platform or toolkit changes (how the app is built, which device runs it) is in
  `apps.py`, in one shape for all. `run.py` never asks which platform it has; a test checks
  that. Every device has the same shape too (`device/__init__.py`).
- The explorer gets the words a screen shows for every toolkit (`words.py`): Kotlin, Swift,
  Dart and JavaScript code, and Android XML, ARB, JSON, .strings and .xcstrings files. Before,
  Flutter and React Native screens got none.
- One slow-start rule: the app is started once, and only if it sits on a screen without
  words that then changes do recordings wait past it. Before: a fixed wait for Flutter on iOS.
- A build counts as kept only after its last step (React Native's iOS bundle), and
  thennow's copy of the source always ends at head.
- iOS taps: journey-walker 0.2.1 has the driver, so thennow needs that version and the
  simulator is driven like an emulator. Saved paths are kept apart for each platform: one app
  often has one id on both.

### Claude plans, the phone follows (2026-12-15)

- `plan.py`: one call per change. Claude gets the diff, reads the source around it (read-only
  tools, kept in the source folder), and names the affected screens, the taps to each from a
  fresh install, and which need an account.
- The finder stays as the second reading. Screens Claude names come first; a screen whose own
  code changed is recorded either way; "no UI change" needs both.
- The recorder makes the planned taps, then the explorer looks: one call when the plan was
  right, and it takes over from there when it was not.
- `python eval/run.py --read` scores the two readings together on the golden pull requests:
  0.81 of the truly affected screens named, against 0.68 for the finder alone
  ([docs/eval/plan.md](docs/eval/plan.md)).
- Device runs, from no saved path: Now in Android (a gap on the Saved tab) and BlueWallet on
  the iOS simulator (a bigger logo on About, two taps in) both say "changed", and the pictures
  show exactly that change. 2 and 4 model calls, 234 and 266 s. On BlueWallet the first planned
  tap was wrong (the button has an icon and no words) and the explorer found the way.
- Wikipedia on iOS: five taps in, reached alone. Its "changed" is not proof: the app shows the
  changed card at random, and it was missing from the base recording.
- React Native on iOS: new packages now always mean `pod install` again (a Podfile can put
  files into the packages; BlueWallet's build failed without it).
- Known: a way through animated first-launch pages is slow (about 98 s a recording on
  Wikipedia, five recordings a screen).

### A run outlives trouble, and touches only its own device (2026-12-15)

- The emulator is always one the run started itself, on a port it picked, checked by name
  before anything is sent to it. No adb command goes out without that name, so a phone on the
  cable or another tool's emulator cannot be hit, also when the emulator never comes up.
- It runs read-only: settings and apps a run changes are thrown away with it, and the AVD
  stays as its owner left it. Default AVD: `thennow`, else the first one not open already.
- "Not on screen" (`StepFailed`, a finding about the app) is told apart from trouble with the
  device. Trouble gets one more try; then that screen is "not compared", with the reason, and
  the run goes on. Two things lost in a row and the device is taken for gone.
- A difference that could not be recorded again is neither a change nor an alarm.
- The report is saved before the videos are made. A missing video, a failed cleanup or a
  post that GitHub refuses costs only itself.
- Why an emulator did not start is said (already open, no disk space).
- Checked for real: the emulator killed in the middle of a run gives a saved report with its
  videos one second later, "could not verify", and nothing left running or in the temporary
  folder. A setting and a file written in one run are gone in the next.

### The Action, made to work on GitHub's machines (2026-12-15)

Checked against the runner image's own scripts and the action versions of today; its scripts
are run in the tests with stand-in tools. **Run on GitHub** (ubuntu-latest, 26.04): both
builds, the emulator, the post and the update of the same comment work, about 5 minutes a run
for the sample app. Not yet tried there: Claude's part, which needs the token as a secret.

- Found there and nowhere else: that machine's ffmpeg (8.0.1) gives black as 16 in a grey
  picture, so every screen differed from itself. The pixels are counted in Python now.
- Its default JDK is 25: the action names the one to build with (`java-version`, 17).

- The emulator is made where the emulator tool looks (GitHub's Linux sets XDG_CONFIG_HOME,
  which only avdmanager follows), and `thennow setup` fails at once when it cannot be seen.
- The token `claude setup-token` makes is accepted (`claude.py`); an API key still is not.
- Less is installed: no JDK (the machine has them; the project's own choice stays), thennow
  in an environment of its own, Claude Code pinned and apart.
- Pull requests from forks are recorded and not posted. `pull_request_target` is refused
  unless the APKs are given. Builds run without the GitHub token and the way to Claude.
- Builds and directions are kept for the next push of the same pull request, also after a
  failed run. GitHub does not share them between pull requests.
- The media branch keeps the last run of each pull request. Only thennow's own comment is
  updated, never another's that starts with its marker.
- `examples/hello` is a two-screen app to try it on; `try-action.yml` does that on pull requests
  that touch it, and `ci.yml` runs the checks on Python 3.12.
- Found on the way: every Android run waited 90 s for a home screen that was already there
  (`dumpsys window windows` no longer names the window in front). Start of the device: 97 s
  to 5 s. With given APKs the sample app takes 94 s in all.

## V4: Team memory

- Shared cache of saved paths and noise masks, in storage the team owns
- Flake history per journey
- Gates, for example "an unexpected change needs sign-off"
- Compare the after screen with a Figma frame
- Reuse recordings as release-notes GIFs

**Exit:** a second PR on a screen the team has already recorded uses no AI and finishes in
about a minute, not counting builds.

## Not planned

See "Out of scope" in [REQUIREMENTS.md](REQUIREMENTS.md).
