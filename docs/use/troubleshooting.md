# Troubleshooting

Start here: on a Mac, run `thennow doctor`. On GitHub, open the job's log and download the
`thennow-report-<job>` artifact. It holds `report.json` and the build logs.

## The Claude token

| You see | Do this |
|---|---|
| ⚠️ `claude-token is empty` | The secret is missing, has another name, or was saved with no value. Its name must be `CLAUDE_CODE_OAUTH_TOKEN`. Pull requests from forks never get secrets |
| ⚠️ `Claude did not read this change (... token is not valid ...)` | The token was cut when it was pasted. Save it again: `pbpaste \| tr -d '[:space:]' \| gh secret set CLAUDE_CODE_OAUTH_TOKEN` |
| `Claude did not read this change (not signed in)` on a Mac | `claude auth login` |

## The build

| You see | Do this |
|---|---|
| The build fails on a missing file (`google-services.json`, `.env`, a key store) | thennow builds in a clean copy that holds only what is in git. Copy the file in with `setup` / `--setup` |
| The build works for you but not for thennow | Look at `build-base.log` or `build-head.log` in the run's folder or the artifact |
| It builds the wrong app, flavor or scheme | `--module`, `--variant`, `--scheme` (see [Mac](mac.md)) |
| `this machine has no JDK 21` | Add `actions/setup-java` before thennow and set `java-version: ""` |
| `check out the full history first` | `fetch-depth: 0` on `actions/checkout` |
| `no Android or iOS app was found` | Give `subdir` / `--subdir` with the app's folder |

## The result

| The comment says | Why, and what you can do |
|---|---|
| **could not reach** a screen | thennow did not find the way to it. Show it once: `thennow path --app com.example --screen SettingsScreen --tap "Settings"`. The way is saved for later runs |
| **change not in view** | The screen looks the same, but the part the change touches was not in the picture. It may need content: see [sample data](mac.md#if-the-app-starts-empty) |
| **needs sign-in** | The screen is behind a login. thennow never signs in. Nothing to do |
| **not compared**: the screen kept moving | An animation that never stops, or a screen that is still loading. Try `THENNOW_SLOW=2` |
| **not compared**: most of the screen changes by itself | A live feed, a video or an ad fills the screen, so pictures cannot be compared |
| **the app is not on screen** | The app closed or crashed at that step, twice: thennow records once more before it says this. If it says so only for the changed app, the pull request broke it |
| **N more screens past the limit of 5** | Only 5 screens are recorded for one pull request. Split the change, or accept the ⚠️ |
| **changed code thennow could not read** | C or C++, or native code inside a React Native or Flutter app. thennow cannot tell which screens it reaches |
| **changed files outside the app's folder** | You use `subdir`, and the change is elsewhere in the repository. The app may use it, so thennow does not say "no change" |
| A screen is **changed** but looks the same to you | Look at the two pictures side by side: thennow sees small and faint changes, such as a colour a shade darker. If it really is the same, please open an issue with the run's report |

## On a Mac

| You see | Do this |
|---|---|
| `another thennow run is using this repository's copy` | One run at a time for each repository. Wait, or see `thennow status` |
| The emulator does not start | `thennow doctor`, then `thennow setup`. A Mac needs about 8 GB of free disk for it |
| It is slow, or screens are recorded half loaded | `THENNOW_SLOW=2 thennow run ...` doubles every wait |
| The disk is full | `thennow clean` removes runs older than 7 days. `thennow clean --all` removes builds and saved ways too |
| `pull request #7 comes from a fork` | Read the pull request, then add `--trust-pr`, or pass APKs you built yourself |
| `there is no commit, branch or tag named ...` | `git fetch` first, or check the name |

## Where things are

- `~/.thennow/runs/<run>/`: each run's `report.json`, `report.html`, videos and build logs
- `~/.thennow/cache/`: builds, and the saved ways to screens (`thennow path` lists them)
- On GitHub: the `thennow-media` branch holds the videos of the last run of each pull request

Still stuck? Open an issue with the run's `report.json`.
