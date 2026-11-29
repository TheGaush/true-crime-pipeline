"""Offline safe-zone scans. The module is loaded from its file, not the package."""

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

_PATH = Path(__file__).resolve().parents[1] / "src" / "agent6_mastering" / "safe_zone_scanner.py"
_SPEC = importlib.util.spec_from_file_location("tc169_zone", _PATH)
assert _SPEC and _SPEC.loader
zone = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = zone
_SPEC.loader.exec_module(zone)

_WIDTH = 1920
_HEIGHT = 1080
_INK = (27, 27, 29)
_CALLOUT = (0xC9, 0x2A, 0x2A)
_FONT_PATH = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
_FONT = ImageFont.truetype(str(_FONT_PATH), 42)


def _parchment() -> np.ndarray:
    ys = np.linspace(0, 1, _HEIGHT, dtype=np.float32)[:, None, None]
    xs = np.linspace(0, 1, _WIDTH, dtype=np.float32)[None, :, None]
    top = np.array([243, 238, 228], dtype=np.float32)
    bottom = np.array([214, 204, 186], dtype=np.float32)
    rgb = top * (1.0 - ys) + bottom * ys
    rgb = rgb + (xs - 0.5) * np.array([8, 5, 3], dtype=np.float32)
    return np.clip(rgb, 0, 255).astype(np.uint8)


def _paint(base: np.ndarray) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    image = Image.fromarray(base.copy())
    return image, ImageDraw.Draw(image)


def _assert_box(box, x0, y0, x1, y1) -> None:
    assert box[0] >= x0 and box[1] >= y0 and box[2] < x1 and box[3] < y1, box


def _bottom_text_frame() -> np.ndarray:
    image, draw = _paint(_parchment())
    origin = (220, 990)
    text = "STATE STREET  12:41 AM"
    _assert_box(draw.textbbox(origin, text, font=_FONT), 96, 973, 1805, _HEIGHT)
    draw.text(origin, text, fill=_INK, font=_FONT)
    return np.asarray(image)


def _top_text_frame() -> np.ndarray:
    image, draw = _paint(_parchment())
    origin = (420, 8)
    text = "CHAPTER ONE"
    _assert_box(draw.textbbox(origin, text, font=_FONT), 96, 0, 1805, 65)
    draw.text(origin, text, fill=_INK, font=_FONT)
    return np.asarray(image)


def _left_text_frame() -> np.ndarray:
    image, draw = _paint(_parchment())
    origin = (6, 470)
    text = "ID"
    _assert_box(draw.textbbox(origin, text, font=_FONT), 0, 65, 96, 973)
    draw.text(origin, text, fill=_INK, font=_FONT)
    return np.asarray(image)


def _right_callout_frame() -> np.ndarray:
    image, draw = _paint(_parchment())
    draw.rectangle((1812, 420, 1896, 640), fill=_CALLOUT)
    return np.asarray(image)


def _centered_card_frame() -> np.ndarray:
    image, draw = _paint(_parchment())
    draw.rectangle((400, 300, 1520, 780), fill=(250, 246, 238))
    draw.text((480, 470), "THE NIGHT DESK", fill=_INK, font=_FONT)
    draw.rectangle((860, 400, 1060, 470), fill=_CALLOUT)
    return np.asarray(image)


def _axon_frame() -> np.ndarray:
    image = Image.fromarray(np.full((_HEIGHT, _WIDTH, 3), (24, 26, 22), dtype=np.uint8))
    draw = ImageDraw.Draw(image)
    draw.text((1460, 8), "AXON BODY 3  2024-03-12", fill=(245, 245, 245), font=_FONT)
    return np.asarray(image)


def _wall() -> np.ndarray:
    rng = np.random.default_rng(0)
    wall = np.full((_HEIGHT, _WIDTH, 3), (48, 44, 40), dtype=np.int16)
    wall += rng.integers(-2, 3, size=wall.shape)
    return np.clip(wall, 0, 255).astype(np.uint8)


def _parchment_edge() -> np.ndarray:
    frame = _parchment()
    frame[1000:, :] = (205, 191, 168)
    return frame


def _sides(hits) -> list[str]:
    return [hit.margin_side for hit in hits]


def test_bottom_bar_text_is_caught_with_scene_and_time():
    hits = zone.scan_frame(_bottom_text_frame(), "bleed", 2.0)
    assert hits == [("bleed", "bottom", 2.0)]
    assert hits[0].scene_id == "bleed"
    assert hits[0].margin_side == "bottom"
    assert hits[0].timestamp_sec == 2.0


def test_top_left_glyphs_and_crimson_callout_are_caught():
    assert _sides(zone.scan_frame(_top_text_frame(), "title", 3.0)) == ["top"]
    assert _sides(zone.scan_frame(_left_text_frame(), "rail", 3.0)) == ["left"]
    assert _sides(zone.scan_frame(_right_callout_frame(), "callout", 3.5)) == ["right"]


def test_parchment_gradient_edge_and_full_bleed_pass():
    assert zone.scan_frame(_parchment(), "paper", 1.0) == []
    assert zone.scan_frame(_parchment_edge(), "edge", 1.0) == []
    assert zone.scan_frame(_wall(), "room", 1.0) == []
    assert zone.scan_frame(_centered_card_frame(), "card", 1.0) == []


def test_foia_bodycam_stamp_passes_and_the_same_stamp_is_caught_otherwise():
    stamp = _axon_frame()
    caught = zone.scan_frame(stamp, "plate", 9.0, visual_engine="STILL_2K_PANZOOM")
    assert [hit.margin_side for hit in caught] == ["top", "right"]
    assert zone.scan_frame(stamp, "bodycam", 9.0, visual_engine="FOIA_REAL_FOOTAGE") == []
    assert zone.scan_frame(stamp, "bodycam", 9.0, exempt_safe_zone_foia=True) == []

    foia = {
        "scene_id": "bodycam",
        "duration_sec": 4.0,
        "start_sec": 20.0,
        "visual_engine": "FOIA_REAL_FOOTAGE",
    }
    flagged = {
        "scene_id": "bodycam",
        "duration_sec": 4.0,
        "visual_engine": "FLOW_HERO_VIDEO",
        "exempt_safe_zone_foia": True,
    }
    assert zone.scan_scene(foia, lambda _ts: stamp) == []
    assert zone.scan_scene(flagged, lambda _ts: stamp) == []


def test_scene_samples_quarter_half_and_three_quarter():
    assert zone.SAMPLE_FRACTIONS == (0.25, 0.5, 0.75)
    assert zone.sample_timestamps(8.0, 4.0) == (6.0, 8.0, 10.0)
    clean = _parchment()
    dirty = _bottom_text_frame()
    seen: list[float] = []

    def frame_at(timestamp: float) -> np.ndarray:
        seen.append(timestamp)
        return dirty if timestamp == 8.0 else clean

    scene = {
        "scene_id": "bleed",
        "duration_sec": 8.0,
        "start_sec": 4.0,
        "visual_engine": "STILL_2K_PANZOOM",
    }
    hits = zone.scan_scene(scene, frame_at)
    assert seen == [6.0, 8.0, 10.0]
    assert hits == [("bleed", "bottom", 8.0)]

    repeated = zone.scan_scene(scene, lambda _ts: dirty)
    assert [(hit.margin_side, hit.timestamp_sec) for hit in repeated] == [
        ("bottom", 6.0),
        ("bottom", 8.0),
        ("bottom", 10.0),
    ]


def test_scanner_does_not_rewrite_a_master_file(tmp_path: Path):
    master = tmp_path / "final_1080p30.mp4"
    master.write_bytes(b"\x00\x00\x00\x18ftypmp42-synthetic-master")
    before = master.read_bytes()
    scene = {
        "scene_id": "bleed",
        "duration_sec": 4.0,
        "visual_engine": "CODE_STICKMAN",
    }
    with pytest.raises(TypeError):
        zone.scan_scene(scene, master)
    hits = zone.scan_scene(scene, lambda _ts: _parchment())
    assert hits == []
    assert master.read_bytes() == before
    assert list(tmp_path.iterdir()) == [master]
