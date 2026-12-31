"""Sample data: an app's own files, saved once and put back before every recording.

A fresh install shows empty lists, and many changes show only with something in them. So an
app can be filled once, by hand or through its own import, and its files saved to a folder.
Both builds then start from the same content. The app's code is not touched, and what is in
the folder is whatever was put there: use invented or freely licensed content, never a real
person's.

The folder:
    state.json          the platform, the app's id, and notes on what was put in and how
    data.tar            Android: the app's own folder (/data/data/<package>)
    shared/             Android: files for the shared storage (/sdcard), if any
    data/, groups/<id>/ iOS: the app's data container and its app groups

Save it with the oldest build that will be recorded: apps can bring older data up to date,
and rarely the other way round.
"""

import json
import re
from pathlib import Path
from typing import Any

from mobile_screen_graph import SetupError

FACTS = "state.json"
# made by the system or by the running app, and wrong or useless on another start
SKIP_ANDROID = ("cache", "code_cache", "lib", "no_backup/androidx.work.workdb*",
                "app_webview/*/Cache", "files/.crashlytics*")
SKIP_IOS = ("Library/Caches", "tmp", "SystemData", ".com.apple.mobile_container_manager*",
            "Library/Saved Application State", "Library/SplashBoard")


def facts(folder: Path) -> dict[str, Any]:
    """What `folder` says it holds. Refuses one that is not a saved state."""
    try:
        said: dict[str, Any] = json.loads((folder / FACTS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SetupError(f"{folder} holds no sample data: save it with `thennow state`") from None
    return said


def check(folder: Path, platform: str, app: str) -> None:
    """Is this state for this app? One of another app would be put where it does not fit."""
    said = facts(folder)
    if said.get("platform") != platform or not _same_app(str(said.get("app", "")), app):
        raise SetupError(f"the sample data in {folder} is for {said.get('app')} on "
                         f"{said.get('platform')}, not for {app} on {platform}")


def may_save(folder: Path) -> None:
    """Saving replaces what is in the folder, so only a new or empty one is taken, or one
    that holds sample data already."""
    if folder.exists() and not (folder / FACTS).is_file() and (
            not folder.is_dir() or any(folder.iterdir())):
        raise SetupError(f"{folder} holds other files, and saving would replace some of them: "
                         "name a new or empty folder")


def _same_app(a: str, b: str) -> bool:
    """A build variant may add a suffix to the id: the data is the same."""
    def plain(name: str) -> str:
        return re.sub(r"\.(?:debug|dev|beta|staging|nightly|internal|profile)$", "", name)

    return plain(a) == plain(b)


def note(folder: Path, platform: str, app: str, about: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / FACTS).write_text(json.dumps(
        {"platform": platform, "app": app, "about": about}, indent=2) + "\n", encoding="utf-8")
