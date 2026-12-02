"""Opt-in episode that calls DeepSeek and Gemini. The default runner never imports the network."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from integration_bridge.blender_scene import (
    CINEMATIC_VERSION,
    choose_kit,
    find_blender,
    render_with_blender,
    spoken_line,
)
from integration_bridge.infographic_motion import PICTURE_VERSION, render_infographic
from integration_bridge.mvp_slice import REPO, screen_narration

DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
SCENE_COUNT = 6
VOICE = "Charon"
VOICE_STYLE = "calm male documentary narrator, measured pace, clear American English"
IMAGE_MODEL = "gemini-3.1-flash-lite-image"
TTS_MODEL = "gemini-3.8-flash-tts"
DISCLOSURE = "The pictures and the voice in this film are synthetic."


class LiveError(RuntimeError):
    pass


def load_env(directory: Path) -> None:
    """Fill empty variables from a local .env. Existing variables stay as they are."""
    file = directory / ".env"
    if not file.is_file():
        return
    for raw in file.read_text(encoding="utf8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        if "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip().strip('"').strip("'")
        if name and not os.environ.get(name, "").strip():
            os.environ[name] = value


def run_live(
    out_dir: Path,
    topic: str,
    *,
    post=None,
    env_dir: Path | None = None,
    ask_image=None,
    blender_bin: str | None = None,
) -> dict:
    """Write a 1080p episode. Blender builds each picture when it is installed. Gemini speaks."""
    if env_dir is not None:
        load_env(env_dir)
    else:
        load_env(Path.cwd())
        load_env(REPO)
    topic = " ".join(topic.split())
    if len(topic) < 8:
        raise LiveError("Pass a topic of at least a few words with --topic.")
    deepseek = _key("DEEPSEEK_API_KEY")
    gemini = _key("GEMINI_API_KEY")
    transport = post or http_post
    ask = ask_image or _ask_image_path
    stills = blender_bin == ""
    if not stills:
        if blender_bin and not Path(blender_bin).is_file():
            raise LiveError(f"BLENDER is set, but that file is not there: {blender_bin}")
        blender_bin = blender_bin or find_blender()
        if not blender_bin:
            raise LiveError(
                "Blender was not found, so this preview did not draw the flat 2D scenes. "
                "Install Blender, or set BLENDER to the app binary, for example "
                "BLENDER=/Applications/Blender.app/Contents/MacOS/Blender"
            )
    out_dir.mkdir(parents=True, exist_ok=True)
    scenes = _saved_scenes(out_dir, topic)
    if scenes is None:
        print("Writing the script with DeepSeek.", flush=True)
        scenes = plan_scenes(transport, deepseek, topic)
        (out_dir / "script.json").write_text(json.dumps({"topic": topic, "scenes": scenes}, indent=2), encoding="utf8")
    else:
        print("Using the script already saved in this folder.", flush=True)
    brief_file = out_dir / "image-briefs.txt"
    if stills:
        briefs = [format_image_request(index, scene) for index, scene in enumerate(scenes, start=1)]
        brief_file.write_text("\n\n".join(briefs) + "\n", encoding="utf8")
        print(
            f"All {SCENE_COUNT} prompts are saved in {brief_file}",
            flush=True,
        )
    else:
        print(
            f"Building a cinematic scene for each line with Blender ({blender_bin}). "
            f"The voice is the male narrator {VOICE}. Saved female recordings are not reused.",
            flush=True,
        )
    clips: list[Path] = []
    spoken = 0
    quota_note = ""
    for index, scene in enumerate(scenes, start=1):
        voice, spent, quota_note = _scene_voice(
            out_dir, index, scene["narration"], transport, gemini, quota_note
        )
        spoken += spent
        if stills:
            image = take_picture(out_dir, index, scene, ask)
            clip = out_dir / f"scene-{index}.mp4"
            render_scene(image, voice, clip, scene["heading"])
        else:
            picture = _moving_picture(out_dir, index, scene, voice, blender_bin)
            clip = out_dir / f"scene-{index}.mp4"
            render_motion(picture, voice, clip, scene["heading"])
        clips.append(clip)
    master = out_dir / "master.mp4"
    print("Mixing the episode.", flush=True)
    concat_scenes(clips, master)
    used_blender = not stills and bool(blender_bin)
    return {
        "mode": "live",
        "title": scenes[0]["heading"],
        "topic": topic,
        "scenes": [scene["heading"] for scene in scenes],
        "renderer": "stills" if stills else ("blender" if used_blender else "infographic"),
        "calls": {
            "deepseek": 1,
            "gemini_image": 0,
            "gemini_tts": spoken,
            "user_images": SCENE_COUNT if stills else 0,
            "blender_scenes": SCENE_COUNT if used_blender else 0,
            "infographic_scenes": 0 if stills or used_blender else SCENE_COUNT,
        },
        "master": str(master),
        "image_briefs": str(brief_file),
        "upload": "Upload master.mp4 yourself in YouTube Studio and mark the film as altered or synthetic.",
    }


def plan_scenes(post, api_key: str, topic: str) -> list[dict]:
    payload = post(
        DEEPSEEK_URL,
        {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        {
            "model": "deepseek-flash",
            "thinking": {"type": "disabled"},
            "max_tokens": 1800,
            "messages": [
                {"role": "system", "content": _script_rules()},
                {"role": "user", "content": topic},
            ],
        },
        120,
    )
    content = _message_text(payload)
    try:
        parsed = json.loads(_json_object(content))
    except json.JSONDecodeError as exc:
        raise LiveError("DeepSeek did not return a script as JSON.") from exc
    scenes = parsed.get("scenes")
    if not isinstance(scenes, list) or len(scenes) != SCENE_COUNT:
        raise LiveError(f"The script must contain exactly {SCENE_COUNT} scenes.")
    cleaned: list[dict] = []
    for index, scene in enumerate(scenes):
        narration = " ".join(str(scene.get("narration", "")).split())
        heading = _heading(str(scene.get("heading", "")), index)
        image_prompt = " ".join(str(scene.get("image_prompt", "")).split())
        if index == 0 and "synthetic" not in narration.lower():
            narration = f"{DISCLOSURE} {narration}"
        if len(narration.split()) < 8 or len(narration.split()) > 90:
            raise LiveError(f"Scene {index + 1} narration must be between 8 and 90 words.")
        screen_narration(narration)
        if len(image_prompt) < 12:
            raise LiveError(f"Scene {index + 1} is missing an image prompt.")
        cleaned.append(
            {
                "heading": heading,
                "narration": narration,
                "image_prompt": (
                    "Editorial infographic illustration, 16:9, clear shapes, no photorealistic face, "
                    "no gore, no logo, no brand name. "
                    + image_prompt[:500]
                ),
            }
        )
    return cleaned


def _saved_scenes(out_dir: Path, topic: str) -> list[dict] | None:
    file = out_dir / "script.json"
    if not file.is_file():
        return None
    try:
        saved = json.loads(file.read_text(encoding="utf8"))
    except json.JSONDecodeError:
        return None
    if saved.get("topic") != topic:
        return None
    scenes = saved.get("scenes")
    if not isinstance(scenes, list) or len(scenes) != SCENE_COUNT:
        return None
    for scene in scenes:
        if not isinstance(scene, dict):
            return None
        narration = str(scene.get("narration", "")).strip()
        prompt = str(scene.get("image_prompt", "")).strip()
        if len(narration.split()) < 8 or len(prompt) < 12:
            return None
        screen_narration(narration)
    return scenes


def format_image_request(index: int, scene: dict) -> str:
    """The text shown when this scene is waiting for a picture."""
    return (
        f"Scene {index} of {SCENE_COUNT} — {scene['heading']}\n"
        "\n"
        "Kind of image needed:\n"
        "  A wide 16:9 editorial illustration, like a diagram in a case file.\n"
        "  Clear shapes, easy to read on a television. An illustration, not a photo of a real person.\n"
        "  Leave out photorealistic faces, gore, logos, and brand names.\n"
        "\n"
        "What this scene is saying:\n"
        f"  {scene['narration']}\n"
        "\n"
        "Prompt to paste into your image tool:\n"
        f"  {scene['image_prompt']}\n"
        "\n"
        "Save the picture as a .jpg or .png, then type its full path below."
    )


def take_picture(out_dir: Path, index: int, scene: dict, ask) -> Path:
    """Show the brief and copy the picture the person provides."""
    existing = _existing_still(out_dir, index)
    brief = format_image_request(index, scene)
    if existing is not None:
        brief += f"\n\nA picture is already saved as {existing.name}. Press Enter to use it, or type a new path."
    while True:
        try:
            answer = ask(brief)
        except EOFError as exc:
            raise LiveError(f"Scene {index} is still waiting for an image path.") from exc
        if not str(answer).strip() and existing is not None:
            print(f"Using {existing.name} for scene {index}.", flush=True)
            return existing
        try:
            source = _picture_file(answer)
        except LiveError as exc:
            print(str(exc), flush=True)
            continue
        header = source.read_bytes()[:8]
        suffix = ".jpg" if header.startswith(b"\xff\xd8") else ".png"
        destination = out_dir / f"scene-{index}{suffix}"
        for other in (".jpg", ".jpeg", ".png"):
            leftover = out_dir / f"scene-{index}{other}"
            if leftover != destination and leftover.is_file():
                leftover.unlink()
        shutil.copyfile(source, destination)
        print(f"Using {destination.name} for scene {index}.", flush=True)
        return destination


def _existing_still(out_dir: Path, index: int) -> Path | None:
    for suffix in (".jpg", ".jpeg", ".png"):
        candidate = out_dir / f"scene-{index}{suffix}"
        if candidate.is_file() and _is_picture(candidate):
            return candidate
    return None


def _is_picture(path: Path) -> bool:
    header = path.read_bytes()[:8]
    return header.startswith(b"\xff\xd8") or header.startswith(b"\x89PNG")


def _ask_image_path(message: str) -> str:
    print(f"\n{message}", flush=True)
    return input("Path to the image: ")


def _picture_file(answer: str) -> Path:
    if not str(answer).strip():
        raise LiveError("Type the full path to a .jpg or .png file.")
    path = _clean_path(str(answer))
    if not path.is_file():
        raise LiveError(f"No file at {path}. Type the full path to the picture.")
    if not _is_picture(path):
        raise LiveError(f"{path.name} is not a JPEG or PNG. Export the picture as .jpg or .png and try again.")
    return path


def _clean_path(answer: str) -> Path:
    text = answer.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        text = text[1:-1]
    text = text.replace("\\ ", " ")
    return Path(text).expanduser()


def _picture_suffix(picture: bytes) -> str:
    if picture.startswith(b"\xff\xd8"):
        return ".jpg"
    return ".png"


def illustrate(post, api_key: str, prompt: str) -> bytes:
    payload = _gemini(
        post,
        api_key,
        {
            "model": IMAGE_MODEL,
            "input": prompt,
            "response_format": {
                "type": "image",
                "mime_type": "image/jpeg",
                "aspect_ratio": "16:9",
                "image_size": "1K",
            },
        },
    )
    kind, mime, data = _first_media(payload, "image")
    if "png" not in mime and not data.startswith(b"\x89PNG") and "jpeg" not in mime and not data.startswith(b"\xff\xd8"):
        raise LiveError(f"Gemini returned {kind or mime or 'an empty body'} instead of a picture.")
    return data


def _voice_path(out_dir: Path, index: int) -> Path:
    """A male recording. scene-N.wav is the old female file and is never read."""
    return out_dir / f"scene-{index}-{VOICE.lower()}.wav"


def _charon_cache(out_dir: Path, narration: str) -> Path:
    """A Charon line kept beside the run folder, so deleting the run does not spend it again."""
    digest = hashlib.sha256(f"{VOICE}\n{narration}".encode("utf8")).hexdigest()
    return out_dir.with_name(out_dir.name + "-charon-cache") / f"{digest}.wav"


def _voice_marker(voice: Path) -> str:
    marker = voice.with_suffix(".source")
    if not marker.is_file():
        return "charon"
    return marker.read_text(encoding="utf8").strip() or "charon"


def _mark_voice(voice: Path, source: str) -> None:
    voice.with_suffix(".source").write_text(source + "\n", encoding="utf8")


def _quota_limited(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "429" in text or "rate limit" in text or "too_many_requests" in text or "too many requests" in text


def _scene_voice(
    out_dir: Path,
    index: int,
    narration: str,
    post,
    api_key: str,
    quota_note: str,
) -> tuple[Path, int, str]:
    """Speak one line with Charon. A free-tier refusal uses a saved Charon line or a local male voice."""
    voice = _voice_path(out_dir, index)
    cached = _charon_cache(out_dir, narration)
    if _long_enough(voice) and _voice_marker(voice) != "local":
        print(f"Scene {index} of {SCENE_COUNT}: using the male voice already saved.", flush=True)
        return voice, 0, quota_note
    if _long_enough(cached):
        voice.write_bytes(cached.read_bytes())
        _mark_voice(voice, "charon")
        print(
            f"Scene {index} of {SCENE_COUNT}: using the Charon line already saved for these words. "
            "Gemini was not called.",
            flush=True,
        )
        return voice, 0, quota_note
    if not quota_note:
        print(
            f"Scene {index} of {SCENE_COUNT}: speaking the line with the male voice {VOICE}. "
            "A saved female recording is not reused.",
            flush=True,
        )
        try:
            spoken = narrate(post, api_key, narration)
        except LiveError as exc:
            if not _quota_limited(exc):
                raise
            quota_note = str(exc)
            print(
                "Gemini's free tier allows 10 Charon lines a day, and that limit is already used. "
                "The remaining lines in this run will not be sent to Gemini. "
                f"{quota_note}",
                flush=True,
            )
        else:
            voice.write_bytes(spoken)
            _mark_voice(voice, "charon")
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_bytes(spoken)
            return voice, 1, quota_note
    voice.write_bytes(_local_male_wav(narration))
    _mark_voice(voice, "local")
    print(
        f"Scene {index} of {SCENE_COUNT}: a local male voice speaks this line so the film can continue. "
        "It is not Charon. The saved female recording is not reused. "
        "After the daily limit resets, the next run speaks this line with Charon.",
        flush=True,
    )
    return voice, 0, quota_note


def _local_male_wav(text: str) -> bytes:
    """A male voice on this Mac. The saved female file is never opened."""
    say = shutil.which("say")
    if say:
        for name in ("Daniel", "Alex", "Fred", "Ralph"):
            wav = _say_wav(say, name, text)
            if wav:
                print(f"Local male voice: {name}.", flush=True)
                return wav
    espeak = shutil.which("espeak-ng") or shutil.which("espeak")
    if espeak:
        wav = _espeak_wav(espeak, text)
        if wav:
            print("Local male voice: espeak.", flush=True)
            return wav
    raise LiveError(
        "Gemini's free tier allows 10 Charon lines a day, and that limit is already used. "
        "No local male voice was found, so this line was not spoken. "
        "A paid upgrade was not used. Run the preview again after the limit resets."
    )


def _say_wav(say: str, voice: str, text: str) -> bytes | None:
    with tempfile.TemporaryDirectory() as folder:
        aiff = Path(folder) / "line.aiff"
        wav = Path(folder) / "line.wav"
        spoken = subprocess.run([say, "-v", voice, "-o", str(aiff), text], capture_output=True, text=True)
        if spoken.returncode != 0 or not aiff.is_file():
            return None
        converted = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(aiff), "-ac", "1", "-ar", "24000", str(wav)],
            capture_output=True,
            text=True,
        )
        if converted.returncode != 0 or not _long_enough(wav):
            return None
        return wav.read_bytes()


def _espeak_wav(espeak: str, text: str) -> bytes | None:
    with tempfile.TemporaryDirectory() as folder:
        wav = Path(folder) / "line.wav"
        spoken = subprocess.run(
            [espeak, "-v", "en+m3", "-w", str(wav), text],
            capture_output=True,
            text=True,
        )
        if spoken.returncode != 0 or not _long_enough(wav):
            return None
        return wav.read_bytes()


def narrate(post, api_key: str, text: str) -> bytes:
    payload = _gemini(
        post,
        api_key,
        {
            "model": TTS_MODEL,
            "input": [
                {
                    "type": "user_input",
                    "content": [
                        {
                            "type": "text",
                            "text": text,
                            "annotations": [{"type": "speech_metadata", "style": VOICE_STYLE}],
                        }
                    ],
                }
            ],
            "response_format": {"type": "audio", "mime_type": "audio/wav"},
            "generation_config": {"speech_config": [{"voice": VOICE}]},
        },
    )
    _kind, mime, data = _first_media(payload, "audio")
    if data.startswith(b"RIFF"):
        return data
    if "l16" in mime or "pcm" in mime or not mime:
        return _pcm_wav(data, 24000)
    return data


def _moving_picture(out_dir: Path, index: int, scene: dict, voice: Path, blender_bin: str | None) -> Path:
    binary = blender_bin or find_blender()
    if not binary:
        raise LiveError(
            "Blender was not found, so this preview did not draw the flat 2D scenes. "
            "Install Blender, or set BLENDER to the app binary, for example "
            "BLENDER=/Applications/Blender.app/Contents/MacOS/Blender"
        )
    return _blender_picture(out_dir, index, scene, voice, binary)


# The preview draws 24 frames a second at 1080p. Samples stay high enough to read.
# An 18 second line is about 432 Blender frames, not 1,080 frames at 60 fps.
# The file you open still plays at 60. A final render draws every frame at 60.
PREVIEW_FPS = 24
PREVIEW_SAMPLES = 16
PLAYBACK_FPS = 60
FINAL_FPS = 60
FINAL_SAMPLES = 32


def preview_frames(seconds: float) -> int:
    """How many Blender frames a preview renders for a line of this length."""
    return max(PREVIEW_FPS * 2, int(round(max(2.0, seconds) * PREVIEW_FPS)))


def _blender_picture(out_dir: Path, index: int, scene: dict, voice: Path, binary: str) -> Path:
    kit = choose_kit(scene)
    seconds = min(30.0, max(2.0, _duration(voice) + 0.25))
    picture = out_dir / f"scene-{index}-picture.mp4"
    stamp = picture.with_suffix(".stamp")
    quality = os.environ.get("LIVE_QUALITY", "final").strip().lower()
    preview = quality == "preview"
    width = 1920
    height = 1080
    render_seconds = seconds
    fps = PREVIEW_FPS if preview else FINAL_FPS
    samples = PREVIEW_SAMPLES if preview else FINAL_SAMPLES
    mark = f"{CINEMATIC_VERSION}:{width}x{height}:{'preview' if preview else 'final'}"
    fresh = stamp.is_file() and stamp.read_text(encoding="utf8").strip() == mark
    if fresh and _long_enough(picture) and _duration(picture) + 0.05 >= seconds:
        print(f"Scene {index} of {SCENE_COUNT}: using the cinematic scene already rendered.", flush=True)
        return picture
    frames = preview_frames(render_seconds) if preview else max(fps * 2, int(round(render_seconds * fps)))
    if preview:
        print(
            f"Scene {index} of {SCENE_COUNT}: Blender draws {frames} frames at {PREVIEW_FPS} fps, "
            f"1920x1080, {PREVIEW_SAMPLES} samples, from this line. "
            f"The preview file plays at {PLAYBACK_FPS} fps. "
            f"A final render, without LIVE_QUALITY=preview, draws every frame at {FINAL_FPS} fps "
            f"with {FINAL_SAMPLES} samples.",
            flush=True,
        )
    else:
        print(
            f"Scene {index} of {SCENE_COUNT}: Blender draws {frames} frames at {FINAL_FPS} fps from this line. "
            f"The file plays at {PLAYBACK_FPS} fps.",
            flush=True,
        )
    try:
        render_with_blender(
            binary,
            picture,
            render_seconds,
            kit,
            samples=samples,
            fps=fps,
            width=width,
            height=height,
            heading=str(scene.get("heading", "Scene")),
            narration=str(scene.get("narration", "")),
            prompt=str(scene.get("image_prompt", "")),
            line=spoken_line(scene),
        )
    except RuntimeError as exc:
        raise LiveError(str(exc)) from exc
    print(f"Scene {index} of {SCENE_COUNT}: Blender finished the {kit} scene.", flush=True)
    stamp.write_text(mark + "\n", encoding="utf8")
    return picture


def _illustrated_picture(out_dir: Path, index: int, scene: dict, voice: Path) -> Path:
    kit = choose_kit(scene)
    seconds = min(30.0, max(2.0, _duration(voice) + 0.25))
    picture = out_dir / f"scene-{index}-picture.mp4"
    stamp = picture.with_suffix(".stamp")
    fresh = stamp.is_file() and stamp.read_text(encoding="utf8").strip() == PICTURE_VERSION
    if fresh and _long_enough(picture) and _duration(picture) + 0.05 >= seconds:
        print(f"Scene {index} of {SCENE_COUNT}: using the illustrated scene already drawn.", flush=True)
        return picture
    print(f"Scene {index} of {SCENE_COUNT}: drawing the illustrated scene ({kit}).", flush=True)
    try:
        render_infographic(picture, seconds, kit, scene["heading"])
    except RuntimeError as exc:
        raise LiveError(str(exc)) from exc
    stamp.write_text(PICTURE_VERSION + "\n", encoding="utf8")
    return picture


def _long_enough(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size < 800:
        return False
    try:
        return _duration(path) >= 0.4
    except (OSError, subprocess.CalledProcessError, ValueError):
        return False


def render_motion(video: Path, voice: Path, clip: Path, heading: str) -> None:
    """Lay the spoken line on a moving picture."""
    duration = _duration(voice)
    if duration < 0.4:
        raise LiveError(f"{voice.name} is too short to be a scene.")
    command = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", str(video),
        "-i", str(voice),
        "-t", f"{duration:.3f}",
        "-vf", _scene_filter(heading),
        "-r", str(PLAYBACK_FPS),
        *_delivery_video_args(),
        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
        "-shortest",
        str(clip),
    ]
    _ffmpeg(command)


def render_scene(image: Path, voice: Path, clip: Path, heading: str) -> None:
    duration = _duration(voice)
    if duration < 0.4:
        raise LiveError(f"{voice.name} is too short to be a scene.")
    video_filter = _scene_filter(heading)
    command = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-loop", "1", "-framerate", str(PLAYBACK_FPS), "-i", str(image),
        "-i", str(voice),
        "-t", f"{duration:.3f}",
        "-vf", video_filter,
        "-r", str(PLAYBACK_FPS),
        *_delivery_video_args(),
        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k",
        "-shortest",
        str(clip),
    ]
    _ffmpeg(command)


def concat_scenes(clips: list[Path], master: Path) -> None:
    listing = master.with_name("scenes.txt")
    lines = []
    for clip in clips:
        escaped = str(clip.resolve()).replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    listing.write_text("\n".join(lines) + "\n", encoding="utf8")
    joined = master.with_name("joined.mp4")
    _ffmpeg(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(listing),
            "-c", "copy", str(joined),
        ]
    )
    _ffmpeg(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", str(joined),
            "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
            str(master),
        ]
    )


def http_post(url: str, headers: dict, body: dict, timeout: int) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf8"),
        headers=headers,
        method="POST",
    )
    host = url.split("/")[2]
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=_ssl_context()) as response:
            return json.loads(response.read().decode("utf8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:600]
        raise LiveError(f"{host} returned HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise LiveError(_reach_error(host, exc.reason)) from exc


def _ssl_context() -> ssl.SSLContext:
    """Use a real CA bundle. The python.org Mac installer ships without one."""
    cafile = _ca_file()
    if cafile is None:
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=cafile)


def _ca_file() -> str | None:
    try:
        import certifi
    except ImportError:
        certifi = None
    else:
        bundle = certifi.where()
        if Path(bundle).is_file():
            return bundle
    env_file = os.environ.get("SSL_CERT_FILE", "").strip()
    candidates = [env_file, "/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem"]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _reach_error(host: str, reason: object) -> str:
    text = str(reason)
    if "CERTIFICATE_VERIFY_FAILED" in text:
        return (
            f"Python could not verify the certificate for {host}. "
            "The API key was not sent. On the Mac, run this once, then run the live command again:\n"
            "  python3 -m pip install certifi\n"
            "If Python came from python.org, this also works:\n"
            "  open \"/Applications/Python 3.12/Install Certificates.command\""
        )
    return f"Could not reach {host}: {reason}"


def _gemini(post, api_key: str, body: dict) -> dict:
    return post(
        GEMINI_URL,
        {"x-goog-api-key": api_key, "Content-Type": "application/json"},
        body,
        180,
    )


def _first_media(payload: dict, wanted: str) -> tuple[str, str, bytes]:
    if isinstance(payload.get("error"), dict):
        raise LiveError(str(payload["error"].get("message") or "Gemini refused the request."))
    blocks = []
    audio = payload.get("output_audio") or payload.get("outputAudio")
    if isinstance(audio, dict):
        blocks.append({"type": "audio", **audio})
    for step in payload.get("steps") or []:
        content = step.get("content") if isinstance(step, dict) else None
        if isinstance(content, dict):
            blocks.append(content)
        elif isinstance(content, list):
            blocks.extend(item for item in content if isinstance(item, dict))
    for candidate in payload.get("candidates") or []:
        parts = ((candidate.get("content") or {}).get("parts")) or []
        blocks.extend(part for part in parts if isinstance(part, dict))
    for block in blocks:
        inline = block.get("inlineData") or block.get("inline_data") or {}
        encoded = block.get("data") or inline.get("data")
        if not encoded or not isinstance(encoded, str):
            continue
        mime = str(block.get("mime_type") or block.get("mimeType") or inline.get("mimeType") or inline.get("mime_type") or "")
        kind = str(block.get("type") or "")
        if wanted == "image" and "audio" in kind:
            continue
        if wanted == "audio" and "image" in kind:
            continue
        try:
            data = base64.b64decode(encoded)
        except ValueError as exc:
            raise LiveError("Gemini returned media that was not base64.") from exc
        if data:
            return kind, mime.lower(), data
    raise LiveError(f"Gemini returned no {wanted}.")


def _message_text(payload: dict) -> str:
    if isinstance(payload.get("error"), dict):
        raise LiveError(str(payload["error"].get("message") or "DeepSeek refused the request."))
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LiveError("DeepSeek returned no script.") from exc
    if isinstance(content, list):
        content = " ".join(str(part.get("text", part)) if isinstance(part, dict) else str(part) for part in content)
    return str(content)


def _json_object(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[-1]
        stripped = stripped.rsplit("```", 1)[0]
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start < 0 or end < start:
        raise LiveError("DeepSeek did not return a script as JSON.")
    return stripped[start : end + 1]


def _script_rules() -> str:
    return (
        "Write a six-scene illustrated YouTube explainer. Return one JSON object and nothing else. "
        "The object has a scenes array of exactly 6 items. Each item has heading, narration, and image_prompt. "
        "heading is at most 32 characters. narration is 2 or 3 spoken sentences, 20 to 60 words, with no stage directions. "
        f"The first narration begins with this sentence: {DISCLOSURE} "
        "Do not accuse a real private person of a crime. Do not explain how to commit a crime. "
        "Do not mention a minor. image_prompt is one sentence naming the place, the main object, "
        "the shot size (wide, medium, or close), and the light (storm, desk lamp, or night). "
        "Describe a cinematic documentary frame with a low horizon and a large subject. "
        "No photorealistic face, no gore, and no logo."
    )


def _heading(value: str, index: int) -> str:
    cleaned = "".join(character if character.isalnum() or character == " " else " " for character in value)
    cleaned = " ".join(cleaned.split())[:32]
    return cleaned or f"Scene {index + 1}"


def _delivery_video_args() -> list[str]:
    """1080p H.264 at constant quality, tagged for a normal SDR television."""
    return [
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", "18",
        "-profile:v", "high",
        "-pix_fmt", "yuv420p",
        "-colorspace", "bt709",
        "-color_primaries", "bt709",
        "-color_trc", "bt709",
        "-movflags", "+faststart",
    ]


def _scene_filter(heading: str) -> str:
    video_filter = "scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos,crop=1920:1080,setsar=1"
    font = _font()
    if font is None:
        return video_filter
    if not _has_filter("drawtext"):
        _note_missing_drawtext()
        return video_filter
    label = _filter_text(heading)
    disclosure = _filter_text("Illustrative reconstruction. Synthetic voice and pictures.")
    return video_filter + (
        f",drawtext=fontfile={font}:text='{label}':fontsize=42:fontcolor=white:"
        "x=48:y=h-140:box=1:boxcolor=black@0.55:boxborderw=12"
        f",drawtext=fontfile={font}:text='{disclosure}':fontsize=24:fontcolor=white:"
        "x=48:y=h-78:box=1:boxcolor=black@0.55:boxborderw=10"
    )


_drawtext_note_sent = False


def _note_missing_drawtext() -> None:
    global _drawtext_note_sent
    if _drawtext_note_sent:
        return
    _drawtext_note_sent = True
    print(
        "This ffmpeg was built without the drawtext filter, so ffmpeg does not add a corner title. "
        "The Blender picture is the shot itself.",
        flush=True,
    )


def _has_filter(name: str) -> bool:
    cached = _FILTERS.get(name)
    if cached is not None:
        return cached
    result = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True)
    listing = f"{result.stdout}\n{result.stderr}"
    found = any(len(parts) >= 2 and parts[1] == name for parts in (line.split() for line in listing.splitlines()))
    _FILTERS[name] = found
    return found


_FILTERS: dict[str, bool] = {}


def _filter_text(value: str) -> str:
    return value.replace("\\", " ").replace(":", " ").replace("'", "")


def _font() -> str | None:
    mac = (
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Verdana.ttf",
        "/Library/Fonts/Arial.ttf",
    )
    linux = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    )
    ordered = mac + linux if sys.platform == "darwin" else linux + mac
    for candidate in ordered:
        if Path(candidate).is_file():
            return candidate
    return None


def _pcm_wav(pcm: bytes, rate: int) -> bytes:
    import io
    import wave

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


def _duration(path: Path) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(result.stdout.strip())


def _ffmpeg(command: list[str]) -> None:
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise LiveError(result.stderr[-500:] or "ffmpeg failed")


def _key(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise LiveError(f"Add {name} to the .env file in the project folder, then run this command again.")
    return value
