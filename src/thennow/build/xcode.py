"""Building an iOS app for the simulator with xcodebuild.

thennow builds in its own copy of the repository (`workspace.py`) with its own derived
data, so base and head share one incremental build. No team or certificate is needed: the
build is signed to run locally ("-"), which keeps the app's entitlements (app groups) so
apps that use them start on the simulator.
"""

import json
import plistlib
import re
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from mobile_screen_graph import SetupError

from thennow.build.env import environment

BUILD_TIMEOUT = 60 * 60
_NOT_APP = ("Tests", "Test", "Widget", "Extension", "Stickers", "Intents", "Clip", "Watch",
            "Mocks", "Kit", "Localizations", "Update ", "Performance")
_NOT_HERE = {"Pods", "Carthage", "build", "node_modules", ".build", "DerivedData"}
_ELSEWHERE = re.compile(r"example|demo|sample|mac|tvos|watch|playground|benchmark", re.I)
MOST_ASKED = 12             # schemes asked about, at some seconds each


@dataclass(frozen=True, slots=True)
class App:
    path: Path
    bundle_id: str
    scheme: str
    seconds: float = 0.0


def container(root: Path) -> Path:
    """The workspace (preferred, it knows the pods) or project at the top of `root`."""
    spaces = sorted(root.glob("*.xcworkspace"))
    if spaces:
        return spaces[0]
    projects = sorted(root.glob("*.xcodeproj"))
    for deeper in ("*/", "*/*/"):
        if projects:
            break
        # a workspace inside a project's own folder (Xcode makes one) is not the app's
        found = [p for p in sorted(root.glob(deeper + "*.xcworkspace"))
                 + sorted(root.glob(deeper + "*.xcodeproj"))
                 if not any(part.endswith(".xcodeproj") or part in _NOT_HERE
                            for part in p.relative_to(root).parts[:-1])]
        projects = [p for p in found if not _ELSEWHERE.search(str(p.relative_to(root)))] or found
    if not projects:
        raise SetupError("no Xcode project or workspace was found")
    return projects[0]


def _makes_an_app(where: Path, flag: str, name: str) -> bool:
    """Does this scheme build an app for the iPhone simulator? Xcode is asked."""
    out = subprocess.run(["xcodebuild", "-showBuildSettings", "-json", flag, str(where),
                          "-scheme", name, "-destination", "generic/platform=iOS Simulator"],
                         capture_output=True, text=True, timeout=300, check=False).stdout
    try:
        targets = json.loads(out[out.index("["):])
    except ValueError:
        return False
    settings = [t.get("buildSettings", {}) for t in targets]
    return any(s.get("PRODUCT_TYPE") == "com.apple.product-type.application"
               and "iphonesimulator" in s.get("SUPPORTED_PLATFORMS", "") for s in settings)


def scheme(where: Path) -> str:
    """The app's scheme: the one named like the project, else the only one that does not
    look like tests, a widget or a library, else the only one that Xcode says makes an
    iPhone app."""
    flag = "-workspace" if where.suffix == ".xcworkspace" else "-project"
    out = subprocess.run(["xcodebuild", "-list", "-json", flag, str(where)],
                         capture_output=True, text=True, timeout=300, check=False).stdout
    try:
        data = json.loads(out)
    except ValueError:
        raise SetupError(f"xcodebuild could not list the schemes of {where.name}") from None
    names: list[str] = (data.get("workspace") or data.get("project") or {}).get("schemes", [])
    if where.stem in names:
        return where.stem
    apps = [n for n in names if not any(word in n for word in _NOT_APP)]
    if len(apps) == 1:
        return apps[0]
    real = [n for n in apps[:MOST_ASKED] if _makes_an_app(where, flag, n)]
    # "App (Debug)" and "App-Beta" are the same app in another dress: the shortest is plain
    plain = min(real, key=len, default="")
    if plain and all(n.lower().startswith(plain.lower()) for n in real):
        return plain
    raise SetupError(f"could not tell the app's scheme among: {', '.join(names) or 'none'}. "
                     "Name it with --scheme")


def build(root: Path, derived: Path, log: Path, name: str = "",
          extra: Sequence[str] = ()) -> App:
    """Build the app's scheme for the simulator (Debug, arm64) and return the .app. `extra`:
    more arguments for xcodebuild, such as NAME=value build settings."""
    where = container(root)
    name = name or scheme(where)
    flag = "-workspace" if where.suffix == ".xcworkspace" else "-project"
    cmd = ["xcodebuild", flag, str(where), "-scheme", name, "-configuration", "Debug",
           # no -sdk: it would build a watch app inside the app for the phone too, and fail
           "-destination", "generic/platform=iOS Simulator",
           "-derivedDataPath", str(derived), "ARCHS=arm64", "ONLY_ACTIVE_ARCH=YES",
           "CODE_SIGN_IDENTITY=-", "CODE_SIGN_STYLE=Manual", "DEVELOPMENT_TEAM=",
           "PROVISIONING_PROFILE_SPECIFIER=", "COMPILER_INDEX_STORE_ENABLE=NO", *extra, "build"]
    started = time.monotonic()
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w", encoding="utf-8") as out:
        try:
            done = subprocess.run(cmd, cwd=root, env=environment(), stdout=out,
                                  stderr=subprocess.STDOUT,
                                  timeout=BUILD_TIMEOUT, check=False)
        except subprocess.TimeoutExpired:
            raise SetupError(f"the {name} build took longer than {BUILD_TIMEOUT // 60} "
                             "min") from None
    if done.returncode:
        lines = log.read_text(encoding="utf-8", errors="ignore").splitlines()
        errors = [line for line in lines if " error: " in line][:8] or lines[-15:]
        raise SetupError(f"the {name} build failed ({log}):\n" + "\n".join(errors))
    return _app(derived, name, time.monotonic() - started)


def _app(derived: Path, name: str, seconds: float) -> App:
    return app_in(derived / "Build" / "Products" / "Debug-iphonesimulator", name, seconds)


def app_in(products: Path, name: str, seconds: float) -> App:
    """The app built into `products`, the one named `name` if any: not an extension, an App
    Clip or the watch app that a scheme can build along with it."""
    apps = []
    for app in sorted(products.glob("*.app")):
        info = app / "Info.plist"
        if not info.exists():
            continue
        with info.open("rb") as f:
            data = plistlib.load(f)
        beside = "NSAppClip" in data or "WKApplication" in data or "WKWatchKitApp" in data
        if data.get("CFBundlePackageType", "APPL") == "APPL" and data.get("CFBundleIdentifier") \
                and not beside:
            apps.append((app, str(data["CFBundleIdentifier"])))
    named = [a for a in apps if a[0].stem == name] or apps
    if not named:
        raise SetupError(f"the build finished but no app was found under {products}")
    return App(named[0][0], named[0][1], name, round(seconds, 1))



