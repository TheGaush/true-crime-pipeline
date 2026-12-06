import base64
import json
import os
import subprocess
import sys
import wave
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
from integration_bridge.blender_scene import (
    choose_kit,
    find_blender,
    plan_shot,
    render_with_blender,
    resolve_performance,
    spoken_line,
)
from integration_bridge.live_episode import (
    LiveError,
    _picture_file,
    _reach_error,
    _ssl_context,
    format_image_request,
    load_env,
    run_live,
    take_picture,
    _has_filter,
)

TOPIC = "How a public record becomes an illustrated explainer"


def test_env_file_does_not_replace_a_variable(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "already")
    (tmp_path / ".env").write_text('DEEPSEEK_API_KEY="from-file"\nGEMINI_API_KEY=studio\n', encoding="utf8")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    load_env(tmp_path)
    assert os.environ["DEEPSEEK_API_KEY"] == "already"
    assert os.environ["GEMINI_API_KEY"] == "studio"


def test_mac_certificate_error_names_the_fix():
    message = _reach_error("api.deepseek.com", Exception("[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate"))
    assert "python3 -m pip install certifi" in message
    assert "Install Certificates.command" in message
    assert _ssl_context() is not None


def test_live_refuses_before_any_call_when_a_key_is_missing(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    def post(*_args, **_kwargs):
        raise AssertionError("network")

    with pytest.raises(LiveError, match="DEEPSEEK_API_KEY"):
        run_live(tmp_path, TOPIC, post=post, env_dir=tmp_path)


def test_image_request_names_the_kind_of_picture_and_the_prompt():
    scene = _scenes()[0]
    brief = format_image_request(1, scene)
    assert "Kind of image needed" in brief
    assert "16:9" in brief
    assert "not a photo of a real person" in brief
    assert "Prompt to paste into your image tool" in brief
    assert "parchment desk" in brief
    assert scene["narration"] in brief


def test_picture_file_rejects_a_missing_path_and_accepts_a_quoted_png(tmp_path: Path):
    picture = tmp_path / "My still.png"
    picture.write_bytes(_png())
    with pytest.raises(LiveError, match="No file"):
        _picture_file(str(tmp_path / "missing.png"))
    found = _picture_file(f'"{picture}"')
    assert found == picture


def test_ffmpeg_filter_list_names_scale_and_ignores_an_unknown_filter():
    assert _has_filter("scale") is True
    assert _has_filter("not-a-real-filter") is False


def test_scene_renders_when_ffmpeg_has_no_drawtext(tmp_path: Path, monkeypatch, capsys):
    import integration_bridge.live_episode as live

    monkeypatch.setattr(live, "_has_filter", lambda _name: False)
    monkeypatch.setattr(live, "_drawtext_note_sent", False)
    image = tmp_path / "plate.png"
    image.write_bytes(_png())
    voice = tmp_path / "line.wav"
    voice.write_bytes(_wav())
    clip = tmp_path / "scene.mp4"
    live.render_scene(image, voice, clip, "Synthetic Media Warning")
    assert clip.is_file() and clip.stat().st_size > 1000
    assert "drawtext" not in live._scene_filter("Synthetic Media Warning")
    assert "without the drawtext filter" in capsys.readouterr().out


def test_caption_is_drawn_when_drawtext_is_available(monkeypatch):
    import integration_bridge.live_episode as live

    monkeypatch.setattr(live, "_has_filter", lambda _name: True)
    monkeypatch.setattr(live, "_font", lambda: "/Library/Fonts/Arial.ttf")
    text = live._scene_filter("Porch camera")
    assert "drawtext" in text
    assert "Porch camera" in text
    assert "Synthetic voice and pictures" in text


def test_delivery_encode_is_constant_quality_full_hd():
    import integration_bridge.live_episode as live

    args = live._delivery_video_args()
    assert args[args.index("-crf") + 1] == "18"
    assert "bt709" in args
    assert "medium" in args
    assert "1920:1080" in live._scene_filter("Porch")


def test_cinematic_scene_script_is_full_hd_eevee():
    import ast

    from integration_bridge.blender_scene import SCENE_FILE

    source = SCENE_FILE.read_text(encoding="utf8")
    ast.parse(source)
    assert "BLENDER_EEVEE" in source
    assert "1920" in source
    assert "ILLUSTRATIVE" in source
    assert "hide_render" in source
    assert "--line" in source
    assert "def build_shot" in source
    assert "def porch_area" in source
    assert "def person" in source
    assert "ILLUSTRATIVE" in source
    assert "pop_label" not in source
    assert "view_settings.exposure" in source
    assert "Base Contrast" in source
    assert "os.path.isfile" in source
    assert "Arial.ttf" in source
    assert "fonts.load" in source


def test_spoken_line_keeps_the_words_of_that_scene():
    line = spoken_line(
        {
            "heading": "The Redacted Statement",
            "narration": "A redacted statement removes sensitive information while preserving the core facts.",
            "image_prompt": "a close page under a desk lamp",
        }
    )
    assert "redacted" in line
    assert "preserving" in line
    assert "facts" in line
    porch = spoken_line({"narration": "Investigators must verify the time, location, and authenticity of the recording."})
    assert "authenticity" in porch
    assert porch != line


def test_choose_kit_follows_the_scene_heading():
    assert choose_kit({"heading": "Synthetic Media Warning", "image_prompt": "a porch camera and a case file"}) == "overview"
    assert choose_kit({"heading": "The Porch Camera", "image_prompt": "a timeline"}) == "porch"
    assert choose_kit({"heading": "The Redacted Statement", "image_prompt": "a page"}) == "document"
    assert choose_kit({"heading": "Combining Evidence", "image_prompt": "arrows"}) == "merge"
    assert choose_kit({"heading": "Building the Case File", "image_prompt": "tabs"}) == "desk"
    assert choose_kit({"heading": "Ethical Considerations", "image_prompt": "a shield"}) == "scale"


def test_preview_keeps_moving_for_the_whole_line():
    import integration_bridge.live_episode as live

    frames = live.preview_frames(18)
    assert frames >= 400
    assert frames < 540
    assert live.PREVIEW_FPS == 24
    assert live.PLAYBACK_FPS == 60
    assert live.FINAL_FPS == 60
    assert live.PREVIEW_SAMPLES >= 16
    assert live.FINAL_SAMPLES >= live.PREVIEW_SAMPLES
    source = Path(live.__file__).read_text(encoding="utf8")
    assert "width = 1920" in source
    assert "height = 1080" in source
    assert not hasattr(live, "_hold_last_frame")


def test_plan_shot_builds_the_place_the_line_names():
    porch = plan_shot(
        "A porch camera watches the front door all night.",
        "A medium shot of the porch at night.",
        "porch",
    )
    assert porch["place"] == "porch"
    assert porch["action"] == "reach"
    assert porch["size"] == "medium"
    assert porch["light"] == "night"
    page = plan_shot(
        "A redacted statement removes sensitive lines and keeps the facts.",
        "A close shot of the page under a desk lamp.",
        "document",
    )
    assert page["place"] == "records"
    assert page["action"] == "redact"
    assert page["size"] == "close"
    assert page["light"] == "lamp"
    filed = plan_shot(
        "The porch camera footage is placed into the case file.",
        "A medium shot of the office desk and the folder under a lamp.",
        "merge",
    )
    assert filed["place"] == "office"
    assert filed["action"] == "file"
    still_porch = plan_shot(
        "The porch camera footage is placed into the case file.",
        "A medium shot of the porch at night.",
        "merge",
    )
    assert still_porch["place"] == "porch"
    assert still_porch["action"] == "file"
    studio = plan_shot(
        "The pictures and the voice in this film are synthetic.",
        "A medium shot of a small studio table.",
        "overview",
    )
    assert studio["place"] == "studio"
    assert studio["action"] == "operate"
    street = plan_shot(
        "The house sits on a quiet residential street.",
        "A wide shot of the street at night.",
        "porch",
    )
    assert street["place"] == "street"
    assert street["size"] == "wide"
    weigh = plan_shot(
        "Accuracy and privacy have to be weighed before publication.",
        "A medium shot of the desk.",
        "scale",
    )
    assert weigh["place"] == "office"
    assert weigh["action"] == "weigh"
    assert {porch["size"], page["size"], street["size"]} == {"medium", "close", "wide"}


def test_beats_follow_the_verbs_and_do_not_invent_a_room():
    plan = {"place": "office", "action": "watch", "size": "medium", "light": "lamp"}
    walked, walked_log = resolve_performance(
        "Someone walks to the house, opens the door, and enters.",
        12,
        plan,
    )
    assert [beat["action"] for beat in walked] == ["walk", "open", "enter"]
    assert {beat["where"] for beat in walked} == {"porch"}
    assert all(line.startswith("SHOT_OK") for line in walked_log)
    stretch = (
        "A porch camera captures a sequence of events, but the raw footage is only the beginning. "
        "Investigators must verify the time, location, and authenticity of the recording. "
        "This step establishes the foundation for the case file. "
        "A redacted statement removes sensitive information while preserving the core facts."
    )
    beats, log = resolve_performance(stretch, 24, plan)
    assert [beat["action"] for beat in beats] == ["capture", "verify", "file", "redact", "keep"]
    assert [beat["where"] for beat in beats] == ["porch", "office", "office", "records", "records"]
    assert beats[2]["who"] == "investigator"
    assert beats[-1]["end"] == 24
    assert all(line.startswith("SHOT_OK") for line in log)
    with pytest.raises(RuntimeError, match="SHOT_FAILED"):
        resolve_performance("Nothing named happens in this sentence.", 4, plan)
    card, card_log = resolve_performance(
        "The pictures and the voice in this film are synthetic.",
        4,
        plan,
    )
    assert [beat["action"] for beat in card] == ["disclose"]
    assert [beat["where"] for beat in card] == ["card"]
    assert all(line.startswith("SHOT_OK") and "action=disclose" in line for line in card_log)
    mixed, mixed_log = resolve_performance(
        "The pictures and the voice in this film are synthetic. "
        "A porch camera captures a sequence of events.",
        8,
        plan,
    )
    assert [beat["action"] for beat in mixed] == ["disclose", "capture"]
    assert [beat["where"] for beat in mixed] == ["card", "porch"]
    assert any("action=disclose" in line for line in mixed_log)
    assert all(line.startswith("SHOT_OK") for line in mixed_log)
    acted, acted_log = resolve_performance(
        "The pictures and the voice in this film are synthetic, and the porch camera captures the door.",
        6,
        plan,
    )
    assert acted[0]["action"] == "capture"
    assert acted[0]["where"] == "porch"
    assert all("action=disclose" not in line for line in acted_log)
    drawn, drawn_log = resolve_performance(
        "Every image is drawn, so nothing here is a photograph of anyone.",
        4,
        plan,
    )
    assert [beat["action"] for beat in drawn] == ["disclose"]
    assert [beat["where"] for beat in drawn] == ["card"]
    assert all(line.startswith("SHOT_OK") for line in drawn_log)
    scene, scene_log = resolve_performance(
        "The pictures and the voice in this film are synthetic. "
        "This illustrated explainer follows how a porch camera and a redacted statement become a case file. "
        "Every image is drawn, so nothing here is a photograph of anyone.",
        16,
        plan,
    )
    assert [beat["action"] for beat in scene] == ["disclose", "redact", "file", "disclose"]
    assert [beat["where"] for beat in scene] == ["card", "porch", "porch", "card"]
    assert all(line.startswith("SHOT_OK") for line in scene_log)
    assert not any("SHOT_FAILED" in line or "SHOT_REJECT" in line for line in scene_log)


def test_clip_names_match_blender_4_and_blender_5():
    source = (
        Path(__file__).parents[1] / "src" / "integration_bridge" / "cinematic_scene.py"
    ).read_text(encoding="utf8")
    end = source.index("try:\n    import bmesh")
    namespace = {}
    exec(source[:end], namespace)
    stem = namespace["clip_stem"]
    assert stem("Idle") == "Idle"
    assert stem("Idle.001") == "Idle"
    assert stem("Idle_CharacterArmature") == "Idle"
    assert stem("Walk") == "Walk"
    assert stem("Walk_CharacterArmature") == "Walk"
    assert stem("Walk_CharacterArmature.001") == "Walk"
    assert stem("Walk_Carry") == "Walk_Carry"
    assert stem("Walk_Carry.001") == "Walk_Carry"
    assert stem("Walk_Carry_CharacterArmature") == "Walk_Carry"
    assert stem("SitDown") == "SitDown"
    assert stem("SitDown_CharacterArmature") == "SitDown"
    assert stem("Death_CharacterArmature") is None
    assert stem("Death") is None


def test_a_later_beat_reuses_the_clip_already_playing():
    source = (
        Path(__file__).parents[1] / "src" / "integration_bridge" / "cinematic_scene.py"
    ).read_text(encoding="utf8")
    namespace = {}
    exec(source[: source.index("try:\n    import bmesh")], namespace)
    playing = namespace["clip_already_playing"]
    trims = namespace["clip_trims"]
    # Scene 3: the first office watch holds Idle past the next beat, which starts at frame 78.
    idle = [{"stem": "Idle", "frame_start": 1.0, "frame_end": 161.0, "hold": True}]
    assert playing(idle, "Idle", 78) == 0
    assert trims(idle, 78) == [(0, 78)]
    # A later beat of a different clip, still inside that Idle, makes room instead of stacking.
    assert playing(idle, "SitDown", 100) is None
    assert trims(idle, 100) == [(0, 100)]
    long_idle = [{"stem": "Idle", "frame_start": 1.0, "frame_end": 400.0, "hold": True}]
    assert playing(long_idle, "SitDown", 211) is None
    assert trims(long_idle, 211) == [(0, 211)]
    held = [{"stem": "Idle", "frame_start": 1.0, "frame_end": 40.0, "hold": True}]
    assert playing(held, "Idle", 78) == 0
    assert trims(held, 78) == []
    walk = [{"stem": "Walk", "frame_start": 1.0, "frame_end": 78.0, "hold": False}]
    assert playing(walk, "Walk", 78) is None
    assert playing(walk, "Idle", 78) is None
    assert trims(walk, 78) == []
    replaced = [
        {"stem": "Idle", "frame_start": 1.0, "frame_end": 78.0, "hold": True},
        {"stem": "SitDown", "frame_start": 78.0, "frame_end": 140.0, "hold": True},
    ]
    assert playing(replaced, "Idle", 100) is None
    assert playing(replaced, "SitDown", 100) == 1
    body = source[source.index("def play_clip") : source.index("def beat_frames")]
    assert body.index("clip_already_playing") < body.index("clip_trims")


def test_the_desk_stretch_stays_on_the_desk_and_plays_the_timeline():
    source = (
        Path(__file__).parents[1] / "src" / "integration_bridge" / "cinematic_scene.py"
    ).read_text(encoding="utf8")
    namespace = {}
    exec(source[: source.index("try:\n    import bmesh")], namespace)
    assert namespace["on_desk"](namespace["FOLDER_HOME"])
    assert namespace["on_desk"](namespace["FOLDER_FILED"])
    assert namespace["on_desk"](namespace["FOLDER_STACK"])
    assert namespace["on_desk"](namespace["PEN_AT"])
    assert namespace["on_desk"](namespace["PAGE_AT"])
    assert namespace["FOLDER_HOME"][2] == namespace["FOLDER_FILED"][2]
    assert namespace["clear_of_desk"](namespace["CLERK"])
    for spec in namespace["OFFICE_SHOTS"].values():
        assert namespace["shot_clears_the_room"](spec[0])
    for spec in namespace["RECORDS_SHOTS"].values():
        assert namespace["shot_clears_the_room"](spec[0])
    assert namespace["room_of"]("records") == "records"
    assert namespace["room_of"]("office") == "office"
    assert namespace["room_of"]("street") == "street"
    assert namespace["room_of"]("porch") == "porch"
    assert namespace["room_of"]("studio") == "studio"
    assert namespace["room_of"]("records") != namespace["room_of"]("office")
    assert namespace["room_of"]("street") != namespace["room_of"]("porch")
    assert "room_of(where)" in source[source.index("def show_room") :]
    plan = {"place": "records", "action": "watch", "size": "medium", "light": "lamp"}
    beats, log = resolve_performance(
        "Gaps and contradictions in that timeline often matter more than the individual pieces. "
        "A case file is not one dramatic reveal, but a stack of small, checkable facts. "
        "Camera clips, redacted pages, and timelines are all labeled, dated, and preserved. "
        "The file grows until the pieces can be read together.",
        18,
        plan,
    )
    assert [beat["action"] for beat in beats] == [
        "timeline",
        "file",
        "redact",
        "keep",
        "timeline",
        "file",
    ]
    assert [beat["where"] for beat in beats] == [
        "records",
        "office",
        "records",
        "records",
        "records",
        "records",
    ]
    assert not any("SHOT_FAILED" in line for line in log)
    assert beats[-1]["end"] == 18
    with pytest.raises(RuntimeError, match="SHOT_FAILED"):
        resolve_performance("Nothing named happens in this sentence.", 4, plan)


def test_the_script_plays_the_asked_actions_and_the_person_line_is_a_card():
    plan = {"place": "office", "action": "watch", "size": "medium", "light": "lamp"}
    card, card_log = resolve_performance("No one here is a real person.", 4, plan)
    assert card[0]["action"] == "disclose"
    assert card[0]["where"] == "card"
    assert all(line.startswith("SHOT_OK") for line in card_log)
    played, played_log = resolve_performance(
        "The only record is a short clip from the porch camera.",
        4,
        plan,
    )
    assert played[0]["action"] == "play"
    assert played[0]["where"] == "porch"
    assert all(line.startswith("SHOT_OK") for line in played_log)
    saved, _saved_log = resolve_performance(
        "That saved clip becomes evidence only once a question is asked of it.",
        4,
        plan,
    )
    assert saved[0]["action"] == "capture"
    beats, log = resolve_performance(
        "A witness wrote that a figure passed the lamp and did not stop. "
        "The statement sits in the file with the name covered. "
        "What remains is the path, the hour, and a door that stayed shut.",
        18,
        plan,
    )
    assert [beat["action"] for beat in beats] == ["write", "pass", "file", "sit", "cover", "shut"]
    assert [beat["where"] for beat in beats] == ["porch", "porch", "records", "records", "records", "porch"]
    assert not any("SHOT_FAILED" in line for line in log)
    assert beats[-1]["end"] == 18
    porch, _porch_log = resolve_performance(
        "Just after ten fourteen at night, a silhouette crossed the porch. "
        "The lamp over the door was lit. "
        "The figure did not knock, did not speak, and did not look back. "
        "It walked the length of the boards and was gone.",
        16,
        plan,
    )
    assert [beat["action"] for beat in porch] == [
        "cross",
        "light",
        "knock",
        "speak",
        "lookback",
        "walk",
        "leave",
    ]
    assert {beat["where"] for beat in porch} == {"porch"}
    heard, _heard_log = resolve_performance(
        "First you hear the boards take the weight. Then a pause.",
        6,
        plan,
    )
    assert [beat["action"] for beat in heard] == ["hear", "weigh", "pause"]
    hidden, _hidden_log = resolve_performance("The face stays hidden on purpose.", 4, plan)
    assert hidden[0]["action"] == "hide"
    with pytest.raises(RuntimeError, match="SHOT_FAILED"):
        resolve_performance("Nothing named happens in this sentence.", 4, plan)


def test_a_wide_lens_line_watches_the_street_and_does_not_abort():
    plan = {"place": "office", "action": "watch", "size": "medium", "light": "lamp"}
    beats, log = resolve_performance(
        "A porch camera records in short loops, triggered by motion near the door. "
        "Its wide lens holds the steps, the path, and a slice of street.",
        12,
        plan,
    )
    assert [beat["action"] for beat in beats] == ["capture", "watch"]
    assert [beat["where"] for beat in beats] == ["porch", "street"]
    assert all(line.startswith("SHOT_OK") for line in log)
    quiet, quiet_log = resolve_performance("The street is empty tonight.", 4, plan)
    assert quiet[0]["where"] == "street"
    assert quiet[0]["action"] == "watch"
    assert any(line.startswith("SHOT_REGENERATED") and "action=watch" in line for line in quiet_log)
    with pytest.raises(RuntimeError, match="SHOT_FAILED"):
        resolve_performance("Nothing named happens in this sentence.", 4, plan)


def test_a_process_diagram_line_is_a_card_and_the_scene_continues():
    plan = {"place": "office", "action": "watch", "size": "medium", "light": "lamp"}
    beats, log = resolve_performance(
        "The pictures and the voice in this film are synthetic. "
        "Everything you are about to see is an illustration of how a porch camera and a redacted statement can become a case file. "
        "Think of it as a diagram of process rather than a record of people.",
        14,
        plan,
    )
    assert [beat["action"] for beat in beats] == ["disclose", "redact", "file", "disclose"]
    assert [beat["where"] for beat in beats] == ["card", "porch", "porch", "card"]
    assert all(line.startswith("SHOT_OK") for line in log)
    assert not any("SHOT_FAILED" in line or "SHOT_REJECT" in line for line in log)
    diagram, diagram_log = resolve_performance(
        "Think of it as a diagram of process rather than a record of people.",
        4,
        plan,
    )
    assert diagram[0]["where"] == "card"
    assert diagram[0]["action"] == "disclose"
    assert all(line.startswith("SHOT_OK") and "action=disclose" in line for line in diagram_log)
    recorded, _recorded_log = resolve_performance(
        "A porch camera records in short loops, triggered by motion near the door.",
        4,
        plan,
    )
    assert recorded[0]["action"] == "capture"
    assert recorded[0]["where"] == "porch"


def test_a_saved_clip_becomes_evidence_and_the_scene_continues():
    plan = {"place": "office", "action": "watch", "size": "medium", "light": "lamp"}
    beats, log = resolve_performance(
        "A porch camera is a small device with a fixed view and a timestamp. "
        "It records continuously, overwriting old footage unless someone chooses to save a clip. "
        "That saved clip becomes evidence only once a question is asked of it.",
        18,
        plan,
    )
    assert [beat["action"] for beat in beats] == ["capture", "capture", "capture"]
    assert [beat["where"] for beat in beats] == ["porch", "porch", "porch"]
    assert not any("SHOT_FAILED" in line for line in log)
    assert any("SHOT_REGENERATED" in line and "saved clip" in line for line in log)
    evidence, evidence_log = resolve_performance(
        "That saved clip becomes evidence only once a question is asked of it.",
        4,
        plan,
    )
    assert evidence[0]["where"] == "porch"
    assert evidence[0]["action"] == "capture"
    assert any(line.startswith("SHOT_REGENERATED") for line in evidence_log)
    with pytest.raises(RuntimeError, match="SHOT_FAILED"):
        resolve_performance("Nothing named happens in this sentence.", 4, plan)


def test_unnamed_lines_keep_the_place_and_the_scene_continues():
    plan = {"place": "office", "action": "watch", "size": "medium", "light": "lamp"}
    beats, log = resolve_performance(
        "Investigators rarely watch every hour of footage. "
        "They look for motion events, then narrow to the minutes that matter. "
        "The question is which minutes are enough. "
        "A redacted statement removes sensitive information while preserving the core facts. "
        "What remains is the part a reader is allowed to see.",
        24,
        plan,
    )
    assert [beat["where"] for beat in beats] == [
        "office",
        "office",
        "office",
        "records",
        "records",
        "records",
    ]
    assert [beat["action"] for beat in beats] == [
        "watch",
        "watch",
        "watch",
        "redact",
        "keep",
        "keep",
    ]
    assert not any("SHOT_FAILED" in line for line in log)
    assert any("SHOT_REGENERATED" in line and "minutes that matter" in line for line in log)
    assert any("SHOT_REGENERATED" in line and "reader is allowed" in line for line in log)
    opening, opening_log = resolve_performance(
        "The question is which minutes are enough.",
        4,
        plan,
    )
    assert opening[0]["where"] == "office"
    assert opening[0]["action"] == "watch"
    assert any(line.startswith("SHOT_REGENERATED") for line in opening_log)
    with pytest.raises(RuntimeError, match="SHOT_FAILED"):
        resolve_performance("Nothing named happens in this sentence.", 4, plan)


def test_blender_quit_is_success_when_the_picture_exists(tmp_path: Path):
    binary = tmp_path / "blender"
    binary.write_text(
        "#!/bin/sh\n"
        "echo 'Blender quit'\n"
        "out=''\n"
        "while [ $# -gt 0 ]; do\n"
        "  if [ \"$1\" = \"--out\" ]; then out=\"$2\"; fi\n"
        "  shift\n"
        "done\n"
        "dd if=/dev/zero of=\"$out\" bs=900 count=1 status=none\n"
        "exit 1\n",
        encoding="utf8",
    )
    binary.chmod(0o755)
    picture = tmp_path / "scene.mp4"
    render_with_blender(str(binary), picture, 2.0, "porch", samples=4, fps=8, width=1280, height=720)
    assert picture.is_file() and picture.stat().st_size > 800


def test_missing_blender_picture_is_still_a_failure(tmp_path: Path):
    binary = tmp_path / "blender"
    binary.write_text("#!/bin/sh\necho 'Blender quit'\nexit 0\n", encoding="utf8")
    binary.chmod(0o755)
    with pytest.raises(RuntimeError, match="did not finish"):
        render_with_blender(str(binary), tmp_path / "scene.mp4", 2.0, "porch")


def test_find_blender_uses_the_BLENDER_variable(tmp_path: Path, monkeypatch):
    binary = tmp_path / "Blender"
    binary.write_text("binary", encoding="utf8")
    monkeypatch.setenv("BLENDER", str(binary))
    assert find_blender() == str(binary)


def test_live_episode_refuses_the_flat_fallback_when_blender_is_missing(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini")
    spoken = _wav()

    def post(url, headers, body, timeout):
        if "deepseek.com" in url:
            scenes = _scenes()
            scenes[0]["heading"] = "Synthetic Media Warning"
            scenes[1]["heading"] = "The Porch Camera"
            return {"choices": [{"message": {"content": json.dumps({"scenes": scenes})}}]}
        encoded = base64.b64encode(spoken).decode("ascii")
        return {"steps": [{"type": "model_output", "content": [{"type": "audio", "mime_type": "audio/wav", "data": encoded}]}]}

    def ask(_message: str) -> str:
        raise AssertionError("picture prompt")

    monkeypatch.setattr("integration_bridge.live_episode.find_blender", lambda: None)
    with pytest.raises(LiveError, match="Blender was not found"):
        run_live(tmp_path, TOPIC, post=post, env_dir=tmp_path, ask_image=ask)
    assert not (tmp_path / "scene-1-picture.mp4").exists()
    assert not (tmp_path / "master.mp4").exists()


def test_a_saved_female_recording_is_not_reused(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini")
    female = _wav()
    for index in range(1, 7):
        (tmp_path / f"scene-{index}.wav").write_bytes(female)
    picture = tmp_path / "provided.png"
    picture.write_bytes(_png())
    voices: list[str] = []

    def post(url, headers, body, timeout):
        if "deepseek.com" in url:
            return {"choices": [{"message": {"content": json.dumps({"scenes": _scenes()})}}]}
        voices.append(body["generation_config"]["speech_config"][0]["voice"])
        encoded = base64.b64encode(female).decode("ascii")
        return {"steps": [{"type": "model_output", "content": [{"type": "audio", "mime_type": "audio/wav", "data": encoded}]}]}

    def ask(_message: str) -> str:
        return str(picture)

    run_live(tmp_path, TOPIC, post=post, env_dir=tmp_path, ask_image=ask, blender_bin="")
    assert voices == ["Charon", "Charon"]
    assert (tmp_path / "scene-1.wav").read_bytes() == female
    assert (tmp_path / "scene-1-charon.wav").is_file()
    source = Path(run_live.__code__.co_filename).read_text(encoding="utf8")
    assert 'VOICE = "Charon"' in source
    assert "9:16" not in source
    assert "16:9" in source


def test_a_saved_male_recording_is_reused(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini")
    male = _wav()
    for index in range(1, 7):
        (tmp_path / f"scene-{index}-charon.wav").write_bytes(male)
    picture = tmp_path / "provided.png"
    picture.write_bytes(_png())
    calls: list[str] = []

    def post(url, headers, body, timeout):
        calls.append(body.get("model") or url)
        return {"choices": [{"message": {"content": json.dumps({"scenes": _scenes()})}}]}

    def ask(_message: str) -> str:
        return str(picture)

    run_live(tmp_path, TOPIC, post=post, env_dir=tmp_path, ask_image=ask, blender_bin="")
    assert "gemini-3.8-flash-tts" not in calls
    assert (tmp_path / "scene-1-charon.wav").read_bytes() == male


def test_a_rate_limit_uses_a_local_male_voice_and_not_the_female_file(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini")
    female = _wav()
    (tmp_path / "live-run" / "scene-1.wav").parent.mkdir()
    (tmp_path / "live-run" / "scene-1.wav").write_bytes(female)
    local = _wav_tone(b"\x40\x00")
    spoken: list[str] = []

    def post(url, headers, body, timeout):
        if "deepseek.com" in url:
            return {"choices": [{"message": {"content": json.dumps({"scenes": _scenes()})}}]}
        spoken.append(body.get("model", ""))
        raise LiveError(
            "generativelanguage.googleapis.com returned HTTP 429: "
            "Rate limit exceeded for model gemini-3.8-flash-tts (limit: 10 requests per day on Free Tier)."
        )

    monkeypatch.setattr("integration_bridge.live_episode._local_male_wav", lambda text: local)
    out = tmp_path / "live-run"
    picture = tmp_path / "provided.png"
    picture.write_bytes(_png())
    run_live(out, TOPIC, post=post, env_dir=tmp_path, ask_image=lambda _message: str(picture), blender_bin="")
    assert spoken == ["gemini-3.8-flash-tts"]
    assert (out / "scene-1-charon.wav").read_bytes() == local
    assert (out / "scene-1-charon.source").read_text(encoding="utf8").strip() == "local"
    assert (out / "scene-1.wav").read_bytes() == female
    assert (out / "master.mp4").is_file()
    cache = tmp_path / "live-run-charon-cache"
    assert not cache.exists()


def test_a_charon_line_survives_deleting_the_run_folder(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini")
    male = _wav()
    calls: list[str] = []

    def post(url, headers, body, timeout):
        if "deepseek.com" in url:
            return {"choices": [{"message": {"content": json.dumps({"scenes": _scenes()})}}]}
        calls.append(body.get("model", ""))
        encoded = base64.b64encode(male).decode("ascii")
        return {"steps": [{"type": "model_output", "content": [{"type": "audio", "mime_type": "audio/wav", "data": encoded}]}]}

    first = tmp_path / "live-run"
    picture = tmp_path / "provided.png"
    picture.write_bytes(_png())
    run_live(first, TOPIC, post=post, env_dir=tmp_path, ask_image=lambda _message: str(picture), blender_bin="")
    assert calls == ["gemini-3.8-flash-tts", "gemini-3.8-flash-tts"]
    cache = tmp_path / "live-run-charon-cache"
    assert len(list(cache.glob("*.wav"))) == 2
    calls.clear()
    import shutil

    shutil.rmtree(first)
    run_live(first, TOPIC, post=post, env_dir=tmp_path, ask_image=lambda _message: str(picture), blender_bin="")
    assert calls == []
    assert (first / "scene-1-charon.wav").read_bytes() == male
    assert (first / "scene-1-charon.source").read_text(encoding="utf8").strip() == "charon"


def test_enter_keeps_a_picture_already_saved(tmp_path: Path):
    saved = tmp_path / "scene-1.png"
    saved.write_bytes(_png())
    asked: list[str] = []

    def ask(message: str) -> str:
        asked.append(message)
        return ""

    kept = take_picture(tmp_path, 1, _scenes()[0], ask)
    assert kept == saved
    assert "Kind of image needed" in asked[0]
    assert "already saved as scene-1.png" in asked[0]


def test_live_episode_asks_for_each_picture_and_speaks_the_lines(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini")
    picture = tmp_path / "provided.png"
    picture.write_bytes(_png())
    note = tmp_path / "notes.txt"
    note.write_text("not a picture", encoding="utf8")
    spoken = _wav()
    calls: list[str] = []
    asked: list[str] = []
    answers = iter([str(note), str(picture)] + [str(picture)] * 5)

    def post(url, headers, body, timeout):
        calls.append(body.get("model") or url)
        if "deepseek.com" in url:
            assert headers["Authorization"] == "Bearer deepseek"
            return {"choices": [{"message": {"content": json.dumps({"scenes": _scenes()})}}]}
        assert "tts" in body["model"]
        encoded = base64.b64encode(spoken).decode("ascii")
        return {"steps": [{"type": "model_output", "content": [{"type": "audio", "mime_type": "audio/wav", "data": encoded}]}]}

    def ask(message: str) -> str:
        asked.append(message)
        return next(answers)

    receipt = run_live(tmp_path, TOPIC, post=post, env_dir=tmp_path, ask_image=ask, blender_bin="")
    assert calls[0] == "deepseek-flash"
    assert calls.count("gemini-3.8-flash-tts") == 2
    assert "gemini-3.1-flash-lite-image" not in calls
    assert len(asked) == 7
    assert "Kind of image needed" in asked[0]
    assert "Prompt to paste into your image tool" in asked[0]
    assert "parchment desk" in (tmp_path / "image-briefs.txt").read_text(encoding="utf8")
    assert receipt["calls"]["user_images"] == 6
    assert receipt["calls"]["gemini_image"] == 0
    master = Path(receipt["master"])
    assert master.is_file()
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(master)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert float(probe.stdout.strip()) > 2
    assert "YouTube Studio" in receipt["upload"]
    assert "synthetic" in (tmp_path / "script.json").read_text(encoding="utf8").lower()


def _scenes() -> list[dict]:
    scenes = []
    for index in range(6):
        narration = "A public file can be shown as a drawing while the narration stays with the record."
        if index == 0:
            narration = "The pictures and the voice in this film are synthetic. " + narration
        scenes.append(
            {
                "heading": f"Part {index + 1}",
                "narration": narration,
                "image_prompt": "A parchment desk with a sealed folder and a lamp, no people.",
            }
        )
    return scenes


def _png() -> bytes:
    path = Path("/tmp/live-episode-plate.png")
    if not path.is_file():
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x1B3A4B:s=640x360", "-frames:v", "1", str(path)],
            check=True,
        )
    return path.read_bytes()


def _wav() -> bytes:
    return _wav_tone(b"\x10\x00")


def _wav_tone(sample: bytes) -> bytes:
    path = Path("/tmp/live-episode-line.wav")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(sample * 16000)
    return path.read_bytes()
