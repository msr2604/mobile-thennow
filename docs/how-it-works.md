# How thennow works

```mermaid
flowchart TD
    A["📝 A pull request, or two commits"] --> B
    subgraph find ["1 · Find the screens"]
        B["thennow walks the code:<br>changed code → who uses it → a screen"]
        C["🤖 Claude reads the change:<br>screens, and the taps to reach them"]
        B --> D["The two lists are put together"]
        C --> D
    end
    D --> E["2 · Build the app twice:<br>before and after"]
    E --> F
    subgraph record ["3 · Record"]
        F["Start a hidden emulator"] --> G["Tap the way to each screen<br>on the old build, then the new one"]
    end
    G --> H["4 · Compare the pictures,<br>leave out what moves by itself"]
    H --> I["5 · One comment on the pull request,<br>or a local page"]
```

## 1. Find the screens

Two readers look at the change, because each one misses things the other finds.

- **The finder** is plain code. It sorts the changed files, then walks from each changed
  piece of code to the code that uses it, until it reaches a screen. It is fast and gives
  the same answer every time, but it does not understand what the code means.
- **Claude** reads the diff and may read the files around it. It names the screens a user
  would see change, and the taps that lead to each one.

A screen that either one names is recorded, up to 5. "No screen changes" needs both to
agree. If the finder could not read part of the change (C++, or native code inside a
React Native or Flutter app), thennow says "could not check" for that part.

## 2. Build twice

thennow copies your repository into `~/.thennow` and builds there: once at the commit the
branch started from, once with the change. Your own checkout is never touched. Builds are
kept, so the next run of the same commit builds nothing.

## 3. Record

thennow starts its own emulator or simulator, with no window. For each screen:

1. If an earlier run saved the way to it, the same taps are replayed. No AI is needed.
2. If not, Claude looks at what is on screen and picks one thing to tap at a time. A way
   that works is saved.

Each screen is recorded on the old build and on the new one, with the same taps. Taps
name a button by its words, never by its position, so they work on both builds.

thennow never signs in, never types a password, and never buys or sends anything. Taps with
words such as "I agree", "Allow", "Buy" or "Send" are refused in code, in English.

## 4. Compare

After every tap, thennow waits for the screen to stop moving and takes a picture. Then it
compares the pictures of the two builds.

- **Things that change by themselves** (a clock, a feed, an ad) would look like a change.
  So the old build is recorded twice. What differs between those two recordings is left
  out. The comment says how much of a screen was left out.
- **A change must show twice.** A screen that looks different is recorded again on both
  builds before thennow calls it "changed".
- **Control screens.** thennow also replays up to 2 screens the change should *not*
  touch. If one of them looks different, that is the 🚨 "unexpected change" alarm.

## 5. Tell

One comment on the pull request, edited in place on later pushes. The videos go to a
`thennow-media` branch of your repository, so no server is needed.

## The one rule

thennow would rather say "I could not check" than be wrong. It says "no visible change"
only when every screen the change reaches was compared and matched. A screen it could not
reach, a screen that kept moving, code it could not read: each is listed with its reason.

## What it cannot see

- Screens behind a login.
- The status bar at the top of the screen. Its clock and icons change by themselves.
- A change smaller than about 16 by 16 pixels, or a colour that moves by a hair in a small
  spot. Whole areas that shift colour a little are seen.
- A thin upright line, like a blinking text cursor. It is left out, so a new line that
  thin and under 160 pixels tall is missed too.
- Sound, haptics, speed and what a screen reader says.
- More than 5 screens in one pull request.

## For contributors

How the code is laid out, and how to run the tests: [CONTRIBUTING.md](../CONTRIBUTING.md).
