"""2K still tours driven by pre-locked spatial anchors."""

from .anchor_loader import (
    OUTPUT_FRAME,
    AnchorBoundsError,
    AnchorInput,
    BakedGridError,
    LoadedPlate,
    Missing2KAssetError,
    SpatialAnchor,
    load_anchors,
    load_plate,
)
from .cli import main, render_manifest


class CrimeScene2KService:
    def render(self, manifest_path: str, stills_dir: str, out_dir: str, scene_id: str | None = None) -> dict:
        return render_manifest(manifest_path, stills_dir, out_dir, scene_id)


__all__ = [
    "OUTPUT_FRAME",
    "AnchorBoundsError",
    "AnchorInput",
    "BakedGridError",
    "CrimeScene2KService",
    "LoadedPlate",
    "Missing2KAssetError",
    "SpatialAnchor",
    "load_anchors",
    "load_plate",
    "main",
    "render_manifest",
]
