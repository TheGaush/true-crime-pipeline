"""Offline gates for the Gemini image adapter. No socket and no spend."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

_PATH = Path(__file__).resolve().parents[1] / "src" / "flow_adapter" / "image_api.py"
_SPEC = importlib.util.spec_from_file_location("tc154_image", _PATH)
assert _SPEC and _SPEC.loader
api = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = api
_SPEC.loader.exec_module(api)

PARCHMENT = api.PARCHMENT
INK = api.INK
BLOOD = (201, 42, 42)
SKIN = (180, 133, 109)
INSTRUCTION = "isolate overturned wooden chair, dim overhead light"
SUFFIX = (
    "Law 12 documentary charcoal and ink on warm parchment. "
    "No crimson blood. No photorealistic human faces. "
    "No baked-in text. No 10x10 grid markings."
)


class Scripted:
    def __init__(self, images):
        self.images = list(images)
        self.payloads = []

    def generate(self, payload):
        self.payloads.append(payload)
        return self.images.pop(0)

    def edit(self, payload, base):
        self.payloads.append(payload)
        image = self.images.pop(0)
        return image(base) if callable(image) else image


def _plate(width=2048, height=1152, color=PARCHMENT) -> Image.Image:
    return Image.new("RGB", (width, height), color)


def _save(tmp_path: Path, image: Image.Image, name="plate.png") -> Path:
    path = tmp_path / name
    image.save(path, format="PNG")
    return path


def _caption(image: Image.Image, text: str, xy=(80, 180)) -> Image.Image:
    edited = image.copy()
    ImageDraw.Draw(edited).text(xy, text, fill=INK, font=ImageFont.load_default())
    return edited


def _grid(image: Image.Image) -> Image.Image:
    array = _rgb(image)
    height, width = array.shape[:2]
    for index in range(1, 10):
        x = index * width // 10
        y = index * height // 10
        array[:, x : x + 2] = INK
        array[y : y + 2, :] = INK
    return Image.fromarray(array, mode="RGB")


def _face(image: Image.Image) -> Image.Image:
    edited = image.copy()
    draw = ImageDraw.Draw(edited)
    draw.rectangle([400, 300, 425, 327], fill=SKIN)
    draw.rectangle([404, 306, 408, 310], fill=(15, 12, 10))
    draw.rectangle([416, 306, 420, 310], fill=(15, 12, 10))
    draw.rectangle([408, 318, 417, 322], fill=(25, 18, 16))
    return edited


def _reflow(image: Image.Image) -> Image.Image:
    array = _rgb(image)
    height, width = array.shape[:2]
    array[: height // 2, : width // 2] = INK
    array[height // 2 :, : width // 2] = INK
    array[height // 2 :, width // 2 :] = INK
    return Image.fromarray(array, mode="RGB")


def _rgb(image: Image.Image):
    import numpy as np

    return np.array(image.convert("RGB"))


def test_payload_pins_2k_and_law12_suffix(tmp_path: Path) -> None:
    plate = api.charcoal_plate()
    transport = Scripted([plate])
    made = api.generate_clean_2k_still(
        "empty hallway",
        {
            "palette": "charcoal-parchment",
            "model_id": "gemini-image",
            "seed": 7,
            "output_path": str(tmp_path / "plates" / "hall.png"),
        },
        transport,
    )
    assert made.width == 2560 and made.height == 1440
    assert made.payloads[0] == {
        "api": "gemini_image_api",
        "model": "gemini-image",
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "text": (
                            "empty hallway\n"
                            "Palette: charcoal-parchment. Atmospheric charcoal-parchment crime-scene plate, 16:9.\n"
                            f"{SUFFIX}"
                        )
                    }
                ],
            }
        ],
        "generation_config": {
            "response_modalities": ["IMAGE"],
            "image_config": {"aspect_ratio": "16:9", "image_size": "2K"},
            "seed": 7,
        },
    }
    assert made.path is not None
    with Image.open(made.path) as saved:
        assert saved.size == (2560, 1440)
        assert api.audit_still(saved.convert("RGB")) == ()
    assert api.audit_still(plate) == ()


def test_narrow_plate_is_rerequested_then_refused() -> None:
    narrow = _plate(1024, 576)
    transport = Scripted([narrow, narrow])
    with pytest.raises(api.ImageResolutionError) as raised:
        api.generate_clean_2k_still("hallway", {"palette": "charcoal-parchment"}, transport)
    assert api.UNDER_MIN_WIDTH in raised.value.codes
    assert len(transport.payloads) == 2
    assert all(
        body["generation_config"]["image_config"]["image_size"] == "2K" for body in transport.payloads
    )

    short = Scripted([_plate(2048, 1151), _plate(2048, 1151)])
    with pytest.raises(api.ImageResolutionError) as short_error:
        api.generate_clean_2k_still("hallway", {"palette": "charcoal-parchment"}, short)
    assert api.UNDER_MIN_HEIGHT in short_error.value.codes

    width_miss = Scripted([_plate(2047, 1152), _plate(2047, 1152)])
    with pytest.raises(api.ImageResolutionError) as width_error:
        api.generate_clean_2k_still("hallway", {"palette": "charcoal-parchment"}, width_miss)
    assert api.UNDER_MIN_WIDTH in width_error.value.codes

    recovered = Scripted([narrow, _plate(2048, 1152)])
    made = api.generate_clean_2k_still("hallway", {"palette": "charcoal-parchment"}, recovered)
    assert made.width == 2048 and made.height == 1152
    assert len(recovered.payloads) == 2


def test_baked_in_text_and_10x10_grid_are_refused(tmp_path: Path) -> None:
    caption = _caption(_plate(), "CASE FILE 14")
    letter = _caption(_plate(), "A")
    grid = _grid(_plate())
    dest = tmp_path / "grid.png"
    text_transport = Scripted([caption])
    with pytest.raises(api.ImageSafetyError) as text_error:
        api.generate_clean_2k_still(
            "hallway",
            {"palette": "charcoal-parchment", "output_path": str(dest)},
            text_transport,
        )
    assert text_error.value.code == api.BAKED_IN_TEXT
    assert not dest.exists()

    assert api.audit_still(letter) == ()
    grid_transport = Scripted([grid])
    with pytest.raises(api.ImageSafetyError) as grid_error:
        api.generate_clean_2k_still("hallway", {"palette": "charcoal-parchment"}, grid_transport)
    assert grid_error.value.code == api.BAKED_IN_GRID

    mullions = _plate()
    draw = ImageDraw.Draw(mullions)
    for index in range(3):
        x = 400 + index * 180
        draw.rectangle([x, 80, x + 6, 1000], fill=INK)
    assert api.audit_still(mullions) == ()


def test_crimson_and_photorealistic_face_are_refused() -> None:
    speck = _plate()
    ImageDraw.Draw(speck).rectangle([300, 300, 334, 300], fill=BLOOD)  # 35 pixels
    small = _plate()
    ImageDraw.Draw(small).rectangle([300, 300, 333, 300], fill=BLOOD)  # 34 pixels
    split = _plate()
    draw = ImageDraw.Draw(split)
    draw.rectangle([300, 300, 303, 304], fill=BLOOD)
    draw.rectangle([900, 700, 903, 704], fill=BLOOD)
    amber = _plate()
    ImageDraw.Draw(amber).rectangle([200, 200, 280, 320], fill=api.AMBER)
    face = _face(_plate())

    assert api.audit_still(amber) == ()
    assert api.audit_still(small) == ()
    assert api.audit_still(split) == ()
    with pytest.raises(api.ImageSafetyError) as blood:
        api.generate_clean_2k_still("hallway", {"palette": "charcoal-parchment"}, Scripted([speck]))
    assert blood.value.code == api.CRIMSON_BLOOD
    with pytest.raises(api.ImageSafetyError) as faced:
        api.generate_clean_2k_still("hallway", {"palette": "charcoal-parchment"}, Scripted([face]))
    assert faced.value.code == api.PHOTOREALISTIC_FACE


def test_multiturn_edit_keeps_outside_quadrants(tmp_path: Path) -> None:
    base = api.charcoal_plate(2048, 1152)
    path = _save(tmp_path, base)
    transport = Scripted([lambda image: api.isolate_clue(image, 4)])
    edited = api.edit_still_multiturn(path, INSTRUCTION, 4, transport)
    assert edited.ssim is not None and edited.ssim >= 0.85
    assert edited.warning is None
    body = edited.payloads[0]
    assert body["generation_config"]["seed"] == 4
    assert body["generation_config"]["image_config"] == {"aspect_ratio": "16:9", "image_size": "2K"}
    assert [turn["role"] for turn in body["contents"]] == ["user", "model", "user"]
    assert body["contents"][1]["parts"][0]["inline_data"] == {
        "mime_type": "image/png",
        "path": str(path),
        "sha256": api.pixel_sha256(base),
    }
    assert body["contents"][2]["parts"][0]["text"] == (
        f"{INSTRUCTION}\n"
        "Keep the room geometry locked. Change only the named clue and its light.\n"
        f"{SUFFIX}"
    )
    assert body["contents"][0]["parts"][0]["text"] == (
        "Locked charcoal-parchment plate. Do not redraw the room."
    )


def test_room_shift_retries_once_then_refuses(tmp_path: Path) -> None:
    base = api.charcoal_plate(2048, 1152)
    path = _save(tmp_path, base)
    shifted = _reflow(base)
    assert api.audit_still(shifted) == ()
    assert api.outside_quadrant_ssim(base, shifted) < 0.85

    recover = Scripted([shifted, lambda image: api.isolate_clue(image, 2)])
    edited = api.edit_still_multiturn(path, INSTRUCTION, 2, recover)
    assert edited.ssim is not None and edited.ssim >= 0.85
    assert edited.warning == api.ROOM_GEOMETRY_RETRY
    assert len(recover.payloads) == 2
    assert recover.payloads[1]["contents"][-1]["parts"][0]["text"] == api.LOCK_RETRY_TEXT
    assert recover.payloads[1]["generation_config"]["image_config"]["image_size"] == "2K"

    refuse = Scripted([shifted, shifted])
    with pytest.raises(api.RoomLockError) as locked:
        api.edit_still_multiturn(path, INSTRUCTION, 2, refuse)
    assert locked.value.ssim < 0.85
    assert len(refuse.payloads) == 2


def test_offline_mock_round_trip_has_no_client(tmp_path: Path) -> None:
    import ast

    source = _PATH.read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    for token in ("urllib", "httpx", "requests", "socket", "genai"):
        assert token not in imported
    assert "GEMINI_API_KEY" not in source
    made = api.generate_clean_2k_still(
        "empty hallway",
        {"palette": "charcoal-parchment", "output_path": str(tmp_path / "plate.png")},
    )
    assert made.width >= 2048 and made.height >= 1152
    assert made.payloads[0]["generation_config"]["image_config"]["image_size"] == "2K"
    edited = api.edit_still_multiturn(made.path, INSTRUCTION, 3)
    assert edited.ssim is not None and edited.ssim >= 0.85
    assert edited.warning is None
    assert isinstance(made.image, Image.Image)


def test_under_width_base_is_not_sent(tmp_path: Path) -> None:
    path = _save(tmp_path, _plate(1024, 576))
    transport = Scripted([])
    with pytest.raises(api.ImageResolutionError) as raised:
        api.edit_still_multiturn(path, INSTRUCTION, 1, transport)
    assert api.UNDER_MIN_WIDTH in raised.value.codes
    assert transport.payloads == []
