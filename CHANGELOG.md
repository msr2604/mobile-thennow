# Changelog

## 1.2.0 (2026-12-31)

- When the explorer says it has reached a screen, a second look checks it: one more model call, which sees the screenshot and the screen's code but not the way there. Only a clear yes counts. Before, a wrong "done" was recorded, compared, and saved for later runs. Paths saved by older versions are checked the first time they are used.
- A control screen whose saved path is broken is reported as not reached. It no longer starts a search with the model.
- New result: **change not in view**. The right screen was reached and looks the same, but the part the change touches was not in the picture. The search first tries to bring it into view. On a saved path the picture is checked again in every run, with one model call for each screen. A screen the app opens on is not checked this way yet.
- Sample data: `thennow state` saves an app's files from an emulator or simulator, and `--state` puts them back before every recording, so lists are not empty.
- Taps that accept terms, grant access, sign up, buy or send are now refused in code, for the model's taps and for saved paths. Some screens behind such a button are now reported as not reached. Only English words are known.
- A screen where only one part keeps moving is compared without that part. Before, the whole screen was not compared.
- Scrolls stop at the same place every time, so scrolled screens can be compared. A small message box that appears late is closed once.
- A pull request merged by rebasing is compared with the commit before its first one, not with its own second-last commit.
- More projects build without flags: app modules named through a version catalog, variants the build file does not show, one APK per processor type, Xcode projects in deeper folders, more schemes, iPhone apps with a watch app or an App Clip, and Flutter versions set at the top of the repository.
- A failed build leaves a report that says so.
- `--avd` also names the simulator for iOS.
- On GitHub's Macs the iPhone simulator can take more than 4 minutes to start. thennow now waits up to 10 before it gives up.
- The GitHub Action is safer: Python no longer picks up files from the pull request's folder, and the actions it uses are pinned to exact commits.

## 1.1.2 (2026-12-19)

- A screen that shows a loading spinner is given up to 20 more seconds to finish loading before thennow calls it "moving". Apps that fetch their first data on launch (Now in Android's For you screen, for example) were reported as "not compared" instead of being compared.

## 1.1.1 (2026-12-19)

No change to how thennow works. The Action is named `mobile-thennow`, so it can be listed on the GitHub Marketplace. Workflows keep using `msr2604/mobile-thennow@v1`.

## 1.1.0 (2026-12-19)

- The GitHub Action records iOS apps too: use `runs-on: macos-latest`. New input `scheme`.
- `examples/hello-ios`: the sample café app for iOS.

## 1.0.2 (2026-12-19)

No change to how thennow works. This release is saved on Zenodo, which gives thennow a DOI for citing it.

## 1.0.1 (2026-12-18)

No change to how thennow works.

- The README's pictures and links now work on the PyPI page too.
- NOTICE says that the GitHub Action downloads Claude Code, which has its own terms.
- Python 3.15 is listed as supported.

## 1.0.0 (2026-12-18)

The first release.

- Finds the screens a pull request touches, in Jetpack Compose, Android Views, SwiftUI,
  UIKit, React Native and Flutter apps. Kotlin, Java, Swift, Objective-C, Dart and
  JavaScript are read, and so are Android resources, storyboards and xib files. Claude
  reads the change too, and the two answers are put together.
- Builds the app before and after, and records each screen on its own hidden Android
  emulator or iOS simulator. The way to a screen is found once and then replayed.
- Compares the pictures. What changes by itself (a clock, a feed) is left out, a change
  must show twice, and screens the change should not touch are replayed as an alarm.
- Writes one comment on the pull request, or a local page. It says "no visible change"
  only for screens it compared, and lists what it could not check.
- Runs as a GitHub Action (Android), or on a Mac (Android and iOS). `thennow verify` lets
  a coding agent check its own work.
