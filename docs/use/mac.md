# thennow on your Mac

Run thennow on your own Mac before you open a pull request, or when you have no CI.
Android and iOS. (Linux works too, for Android.)

## 1. Install

You need Python 3.12 or newer (`python3 --version`; `brew install python@3.12` if older).

```bash
pipx install mobile-thennow      # or: uv tool install mobile-thennow
thennow setup
```

(Or straight from the source: `pipx install git+https://github.com/msr2604/mobile-thennow`.)

`thennow setup` shows what it will install, and asks first:

- ffmpeg, the GitHub CLI and a JDK 17 (with Homebrew)
- Google's Android tools, the emulator and one Android image (about 1.5 GB)
- one emulator named `thennow`

It skips what you already have. If you use Android Studio, it uses your SDK.

## 2. Sign in once

```bash
gh auth login            # to read and comment on your pull requests
claude auth login        # Claude reads the change and finds the screens
```

thennow uses your Claude plan through Claude Code. It never uses an API key.

## 3. Check

```bash
thennow doctor
```

Every line should say `ok`. A line that says `MISSING` also says how to fix it.

## 4. Run it

```bash
cd my-app
thennow run --diff main..my-branch --no-post   # a local page, nothing is posted
thennow run --pr 123                           # record and comment on pull request 123
```

The first run takes 10 to 20 minutes, mostly building the app twice. When it ends you see:

```text
  Saved: changed
  Home [control]: no visible change
report: /Users/you/.thennow/runs/20261218-101500-3a04ef5/report.html
result: changed
```

Open the report in a browser. It has the videos and the pictures.

The next run is faster: builds and the taps to each screen are kept in `~/.thennow`.

## If it guesses wrong

thennow guesses which app to build. You can name it:

| Flag | For |
|---|---|
| `--module :phone` | the Android app module |
| `--variant prodDebug` | the Android build variant, or the Flutter flavor |
| `--scheme MyApp` | the iOS scheme, or the Flutter flavor |
| `--subdir apps/mobile` | an app that is not at the top of the repository |
| `--setup "make deps"` | a command to run before each build, in thennow's clean copy |
| `--base-apk a.apk --head-apk b.apk` | apps you already built: then nothing is built |
| `--state my-data` | sample data for the app, saved with `thennow state` (below) |

An Expo app has no `android` folder until it is made:
`--setup "npm ci && npx expo prebuild --platform android --no-install"`.

## If the app starts empty

A fresh install has empty lists, and many changes show only with something in them. Fill the
app once on an emulator or simulator, with invented content, then save its files:

```
thennow state my-data --device emulator-5554 --app com.example --about "three notes"
```

For iOS add `--platform ios` and give the simulator's UDID. Then add `--state my-data` to your
run: both builds start from it. Save it with the older build, into a new folder.

## Good to know

- 🛟 thennow starts its own hidden emulator. It never touches a phone on the cable or an
  emulator you have open.
- 🧳 It builds in its own copy of your repository. Your checkout is never changed. A file
  that is not in git (such as `google-services.json`) has to be copied in with `--setup`.
- 🍴 A pull request from a fork is not built unless you add `--trust-pr`: building runs
  its code on your Mac, as you. Read it first.
- 🐢 On a slow machine, `THENNOW_SLOW=2 thennow run ...` doubles every wait.
- 🧹 `thennow clean` removes old runs. `thennow clean --all` removes everything it keeps.

iOS app? See [iOS](ios.md). Stuck? See [Troubleshooting](troubleshooting.md).
