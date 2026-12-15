"""Boxes around what differs, and the noise mask from a second base recording."""

import shutil
import struct
import zlib
from pathlib import Path

import pytest

from thennow import regions, verdict
from thennow.reach import Found
from thennow.run import CHANGED, NOT_COMPARED, SAME, Journey, Recorder, Take

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")

W, H = 320, 640
Rect = tuple[int, int, int, int, tuple[int, int, int]]


def png(*rects: Rect) -> bytes:
    """A white screen with filled rectangles."""
    rows = []
    for y in range(H):
        row = bytearray(b"\xff" * (W * 3))
        for x0, y0, x1, y1, (r, g, b) in rects:
            if y0 <= y < y1:
                row[x0 * 3:x1 * 3] = bytes((r, g, b)) * (x1 - x0)
        rows.append(b"\x00" + bytes(row))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    head = struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head)
            + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))


RED, BLUE, GREY = (220, 0, 0), (0, 0, 220), (90, 90, 90)
BUTTON = (40, 300, 200, 360, BLUE)


def test_a_changed_area_is_boxed_on_block_edges() -> None:
    g = regions.grid(png(BUTTON), png((40, 300, 200, 360, RED)))
    assert regions.boxes(g) == [(32, 288, 208, 368)]


def test_a_few_pixels_are_noise() -> None:
    g = regions.grid(png(), png((100, 100, 102, 110, GREY)))     # a text cursor
    assert regions.boxes(g) == []


def test_the_status_bar_is_left_out() -> None:
    g = regions.grid(png((0, 0, W, 20, GREY)), png((0, 0, W, 20, RED)))
    assert regions.boxes(g, skip_top=0.04) == []


def test_boxes_that_touch_become_one() -> None:
    g = regions.grid(png(), png((40, 100, 120, 140, RED), (40, 150, 120, 200, RED)))
    assert len(regions.boxes(g)) == 1


def test_the_noise_mask_hides_what_moves_by_itself() -> None:
    clock_a, clock_b = (200, 500, 300, 540, GREY), (200, 500, 260, 540, GREY)
    base, base2 = png(BUTTON, clock_a), png(BUTTON, clock_b)
    head = png((40, 300, 200, 360, RED), clock_b)
    ignore = regions.mask(regions.grid(base, base2))
    assert regions.boxes(regions.grid(base, head), ignore=ignore) == [(32, 288, 208, 368)]


def test_compare_keeps_plain_pictures_and_uses_the_noise_recording(tmp_path: Path) -> None:
    feed_a, feed_b = (0, 400, W, 600, GREY), (0, 400, W, 600, BLUE)
    before, again = [(png(BUTTON, feed_a), True)], [(png(BUTTON, feed_b), True)]
    journey = Journey("Home")
    verdict.compare(journey, before, [(png(BUTTON, feed_b), True)], 0.0, [(before, again)],
                      tmp_path)
    assert journey.status == SAME
    journey = Journey("Home")
    after = [(png((40, 300, 200, 360, RED), feed_b), True)]
    verdict.compare(journey, before, after, 0.0, [(before, again)], tmp_path)
    assert journey.status == CHANGED
    assert journey.boxes == {"0": [[32, 288, 208, 368]]}
    for key in ("shot_before", "shot_after"):
        assert Path(journey.files[key]).exists()
    assert Path(journey.files["shot_after"]).read_bytes() == after[0][0]   # plain, no frames


def test_a_screen_that_changes_by_itself_is_not_compared(tmp_path: Path) -> None:
    before = [(png((0, 0, W, H, GREY)), True)]
    again = [(png((0, 0, W, H, BLUE)), True)]
    journey = Journey("Feed")
    verdict.compare(journey, before, [(png((0, 0, W, H, RED)), True)], 0.0,
                      [(before, again)], tmp_path)
    assert journey.status == NOT_COMPARED
    assert journey.noisy == [0]


def test_base_is_recorded_again_after_head(tmp_path: Path) -> None:
    """A feed that changes during the run (here: from the head recording on) changes
    between the two base recordings too, so it is not reported as a change."""
    old, new = png((20, 100, 300, 500, BLUE)), png((20, 100, 300, 500, RED))
    journey, order = _run_with(tmp_path, [old, new, new])
    assert order == ["base.apk", "head.apk", "base.apk"]
    assert journey.status != CHANGED


def _run_with(tmp_path: Path, pictures: list[bytes]) -> tuple[Journey, list[str]]:
    """Run _both on a fake device whose recordings show `pictures` in turn."""
    order: list[str] = []

    class Device:
        installed, phone, status_bar = "", None, 0.035

        def uninstall(self, _app: str) -> None: ...

        def install(self, apk: Path) -> None:
            self.installed = apk.name

    device = Device()

    def take(*_a: object, **_k: object) -> Take:
        order.append(device.installed)
        return Take(None, [(pictures[len(order) - 1], True)])

    rec = Recorder(tmp_path / "home", tmp_path, log=lambda _m: None)
    rec._take = take                                              # type: ignore[method-assign]
    rec._path = lambda *_a: Found([], "launch")                   # type: ignore[method-assign]
    rec._boot = lambda *_a: 0.0                                   # type: ignore[method-assign]
    run = type("R", (), {"journeys": [Journey("Home", how="launch")], "platform": "android",
                         "framework": "x", "app": "pkg"})()
    rec._both(run, device, Path("base.apk"), Path("head.apk"), tmp_path)  # type: ignore[arg-type]
    return run.journeys[0], order


def test_a_change_that_does_not_show_again_is_left_out(tmp_path: Path) -> None:
    left, right = png((60, 300, 100, 400, GREY)), png((200, 300, 240, 400, GREY))
    # base, head, base again: the engine's arrow happened to agree on base; then base3, head2
    journey, order = _run_with(tmp_path, [left, right, left, right, left])
    assert order == ["base.apk", "head.apk", "base.apk", "base.apk", "head.apk"]
    assert journey.status == SAME


def test_a_change_that_shows_every_time_is_kept(tmp_path: Path) -> None:
    blue, red = png(BUTTON), png((40, 300, 200, 360, RED))
    journey, _ = _run_with(tmp_path, [blue, red, blue, blue, red])
    assert journey.status == CHANGED
    assert journey.boxes == {"0": [[32, 288, 208, 368]]}


@pytest.mark.parametrize("colour", [(30, 0, 0), (0, 30, 0), (0, 0, 30)])
def test_a_faint_change_in_one_colour_counts_and_black_is_no_change(
        colour: tuple[int, int, int]) -> None:
    black = (0, 0, W, H, (0, 0, 0))
    assert set(regions.grid(png(black), png(black)).counts) == {0}
    g = regions.grid(png(black), png(black, (32, 320, 48, 336, colour)))
    assert g.hot() == {(320 // 16) * g.cols + 2}
    assert g.counts[(320 // 16) * g.cols + 2] == 256       # the whole block, all of it


def test_a_picture_that_is_no_multiple_of_a_block_has_clean_edges(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(f"{__name__}.W", 330)
    monkeypatch.setattr(f"{__name__}.H", 650)
    assert set(regions.grid(png(BUTTON), png(BUTTON)).counts) == {0}


def test_black_is_black_whatever_number_stands_for_it() -> None:
    """GitHub's Linux gives 16 to 235 where a Mac gives 0 to 255."""
    full = bytes([0] * 20 + [255] * 12) * 16               # 32 x 16: 12 white at the right
    narrow = bytes([16] * 20 + [235] * 12) * 16
    assert regions._count(full, 32, 16, 2, 1) == (0, 192)
    assert regions._count(narrow, 32, 16, 2, 1) == (0, 192)
