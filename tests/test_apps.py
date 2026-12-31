"""Every kind of app goes through the same recorder; what differs is in apps.py only."""

import re
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from journey_core.errors import ConfigError
from journey_core.screen import Element, Observation
from mobile_screen_graph import SetupError

from thennow import apps, builds, journeys, run, session, verdict, videos, ways
from thennow import slow as waits
from thennow.build import flutter, gradle, rn, xcode
from thennow.device import ios
from thennow.options import Options
from thennow.reach import Runner, loading
from thennow.run import Recorder
from thennow.session import Session
from thennow.verdict import Run
from thennow.workspace import Workspace


@pytest.fixture(autouse=True)
def sdk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(apps, "sdk_root", lambda: tmp_path / "sdk")


def test_the_recorder_never_asks_which_platform_or_toolkit_it_has() -> None:
    for module in (run, session, ways, builds, journeys, videos, verdict):
        source = Path(module.__file__).read_text(encoding="utf-8")
        code = re.sub(r'""".*?"""|#[^\n]*', "", source, flags=re.DOTALL)
        named = re.findall(r"(?i)\b(?:ios|android|flutter|react.?native|gradle|xcode)\b", code)
        assert named == [], module.__name__


@pytest.mark.parametrize(("platform", "framework", "kind"), [
    ("android", "native-compose", apps.Android), ("android", "native-views", apps.Android),
    ("android", "react-native", apps.AndroidReactNative),
    ("android", "flutter", apps.AndroidFlutter),
    ("ios", "swiftui", apps.Ios), ("ios", "uikit", apps.Ios),
    ("ios", "react-native", apps.IosReactNative), ("ios", "flutter", apps.IosFlutter),
])
def test_each_toolkit_has_a_kind(tmp_path: Path, platform: str, framework: str,
                                 kind: type[apps.Kind]) -> None:
    got = apps.kind(platform, framework, "", tmp_path)
    assert type(got) is kind
    assert got.ext == (".app" if platform == "ios" else ".apk")


def test_no_sdk_says_what_to_do(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(apps, "sdk_root", lambda: None)
    with pytest.raises(SetupError, match="thennow setup"):
        apps.kind("android", "flutter", "", tmp_path)


def test_react_native_installs_first_and_bundles_into_the_kept_copy(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    did: list[str] = []

    def step(name: str, seconds: float) -> object:
        def go(root: Path, *rest: object) -> float:
            did.append(f"{name} {Path(str(rest[0])).name}")
            return seconds
        return go

    monkeypatch.setattr(rn, "prepare", step("js", 5.0))
    monkeypatch.setattr(rn, "prepare_ios", step("pods", 7.0))
    monkeypatch.setattr(rn, "bundle_ios", step("bundle", 1.0))
    monkeypatch.setattr(rn, "android_root", lambda root: root / "android")
    monkeypatch.setattr(rn, "ios_root", lambda root: root / "ios")
    monkeypatch.setattr(gradle, "app_module", lambda root: f":{root.name}")
    monkeypatch.setattr(gradle, "variant", lambda _r, _m: "debug")
    monkeypatch.setattr(gradle, "build", lambda root, module, name, *_a, **_k: gradle.Apk(
        root / "a.apk", f"pkg{module}", name, 10.0))
    monkeypatch.setattr(xcode, "build", lambda root, *_a, **_k: xcode.App(
        root / "A.app", "bundle", "App", 20.0))
    log = tmp_path / "build-head.log"
    built = apps.kind("android", "react-native", "", tmp_path).build(tmp_path, log, [])
    assert (built.app, built.variant, built.seconds) == ("pkg:android", "debug", 15.0)
    assert built.finish is None
    built = apps.kind("ios", "react-native", "", tmp_path).build(tmp_path, log, [])
    assert (built.path, built.variant, built.seconds) == (tmp_path / "ios/A.app", "App Debug",
                                                          27.0)
    assert did == ["js js-head.log", "pods js-head.log"]
    assert built.finish is not None
    built.finish(tmp_path / "Kept.app")
    assert did[-1] == "bundle Kept.app"


# ---- one build flow ---------------------------------------------------------------------------
class FakeKind(apps.Kind):
    slot, ext = "fake", ".apk"

    def __init__(self, finish_fails: bool = False) -> None:
        self.built: list[str] = []
        self.finish_fails = finish_fails

    def env(self, root: Path) -> dict[str, str]:
        return {"WHO": "kind"}

    def build(self, root: Path, log: Path, args: Sequence[str]) -> apps.Built:
        commit = (root / "commit").read_text()
        self.built.append(commit)
        path = root / "out.apk"
        path.write_text(commit)
        return apps.Built(path, "pkg", "debug", 3.0, self._finish)

    def _finish(self, kept: Path) -> float:
        if self.finish_fails:
            raise SetupError("no bundle")
        kept.write_text(kept.read_text() + " finished")
        return 0.0


def recorder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setup: str = "") -> Recorder:
    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None,
                   options=Options(setup=setup))

    def checkout(commit: str) -> Path:
        rec.ws.src.mkdir(parents=True, exist_ok=True)
        (rec.ws.src / "commit").write_text(commit)
        return rec.ws.src

    monkeypatch.setattr(rec.ws, "checkout", checkout)
    return rec


def test_both_versions_are_built_once_and_then_kept(tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    rec = recorder(tmp_path, monkeypatch, setup='echo "$WHO" >> ran')
    run_ = Run("r", "/app", "base", "head", "x", "y")
    kind = FakeKind()
    paths = rec.builds.get(run_, kind, "", tmp_path)
    assert [p.read_text() for p in paths] == ["base finished", "head finished"]
    assert (run_.app, run_.variant) == ("pkg", "debug")
    assert (rec.ws.src / "ran").read_text() == "kind\nkind\n"       # setup, with the kind's env
    rec.ws.checkout("other")                                       # another run used the copy
    assert rec.builds.get(run_, kind, "", tmp_path) == paths
    assert kind.built == ["base", "head"]                          # nothing built again
    assert (rec.ws.src / "ran").read_text() == "kind\nkind\n"       # nor set up
    # the explorer reads words from the copy, so it must hold head even when all was kept
    assert (rec.ws.src / "commit").read_text() == "head"


def test_a_build_whose_last_step_failed_is_not_kept(tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    rec = recorder(tmp_path, monkeypatch)
    run_ = Run("r", "/app", "base", "head", "x", "y")
    with pytest.raises(SetupError, match="no bundle"):
        rec.builds.get(run_, FakeKind(finish_fails=True), "", tmp_path, ("base",))
    assert rec.ws.cached("base", "fake") is None
    kind = FakeKind()
    rec.builds.get(run_, kind, "", tmp_path, ("base",))
    assert kind.built == ["base"]


def test_an_older_kept_build_stops_counting_while_a_new_one_is_made(tmp_path: Path) -> None:
    ws = Workspace(tmp_path / "home", tmp_path)
    built = tmp_path / "a.apk"
    built.write_text("x")
    ws.keep("c", "v", built, {})
    with pytest.raises(RuntimeError):
        ws.keep("c", "v", built, {}, lambda _p: (_ for _ in ()).throw(RuntimeError()).send(None))
    assert ws.cached("c", "v") is None


def test_ios_apps_built_elsewhere_are_refused_in_words(tmp_path: Path) -> None:
    with pytest.raises(SetupError, match="Android only"):
        apps.kind("ios", "swiftui", "", tmp_path).app_of(tmp_path)


def test_the_flutter_the_project_pins_runs_its_setup(monkeypatch: pytest.MonkeyPatch,
                                                     tmp_path: Path) -> None:
    monkeypatch.setattr(flutter, "pinned", lambda _r: ("3.35.1", "fvm"))
    monkeypatch.setattr(flutter, "tool", lambda want, where: f"{where}/{want}")
    monkeypatch.setattr(flutter, "environment", lambda tool: {"FLUTTER": tool})
    for platform in ("android", "ios"):
        assert apps.kind(platform, "flutter", "", tmp_path).env(tmp_path) == {
            "FLUTTER": "fvm/3.35.1"}
        assert apps.kind(platform, "react-native", "", tmp_path).env(tmp_path) is None


# ---- one rule for slow starts, one for devices that cannot tap ---------------------------------
class Screen:
    """A phone whose screen changes at set times: (from second, picture, words)."""

    def __init__(self, *shows: tuple[float, bytes, str]) -> None:
        self.now, self.shows = 0.0, shows

    def observe(self, screenshot: bool = True) -> object:

        _, png, text = [s for s in self.shows if s[0] <= self.now][-1]
        words = (Element(0, "view", text=text, bounds=(0, 0, 9, 9)),) if text else ()
        return Observation(png if screenshot else b"", words, "app", (10, 10))

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.mark.parametrize(("shows", "slow", "longest"), [
    ([(0, b"home", "Home")], False, 5),                       # its own screen: no waiting
    ([(0, b"logo", ""), (8, b"home", "Home")], True, 10),     # a launch screen, then the app
    ([(0, b"map", "")], False, 30),                           # no words, but nothing else comes
])
def test_a_slow_start_is_found_by_looking_not_by_toolkit(
        shows: list[tuple[float, bytes, str]], slow: bool, longest: float) -> None:
    phone = Screen(*shows)
    runner = Runner(phone, sleep=phone.sleep, clock=lambda: phone.now)  # type: ignore[arg-type]
    assert runner.starts_slowly(20.0) is slow
    assert phone.now <= longest


def test_the_start_is_measured_on_a_fresh_launch(tmp_path: Path) -> None:
    did: list[str] = []
    device = type("D", (), {"fresh": lambda _s, app: did.append(f"fresh {app}"),
                            "launch": lambda _s, app: did.append(f"launch {app}")})()
    for slow, seconds in ((True, session.BOOT_SECONDS), (False, 0.0)):
        runner = type("R", (), {"starts_slowly": lambda _s, _limit, slow=slow: slow})()
        here = Session(device, "pkg", tmp_path, lambda _m: None, runner=runner)
        here.find_boot()
        assert here.boot == seconds
    assert did == ["fresh pkg", "launch pkg"] * 2


# ---- tapping on iOS -----------------------------------------------------------------------
class FakeDriver:
    def __init__(self, bundle: str, serial: str) -> None:
        self.bundle, self.serial = bundle, serial


def simulator(monkeypatch: pytest.MonkeyPatch, claim: Callable[[], None]) -> ios.Simulator:
    naps: list[float] = []
    sim = ios.Simulator(sleep=naps.append, clock=lambda: 10.0)
    sim.naps = naps                                                # type: ignore[attr-defined]
    sim.udid, sim.bundle = "udid", "pkg"
    driver = type("D", (FakeDriver,), {"claim": lambda _s: claim()})
    monkeypatch.setattr(ios, "IOSDevice", driver)
    return sim


def test_an_ios_simulator_can_be_tapped(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = simulator(monkeypatch, lambda: None)
    phone = sim.phone
    assert (phone.bundle, phone.serial) == ("pkg", "udid")
    assert sim.phone is phone                              # one driver for the whole run
    assert sim.naps == []                                  # type: ignore[attr-defined]


def test_the_driver_waits_after_a_boot(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = simulator(monkeypatch, lambda: None)
    sim.started, sim._booted_at = True, 4.0                # booted 6 s ago, by this run
    assert sim.phone is not None
    assert sim.naps == [ios.DRIVER_AFTER_BOOT - 6.0]       # type: ignore[attr-defined]


def test_a_driver_that_does_not_start_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    def claim() -> None:
        raise ConfigError("Xcode is missing")

    with pytest.raises(SetupError, match="iOS driver did not start: Xcode is missing"):
        _ = simulator(monkeypatch, claim).phone


def test_a_named_module_variant_or_scheme_is_built_instead_of_a_guess(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    got: list[tuple[object, ...]] = []

    class Apk:
        path, package, variant, seconds = tmp_path / "a.apk", "io.app", "x", 1.0

    def guess(*_a: object) -> str:
        raise AssertionError("guessed although named")

    monkeypatch.setattr(gradle, "app_module", guess)
    monkeypatch.setattr(gradle, "variant", guess)
    monkeypatch.setattr(gradle, "build", lambda _r, module, name, *_a, **_k: got.append(
        ("gradle", module, name)) or Apk())
    monkeypatch.setattr(flutter, "build", lambda *a: got.append(("flutter", a[4])) or Apk())
    app = xcode.App(tmp_path / "A.app", "io.app", "S", 1.0)
    monkeypatch.setattr(xcode, "build", lambda *a: got.append(("xcode", a[3])) or app)
    monkeypatch.setattr(flutter, "build_ios", lambda *a: got.append(("ios", a[3])) or app)
    choice = apps.Choice(":phone", "prodDebug", "Prod")
    for platform, framework in (("android", "native"), ("android", "flutter"),
                                ("ios", "swiftui"), ("ios", "flutter")):
        apps.kind(platform, framework, "", tmp_path, choice).build(tmp_path, tmp_path / "l",
                                                                   [])
    assert got == [("gradle", ":phone", "prodDebug"), ("flutter", "prodDebug"),
                   ("xcode", "Prod"), ("ios", "Prod")]


def test_another_variant_is_kept_apart_from_the_guessed_one(tmp_path: Path) -> None:
    plain = Options()
    named = Options(choice=apps.Choice(variant="prodDebug"))
    assert plain.build_tag() == ""
    assert named.build_tag()
    assert named.build_tag() != Options(choice=apps.Choice(scheme="prodDebug")).build_tag()
    # a repository may hold two apps, and a setup command changes what is built
    assert plain.build_tag("apps/one") != plain.build_tag("apps/two")
    assert Options(setup="make gen").build_tag()


@pytest.mark.parametrize(("cls", "text", "busy"), [
    ("android.widget.ProgressBar", "", True),
    ("UIActivityIndicatorView", "", True),            # iOS, no words at all
    ("ActivityIndicator", "", True),                  # React Native
    ("LinearProgressIndicator", "", True),            # Flutter, Compose
    ("ShimmerFrameLayout", "", True),
    ("TextView", "読み込み中", False),                 # words in another language alone
    ("TextView", "Loading…", True),
    ("TextView", "Settings", False),
])
def test_a_busy_indicator_is_known_by_what_it_is(cls: str, text: str, busy: bool) -> None:
    shown = Observation(b"", (Element(0, cls, text=text, bounds=(0, 0, 9, 9)),), "io.app",
                        (9, 9))
    assert loading(shown) is busy


@pytest.mark.parametrize(("value", "factor"), [("2", 2.0), ("", 1.0), ("0.5", 1.0),
                                                ("fast", 1.0)])
def test_waits_stretch_for_a_slower_machine(monkeypatch: pytest.MonkeyPatch, value: str,
                                            factor: float) -> None:
    monkeypatch.setenv("THENNOW_SLOW", value)
    assert waits._factor() == factor


def test_an_expo_app_is_told_how_to_make_its_native_folders(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"dependencies": {"expo": "^52.0.0"}}')
    with pytest.raises(SetupError, match="npx expo prebuild --platform android"):
        rn.android_root(tmp_path)
    with pytest.raises(SetupError, match="npx expo prebuild --platform ios"):
        rn.ios_root(tmp_path)
    (tmp_path / "package.json").write_text('{"dependencies": {"react-native": "0.76"}}')
    with pytest.raises(SetupError) as plain:
        rn.android_root(tmp_path)
    assert "expo" not in str(plain.value)
