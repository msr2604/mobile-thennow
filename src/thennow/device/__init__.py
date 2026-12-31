"""The devices an app runs on. The recorder uses any of them through `Device`."""

from pathlib import Path
from typing import Protocol

from thennow.reach import Phone


class Device(Protocol):
    """One emulator or simulator for one run."""

    status_bar: float            # its share of the screen's height, left out of comparisons

    @property
    def phone(self) -> Phone: ...        # looks and touches

    def start(self) -> None: ...

    def prepare(self) -> None: ...

    def shutdown(self) -> None: ...

    def install(self, app: Path, /) -> None: ...

    def uninstall(self, app: str, /) -> None: ...

    def fresh(self, app: str, /) -> None: ...

    def restore(self, app: str, state: Path, /) -> None: ...     # sample data (sample.py)

    def save(self, app: str, state: Path, /) -> None: ...

    def launch(self, app: str, /) -> None: ...

    def open_url(self, url: str, app: str, /) -> None: ...

    def drag(self, x: int, y1: int, y2: int, /) -> None: ...     # a scroll without a fling

    def start_recording(self) -> None: ...

    def stop_recording(self, dest: Path, /) -> Path: ...
