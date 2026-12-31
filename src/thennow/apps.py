"""Where one kind of app differs from another, in one place.

The recorder does the same for every app: build both versions, install, drive, record,
compare. What a kind of app (a platform and a toolkit) changes is how it is built and which
device runs it. Each kind says that here, in the same shape, and nothing in run.py asks
which platform or toolkit it has.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from mobile_screen_graph import SetupError

from thennow.build import flutter, gradle, rn, xcode
from thennow.device.android import Emulator, sdk_root
from thennow.device.ios import Simulator

if TYPE_CHECKING:
    from thennow.device import Device


@dataclass(slots=True)
class Built:
    path: Path                                        # an APK, or an iOS .app folder
    app: str                                          # its package or bundle id
    variant: str
    seconds: float
    finish: Callable[[Path], float] | None = None     # last work, on the copy thennow keeps


@dataclass(frozen=True, slots=True)
class Choice:
    """What the user named instead of letting thennow guess; "" is a guess."""
    module: str = ""             # Android: the Gradle app module
    variant: str = ""            # Android: the Gradle variant; Flutter: the flavor
    scheme: str = ""             # iOS: the Xcode scheme; Flutter: the flavor

    def tag(self) -> str:
        return "\0".join((self.module, self.variant, self.scheme)) if any(
            (self.module, self.variant, self.scheme)) else ""


GUESS = Choice()


class Kind:
    """How one kind of app is built and run. `slot` names its build in the cache."""

    slot = ""
    ext = ""
    choice = GUESS

    def env(self, root: Path) -> dict[str, str] | None:
        """The environment for the project's own setup command; None: as it is."""
        return None

    def build(self, root: Path, log: Path, args: Sequence[str]) -> Built:
        """Build the app whose source is at `root`, writing what the tools say to `log`."""
        raise NotImplementedError

    def app_of(self, built: Path) -> str:
        """The package or bundle id of an app built elsewhere."""
        raise NotImplementedError

    def device(self) -> "Device":
        raise NotImplementedError


# ---- Android -------------------------------------------------------------------------------
class Android(Kind):
    slot, ext = "android", ".apk"

    def __init__(self, avd: str = "") -> None:
        sdk = sdk_root()
        if sdk is None:
            raise SetupError("the Android SDK was not found: run `thennow setup`, or set "
                             "ANDROID_HOME")
        self.sdk = sdk
        self.avd = avd

    def build(self, root: Path, log: Path, args: Sequence[str]) -> Built:
        module = self.choice.module or gradle.app_module(root)
        name = self.choice.variant or gradle.variant(root, module)
        built = gradle.build(root, module, name, self.sdk, log, args,
                             guessed=not self.choice.variant)
        return Built(built.path, built.package, built.variant, built.seconds)

    def app_of(self, built: Path) -> str:
        return gradle.package_of(built, self.sdk)

    def device(self) -> "Device":
        return Emulator(self.avd)


class AndroidReactNative(Android):
    slot = "android-rn"

    def build(self, root: Path, log: Path, args: Sequence[str]) -> Built:
        seconds = rn.prepare(root, _js(log))
        built = super().build(rn.android_root(root), log, args)
        built.seconds = round(built.seconds + seconds, 1)
        return built


class AndroidFlutter(Android):
    slot = "flutter-profile"

    def env(self, root: Path) -> dict[str, str] | None:
        return _flutter_env(root)

    def build(self, root: Path, log: Path, args: Sequence[str]) -> Built:
        built = flutter.build(root, self.sdk, log, args, self.choice.variant or None)
        return Built(built.path, built.package, built.variant, built.seconds)


# ---- iOS ---------------------------------------------------------------------------------------
class Ios(Kind):
    slot, ext = "sim-debug", ".app"

    def __init__(self, derived: Path, simulator: str = "") -> None:
        self.derived = derived                        # Xcode's build folder
        self.simulator = simulator                    # its name; "": thennow's own

    def build(self, root: Path, log: Path, args: Sequence[str]) -> Built:
        return _app(xcode.build(root, self.derived, log, self.choice.scheme, args))

    def app_of(self, built: Path) -> str:
        raise SetupError("an app built elsewhere can be given for Android only (--base-apk, "
                         "--head-apk)")

    def device(self) -> "Device":
        return Simulator(self.simulator)


class IosReactNative(Ios):
    def build(self, root: Path, log: Path, args: Sequence[str]) -> Built:
        seconds = rn.prepare_ios(root, _js(log))
        built = super().build(rn.ios_root(root), log, args)
        built.seconds = round(built.seconds + seconds, 1)
        # into the kept copy: a bundle left in Xcode's own output would be seen by the next
        # build's scripts (a source map upload, say)
        built.finish = lambda kept: rn.bundle_ios(root, kept, _js(log))
        return built


class IosFlutter(Ios):
    def env(self, root: Path) -> dict[str, str] | None:
        return _flutter_env(root)

    def build(self, root: Path, log: Path, args: Sequence[str]) -> Built:
        return _app(flutter.build_ios(root, log, args, self.choice.scheme or None))


def kind(platform: str, framework: str, avd: str, derived: Path,
         choice: Choice = GUESS) -> Kind:
    """The kind of app this is. A toolkit not named here is the platform's own."""
    made: Kind
    if platform == "ios":
        made = {"react-native": IosReactNative, "flutter": IosFlutter}.get(
            framework, Ios)(derived, avd)
    else:
        made = {"react-native": AndroidReactNative, "flutter": AndroidFlutter}.get(
            framework, Android)(avd)
    made.choice = choice
    return made


def _app(built: xcode.App) -> Built:
    return Built(built.path, built.bundle_id, f"{built.scheme} Debug", built.seconds)


def _js(log: Path) -> Path:
    return log.with_name(log.name.replace("build-", "js-"))


def _flutter_env(root: Path) -> dict[str, str]:
    """The setup command runs with the Flutter the project pins first on PATH."""
    return flutter.environment(flutter.tool(*flutter.pinned(root)))
