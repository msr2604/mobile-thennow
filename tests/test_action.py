"""The GitHub Action's own scripts, run here as a runner would, with stand-in tools."""

import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

import pytest

ACTION = (Path(__file__).parent.parent / "action.yml").read_text(encoding="utf-8")


def script(name: str) -> str:
    """The `run: |` text of one step."""
    step = ACTION.split(f"- name: {name}\n", 1)[1].split("\n    - ", 1)[0]
    lines = step.split("run: |\n", 1)[1].split("\n")
    return "\n".join(line[8:] for line in lines if not line or line.startswith(" " * 8))


class Runner:
    def __init__(self, tmp_path: Path) -> None:
        self.temp, self.tools = tmp_path / "temp", tmp_path / "bin"
        self.temp.mkdir()
        self.tools.mkdir()
        self.output = tmp_path / "output"
        self.output.write_text("")
        self.tool("git", 'echo "${SHALLOW:-false}"')
        self.env = {"PATH": f"{self.tools}:/usr/bin:/bin", "HOME": str(tmp_path),
                    "RUNNER_TEMP": str(self.temp), "GITHUB_OUTPUT": str(self.output),
                    "GITHUB_WORKSPACE": str(tmp_path), "GITHUB_REPOSITORY": "me/app",
                    "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64", "EVENT": "pull_request",
                    "HEAD_REPO": "me/app", "PR": "7", "POST": "true", "BASE_APK": "",
                    "HEAD_APK": "", "HAS_CLAUDE": "true", "SETUP": "",
                    "BUILD_ARGS": "", "SUBDIR": "", "SCHEME": "", "PLATFORM": "android",
                    "CONTROLS": "2", "FAIL": "true", "JAVA": "17",
                    "JAVA_HOME": "/jdk/25", "JAVA_HOME_17_X64": "/jdk/17",
                    "JAVA_HOME_21_X64": "/jdk/21"}

    def tool(self, name: str, text: str, where: Path | None = None) -> None:
        path = (where or self.tools) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\n{text}\n")
        path.chmod(0o755)

    def run(self, step: str, **env: str) -> "subprocess.CompletedProcess[str]":
        return subprocess.run(["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c",
                               script(step)], env=self.env | env, capture_output=True,
                              text=True, check=False, cwd=self.temp.parent)


@pytest.fixture
def runner(tmp_path: Path) -> Runner:
    return Runner(tmp_path)


# ---- what is refused, and who may post ---------------------------------------------------------
@pytest.mark.parametrize(("env", "said"), [
    ({"RUNNER_OS": "macOS"}, "macos-latest"),               # an Intel Mac
    ({"RUNNER_ARCH": "ARM64"}, "ubuntu-latest"),            # an Arm Linux machine
    ({"RUNNER_OS": "Windows"}, "ubuntu-latest"),
    ({"RUNNER_OS": "macOS", "RUNNER_ARCH": "ARM64", "XCODE": "no"}, "no Xcode"),
    ({"RUNNER_OS": "macOS", "RUNNER_ARCH": "ARM64", "BASE_APK": "a.apk", "HEAD_APK": "b.apk",
      "XCODE": "yes"}, "base-apk and head-apk are for Android"),
    ({"PR": ""}, "pull_request events"),
    ({"BASE_APK": "a.apk"}, "both base-apk and head-apk"),
    ({"HEAD_APK": "a.apk"}, "both base-apk and head-apk"),
    ({"SHALLOW": "true"}, "fetch-depth: 0"),
    ({"EVENT": "pull_request_target"}, "without secrets"),
    # a repository that sends its secrets to forks: a stranger's build would run next to them
    ({"HEAD_REPO": "stranger/app"}, "does not build a stranger's code"),
])
def test_what_cannot_work_is_refused_before_anything_runs(runner: Runner, env: dict[str, str],
                                                          said: str) -> None:
    xcode = env.pop("XCODE", "")
    if xcode == "yes":
        runner.tool("xcodebuild", "true")
    if xcode == "no":                       # this Mac's own /usr/bin/xcodebuild is out of reach
        env["PATH"] = f"{runner.tools}:/bin"
    done = runner.run("Check the runner", **env)
    assert done.returncode == 1
    assert done.stdout.startswith("::error::")
    assert said in done.stdout


@pytest.mark.parametrize(("env", "post"), [
    ({}, "true"),
    ({"POST": "false"}, "false"),
    ({"HEAD_REPO": "stranger/app", "HAS_CLAUDE": "false"}, "false"),   # a fork cannot write
    ({"HEAD_REPO": "stranger/app", "BASE_APK": "a", "HEAD_APK": "b"}, "false"),
    ({"EVENT": "pull_request_target", "HEAD_REPO": "stranger/app", "BASE_APK": "a",
      "HEAD_APK": "b"}, "true"),                           # this event's token can
])
def test_a_fork_is_recorded_but_not_posted(runner: Runner, env: dict[str, str],
                                           post: str) -> None:
    done = runner.run("Check the runner", **env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert runner.output.read_text() == f"post={post}\nplatform=android\n"


def test_an_empty_token_is_said_and_stops_nothing(runner: Runner) -> None:
    """A secret saved without a value looks like any other in GitHub's list."""
    assert "::warning::" not in runner.run("Check the runner").stdout
    done = runner.run("Check the runner", HAS_CLAUDE="false")
    assert done.returncode == 0
    assert "::warning::claude-token is empty" in done.stdout


def test_room_is_made_only_when_short_and_only_on_githubs_machine(runner: Runner) -> None:
    text = script("Make room on GitHub's machine")
    folders = re.findall(r"(/(?:opt|usr)/[^ ;]+)", text)
    assert len(folders) == 7
    assert not [f for f in folders if re.search(r"android|java|jvm|node|python|flutter", f, re.I)]
    machine = runner.temp / "machine"
    for folder in folders[1:]:                             # the first is not on this machine
        (machine / folder[1:]).mkdir(parents=True)
    text = re.sub(r"(?<= )/(?=(?:opt|usr)/)", f"{machine}/", text)
    # `df`: some GB at the start, and 10 more after each removal
    runner.tool("sudo", 'echo "$3" >> "$RUNNER_TEMP/gone"; "$@"')
    runner.tool("df", 'n=$(cat "$RUNNER_TEMP/gone" 2>/dev/null | wc -l)\necho Filesystem\n'
                      'echo "/dev/root 1 1 $(( (START + n * 10) * 1048576 )) 88% /"')

    def gone(where: str, start: int) -> list[str]:
        ran = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", text], capture_output=True,
                             text=True, check=False,
                             env=runner.env | {"RUNNER_ENVIRONMENT": where, "START": str(start)})
        assert ran.returncode == 0, ran.stderr
        return [f for f in folders[1:] if not (machine / f[1:]).exists()]

    assert gone("self-hosted", 9) == []                    # somebody's own machine
    assert gone("github-hosted", 60) == []                 # room enough
    assert gone("github-hosted", 9) == folders[1:3]        # 9, 19, 29: and no more


@pytest.mark.parametrize(("os_", "arch", "platform"), [
    ("Linux", "X64", "android"), ("macOS", "ARM64", "ios")])
def test_the_machine_picks_the_platform(runner: Runner, os_: str, arch: str,
                                        platform: str) -> None:
    runner.tool("xcodebuild", "true")
    done = runner.run("Check the runner", RUNNER_OS=os_, RUNNER_ARCH=arch)
    assert done.returncode == 0, done.stdout
    assert f"platform={platform}" in runner.output.read_text().splitlines()


# ---- the run ----------------------------------------------------------------------
def recorded(runner: Runner, code: int, result: str = "", **env: str
             ) -> tuple[int, list[str], str, str]:
    """Run the recording step: its exit code, thennow's arguments, its output, and the way
    to Claude it was given."""
    venv = runner.temp / "thennow-venv" / "bin"
    write = f"""echo '{{"result": "{result}"}}' > "$RUNNER_TEMP/thennow.json"\n""" if result else ""
    runner.tool("thennow", 'for a in "$@"; do echo "$a"; done > "$RUNNER_TEMP/args"\n'
                           'echo "$JAVA_HOME" > "$RUNNER_TEMP/java"\n'
                           'echo "$JOURNEY_CLAUDE" > "$RUNNER_TEMP/claude"\n'
                           f"{write}exit {code}", venv)
    runner.tool("python", 'exec /usr/bin/env python3 "$@"', venv)
    done = runner.run("Record before and after", PATH=f"{runner.env['PATH']}:"
                      + os.environ["PATH"], **env)
    return (done.returncode, (runner.temp / "args").read_text().splitlines(),
            runner.output.read_text().strip(), (runner.temp / "claude").read_text().strip())


def test_the_options_reach_thennow_whole(runner: Runner) -> None:
    code, args, output, claude = recorded(
        runner, 0, "changed", SETUP="cp 'a b' c; $(touch owned)", SUBDIR="my app",
        BUILD_ARGS="-Pname=a b\n\n--offline", CONTROLS="1")
    assert code == 0
    assert args == ["run", "--pr", "7", "--trust-pr", "--platform", "android", "--controls",
                    "1", "--json", f"{runner.temp}/thennow.json",
                    "--setup", "cp 'a b' c; $(touch owned)",
                    "--subdir", "my app", "--build-arg=-Pname=a b", "--build-arg=--offline",
                    "--keep", "--fail-on-alarm"]
    assert not (runner.temp.parent / "owned").exists()     # passed on, never run by this step
    assert output == "result=changed"
    assert claude == ""


def test_given_apks_and_no_posting(runner: Runner) -> None:
    _, args, _, _ = recorded(runner, 0, "changed", BASE_APK="b.apk", HEAD_APK="h.apk",
                             POST="false", FAIL="false")
    assert args[-5:] == ["--base-apk", "b.apk", "--head-apk", "h.apk", "--no-post"]


@pytest.mark.parametrize(("env", "java"), [
    ({}, "/jdk/17"), ({"JAVA": "21"}, "/jdk/21"),
    ({"JAVA": ""}, "/jdk/25"),                             # the job's own choice
    ({"BASE_APK": "b", "HEAD_APK": "h"}, "/jdk/25"),       # nothing is built: not looked at
])
def test_the_jdk_is_named_not_the_machines_default(runner: Runner, env: dict[str, str],
                                                   java: str) -> None:
    recorded(runner, 0, "changed", **env)
    assert (runner.temp / "java").read_text().strip() == java


def test_a_jdk_the_machine_lacks_is_said(runner: Runner) -> None:
    done = runner.run("Record before and after", JAVA="19")
    assert done.returncode == 1
    assert "no JDK 19" in done.stdout


@pytest.mark.parametrize(("code", "result", "says"), [
    (3, "unexpected change", "unexpected change"), (2, "", "could not verify"),
    (0, "no visible change", "no visible change")])
def test_the_jobs_end_is_thennows(runner: Runner, code: int, result: str, says: str) -> None:
    got, _, output, _ = recorded(runner, code, result)
    assert got == code
    assert output == f"result={says}"


def test_ios_gets_its_scheme_and_no_jdk(runner: Runner) -> None:
    _, args, _, _ = recorded(runner, 0, "changed", PLATFORM="ios", SCHEME="Hello", JAVA="19")
    assert args[4:6] == ["--platform", "ios"]
    assert args[args.index("--scheme") + 1] == "Hello"
    assert (runner.temp / "java").read_text().strip() == "/jdk/25"   # not looked at


# ---- the token ----------------------------------------------------------------------
def test_the_token_reaches_claude_code_and_no_one_else(runner: Runner) -> None:
    runner.tool("claude", 'echo "$CLAUDE_CODE_OAUTH_TOKEN|$*"',
                runner.temp / "thennow-claude-code" / "node_modules" / ".bin")
    done = runner.run("Sign in Claude Code", THENNOW_CLAUDE_AUTH="tok$en 'x'")
    assert done.returncode == 0
    assert "tok" not in done.stdout + done.stderr
    auth = runner.temp / "thennow-claude-auth"
    assert auth.stat().st_mode & 0o077 == 0
    wrapper = runner.temp / "thennow-claude"
    said = subprocess.run([str(wrapper), "-p", "a b"], capture_output=True, text=True,
                          check=True, env={"PATH": "/usr/bin:/bin"}).stdout
    assert said == "tok$en 'x'|-p a b\n"
    assert recorded(runner, 0, "changed")[3] == str(wrapper)
    assert runner.output.read_text().count("tok") == 0


def test_no_input_is_pasted_into_a_script() -> None:
    """A value pasted in with ${{ }} is code; one passed in the environment is text."""
    for body in re.findall(r"run: \|\n((?: {8}[^\n]*\n|\n)+)", ACTION):
        assert "${{" not in body
    for line in re.findall(r"run: (?!\|)([^\n]*)", ACTION):
        assert "${{" not in line


def test_every_option_is_in_the_guide() -> None:
    guide = (Path(__file__).parent.parent / "docs/use/github-actions.md").read_text("utf-8")
    inputs = re.findall(r"^  ([a-z-]+):$", ACTION.split("inputs:")[1].split("outputs:")[0], re.M)
    assert len(inputs) == 12
    for name in inputs:
        assert f"`{name}`" in guide, name


# ---- what the action installs ----------------------------------------------------------------
ROOT = Path(__file__).parent.parent


def test_every_install_is_an_exact_version_with_a_checksum() -> None:
    """What the action installs runs next to the repository's tokens."""
    wanted = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    names = {re.split(r"[<>=!~ ]", dep, maxsplit=1)[0] for dep in wanted} | {"setuptools"}
    locked = (ROOT / "action-deps" / "requirements.txt").read_text()
    pins = dict(re.findall(r"^([\w.-]+)==(\S+) \\$", locked, re.M))
    assert set(pins) >= names, "run `make lock`"
    for name in pins:
        assert re.search(rf"^{re.escape(name)}==.*\n    --hash=sha256:[0-9a-f]{{64}}", locked, re.M)
    assert "--require-hashes" in ACTION
    assert "--no-build-isolation" in ACTION               # nothing fetched to build thennow
    lock = json.loads((ROOT / "action-deps" / "package-lock.json").read_text())
    asked = json.loads((ROOT / "action-deps" / "package.json").read_text())["dependencies"]
    for name, version in asked.items():
        assert lock["packages"][f"node_modules/{name}"]["version"] == version
    assert all("integrity" in entry for where, entry in lock["packages"].items() if where)
    assert "npm ci" in ACTION
    assert "npm install" not in ACTION


def test_python_never_imports_from_the_pull_requests_folder() -> None:
    """The steps run in the checkout: without -I a venv.py or json.py there would be run."""
    calls = re.findall(r'(?:"\$PYTHON"|bin/python") (\S+)', ACTION)
    assert len(calls) == 4
    assert set(calls) == {"-I"}


def test_the_actions_it_uses_are_pinned_to_a_commit() -> None:
    used = re.findall(r"uses: (\S+)", ACTION)
    assert used
    assert [u for u in used if not re.search(r"@[0-9a-f]{40}$", u)] == []
