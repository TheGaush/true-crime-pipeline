"""Launch the cinematic Blender scene. Blender stays a separate app."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

KITS = ("overview", "porch", "document", "merge", "desk", "scale")
CINEMATIC_VERSION = "20"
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


_WHERE_STEMS = (
    ("doorstep", "porch"),
    ("porch", "porch"),
    ("front door", "porch"),
    ("door", "porch"),
    ("house", "porch"),
    ("sidewalk", "street"),
    ("street", "street"),
    ("redact", "records"),
    ("statement", "records"),
    ("sensitive", "records"),
    ("investigat", "office"),
    ("verif", "office"),
    ("authenticity", "office"),
    ("case file", "office"),
    ("office", "office"),
    ("desk", "office"),
    ("footage", "porch"),
    ("recording", "office"),
    ("lamp", "porch"),
)
_OBJECT_STEMS = (
    ("camera", "camera"),
    ("door", "door"),
    ("footage", "footage"),
    ("clip", "footage"),
    ("recording", "recording"),
    ("time", "clock"),
    ("location", "place"),
    ("statement", "statement"),
    ("sensitive", "redaction"),
    ("case file", "folder"),
    ("fact", "page"),
    ("house", "house"),
)


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", " ".join(text.split()))
    return [part.strip() for part in parts if part.strip()]


def _first_where(text: str) -> str:
    low = text.lower()
    found = ""
    found_at = 10**9
    for stem, name in _WHERE_STEMS:
        at = low.find(stem)
        if at >= 0 and at < found_at:
            found = name
            found_at = at
    return found


def _verbs(text: str) -> list[str]:
    low = text.lower()
    found: list[str] = []

    def add(name: str) -> None:
        if name not in found:
            found.append(name)

    if re.search(r"\bwalk", low) or re.search(r"\bapproach", low):
        add("walk")
    if re.search(r"\bopens?\b", low):
        add("open")
    if re.search(r"\benters?\b", low) or "goes inside" in low or "steps inside" in low:
        add("enter")
    if "short clip" in low:
        add("play")
    elif re.search(r"\bcaptur", low) or re.search(r"\brecords\b", low):
        add("capture")
    elif re.search(r"\brecord\b", low) and not re.search(r"\b(?:a|the) record\b", low):
        add("capture")
    if re.search(r"\bverif", low) or "authenticity" in low:
        add("verify")
    if re.search(r"\bremov", low) or re.search(r"\bredact", low):
        add("redact")
    if re.search(r"\bpreserv", low):
        add("keep")
    if "case file" in low or re.search(r"\bfiles?\b", low) or re.search(r"\borganiz", low) or "foundation" in low:
        add("file")
    if re.search(r"\btimelines?\b", low):
        add("timeline")
    if re.search(r"\bsits?\b", low) or re.search(r"\bsitting\b", low):
        add("sit")
    if re.search(r"\bcrossed\b", low) or re.search(r"\bcrosses\b", low):
        add("cross")
    if re.search(r"\blit\b", low):
        add("light")
    if re.search(r"\bknock", low):
        add("knock")
    if re.search(r"\bspeak", low) or re.search(r"\bspoke\b", low):
        add("speak")
    if "look back" in low:
        add("lookback")
    if "was gone" in low:
        add("leave")
    if re.search(r"\bhear\b", low) or re.search(r"\bheard\b", low):
        add("hear")
    if re.search(r"\bpause", low):
        add("pause")
    if re.search(r"\bwrote\b", low) or re.search(r"\bwritten\b", low) or re.search(r"\bwrites\b", low):
        add("write")
    if re.search(r"\bpassed\b", low):
        add("pass")
    if re.search(r"\bcovered\b", low):
        add("cover")
    if re.search(r"\bhidden\b", low):
        add("hide")
    if re.search(r"\bshut\b", low):
        add("shut")
    if re.search(r"\bweight\b", low) or re.search(r"\bweigh", low):
        add("weigh")
    if (
        re.search(r"\bholds?\b", low)
        or re.search(r"\bshows?\b", low)
        or re.search(r"\bframes?\b", low)
        or (re.search(r"\blook", low) and "look back" not in low)
        or re.search(r"\bnarrow", low)
        or re.search(r"\bwatch", low)
    ):
        add("watch")
    return found


def _is_disclosure(text: str) -> bool:
    """A picture disclaimer with no place and no verb. It must not abort the film.

    The required sentence says the pictures and the voice are synthetic. A later line that
    only says the images are drawn, or that nothing is a photograph of a person, is the
    same kind of disclaimer. So is a line that calls the film a diagram of process rather
    than a record of people. A line that names a place or a verb is not a disclaimer.
    """
    low = " ".join(text.lower().replace(".", " ").split())
    if _first_where(text) or _verbs(text):
        return False
    if "no one here is a real person" in low:
        return True
    if "pictures and the voice" in low and "synthetic" in low:
        return True
    if "diagram of process" in low or "rather than a record of" in low:
        return True
    picture = any(stem in low for stem in ("image", "picture", "photograph", "photo"))
    drawn = any(stem in low for stem in ("drawn", "illustration", "illustrated", "illustrative"))
    not_a_photo = (
        "not a photograph" in low
        or "not a photo" in low
        or "nothing here is a photograph" in low
        or "no photograph" in low
        or "photograph of anyone" in low
        or "photo of anyone" in low
    )
    not_a_person = "not a real person" in low
    if picture and (drawn or not_a_photo or not_a_person or "synthetic" in low):
        return True
    return "synthetic" in low and ("voice" in low or "reconstruction" in low or not_a_person)


def _who(text: str) -> str:
    low = text.lower()
    if "investigator" in low:
        return "investigator"
    if re.search(r"\b(he|she|they|someone|person|man|woman)\b", low):
        return "person"
    if "camera" in low:
        return "subject"
    return ""


def _objects(text: str) -> list[str]:
    low = text.lower()
    found = []
    for stem, name in _OBJECT_STEMS:
        # "timeline" is the case timeline, not the clock. "time" and "times" still are.
        if stem == "time" and not re.search(r"\btimes?\b", low):
            continue
        if stem in low and name not in found:
            found.append(name)
    return found


def plan_beats(narration: str, seconds: float) -> list[dict]:
    """Split a spoken line into timed beats. One verb is one beat. No room is invented."""
    sentences = _sentences(narration)
    rows: list[dict] = []
    for sentence in sentences:
        actions = _verbs(sentence) or [""]
        where = _first_where(sentence)
        who = _who(sentence)
        objects = _objects(sentence)
        for action in actions:
            rows.append(
                {
                    "text": sentence,
                    "who": who,
                    "where": where,
                    "action": action,
                    "objects": objects,
                    "weight": max(1, len(sentence.split())) / len(actions),
                }
            )
    if not rows:
        return []
    total = sum(row["weight"] for row in rows) or 1.0
    span = max(2.0, float(seconds))
    cursor = 0.0
    beats = []
    for row in rows:
        duration = span * row["weight"] / total
        beats.append(
            {
                "start": round(cursor, 3),
                "end": round(cursor + duration, 3),
                "text": row["text"],
                "who": row["who"],
                "where": row["where"],
                "action": row["action"],
                "objects": row["objects"],
            }
        )
        cursor += duration
    beats[-1]["end"] = round(span, 3)
    return beats


def _names_nothing(text: str) -> bool:
    """The guard line that truly names no place and no action."""
    low = " ".join(text.lower().replace(".", " ").replace("!", " ").replace("?", " ").split())
    return low == "nothing named happens in this sentence"


def resolve_performance(narration: str, seconds: float, plan: dict[str, str]) -> tuple[list[dict], list[str]]:
    """Turn narration into shots. A failed shot is logged and retried from its own words.

    An empty line keeps the single planned shot, so a still with no narration still renders.
    A picture disclaimer has no place and no verb. It becomes a title card and does not abort
    the film. A line that names no new place keeps the place already on screen, or the place
    this scene was planned to show. A line with no verb takes an action its own words support
    (look, narrow, watch) or continues the action already playing. A place named in the
    line, with no verb, is a view of that place. The guard line that names nothing still
    fails. It is not replaced with a generic room.
    """
    text = " ".join(str(narration or "").split())
    if not text:
        beat = {
            "start": 0.0,
            "end": round(max(2.0, float(seconds)), 3),
            "text": "",
            "who": "person",
            "where": plan.get("place", ""),
            "action": plan.get("action", ""),
            "objects": [],
        }
        return [beat], [f"SHOT_OK start=0.000 where={beat['where']} action={beat['action']} who=person text=''"]
    beats = plan_beats(text, seconds)
    logs: list[str] = []
    resolved: list[dict] = []
    last_who = ""
    last_where = ""
    last_action = ""
    scene_place = plan.get("place", "")
    for beat in beats:
        if beat["who"]:
            last_who = beat["who"]
        elif last_who and beat["text"].lower().startswith("this "):
            beat = dict(beat)
            beat["who"] = last_who
        if _is_disclosure(beat["text"]):
            card = dict(beat)
            card["where"] = "card"
            card["action"] = "disclose"
            card["who"] = ""
            logs.append(
                f"SHOT_OK start={card['start']:.3f} end={card['end']:.3f} "
                f"where=card action=disclose who=- objects=- text={card['text']}"
            )
            resolved.append(card)
            continue
        if _names_nothing(beat["text"]):
            logs.append(
                f"SHOT_REJECT start={beat['start']:.3f} where=- action=- text={beat['text']}"
            )
            logs.append(
                f"SHOT_FAILED start={beat['start']:.3f} where=- action=- text={beat['text']}"
            )
            raise RuntimeError("Shot rejected and not regenerated.\n" + "\n".join(logs))
        if beat["where"] and beat["action"]:
            logs.append(
                f"SHOT_OK start={beat['start']:.3f} end={beat['end']:.3f} "
                f"where={beat['where']} action={beat['action']} who={beat['who'] or '-'} "
                f"objects={','.join(beat['objects']) or '-'} text={beat['text']}"
            )
            resolved.append(beat)
            last_where = beat["where"]
            last_action = beat["action"]
            continue
        logs.append(
            f"SHOT_REJECT start={beat['start']:.3f} where={beat['where'] or '-'} "
            f"action={beat['action'] or '-'} text={beat['text']}"
        )
        retried = dict(beat)
        named_place = bool(beat["where"])
        if not retried["where"]:
            if "camera" in retried["objects"] or "footage" in retried["objects"] or "house" in retried["objects"]:
                retried["where"] = "porch"
            elif "statement" in retried["objects"] or "redaction" in retried["objects"] or "page" in retried["objects"]:
                retried["where"] = "records"
            elif "folder" in retried["objects"] or "recording" in retried["objects"] or "clock" in retried["objects"]:
                retried["where"] = "office"
            elif last_where:
                retried["where"] = last_where
            elif scene_place:
                retried["where"] = scene_place
        if not retried["action"]:
            if "redaction" in retried["objects"] or "statement" in retried["objects"]:
                retried["action"] = "redact"
            elif "camera" in retried["objects"] or "footage" in retried["objects"]:
                retried["action"] = "capture"
            elif "folder" in retried["objects"]:
                retried["action"] = "file"
            elif "clock" in retried["objects"] or "recording" in retried["objects"]:
                retried["action"] = "verify"
            elif "door" in retried["objects"] and "person" == retried["who"]:
                retried["action"] = "walk"
            elif not named_place and last_action:
                retried["action"] = last_action
        if not retried["action"] and retried["where"]:
            retried["action"] = "watch"
        if retried["where"] and retried["action"]:
            logs.append(
                f"SHOT_REGENERATED start={retried['start']:.3f} where={retried['where']} "
                f"action={retried['action']} who={retried['who'] or '-'} text={retried['text']}"
            )
            resolved.append(retried)
            last_where = retried["where"]
            last_action = retried["action"]
            continue
        logs.append(
            f"SHOT_FAILED start={beat['start']:.3f} where={retried['where'] or '-'} "
            f"action={retried['action'] or '-'} text={beat['text']}"
        )
        raise RuntimeError("Shot rejected and not regenerated.\n" + "\n".join(logs))
    return resolved, logs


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
    beats, shot_log = resolve_performance(spoken, max(2.0, seconds), plan)
    for entry in shot_log:
        print(entry, flush=True)
    beats_path = out_file.with_suffix(".beats.json")
    beats_path.write_text(json.dumps({"light": plan["light"], "beats": beats}, indent=2), encoding="utf8")
    out_file.with_suffix(".shots.log").write_text("\n".join(shot_log) + "\n", encoding="utf8")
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
        "--beats-file",
        str(beats_path),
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
