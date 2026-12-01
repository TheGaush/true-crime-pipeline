"""Launch the cinematic Blender scene. Blender stays a separate app."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

KITS = ("overview", "porch", "document", "merge", "desk", "scale")
CINEMATIC_VERSION = "10"
SCENE_FILE = Path(__file__).with_name("cinematic_scene.py")
_PROMPT_BOILERPLATE = "no brand name."
_KIT_PLACE = {
    "overview": "studio",
    "porch": "porch",
    "document": "records",
    "merge": "office",
    "desk": "office",
    "scale": "office",
}
# Longer stems first so "doorstep" wins over a shorter neighbor at the same token.
_PLACE_STEMS = (
    ("doorstep", "porch"),
    ("sidewalk", "street"),
    ("neighborhood", "street"),
    ("synthetic", "studio"),
    ("statement", "records"),
    ("document", "records"),
    ("archive", "records"),
    ("privacy", "office"),
    ("accuracy", "office"),
    ("evidence", "office"),
    ("balance", "office"),
    ("street", "street"),
    ("studio", "studio"),
    ("office", "office"),
    ("porch", "porch"),
    ("redact", "records"),
    ("ethic", "office"),
    ("page", "records"),
    ("desk", "office"),
)
_ACTION_STEMS = (
    ("privacy", "weigh"),
    ("accuracy", "weigh"),
    ("balance", "weigh"),
    ("footage", "reach"),
    ("camera", "reach"),
    ("record", "reach"),
    ("folder", "file"),
    ("placed", "file"),
    ("filing", "file"),
    ("review", "read"),
    ("verify", "read"),
    ("check", "read"),
    ("redact", "redact"),
    ("remov", "redact"),
    ("combin", "file"),
    ("weigh", "weigh"),
    ("ethic", "weigh"),
    ("merge", "file"),
    ("merg", "file"),
    ("read", "read"),
    ("file", "file"),
    ("synthetic", "operate"),
)


def choose_kit(scene: dict) -> str:
    """Pick a built-in 3D set from the scene heading, then from the picture prompt."""
    heading = str(scene.get("heading", "")).lower()
    prompt = str(scene.get("image_prompt", "")).lower()
    if "warning" in heading or "synthetic" in heading:
        return "overview"
    for text in (heading, prompt):
        if any(word in text for word in ("ethic", "privacy", "balance", "scale", "timeline")):
            return "scale"
        if "redact" in text or "statement" in text or "document" in text or "archive" in text:
            return "document"
        if any(word in text for word in ("combin", "merg", "synthesis")):
            return "merge"
        if any(word in text for word in ("porch", "house", "street", "neighborhood")):
            return "porch"
        if any(word in text for word in ("case file", "dashboard", "building", "desk", "office", "board")):
            return "desk"
    return "overview"


def _blender_candidates():
    """Mac app bundles first, then a Homebrew or local binary that is not on PATH."""
    roots = (Path("/Applications"), Path.home() / "Applications")
    for root in roots:
        yield root / "Blender.app" / "Contents" / "MacOS" / "Blender"
        if root.is_dir():
            for app in sorted(root.glob("Blender*.app")):
                yield app / "Contents" / "MacOS" / "Blender"
    yield Path("/opt/homebrew/bin/blender")
    yield Path("/usr/local/bin/blender")


def find_blender() -> str | None:
    """The Blender app on this machine, or nothing when it is not installed."""
    env = os.environ.get("BLENDER", "").strip()
    if env and Path(env).is_file():
        return env
    seen: set[str] = set()
    for candidate in _blender_candidates():
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_file():
            return key
    return shutil.which("blender")


def _picture_sentence(prompt: str) -> str:
    """Drop the canned prefix so it cannot pick the place or the action."""
    text = " ".join(str(prompt or "").split())
    marker_at = text.lower().rfind(_PROMPT_BOILERPLATE)
    if marker_at >= 0:
        text = text[marker_at + len(_PROMPT_BOILERPLATE) :]
    return text.strip()


def _last_stem(text: str, table: tuple[tuple[str, str], ...]) -> str | None:
    found = None
    found_at = -1
    for match in re.finditer(r"[a-z0-9]+", text.lower()):
        token = match.group()
        if token.startswith("documentar"):
            continue
        for stem, name in table:
            if token.startswith(stem) and match.start() >= found_at:
                found = name
                found_at = match.start()
                break
    return found


def _explicit_size(text: str) -> str | None:
    found = None
    for token in re.findall(r"[a-z]+", text.lower()):
        if token in ("wide", "medium", "close"):
            found = token
    return found


def plan_shot(narration: str, prompt: str, kit: str) -> dict[str, str]:
    """Choose the place, the action, the shot size, and the light from this line.

    The image sentence picks the place when it names one. Otherwise the narration
    does. A line that says porch is the porch, unless the image sentence names a
    different place on purpose. Shot words in the image sentence win.
    """
    spoken = " ".join(str(narration or "").split())
    picture = _picture_sentence(prompt)
    spoken_place = _last_stem(spoken, _PLACE_STEMS)
    picture_place = _last_stem(picture.lower().replace("desk lamp", "lamp"), _PLACE_STEMS)
    if picture_place and spoken_place == "porch" and picture_place != "porch":
        place = picture_place
    else:
        place = picture_place or spoken_place or _KIT_PLACE.get(kit, "office")
    if spoken_place == "porch" and picture_place is None:
        place = "porch"
    action = _last_stem(f"{spoken} {picture}", _ACTION_STEMS)
    if action is None:
        action = "weigh" if kit == "scale" else "operate" if place == "studio" else "watch"
    size = _explicit_size(picture) or _explicit_size(spoken)
    if size is None:
        if action == "redact" or place == "records":
            size = "close"
        elif place == "street":
            size = "wide"
        else:
            size = "medium"
    blob = f"{spoken} {picture}".lower()
    if "storm" in blob:
        light = "storm"
    elif "lamp" in blob or place in ("office", "records", "studio"):
        light = "lamp"
    else:
        light = "night"
    return {"place": place, "action": action, "size": size, "light": light}


def spoken_line(scene: dict) -> str:
    """The words this shot has to show: heading, narration, and picture sentence."""
    raw = " ".join(str(scene.get(key, "")) for key in ("heading", "narration", "image_prompt"))
    cleaned = "".join(character if character.isalnum() or character == " " else " " for character in raw)
    return " ".join(cleaned.split())[:480]


def render_with_blender(
    binary: str,
    out_file: Path,
    seconds: float,
    kit: str,
    *,
    samples: int = 24,
    fps: int = 30,
    width: int = 1920,
    height: int = 1080,
    frame: int | None = None,
    heading: str = "Scene",
    line: str = "",
    narration: str = "",
    prompt: str = "",
) -> None:
    """Render one cinematic scene. A PNG path, or frame, renders a single still."""
    out_file.parent.mkdir(parents=True, exist_ok=True)
    spoken = narration or line
    plan = plan_shot(spoken, prompt, kit if kit in KITS else "overview")
    command = [
        binary,
        "--background",
        "--factory-startup",
        "--python",
        str(SCENE_FILE),
        "--",
        "--out",
        str(out_file),
        "--seconds",
        f"{max(2.0, seconds):.3f}",
        "--kit",
        kit if kit in KITS else "overview",
        "--fps",
        str(fps),
        "--samples",
        str(samples),
        "--width",
        str(width),
        "--height",
        str(height),
        "--heading",
        " ".join(heading.split())[:28] or "Scene",
        "--line",
        spoken_line({"narration": spoken, "image_prompt": _picture_sentence(prompt)}) or "Scene",
        "--place",
        plan["place"],
        "--action",
        plan["action"],
        "--size",
        plan["size"],
        "--light",
        plan["light"],
    ]
    if frame is not None:
        command.extend(["--frame", str(frame)])
    subprocess.run(command, text=True)
    # Blender prints "Blender quit" and may exit non-zero after a finished file.
    # That exit, between scenes, is a normal end. Only a missing picture is a failure.
    if out_file.is_file() and out_file.stat().st_size > 800:
        return
    raise RuntimeError(
        "Blender did not finish the cinematic scene. "
        f"The scene file is {SCENE_FILE}."
    )
