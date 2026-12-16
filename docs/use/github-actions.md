# thennow on GitHub Actions

Every pull request gets one comment with before and after videos of the screens it
changes. Android, on GitHub's own Linux machines. Nothing to install.

## What the comment shows

- **A screen changed:** two pictures side by side, before and after, with a before/after
  video folded underneath.
- **A screen looks the same:** only a video of the app after the PR.
- **Every screen the PR reaches looks the same:** "✅ No visible change".
- **The PR touches no screen:** "✅ No UI or experience change expected", with a video of
  the app after the PR. This comes from reading the code; nothing is compared.
- **thennow could not check something:** it says so and lists what and why, and never
  shows a ✅. Examples: a screen it could not reach, a screen behind sign-in, more than 5
  screens in one PR, or changed code it cannot read (Java, Objective-C, native code in a
  React Native or Flutter app).

## 1. Add the workflow

Save this as `.github/workflows/thennow.yml`:

```yaml
name: thennow
on: pull_request

permissions:
  contents: write        # the videos are pushed to a thennow-media branch
  pull-requests: write   # for the comment

jobs:
  screens:
    runs-on: ubuntu-latest
    timeout-minutes: 60
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0             # thennow compares the PR with its base
      - uses: msr2604/mobile-thennow@v1
        with:
          claude-token: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
```

thennow builds both versions of the app itself (Gradle, Flutter or React Native), with JDK 17.
For another one, set `java-version: 21`. For Flutter, add a Flutter setup step with your version before it.

It builds in its own clean copy of the repository. A file that is not in git, such as
`google-services.json`, must be put there with `setup`:

```yaml
          setup: cp "$GITHUB_WORKSPACE/app/google-services.json" app/
```

## 2. Faster: give it the APKs you already build

If your CI already builds the app, pass the two APKs. thennow then builds nothing, so it
needs no JDK, no Flutter and no build flags. The base APK is the app as it was where the
pull request's branch left the base branch.

```yaml
      - uses: msr2604/mobile-thennow@v1
        with:
          base-apk: base/app-debug.apk
          head-apk: head/app-debug.apk
          claude-token: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
```

## 3. The AI token

Claude reads each change to plan which screens to record and what to tap, and finds its way
where the plan does not hold. It needs a Claude Code token:

1. On your laptop: `claude setup-token`
2. In the repo: Settings > Secrets and variables > Actions > New secret,
   name `CLAUDE_CODE_OAUTH_TOKEN`. Paste it as one line.

Claude can only read the source (no commands, no other files) and choose taps in the app.

Without the token thennow still runs, with less: it names screens by walking the code, and
reaches only the first screen and screens it has directions for. It then never says "no UI
change", because nobody read the change.

## What it costs

- Public repos: free.
- Private repos: GitHub's monthly free minutes, then about 1 cent a minute on Linux.
- A run takes about 2 minutes to set up, two builds of your app, and then about 2 minutes a
  screen (measured on a Mac; on GitHub only with a tiny sample app so far). The next push to the same pull request is faster: its base
  build and its directions are kept.
- The AI uses your Claude plan: one call to read the change, then a few for each screen, and
  never more than 40 a run.

## Options

| Input | Default | What it does |
|---|---|---|
| `base-apk`, `head-apk` | empty | APKs built by an earlier step; then nothing is built |
| `setup` | empty | a command that prepares thennow's clean copy for building |
| `build-args` | empty | more build arguments, one per line |
| `java-version` | `17` | the JDK to build with; empty: the job's own `JAVA_HOME` |
| `subdir` | empty | where the app sits, if not at the top |
| `claude-token` | empty | lets Claude read the change and find screens |
| `controls` | `2` | screens the PR should not touch, replayed as an alarm |
| `fail-on-alarm` | `true` | fail the job when one of those screens changed |
| `post` | `true` | post the comment; `false` keeps the report as an artifact only |
| `github-token` | the job's token | reads the pull request, pushes the videos, comments |

The output `result` is one of:

- `changed`: a screen changed (or is new).
- `no visible change`: every screen the PR reaches was compared and looks the same.
- `no screen affected`: the PR touches no screen.
- `unexpected change`: a screen the PR should not touch changed.
- `could not verify`: something could not be checked. The job stays green.

The full report is always kept as the `thennow-report-<job>` artifact, for 7 days.

## Good to know

- Your app must work signed out: thennow never signs in.
- GitHub's machine has little free disk. When there are less than 25 GB, thennow removes tools
  a mobile build does not use (CodeQL, Haskell, Swift, .NET, PowerShell, Azure's). If a later
  step of the same job needs one of them, run it in a job of its own.
- At most 5 screens of one pull request are recorded. The others are named.
- Pull requests from forks get a read-only token and no secrets: they are recorded without
  Claude and without a comment, and the report is an artifact.
- The videos are on a `thennow-media` branch of your repository, the last run of each pull
  request.

## Who can see the tokens

A build runs the pull request's code. thennow starts it without its own GitHub token and
without the way to Claude, but any code in the same job runs as the same user and can look
for them. So:

- With `on: pull_request`, as above, this is safe: a pull request from a fork gets no secrets,
  and whoever can push a branch to your repository can already use them.
- `on: pull_request_target` gives a stranger's pull request your secrets. thennow then refuses
  to build. Build the two APKs in a job without secrets and pass them to a second job.
