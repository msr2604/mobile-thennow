"""`thennow setup` and APKs built elsewhere: no device, no downloads."""

import shutil
import stat
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from mobile_screen_graph import SetupError

from thennow import apps, setup
from thennow.build import gradle
from thennow.cli import main
from thennow.run import Recorder, Run
from thennow.setup import AVD, Machine, image, plan


def record(ran: list[list[str]], code: int) -> Callable[[Sequence[str]], int]:
    def run(cmd: Sequence[str]) -> int:
        ran.append(list(cmd))
        return code
    return run


READY = {"ffmpeg", "gh", "java", "brew", "sdkmanager", "avdmanager"}


def parts(arm: bool) -> set[str]:
    return {"platform-tools", "emulator", image(arm)}


def test_a_ready_machine_needs_nothing() -> None:
    m = Machine("Darwin", True, Path("/sdk"), READY, parts(True), ["Pixel"])
    assert plan(m) == ([], [])


def test_a_new_mac_gets_tools_from_homebrew_and_the_rest_from_sdkmanager() -> None:
    steps, problems = plan(Machine("Darwin", True, None, {"brew"}))
    assert not problems
    cmds = [s.cmd for s in steps]
    assert cmds.pop(0) == ("brew", "install", "ffmpeg", "gh")
    assert cmds[0] == ("brew", "install", "--cask", "temurin@17")
    assert cmds[1] == ("brew", "install", "--cask", "android-commandlinetools")
    sdk = Path.home() / "Library/Android/sdk"
    assert cmds[2] == ("sdkmanager", f"--sdk_root={sdk}", "platform-tools", "emulator",
                       "system-images;android-34;google_apis;arm64-v8a")
    assert cmds[3][:5] == ("avdmanager", "create", "avd", "-n", AVD)


def test_a_mac_without_homebrew_is_told_where_to_get_it() -> None:
    _, problems = plan(Machine("Darwin", False, None, set()))
    assert any("brew.sh" in p for p in problems)


def test_a_ci_runner_with_an_sdk_only_needs_the_image_and_an_emulator() -> None:
    have = {"ffmpeg", "gh", "java", "sdkmanager", "avdmanager"}
    steps, problems = plan(Machine("Linux", False, Path("/sdk"), have,
                                   {"platform-tools", "emulator"}))
    assert not problems
    assert [s.cmd[0] for s in steps] == ["sdkmanager", "avdmanager"]
    assert steps[0].cmd[-1].endswith("x86_64")


def test_an_existing_emulator_is_used_so_no_image_or_sdkmanager_is_installed() -> None:
    have = {"ffmpeg", "gh", "java", "brew"}
    steps, _ = plan(Machine("Darwin", True, Path("/sdk"), have,
                            {"platform-tools", "emulator"}, ["Medium_Phone"]))
    assert steps == []


def test_linux_says_when_the_emulator_cannot_use_kvm() -> None:
    m = Machine("Linux", False, Path("/sdk"), READY, parts(False), ["x"], kvm=False)
    assert any("kvm" in p for p in plan(m)[1])


def test_setup_asks_first_and_changes_nothing_on_no(monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(setup, "look", lambda: Machine("Darwin", True, None, {"brew"}))
    ran: list[list[str]] = []
    code = setup.main(ask=lambda _q: "n", runner=record(ran, 0))
    assert code == 1
    assert ran == []
    assert "Nothing was changed" in capsys.readouterr().out


def test_setup_runs_every_step_on_yes_and_stops_at_a_failure(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup, "look", lambda: Machine("Darwin", True, None, {"brew"}))
    ran: list[list[str]] = []
    assert setup.main(yes=True, runner=record(ran, 0), seen=lambda: [AVD]) == 0
    assert len(ran) == 5
    ran.clear()
    assert setup.main(yes=True, runner=record(ran, 1)) == 1
    assert len(ran) == 1


def test_an_emulator_that_was_made_out_of_sight_is_not_called_done(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(setup, "look", lambda: Machine("Linux", False, Path("/sdk"), READY,
                                                       parts(False)))
    assert setup.main(yes=True, runner=record([], 0), seen=lambda: []) == 1
    said = capsys.readouterr()
    assert "does not see it: set ANDROID_AVD_HOME" in said.err
    assert "Done" not in said.out


def test_the_emulator_is_made_where_the_emulator_tool_looks(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub's Linux machines set XDG_CONFIG_HOME, which only avdmanager follows."""
    tool = tmp_path / "avdmanager"
    tool.write_text(f'#!/bin/sh\nread answer; echo "$ANDROID_AVD_HOME $answer" > {tmp_path}/got\n')
    tool.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.delenv("ANDROID_AVD_HOME", raising=False)
    assert setup._run([str(tool)], tmp_path) == 0
    assert (tmp_path / "got").read_text() == f"{tmp_path}/.android/avd no\n"
    assert (tmp_path / ".android/avd").is_dir()
    monkeypatch.setenv("ANDROID_AVD_HOME", str(tmp_path / "mine"))      # the user's word wins
    setup._run([str(tool)], tmp_path)
    assert (tmp_path / "got").read_text().startswith(str(tmp_path / "mine"))


def test_a_new_emulator_asks_for_little_storage(tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANDROID_AVD_HOME", str(tmp_path))
    monkeypatch.setattr(setup, "look", lambda: Machine("Linux", False, Path("/sdk"), READY,
                                                       parts(False)))
    config = tmp_path / f"{AVD}.avd" / "config.ini"
    config.parent.mkdir()
    config.write_text("hw.ramSize=2G\ndisk.dataPartition.size = 6442450944\n")
    assert setup.main(yes=True, runner=record([], 0), seen=lambda: [AVD]) == 0
    assert config.read_text() == f"hw.ramSize=2G\ndisk.dataPartition.size={setup.DISK}\n"
    setup.shrink(tmp_path / "none.ini")                    # made elsewhere: left alone


def test_an_emulator_that_is_already_there_is_left_as_it_is(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANDROID_AVD_HOME", str(tmp_path))
    monkeypatch.setattr(setup, "look", lambda: Machine("Linux", False, Path("/sdk"), READY, {
        "emulator"}, [AVD]))
    config = tmp_path / f"{AVD}.avd" / "config.ini"
    config.parent.mkdir()
    config.write_text("disk.dataPartition.size=6G\n")
    assert setup.main(yes=True, runner=record([], 0)) == 0
    assert config.read_text() == "disk.dataPartition.size=6G\n"


def test_a_java_command_without_a_jdk_is_not_a_jdk(tmp_path: Path,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """macOS always has a `java` that only offers to install one."""
    monkeypatch.delenv("JAVA_HOME", raising=False)
    monkeypatch.setattr(gradle, "_MAC_JAVA", str(tmp_path / "none"))
    java = tmp_path / "jdk/bin/java"
    java.parent.mkdir(parents=True)
    java.write_text("")
    monkeypatch.setattr(shutil, "which", lambda _n: str(java))
    with pytest.raises(SetupError, match="no JDK"):
        gradle.java_home()
    monkeypatch.setattr(setup, "java_home", gradle.java_home)
    monkeypatch.setattr(setup, "tool", lambda _n: None)
    assert "java" not in setup.look().have
    (java.parent / "javac").write_text("")                # Linux, with a real one
    assert gradle.java_home() == str(java.parent.parent)
    assert "java" in setup.look().have


# ---- APKs built elsewhere --------------------------------------------------------------------
def fake_aapt2(sdk: Path, package: str) -> None:
    tool = sdk / "build-tools" / "35.0.0" / "aapt2"
    tool.parent.mkdir(parents=True)
    tool.write_text(f"#!/bin/sh\necho \"package: name='{package}' versionCode='1'\"\n")
    tool.chmod(tool.stat().st_mode | stat.S_IEXEC)


def test_the_package_is_read_from_a_built_apk(tmp_path: Path) -> None:
    fake_aapt2(tmp_path, "com.example.app")
    assert gradle.package_of(tmp_path / "app.apk", tmp_path) == "com.example.app"


def test_no_aapt2_says_how_to_get_it(tmp_path: Path) -> None:
    with pytest.raises(SetupError, match="build-tools"):
        gradle.package_of(tmp_path / "app.apk", tmp_path)


def test_one_apk_without_the_other_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["run", "--diff", "a..b", "--base-apk", "base.apk"])
    assert code == 2
    assert "both --base-apk and --head-apk" in capsys.readouterr().err


def test_given_apks_are_used_as_they_are_and_must_be_one_app(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sdk = tmp_path / "sdk"
    fake_aapt2(sdk, "com.example.app")
    base, head = tmp_path / "base.apk", tmp_path / "head.apk"
    base.write_bytes(b"x")
    head.write_bytes(b"y")
    rec = Recorder(tmp_path / "home", tmp_path, apks=(base, head))
    monkeypatch.setattr(rec.ws, "checkout", lambda commit: tmp_path)
    run = Run("id", str(tmp_path), "b" * 40, "h" * 40, "android", "compose")
    monkeypatch.setattr(apps, "sdk_root", lambda: sdk)
    kind = apps.kind("android", "compose", "", tmp_path)
    assert rec._given(run, kind, ("base", "head")) == [base, head]
    assert (run.app, run.variant) == ("com.example.app", "given")
    calls = iter(["com.base.app", "com.head.app"])
    monkeypatch.setattr(gradle, "package_of", lambda _a, _s: next(calls))
    with pytest.raises(SetupError, match="different apps"):
        rec._given(run, kind, ("base", "head"))
