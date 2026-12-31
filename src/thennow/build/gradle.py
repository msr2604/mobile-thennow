"""Building one variant of one Android app module with the project's own Gradle wrapper.

thennow builds in its own copy of the repository (`workspace.py`), never in the user's
checkout. The variant is the demo one when the project has a demo flavor, because that one
needs no sign-in; `--variant` names another.
"""

import json
import os
import platform
import re
import shutil
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mobile_screen_graph import SetupError

from thennow.build.env import environment

_APP_PLUGIN = re.compile(r"(?:com\.android\.application|[\w.]*android[.-]application)\b"
                         r"(?![.-](?:compose|flavors|jacoco|firebase))")
_DEMO_FLAVOR = re.compile(r"""\bdemo\s*\(|create\(\s*["']demo["']|\bdemo\s*\{""")
BUILD_TIMEOUT = 45 * 60


@dataclass(frozen=True, slots=True)
class Apk:
    path: Path
    package: str
    variant: str
    seconds: float = 0.0


def _aliases(root: Path) -> list[str]:
    """How the project's version catalog calls the Android application plugin, as a build
    script writes it: `android-app = { id = "com.android.application" }` is
    `libs.plugins.android.app`."""
    out = []
    for toml in sorted((root / "gradle").glob("*.toml")):
        text = toml.read_text(encoding="utf-8", errors="ignore")
        for key in re.findall(r"""^\s*([\w.-]+)\s*=\s*(?:\{[^}\n]*\bid\s*=\s*)?["']"""
                              r"""com\.android\.application\b""", text, re.M):
            out.append("plugins." + re.sub(r"[-_]", ".", key))
    return out


_NOT_PHONE = re.compile(r"wear|watch|(?:^|[^a-z])tv(?:$|[^a-z])|automotive|"
                        r"(?:^|[^a-z])car(?:$|[^a-z])|benchmark|catalog|sample|"
                        r"example|demo|test|lint|playground", re.I)
_LAUNCHER = "android.intent.category.LAUNCHER"


def _by_launcher(root: Path) -> list[str]:
    """The modules whose manifest has a launcher activity: apps, whatever plugin or helper
    script makes them so."""
    out = []
    for manifest in sorted(root.glob("**/src/*/AndroidManifest.xml")):
        folder = manifest.parents[2]
        rel = folder.relative_to(root)
        if any(p.startswith(".") or p in {"build", "node_modules"} for p in rel.parts) or (
                rel == Path() or not any(folder.glob("*.gradle*"))):
            continue
        name = ":" + ":".join(rel.parts)
        if name not in out and _LAUNCHER in manifest.read_text(encoding="utf-8",
                                                               errors="ignore"):
            out.append(name)
    return out


def app_module(root: Path) -> str:
    """The Gradle path of the app module. `app` when it is one, else the only module that
    applies the Android application plugin, by its id or by the project's own name for it.
    With several, or none, the manifests decide: a module that starts from the home screen
    is an app, and one for a watch, a car or a test is not the one a phone runs."""
    named = _aliases(root)
    found = []
    for script in sorted(root.glob("**/build.gradle*")):
        rel = script.parent.relative_to(root)
        if any(part.startswith(".") or part in {"build", "build-logic", "buildSrc"}
               for part in rel.parts) or rel == Path():
            continue
        head = script.read_text(encoding="utf-8", errors="ignore")[:4000]
        if _APP_PLUGIN.search(head) or any(
                re.search(re.escape(n) + r"(?![\w.])", re.sub(r"[-_]", ".", head))
                for n in named):
            found.append(":" + ":".join(rel.parts))
    if ":app" in found:
        return ":app"
    if len(found) == 1:
        return found[0]
    launched = _by_launcher(root)
    for these in ([m for m in found if m in launched], [] if found else launched):
        phone = [m for m in these if not _NOT_PHONE.search(m)]
        if ":app" in phone:
            return ":app"
        if len(phone) == 1:
            return phone[0]
    found = found or launched
    if not found:
        raise SetupError("no Android app module was found (a build file that applies "
                         "com.android.application)")
    raise SetupError("several app modules were found: " + ", ".join(found)
                     + ". Name one with --module")


def variant(root: Path, module: str = ":app") -> str:
    """`demoDebug` when the project declares a demo flavor; else the debug build of the
    app module's default flavor (`isDefault = true`) or, failing that, its first flavor;
    else `debug`."""
    for script in [*root.glob("*/build.gradle*"), *root.glob("build-logic/**/*.kt"),
                   *root.glob("buildSrc/**/*.kt")]:
        if _DEMO_FLAVOR.search(script.read_text(encoding="utf-8", errors="ignore")):
            return "demoDebug"
    folder = root.joinpath(*module.strip(":").split(":"))
    for script in sorted(folder.glob("build.gradle*")):
        names, default = flavors(script.read_text(encoding="utf-8", errors="ignore"))
        if names:
            return f"{default or names[0]}Debug"
    return "debug"


_FLAVOR = re.compile(r"""^\s*(?:create\(\s*["'](\w+)["']\s*\)|register\(\s*["'](\w+)["']\s*\)|"""
                     r"""(\w+))\s*\{""")
_IS_DEFAULT = re.compile(r"\bisDefault(?:\.set\()?\s*=?\s*true\b")


def flavors(script: str) -> tuple[list[str], str]:
    """The flavor names declared in one `productFlavors { }` block of a build script, and
    the one marked `isDefault` ("" when none is)."""
    at = script.find("productFlavors")
    if at < 0 or "{" not in script[at:]:
        return [], ""
    start = script.index("{", at) + 1
    names: list[str] = []
    default = ""
    depth = 1
    for line in script[start:].splitlines():
        if depth == 1:
            match = _FLAVOR.match(line)
            if match is not None:
                names.append(next(g for g in match.groups() if g))
        if depth >= 2 and names and _IS_DEFAULT.search(line):
            default = default or names[-1]
        depth += line.count("{") - line.count("}")
        if depth <= 0:
            break
    return names, default


_MAC_JAVA = "/usr/libexec/java_home"


def java_home() -> str:
    """The JDK to build with: the one the user names, else one that is installed."""
    if os.environ.get("JAVA_HOME"):
        return os.environ["JAVA_HOME"]
    if Path(_MAC_JAVA).exists():
        for version in ("17", "21", "17+"):
            done = subprocess.run([_MAC_JAVA, "-v", version], capture_output=True, text=True,
                                  check=False)
            if done.returncode == 0 and done.stdout.strip():
                return done.stdout.strip()
    else:
        java = shutil.which("java")           # Linux: the JDK the `java` on PATH is in
        home = Path(java).resolve().parent.parent if java else None
        if home is not None and (home / "bin" / "javac").exists():
            return str(home)
    raise SetupError("no JDK 17 or newer was found: install one, or set JAVA_HOME")


_TASKS = re.compile(r"\bassemble([A-Z]\w*Debug)\b")
_NO_TASK = re.compile(r"Cannot locate tasks that match|is ambiguous in|not found in p", re.I)
_OPEN = re.compile(r"foss|floss|oss|libre|free|fdroid|f_droid|open|vanilla|generic|github", re.I)


def other_variant(said: str) -> str:
    """The debug variant to take when Gradle does not know the guessed one, from the tasks it
    lists: a demo one, else one without a store's own services, else the first."""
    found = [v for v in dict.fromkeys(_TASKS.findall(said))
             if not re.search(r"AndroidTest|UnitTest|Benchmark", v)]
    if not found:
        return ""
    best = ([v for v in found if "demo" in v.lower()] or [v for v in found if _OPEN.search(v)]
            or found)
    first = str(best[0])
    return first[0].lower() + first[1:]


def package_of(apk: Path, sdk: Path) -> str:
    """The application id inside a built APK, read with the SDK's aapt2 (newest first)."""
    tools = sorted(sdk.glob("build-tools/*/aapt2"), key=lambda p: _version(p.parent.name),
                   reverse=True)
    if not tools:
        raise SetupError("aapt2 was not found in the Android SDK's build-tools: "
                         "sdkmanager 'build-tools;35.0.0'")
    out = subprocess.run([str(tools[0]), "dump", "badging", str(apk)], capture_output=True,
                         text=True, check=False)
    found = re.search(r"package: name='([^']+)'", out.stdout)
    if out.returncode != 0 or found is None:
        raise SetupError(f"{apk} is not an APK aapt2 can read: {out.stderr.strip()[:200]}")
    return found.group(1)


def _version(name: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", name)) or (0,)


def build(root: Path, module: str, name: str, sdk: Path, log: Path,
          extra: Sequence[str] = (), guessed: bool = False) -> Apk:
    """`guessed`: nobody named the variant, so another one may be tried when Gradle does
    not know it. Run `gradlew <module>:assemble<Variant>` in `root` and return the APK.
    `extra`: more arguments for Gradle, such as -Pname=value."""
    gradlew = root / "gradlew"
    if not gradlew.exists():
        raise SetupError("the project has no Gradle wrapper (gradlew)")
    env = {**environment(), "ANDROID_HOME": str(sdk), "JAVA_HOME": java_home()}
    started = time.monotonic()
    log.parent.mkdir(parents=True, exist_ok=True)

    def gradle(*tasks: str) -> int:
        with log.open("w", encoding="utf-8") as out:
            try:
                return subprocess.run([str(gradlew), "--console=plain", *tasks, *extra],
                                      cwd=root, env=env, stdout=out,
                                      stderr=subprocess.STDOUT, timeout=BUILD_TIMEOUT,
                                      check=False).returncode
            except subprocess.TimeoutExpired:
                raise SetupError(f"{tasks[0]} took longer than {BUILD_TIMEOUT // 60} "
                                 "min") from None

    def task_of(variant_: str) -> str:
        return f"{module}:assemble{variant_[:1].upper()}{variant_[1:]}"

    task = task_of(name)
    failed = gradle(task)
    if failed and guessed and _NO_TASK.search(log.read_text(encoding="utf-8",
                                                            errors="ignore")):
        # the build file could not be read for its variants: Gradle can say them
        gradle(f"{module}:tasks", "--all")
        other = other_variant(log.read_text(encoding="utf-8", errors="ignore"))
        if other and other != name:
            name, task = other, task_of(other)
            failed = gradle(task)
    if failed:
        tail = log.read_text(encoding="utf-8", errors="ignore").strip().splitlines()[-15:]
        raise SetupError(f"{task} failed. Last lines of {log}:\n" + "\n".join(tail))
    return _apk(root, module, name, time.monotonic() - started)


def _apk(root: Path, module: str, name: str, seconds: float) -> Apk:
    outputs = root.joinpath(*module.strip(":").split(":")) / "build" / "outputs" / "apk"
    return apk_in(outputs, name, seconds)


def apk_in(outputs: Path, name: str, seconds: float) -> Apk:
    """The APK of variant `name` under a Gradle `outputs/apk` folder, by its metadata."""
    for meta in outputs.glob("**/output-metadata.json"):
        data = json.loads(meta.read_text(encoding="utf-8"))
        if data.get("variantName") != name:
            continue
        file = _for_this_machine(data.get("elements", []))
        if file:
            return Apk(meta.parent / file, data["applicationId"], name, round(seconds, 1))
    raise SetupError(f"the build finished but no {name} APK was found under {outputs}")


_ABIS = {"arm64": "arm64-v8a", "aarch64": "arm64-v8a", "x86_64": "x86_64", "amd64": "x86_64"}


def _for_this_machine(elements: list[dict[str, Any]]) -> str:
    """The APK an emulator on this machine can run. A project may build one per processor
    type: the one for every type is taken first, then the one for this machine's."""
    want = _ABIS.get(platform.machine().lower(), "arm64-v8a")
    whole, own = "", ""
    for e in elements:
        file = str(e.get("outputFile") or "")
        abis = [str(f.get("value")) for f in e.get("filters") or []
                if f.get("filterType") == "ABI"]
        if file and not abis:
            whole = whole or file
        elif file and want in abis:
            own = own or file
    if not whole and not own and any(e.get("outputFile") for e in elements):
        raise SetupError(f"the build made no APK for this machine's processor type ({want})")
    return whole or own
