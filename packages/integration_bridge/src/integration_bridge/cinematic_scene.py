"""Blender entry for one designed documentary shot. Run this file with Blender, not Python.

Each spoken line arrives as a place, an action, a shot size, and a light. The place is
built as a set: a porch, a street, an office, or a small studio. A posed CC0 figure
stands in it. The camera is sized to that subject and moves toward it.

Flags, unchanged so blender_scene.py can launch this file:
  --out --seconds --kit --fps --samples --width --height --frame --heading --line
  --place --action --size --light
"""

import json
import math
import os
import sys

_CLIP_STEMS = ("Walk_Carry", "Run_Carry", "SitDown", "StandUp", "PickUp", "Walk", "Idle", "Run")


def clip_stem(action_name):
    """The clip inside a Blender action name.

    Blender 4 names an import Idle_CharacterArmature. Blender 5 names it Idle, and the
    second character Idle.001. Walk_Carry must not be read as Walk.
    """
    base = str(action_name).split(".", 1)[0]
    for stem in _CLIP_STEMS:
        if base == stem or str(action_name).startswith(stem + "_"):
            return stem
    return None


def clip_already_playing(existing, stem, start):
    """Index of the strip already playing this clip at start, or None.

    The latest strip that begins at or before start is the one on screen. The same
    clip is reused when that strip still occupies start, or when it is held and no
    later strip has replaced it. A later beat must not stack a second copy.
    """
    start = max(1, int(start))
    current = None
    for index, strip in enumerate(existing):
        if strip["frame_start"] > start:
            continue
        if current is None or strip["frame_start"] >= existing[current]["frame_start"]:
            current = index
    if current is None:
        return None
    strip = existing[current]
    if strip["stem"] != stem:
        return None
    if start < strip["frame_end"] or strip.get("hold"):
        return current
    return None


def clip_trims(existing, start):
    """Earlier strips that occupy start, as (index, frame_end) so a new clip can begin.

    frame_end is the first frame the old strip must not occupy. A strip that already
    ends at start is left alone.
    """
    start = max(1, int(start))
    trims = []
    for index, strip in enumerate(existing):
        if strip["frame_start"] < start < strip["frame_end"]:
            trims.append((index, start))
    return trims


# The desktop is a slab whose top is 0.7825. Props sit on that surface.
# The clerk stands to the left of it, on the floor, and the camera stays in
# front of both so a later beat cannot jump into the wood or the ceiling.
DESK_TOP = 0.7825
FLOOR_Z = 0.04
CLERK = (-0.95, -1.2, FLOOR_Z)
PAGE_AT = (0.04, -0.28, DESK_TOP)
FOLDER_HOME = (-0.34, -0.52, DESK_TOP + 0.011)
FOLDER_FILED = (0.04, -0.52, DESK_TOP + 0.011)
FOLDER_STACK = (0.04, -0.52, DESK_TOP + 0.028)
PEN_AT = (0.38, -0.56, DESK_TOP + 0.004)
LAMP_AT = (-0.55, -0.22, DESK_TOP)
CLOCK_AT = (-0.46, -0.5, DESK_TOP)
# at, look, lens. y is in front of the desk (desk front is -0.71); z is under the ceiling.
OFFICE_SHOTS = {
    "watch": ((1.15, -2.85, 1.55), (-0.35, -0.55, 1.0), 28),
    "timeline": ((1.05, -2.7, 1.5), (-0.25, -0.5, 0.98), 30),
    "file": ((0.95, -2.55, 1.42), (-0.3, -0.5, 0.98), 30),
    # Stay with the file camera. A closer lens crops the clerk out of the shot.
    "redact": ((0.98, -2.55, 1.44), (-0.28, -0.48, 0.97), 32),
    "keep": ((1.02, -2.6, 1.46), (-0.3, -0.5, 0.98), 30),
    "verify": ((1.05, -2.65, 1.48), (-0.3, -0.5, 0.98), 30),
    "sit": ((1.05, -2.65, 1.48), (-0.3, -0.5, 0.98), 30),
}
# The file room is the same shell size, so the camera stays in that safe volume,
# but it looks at the archive table rather than the office desk.
RECORDS_SHOTS = {
    "watch": ((1.15, -2.8, 1.55), (-0.2, -0.55, 0.98), 28),
    "timeline": ((1.05, -2.7, 1.5), (-0.15, -0.5, 0.95), 30),
    "file": ((0.98, -2.6, 1.46), (-0.1, -0.48, 0.94), 30),
    "redact": ((0.95, -2.55, 1.44), (-0.05, -0.45, 0.92), 32),
    "keep": ((1.05, -2.65, 1.48), (-0.15, -0.5, 0.96), 30),
    "cover": ((0.95, -2.55, 1.44), (-0.05, -0.45, 0.92), 32),
    "sit": ((1.1, -2.7, 1.5), (-0.1, -0.6, 0.98), 30),
    "write": ((1.05, -2.65, 1.48), (-0.1, -0.5, 0.95), 30),
    "verify": ((1.05, -2.65, 1.48), (-0.15, -0.5, 0.95), 30),
}
STUDIO_SHOTS = {
    "watch": ((1.7, -2.6, 1.45), (0.1, 0.0, 0.7), 30),
    "operate": ((1.5, -2.4, 1.35), (0.05, 0.05, 0.65), 32),
}
# The street camera stands in the road. It must not reuse the porch lens.
STREET_SHOTS = {
    "watch": ((0.4, -6.9, 1.75), (0.1, -1.0, 1.2), 28),
}
PORCH_PLAY = ((1.3, -2.9, 1.55), (-0.4, -0.2, 1.5), 36)


def on_desk(point):
    """True when a prop's origin is on the desktop, not above the room."""
    x, y, z = point
    return -0.68 <= x <= 0.78 and -0.71 <= y <= 0.01 and abs(z - DESK_TOP) <= 0.04


def clear_of_desk(point):
    """True when a person is not standing inside the desktop."""
    x, y, _z = point
    return not (-0.68 <= x <= 0.78 and -0.71 <= y <= 0.01)


def shot_clears_the_room(at):
    """A camera in front of the desk, inside the walls, and under the ceiling."""
    x, y, z = at
    return -2.0 < x < 2.0 and y < -1.15 and 1.05 < z < 2.2


def room_of(where):
    """Porch, street, office, records, and studio are different rooms."""
    if where in ("porch", "street", "office", "records", "studio", "card"):
        return where
    return "office"


try:
    import bmesh
    import bpy
    from mathutils import Matrix, Vector
except ImportError:
    raise SystemExit("This file runs inside Blender.")

argv = sys.argv[sys.argv.index("--") + 1 :]


def flag(name, default):
    if name not in argv:
        return default
    return argv[argv.index(name) + 1]


out = flag("--out", "")
seconds = float(flag("--seconds", "4"))
fps = int(flag("--fps", "24"))
samples = int(flag("--samples", "16"))
width = int(flag("--width", "1920"))
height = int(flag("--height", "1080"))
frame_flag = flag("--frame", "")
heading = " ".join(
    "".join(character if character.isalnum() or character == " " else " " for character in flag("--heading", "Scene")).split()
)[:28] or "Scene"
line = " ".join(flag("--line", "").split())[:480]
place = flag("--place", "office")
action = flag("--action", "watch")
size = flag("--size", "medium")
mood = flag("--light", "night")
if place not in ("porch", "street", "office", "records", "studio"):
    place = "office"
if action not in ("watch", "reach", "read", "redact", "file", "weigh", "operate"):
    action = "watch"
if size not in ("wide", "medium", "close"):
    size = "medium"
if mood not in ("night", "lamp", "storm"):
    mood = "night"
beats_file = flag("--beats-file", "")
if place in ("office", "records") and action == "reach":
    action = "read"
if place != "studio" and action == "operate":
    action = "watch"

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.frame_start = 1
scene.frame_end = max(fps * 2, int(round(seconds * fps)))
scene.render.fps = fps
scene.render.resolution_x = width
scene.render.resolution_y = height
scene.render.resolution_percentage = 100
scene.render.use_motion_blur = False
scene.render.filter_size = 1.0
engine = None
for candidate in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
    try:
        scene.render.engine = candidate
        engine = candidate
        break
    except TypeError:
        continue
if engine is None:
    raise RuntimeError("This Blender has no Eevee engine.")
eevee = scene.eevee
eevee.taa_render_samples = samples
if hasattr(eevee, "taa_samples"):
    eevee.taa_samples = min(16, samples)
if hasattr(eevee, "use_raytracing"):
    eevee.use_raytracing = False
if hasattr(eevee, "use_gtao"):
    eevee.use_gtao = True
if hasattr(eevee, "gtao_distance"):
    eevee.gtao_distance = 0.9
if hasattr(eevee, "gtao_factor"):
    eevee.gtao_factor = 1.15
try:
    scene.view_settings.view_transform = "AgX"
except TypeError:
    scene.view_settings.view_transform = "Filmic"
scene.view_settings.exposure = 0.22
for look_name in ("AgX - Base Contrast", "None", "AgX - Medium Contrast"):
    try:
        scene.view_settings.look = look_name
        break
    except TypeError:
        continue

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "assets")
HDRI = os.path.join(ASSETS, "night_1k.hdr")
_gltf_ready = False


def set_input(node, names, value):
    for name in names:
        socket = node.inputs.get(name)
        if socket is not None:
            socket.default_value = value
            return


def ensure_nodes(datablock):
    """Turn on a node tree. Blender 5 already has one, and reading use_nodes warns."""
    if getattr(datablock, "node_tree", None) is not None:
        return
    datablock.use_nodes = True


def material(name, color, rough=0.55, metal=0.0, emission=0.0, bump=0.0, scale=8.0, specular=0.35, glow=None):
    made = bpy.data.materials.new(name)
    ensure_nodes(made)
    tree = made.node_tree
    node = tree.nodes["Principled BSDF"]
    set_input(node, ("Base Color",), (*color, 1))
    set_input(node, ("Roughness",), rough)
    set_input(node, ("Metallic",), metal)
    set_input(node, ("Specular IOR Level", "Specular"), specular)
    emit = color if glow is None else glow
    set_input(node, ("Emission Color", "Emission"), (*emit, 1))
    set_input(node, ("Emission Strength",), emission)
    if bump > 0:
        noise = tree.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = scale
        noise.inputs["Detail"].default_value = 4.0
        bump_node = tree.nodes.new("ShaderNodeBump")
        bump_node.inputs["Strength"].default_value = bump
        tree.links.new(noise.outputs["Fac"], bump_node.inputs["Height"])
        tree.links.new(bump_node.outputs["Normal"], node.inputs["Normal"])
    return made


YARD = material("Yard", (0.02, 0.025, 0.018), 0.92, emission=0.02)
CONCRETE = material("Concrete", (0.16, 0.16, 0.15), 0.84, emission=0.04)
ROAD = material("Road", (0.015, 0.015, 0.016), 0.7, emission=0.015)
SIDING = material("Siding", (0.27, 0.31, 0.34), 0.72, emission=0.06)
TRIM = material("Trim", (0.58, 0.54, 0.46), 0.48, emission=0.08)
DOOR = material("Door", (0.09, 0.12, 0.11), 0.46, emission=0.05)
WOOD = material("Wood", (0.24, 0.13, 0.06), 0.48, bump=0.05, scale=11, emission=0.05)
FLOOR = material("Floor wood", (0.18, 0.1, 0.05), 0.5, bump=0.04, scale=9, emission=0.04)
WALL = material("Wall", (0.045, 0.046, 0.05), 0.86, emission=0.03)
PAPER = material("Paper", (0.68, 0.64, 0.54), 0.62, emission=0.18)
INK = material("Ink", (0.015, 0.015, 0.018), 0.4)
MANILA = material("Manila", (0.55, 0.38, 0.16), 0.58, emission=0.08)
COAT = material("Coat", (0.11, 0.12, 0.13), 0.62, emission=0.06)
TROUSER = material("Trouser", (0.05, 0.055, 0.062), 0.7, emission=0.03)
SHIRT = material("Shirt", (0.5, 0.5, 0.47), 0.55, emission=0.06)
SKIN = material("Skin", (0.42, 0.28, 0.2), 0.48, emission=0.1)
HAIR = material("Hair", (0.035, 0.028, 0.022), 0.55, emission=0.03)
SHOE = material("Shoe", (0.02, 0.02, 0.022), 0.45, emission=0.02)
METAL = material("Metal", (0.22, 0.23, 0.25), 0.32, metal=0.85, specular=0.5, emission=0.04)
BRASS = material("Brass", (0.62, 0.42, 0.14), 0.32, metal=0.8, emission=0.08)
BULB = material("Bulb", (1.0, 0.8, 0.48), 0.3, emission=18.0, glow=(1.0, 0.78, 0.42))
WINDOW = material("Window", (0.85, 0.55, 0.28), 0.25, emission=1.6, glow=(1.0, 0.62, 0.32))
PANEL = material("Door panel", (0.14, 0.18, 0.16), 0.5, emission=0.05)
MOON_GLASS = material("Moon glass", (0.35, 0.48, 0.7), 0.15, emission=1.4, glow=(0.45, 0.62, 0.9))
LED = material("Record lamp", (1.0, 0.08, 0.04), 0.3, emission=16.0)
LEAF = material("Leaf", (0.05, 0.14, 0.06), 0.6, emission=0.04)
POT = material("Pot", (0.16, 0.09, 0.06), 0.65, emission=0.04)
WHITE = material("Slate text", (0.9, 0.9, 0.86), 0.4, emission=1.2)
SLATE = material("Slate", (0.04, 0.045, 0.05), 0.4, emission=0.05)
members = None


def adopt(obj):
    if members is not None and obj not in members:
        members.append(obj)
    return obj


BOOKS = (
    material("Book a", (0.28, 0.1, 0.1), 0.55, emission=0.05),
    material("Book b", (0.1, 0.18, 0.28), 0.55, emission=0.05),
    material("Book c", (0.22, 0.18, 0.1), 0.55, emission=0.05),
    material("Book d", (0.12, 0.16, 0.12), 0.55, emission=0.05),
)


def mesh(kind, name, location, size, surface, rotation=(0.0, 0.0, 0.0), bevel=0.0, segments=2):
    data = bpy.data.meshes.new(name)
    tool = bmesh.new()
    if kind == "box":
        bmesh.ops.create_cube(tool, size=1.0)
        scale = size
    elif kind == "cyl":
        bmesh.ops.create_cone(tool, cap_ends=True, segments=24, radius1=0.5, radius2=0.5, depth=1.0)
        scale = size
    elif kind == "sphere":
        bmesh.ops.create_uvsphere(tool, u_segments=24, v_segments=12, radius=0.5)
        scale = size
    elif kind == "cone":
        bmesh.ops.create_cone(tool, cap_ends=True, segments=8, radius1=0.5, radius2=0.0, depth=1.0)
        scale = size
    else:
        bmesh.ops.create_grid(tool, x_segments=1, y_segments=1, size=0.5)
        scale = (size[0], size[1], 1.0)
    for vert in tool.verts:
        vert.co.x *= scale[0]
        vert.co.y *= scale[1]
        vert.co.z *= scale[2]
    for face in tool.faces:
        face.smooth = True
    tool.to_mesh(data)
    tool.free()
    obj = bpy.data.objects.new(name, data)
    scene.collection.objects.link(obj)
    obj.location = location
    obj.rotation_euler = rotation
    if bevel and kind == "box":
        width = min(bevel, min(size) * 0.32)
        if width > 0.001:
            modifier = obj.modifiers.new("Bevel", "BEVEL")
            modifier.width = width
            modifier.segments = segments
            modifier.limit_method = "ANGLE"
            modifier.angle_limit = math.radians(40)
    data.materials.append(surface)
    adopt(obj)
    try:
        for selected in list(getattr(bpy.context, "selected_objects", []) or []):
            selected.select_set(False)
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.shade_auto_smooth(angle=math.radians(50))
    except (AttributeError, TypeError, RuntimeError):
        pass
    return obj


def light(kind, name, location, energy, color, size=0.6, shadow=True):
    bpy.ops.object.light_add(type=kind, location=location)
    lamp = bpy.context.object
    lamp.name = name
    lamp.data.energy = energy
    lamp.data.color = color
    lamp.data.use_shadow = shadow
    if kind == "AREA":
        lamp.data.size = size
        if hasattr(lamp.data, "size_y"):
            lamp.data.size_y = size
    if kind == "SUN" and hasattr(lamp.data, "angle"):
        lamp.data.angle = math.radians(8)
    adopt(lamp)
    return lamp


def aim(obj, target):
    direction = Vector(target) - Vector(obj.location)
    if direction.length < 1e-4:
        return
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def empty(name, location, parent=None):
    obj = bpy.data.objects.new(name, None)
    scene.collection.objects.link(obj)
    if parent is not None:
        obj.parent = parent
        obj.matrix_parent_inverse = Matrix.Identity(4)
    obj.location = location
    adopt(obj)
    return obj


def parent_local(child, parent, location, rotation=(0.0, 0.0, 0.0)):
    child.parent = parent
    child.matrix_parent_inverse = Matrix.Identity(4)
    child.location = location
    child.rotation_euler = rotation
    return child


def part(name, parent, location, size, surface, rotation=(0.0, 0.0, 0.0), bevel=0.02, kind="box", segments=2):
    obj = mesh(kind, name, (0.0, 0.0, 0.0), size, surface, bevel=bevel, segments=segments)
    return parent_local(obj, parent, location, rotation)


def _action_curves(obj):
    data = obj.animation_data
    action_data = data.action if data else None
    if action_data is None:
        return []
    curves = list(getattr(action_data, "fcurves", []) or [])
    if curves:
        return curves
    try:
        bag = action_data.layers[0].strips[0].channelbag(data.action_slot)
        return list(bag.fcurves)
    except (AttributeError, IndexError, TypeError, RuntimeError):
        return []


def hold_hidden(obj, hidden, frame):
    obj.hide_render = hidden
    obj.hide_viewport = hidden
    obj.keyframe_insert(data_path="hide_render", frame=frame)
    obj.keyframe_insert(data_path="hide_viewport", frame=frame)
    for curve in _action_curves(obj):
        if curve.data_path not in {"hide_render", "hide_viewport"}:
            continue
        for point in curve.keyframe_points:
            point.interpolation = "CONSTANT"


def blink(obj):
    """The record lamp ticks through the line. The rest of the camera stays put."""
    end = max(8, scene.frame_end)
    frames = [1]
    for mark in (0.22, 0.48, 0.74):
        frame = max(2, int(end * mark))
        frames.append(frame)
        frames.append(min(end - 1, frame + max(2, end // 18)))
    frames.append(end)
    hidden = False
    last = 0
    for frame in frames:
        if frame <= last:
            continue
        hold_hidden(obj, hidden, frame)
        hidden = not hidden
        last = frame
    hold_hidden(obj, False, end)


def load_font():
    """A font file that is actually on this machine. Never pack a missing Linux path."""
    mac = (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Supplemental/Verdana Bold.ttf",
        "/System/Library/Fonts/Supplemental/Verdana.ttf",
        "/Library/Fonts/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    )
    linux = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    )
    ordered = mac + linux if sys.platform == "darwin" else linux + mac
    for candidate in ordered:
        if not os.path.isfile(candidate):
            continue
        try:
            return bpy.data.fonts.load(candidate)
        except (RuntimeError, OSError, TypeError):
            continue
    return None


def caption(text, location, size=0.08, rotation=(0.0, 0.0, 0.0), surface=None):
    bpy.ops.object.text_add(location=location, rotation=rotation)
    obj = bpy.context.object
    obj.data.body = text
    obj.data.align_x = "CENTER"
    obj.data.size = size
    obj.data.extrude = 0.001
    font = load_font()
    if font is not None:
        obj.data.font = font
    obj.data.materials.append(surface or WHITE)
    return obj


def ease_all():
    for obj in bpy.data.objects:
        data = obj.animation_data
        action_data = data.action if data else None
        if action_data is None:
            continue
        curves = list(getattr(action_data, "fcurves", []) or [])
        if not curves:
            try:
                bag = action_data.layers[0].strips[0].channelbag(data.action_slot)
                curves = list(bag.fcurves)
            except (AttributeError, IndexError, TypeError):
                curves = []
        for curve in curves:
            constant = curve.data_path in {"hide_render", "hide_viewport"}
            for point in curve.keyframe_points:
                if constant:
                    point.interpolation = "CONSTANT"
                    continue
                point.interpolation = "BEZIER"
                point.handle_left_type = "AUTO_CLAMPED"
                point.handle_right_type = "AUTO_CLAMPED"


def key_rot(obj, frame, rotation):
    obj.rotation_euler = rotation
    obj.keyframe_insert(data_path="rotation_euler", frame=frame)


def animate(head, left, right, doing):
    end = scene.frame_end
    mid = max(2, (1 + end) // 2)
    if doing in ("read", "redact", "file", "weigh"):
        key_rot(left, 1, (math.radians(-38), 0.22, 0.12))
        key_rot(right, 1, (math.radians(-38), -0.22, -0.12))
        key_rot(left, end, (math.radians(-52), 0.12, 0.06))
        key_rot(right, end, (math.radians(-24), -0.32, -0.04))
        key_rot(head, 1, (math.radians(16), 0.0, math.radians(-8)))
        if doing == "weigh":
            key_rot(head, mid, (math.radians(14), 0.0, math.radians(26)))
            key_rot(head, end, (math.radians(14), 0.0, math.radians(-26)))
        else:
            key_rot(head, mid, (math.radians(22), 0.0, 0.0))
            key_rot(head, end, (math.radians(18), 0.0, math.radians(10)))
    elif doing == "reach":
        key_rot(left, 1, (math.radians(-12), 0.15, 0.08))
        key_rot(left, end, (math.radians(-42), 0.08, 0.12))
        key_rot(right, 1, (math.radians(-8), -0.12, -0.04))
        key_rot(right, end, (math.radians(-14), -0.08, -0.04))
        key_rot(head, 1, (math.radians(-4), 0.0, math.radians(8)))
        key_rot(head, end, (math.radians(-8), 0.0, math.radians(14)))
    elif doing == "operate":
        key_rot(right, 1, (math.radians(-46), -0.15, -0.25))
        key_rot(right, end, (math.radians(-62), -0.05, -0.35))
        key_rot(left, 1, (math.radians(-12), 0.28, 0.1))
        key_rot(left, end, (math.radians(-18), 0.2, 0.08))
        key_rot(head, 1, (math.radians(6), 0.0, math.radians(-14)))
        key_rot(head, end, (math.radians(2), 0.0, math.radians(-6)))
    else:
        key_rot(head, 1, (0.04, 0.0, math.radians(-12)))
        key_rot(head, mid, (math.radians(-4), 0.0, math.radians(4)))
        key_rot(head, end, (math.radians(-8), 0.0, math.radians(16)))
        key_rot(left, 1, (math.radians(-10), 0.32, 0.12))
        key_rot(left, end, (math.radians(-20), 0.18, 0.16))
        key_rot(right, 1, (math.radians(-8), -0.28, -0.08))
        key_rot(right, end, (math.radians(-12), -0.2, -0.06))


def enable_gltf():
    global _gltf_ready
    if _gltf_ready:
        return
    import addon_utils

    addon_utils.enable("io_scene_gltf2")
    _gltf_ready = True


def place_figure(name, filename, origin, yaw):
    """Drop a posed CC0 figure on the floor. The file faces -Y, which is toward the camera."""
    enable_gltf()
    path = os.path.join(ASSETS, filename)
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=path)
    root = empty(name, origin)
    root.rotation_euler = (0.0, 0.0, yaw)
    for obj in list(bpy.data.objects):
        if obj in before or obj == root or obj.parent is not None:
            continue
        obj.parent = root
        obj.matrix_parent_inverse = Matrix.Identity(4)
        obj.location = (0.0, 0.0, 0.0)
    return root


def cast(name, origin, yaw, doing, filename=None):
    """Use a free posed figure for this action. The block person remains only if the file is missing."""
    if filename is None:
        filename = "mechanic.glb" if doing == "operate" else "coat_standing.glb"
    if os.path.isfile(os.path.join(ASSETS, filename)):
        return place_figure(name, filename, origin, yaw)
    root, _hand = person(name, origin, yaw, doing)
    return root


def person(name, origin, yaw, doing):
    """A stylized investigator. Rounded clothing, a modeled face, feet on the floor."""
    root = empty(name, origin)
    root.rotation_euler = (0.0, 0.0, yaw)
    for side in (-1.0, 1.0):
        part(f"{name} thigh {side}", root, (side * 0.09, 0.0, 0.78), (0.13, 0.14, 0.42), TROUSER, bevel=0.035, segments=3)
        part(f"{name} shin {side}", root, (side * 0.09, 0.02, 0.34), (0.11, 0.12, 0.5), TROUSER, bevel=0.03, segments=3)
        part(f"{name} shoe {side}", root, (side * 0.09, -0.02, 0.055), (0.12, 0.24, 0.1), SHOE, bevel=0.02)
    part(f"{name} torso", root, (0.0, 0.0, 1.16), (0.5, 0.24, 0.58), COAT, bevel=0.06, segments=4)
    part(f"{name} collar", root, (0.0, -0.07, 1.38), (0.16, 0.06, 0.06), SHIRT, bevel=0.012)
    part(f"{name} neck", root, (0.0, 0.0, 1.48), (0.08, 0.08, 0.1), SKIN, bevel=0.02)
    head = empty(f"{name} head", (0.0, 0.0, 1.52), parent=root)
    part(f"{name} skull", head, (0.0, 0.0, 0.14), (0.22, 0.24, 0.26), SKIN, bevel=0.08, segments=4)
    part(f"{name} hair", head, (0.0, 0.03, 0.24), (0.23, 0.24, 0.14), HAIR, bevel=0.04, segments=3)
    part(f"{name} nose", head, (0.0, -0.125, 0.12), (0.028, 0.04, 0.05), SKIN, bevel=0.012)
    part(f"{name} mouth", head, (0.0, -0.128, 0.055), (0.04, 0.012, 0.008), INK, bevel=0.002)
    for side in (-1.0, 1.0):
        part(f"{name} ear {side}", head, (side * 0.115, 0.0, 0.13), (0.03, 0.05, 0.07), SKIN, bevel=0.01)
        part(f"{name} brow {side}", head, (side * 0.048, -0.12, 0.19), (0.055, 0.02, 0.014), HAIR, bevel=0.004)
        part(
            f"{name} eye {side}",
            head,
            (side * 0.048, -0.118, 0.15),
            (0.026, 0.018, 0.022),
            WHITE,
            bevel=0.0,
            kind="sphere",
        )
        part(
            f"{name} pupil {side}",
            head,
            (side * 0.048, -0.136, 0.15),
            (0.012, 0.01, 0.012),
            INK,
            bevel=0.0,
            kind="sphere",
        )
    shoulders = []
    for side in (-1.0, 1.0):
        shoulder = empty(f"{name} shoulder {side}", (side * 0.26, 0.0, 1.36), parent=root)
        part(f"{name} cap {side}", shoulder, (side * -0.02, 0.0, 0.02), (0.16, 0.16, 0.16), COAT, kind="sphere", bevel=0.0)
        part(f"{name} upper {side}", shoulder, (0.0, 0.0, -0.14), (0.12, 0.12, 0.32), COAT, bevel=0.04, segments=3)
        elbow = empty(f"{name} elbow {side}", (0.0, 0.0, -0.28), parent=shoulder)
        part(f"{name} fore {side}", elbow, (0.0, 0.0, -0.12), (0.1, 0.1, 0.28), COAT, bevel=0.035, segments=3)
        hand = empty(f"{name} hand {side}", (0.0, 0.0, -0.26), parent=elbow)
        part(f"{name} palm {side}", hand, (0.0, 0.02, -0.04), (0.08, 0.05, 0.1), SKIN, bevel=0.028, segments=3)
        shoulders.append(shoulder)
    animate(head, shoulders[0], shoulders[1], doing)
    return root, shoulders[1]


def security_camera(location):
    root = empty("Security camera", location)
    root.rotation_euler = (math.radians(18), 0.0, math.radians(-16))
    part("Camera body", root, (0.0, -0.06, 0.0), (0.22, 0.16, 0.14), METAL, bevel=0.012)
    part("Camera hood", root, (0.0, -0.16, 0.0), (0.12, 0.1, 0.1), METAL, bevel=0.008)
    part("Lens", root, (0.0, -0.22, 0.0), (0.07, 0.08, 0.07), METAL, rotation=(math.radians(90), 0.0, 0.0), kind="cyl", bevel=0.0)
    led = part("Record lamp", root, (0.07, -0.02, 0.06), (0.028, 0.02, 0.028), LED, kind="sphere", bevel=0.0)
    part("Camera mount", root, (0.0, 0.1, 0.02), (0.06, 0.14, 0.04), METAL, bevel=0.004)
    blink(led)
    return root


def folder(parent, location, rotation=(math.radians(8), 0.2, 0.4)):
    root = empty("Folder", (0.0, 0.0, 0.0), parent=parent)
    parent_local(root, parent, location, rotation)
    part("Folder cover", root, (0.0, 0.0, 0.0), (0.26, 0.18, 0.02), MANILA, bevel=0.004)
    part("Folder tab", root, (-0.06, 0.1, 0.02), (0.1, 0.04, 0.012), MANILA, bevel=0.002)
    return root


def document(location, rotation=(math.radians(58), 0.0, math.radians(-6)), redact=False):
    """A page whose bottom edge sits on the desk and leans toward the camera."""
    tilt = math.radians(40)
    yaw = rotation[2] if rotation else math.radians(-4)
    # A little above the wood so the tilted face does not cut the desktop.
    root = empty("Document", (location[0], location[1], DESK_TOP + 0.01))
    root.rotation_euler = (tilt, 0.0, yaw)
    # Local Z runs up the page from the contact point, so the bottom edge is on the wood.
    part("Page", root, (0.0, 0.0, 0.2), (0.32, 0.008, 0.4), PAPER, bevel=0.002)
    for index in range(5):
        part(
            f"Line {index}",
            root,
            (0.0, -0.0045, 0.12 + index * 0.05),
            (0.16, 0.002, 0.006),
            INK,
            bevel=0.0,
        )
    if redact:
        end = scene.frame_end
        for index, zed in enumerate((0.16, 0.26, 0.36)):
            bar = part(f"Redaction {index}", root, (0.26, -0.012, zed), (0.2, 0.004, 0.018), INK, bevel=0.0)
            bar.keyframe_insert("location", frame=1)
            bar.location = (0.0, -0.012, zed)
            bar.keyframe_insert("location", frame=max(2, int(end * (0.45 + index * 0.16))))
    return root


def desk_lamp(location):
    root = empty("Desk lamp", (location[0], location[1], DESK_TOP))
    part("Lamp base", root, (0.0, 0.0, 0.015), (0.12, 0.12, 0.03), BRASS, bevel=0.006)
    part("Lamp stem", root, (0.0, 0.0, 0.18), (0.025, 0.025, 0.28), BRASS, kind="cyl", bevel=0.0)
    part("Lamp arm", root, (0.1, 0.0, 0.32), (0.22, 0.025, 0.025), BRASS, kind="cyl", bevel=0.0)
    part("Shade", root, (0.22, 0.0, 0.26), (0.16, 0.16, 0.1), METAL, kind="cone", bevel=0.0)
    part("Lamp bulb", root, (0.22, 0.0, 0.24), (0.04, 0.04, 0.04), BULB, kind="sphere", bevel=0.0)
    return root


def chair(location):
    root = empty("Chair", location)
    part("Seat", root, (0.0, 0.0, 0.42), (0.46, 0.46, 0.05), WOOD, bevel=0.008)
    part("Back", root, (0.0, 0.2, 0.86), (0.46, 0.04, 0.55), WOOD, bevel=0.008)
    for x_side in (-0.18, 0.18):
        for y_side in (-0.18, 0.18):
            part(f"Leg {x_side} {y_side}", root, (x_side, y_side, 0.23), (0.04, 0.04, 0.46), WOOD, bevel=0.004)
    return root


def work_desk(location):
    root = empty("Desk", location)
    part("Desktop", root, (0.0, 0.0, 0.76), (1.46, 0.72, 0.045), WOOD, bevel=0.006)
    for x_side in (-0.64, 0.64):
        for y_side in (-0.28, 0.28):
            part(f"Desk leg {x_side} {y_side}", root, (x_side, y_side, 0.37), (0.05, 0.05, 0.74), WOOD, bevel=0.004)
    return root


def bookshelf(location):
    root = empty("Shelf", location)
    part("Shelf side l", root, (-0.42, 0.0, 0.7), (0.04, 0.28, 1.4), WOOD, bevel=0.004)
    part("Shelf side r", root, (0.42, 0.0, 0.7), (0.04, 0.28, 1.4), WOOD, bevel=0.004)
    for row in range(4):
        part(f"Shelf board {row}", root, (0.0, 0.0, 0.12 + row * 0.36), (0.84, 0.26, 0.025), WOOD, bevel=0.003)
        for book in range(7):
            height = 0.22 + (book % 3) * 0.03
            part(
                f"Book {row} {book}",
                root,
                (-0.32 + book * 0.1, 0.0, 0.15 + row * 0.36 + height / 2),
                (0.045, 0.18, height),
                BOOKS[(row + book) % len(BOOKS)],
                bevel=0.002,
            )
    return root


def plant(location):
    root = empty("Plant", location)
    part("Pot", root, (0.0, 0.0, 0.12), (0.22, 0.22, 0.2), POT, kind="cyl", bevel=0.0)
    part("Shrub", root, (0.0, 0.0, 0.34), (0.32, 0.3, 0.26), LEAF, kind="sphere", bevel=0.0)
    return root


def porch_area(doing, with_actor=True):
    """House front: wall, door, deck, posts, window, and the camera mounted there."""
    for index in range(10):
        mesh("box", f"Siding {index}", (0.1, 0.42, 0.38 + index * 0.22), (4.7, 0.1, 0.18), SIDING, bevel=0.0)
    mesh("box", "Foundation", (0.1, 0.36, 0.16), (4.8, 0.16, 0.32), CONCRETE, bevel=0.0)
    mesh("box", "Door frame", (-0.25, 0.28, 1.15), (1.15, 0.08, 2.25), TRIM, bevel=0.004)
    mesh("box", "Door", (-0.25, 0.22, 1.08), (0.96, 0.06, 2.02), DOOR, bevel=0.006)
    mesh("box", "Door panel", (-0.25, 0.18, 1.35), (0.62, 0.02, 0.62), PANEL, bevel=0.003)
    mesh("box", "Door panel low", (-0.25, 0.18, 0.58), (0.62, 0.02, 0.5), PANEL, bevel=0.003)
    mesh("cyl", "Knob", (-0.62, 0.14, 1.02), (0.045, 0.05, 0.045), BRASS, bevel=0.0)
    mesh("box", "Window frame", (1.25, 0.28, 1.55), (0.95, 0.08, 1.15), TRIM, bevel=0.004)
    mesh("box", "Window glass", (1.25, 0.22, 1.55), (0.78, 0.03, 0.95), WINDOW, bevel=0.0)
    mesh("box", "Mullion", (1.25, 0.2, 1.55), (0.03, 0.04, 0.95), TRIM, bevel=0.0)
    mesh("box", "Mullion bar", (1.25, 0.2, 1.55), (0.78, 0.04, 0.03), TRIM, bevel=0.0)
    mesh("box", "Sill", (1.25, 0.16, 0.95), (1.05, 0.16, 0.05), TRIM, bevel=0.003)
    for index in range(8):
        mesh("box", f"Deck {index}", (0.15, -0.05 - index * 0.28, 0.16), (3.5, 0.22, 0.07), WOOD, bevel=0.003)
    mesh("box", "Step", (0.15, -2.35, 0.08), (1.7, 0.46, 0.12), WOOD, bevel=0.004)
    mesh("box", "Walk", (0.15, -3.05, 0.04), (1.35, 1.1, 0.06), CONCRETE, bevel=0.0)
    for side in (-1.75, 1.7):
        mesh("box", f"Post {side}", (side, -0.35, 1.35), (0.14, 0.14, 2.35), TRIM, bevel=0.008)
        mesh("box", f"Capital {side}", (side, -0.35, 2.48), (0.22, 0.22, 0.06), TRIM, bevel=0.004)
    mesh("box", "Rail", (0.05, -0.35, 0.92), (3.2, 0.06, 0.07), TRIM, bevel=0.004)
    for index in range(7):
        mesh("box", f"Baluster {index}", (-1.35 + index * 0.45, -0.35, 0.58), (0.035, 0.035, 0.62), TRIM, bevel=0.002)
    mesh("box", "Eave", (0.15, 0.15, 2.62), (5.0, 1.5, 0.1), SIDING, bevel=0.0)
    mesh("box", "Roof", (0.15, 0.45, 2.85), (5.1, 2.4, 0.12), DOOR, bevel=0.0)
    mesh("box", "Doormat", (-0.25, -0.55, 0.21), (0.7, 0.4, 0.015), MANILA, bevel=0.0)
    mesh("cyl", "Lamp housing", (-0.25, 0.05, 2.42), (0.16, 0.12, 0.1), BRASS, bevel=0.0)
    mesh("sphere", "Porch bulb", (-0.25, -0.02, 2.36), (0.07, 0.07, 0.07), BULB, bevel=0.0)
    security_camera((-0.72, 0.08, 1.92))
    plant((1.45, -0.85, 0.2))
    # The coat figure faces the yard. A seated or crouching pose would not belong on the deck.
    root = cast("Investigator", (0.55, -1.15, 0.2), math.radians(18), "watch") if with_actor else empty("Porch anchor", (0.55, -1.15, 0.2))
    if doing == "file" and with_actor:
        folder(root, (0.18, -0.34, 0.98), (math.radians(75), 0.3, 0.5))
    mesh("plane", "Yard", (0.0, -1.5, 0.0), (18, 16, 1), YARD, bevel=0.0)
    return root


def street_dressing():
    mesh("box", "Sidewalk", (0.4, -4.3, 0.05), (10.5, 1.8, 0.08), CONCRETE, bevel=0.0)
    mesh("box", "Curb", (0.4, -5.25, 0.06), (10.5, 0.16, 0.12), CONCRETE, bevel=0.0)
    mesh("box", "Road", (0.4, -6.6, 0.02), (12.0, 2.6, 0.04), ROAD, bevel=0.0)
    mesh("cyl", "Street pole", (-3.4, -4.5, 1.7), (0.1, 0.1, 3.4), METAL, bevel=0.0)
    mesh("box", "Street head", (-3.4, -4.5, 3.35), (0.55, 0.28, 0.12), METAL, bevel=0.006)
    mesh("box", "Neighbor wall", (5.3, 0.4, 1.4), (2.2, 0.12, 2.6), SIDING, bevel=0.0)
    mesh("box", "Neighbor door", (5.1, 0.28, 1.05), (0.7, 0.06, 1.8), DOOR, bevel=0.004)
    mesh("box", "Neighbor window", (6.0, 0.28, 1.6), (0.55, 0.04, 0.6), WINDOW, bevel=0.0)
    lamp = light("AREA", "Street lamp", (-3.4, -4.35, 3.15), 140 if mood != "storm" else 70, (1.0, 0.78, 0.5), 0.7)
    aim(lamp, (0.2, -2.0, 0.4))


def office_shell():
    mesh("box", "Floor", (0.0, -0.6, 0.02), (5.2, 4.4, 0.04), FLOOR, bevel=0.0)
    mesh("box", "Back wall", (0.0, 1.15, 1.45), (5.2, 0.1, 2.9), WALL, bevel=0.0)
    mesh("box", "Left wall", (-2.55, -0.7, 1.45), (0.1, 3.8, 2.9), WALL, bevel=0.0)
    mesh("box", "Right wall", (2.55, -0.7, 1.45), (0.1, 3.8, 2.9), WALL, bevel=0.0)
    mesh("box", "Ceiling", (0.0, -0.6, 2.9), (5.2, 4.4, 0.08), WALL, bevel=0.0)
    mesh("box", "Baseboard", (0.0, 1.08, 0.08), (5.0, 0.04, 0.1), TRIM, bevel=0.0)
    mesh("box", "Office window", (1.45, 1.08, 1.7), (1.15, 0.05, 1.05), MOON_GLASS, bevel=0.0)
    mesh("box", "Office window frame", (1.45, 1.04, 1.7), (1.28, 0.04, 1.18), TRIM, bevel=0.003)
    mesh("box", "Rug", (0.05, -0.85, 0.05), (2.1, 1.5, 0.012), MANILA, bevel=0.0)


def office_set(doing, with_actor=True):
    office_shell()
    work_desk((0.05, -0.35, 0.0))
    desk_lamp(LAMP_AT)
    bookshelf((-2.15, 0.55, 0.0))
    chair((1.35, 0.55, 0.0))
    # Three-quarter view, facing the page, so the coat and the desk both read.
    root = cast("Investigator", (0.72, -1.35, 0.0), math.radians(125), "watch") if with_actor else empty("Office anchor", (0.15, -1.15, 0.0))
    if doing == "weigh":
        document((-0.28, -0.22, DESK_TOP), (math.radians(58), 0.0, math.radians(-8)))
        covered = document((0.32, -0.16, DESK_TOP), (math.radians(58), 0.0, math.radians(10)))
        part("Cover", covered, (0.0, -0.02, 0.0), (0.28, 0.008, 0.36), COAT, bevel=0.0)
        mesh("box", "Scale base", (0.02, -0.15, 0.82), (0.16, 0.1, 0.03), BRASS, bevel=0.004)
        mesh("cyl", "Scale post", (0.02, -0.15, 0.98), (0.02, 0.02, 0.28), BRASS, bevel=0.0)
        beam = mesh("box", "Scale beam", (0.02, -0.15, 1.12), (0.46, 0.02, 0.02), BRASS, bevel=0.002)
        beam.rotation_euler = (0.0, math.radians(-7), 0.0)
        beam.keyframe_insert("rotation_euler", frame=1)
        beam.rotation_euler = (0.0, math.radians(8), 0.0)
        beam.keyframe_insert("rotation_euler", frame=scene.frame_end)
    else:
        document(PAGE_AT, (math.radians(58), 0.0, math.radians(-6)), redact=(doing == "redact"))
        if doing == "file":
            held = folder(root, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
            # Leave the person and slide the folder across the desktop.
            held.parent = None
            held.matrix_parent_inverse = Matrix.Identity(4)
            held.location = FOLDER_HOME
            held.rotation_euler = (0.0, 0.0, math.radians(-8))
            held.keyframe_insert("location", frame=1)
            held.keyframe_insert("rotation_euler", frame=1)
            held.location = FOLDER_FILED
            held.keyframe_insert("location", frame=max(2, int(scene.frame_end * 0.7)))
    mesh("box", "Pen", PEN_AT, (0.14, 0.012, 0.008), INK, bevel=0.0)
    return root


def records_set():
    """File room. Same footprint as the office, none of the desk props."""
    office_shell()
    mesh("box", "Archive top", (0.0, -0.45, 0.78), (1.7, 0.8, 0.05), TRIM, bevel=0.004)
    for x_side in (-0.75, 0.75):
        for y_side in (-0.75, -0.15):
            mesh(
                "box",
                f"Archive leg {x_side} {y_side}",
                (x_side, y_side, 0.38),
                (0.06, 0.06, 0.72),
                WOOD,
                bevel=0.0,
            )
    bookshelf((-2.05, 0.45, 0.0))
    chair((0.95, -1.05, 0.0))
    mesh("box", "Statement page", (0.05, -0.42, 0.82), (0.36, 0.5, 0.008), PAPER, bevel=0.001)
    for index in range(4):
        mesh(
            "box",
            f"Record line {index}",
            (0.05, -0.28 - index * 0.08, 0.828),
            (0.22, 0.008, 0.003),
            INK,
            bevel=0.0,
        )
    lamp = light("AREA", "Archive light", (0.2, -1.7, 1.85), 150, (0.72, 0.8, 1.0), 0.9)
    aim(lamp, (0.05, -0.42, 0.82))
    return None


def studio_stage():
    """Stage for unplaced lines. Not the office and not a world swap."""
    mesh("box", "Stage floor", (0.0, -0.4, 0.0), (6.0, 5.0, 0.06), FLOOR, bevel=0.0)
    mesh("box", "Backdrop", (0.0, 1.3, 1.5), (6.0, 0.08, 3.0), WALL, bevel=0.0)
    mesh("box", "Workbench", (0.0, 0.05, 0.42), (1.3, 0.7, 0.06), WOOD, bevel=0.006)
    miniature((0.05, 0.08, 0.48))
    cinema_camera((-0.28, -0.42, 0.62))
    lamp = light("AREA", "Stage lamp", (-0.15, -0.85, 1.7), 140, (1.0, 0.8, 0.55), 0.55)
    aim(lamp, (0.05, 0.05, 0.6))


def miniature(origin):
    root = empty("Miniature", origin)
    part("Model wall", root, (0.0, 0.08, 0.22), (0.7, 0.06, 0.4), SIDING, bevel=0.004)
    part("Model door", root, (-0.08, 0.04, 0.16), (0.14, 0.03, 0.28), DOOR, bevel=0.003)
    part("Model window", root, (0.18, 0.04, 0.24), (0.12, 0.02, 0.12), WINDOW, bevel=0.0)
    part("Model roof", root, (0.0, 0.06, 0.44), (0.78, 0.28, 0.04), DOOR, bevel=0.003)
    part("Model step", root, (0.0, -0.08, 0.03), (0.36, 0.12, 0.04), WOOD, bevel=0.002)
    part("Model camera", root, (-0.22, 0.0, 0.32), (0.05, 0.04, 0.04), METAL, bevel=0.003)
    return root


def cinema_camera(location):
    """A camera on a tripod, aimed at the miniature on the table."""
    x, y, z = location
    mesh("box", "Cinema body", (x, y, z), (0.26, 0.18, 0.16), METAL, bevel=0.008)
    mesh("cyl", "Cinema lens", (x, y + 0.16, z), (0.09, 0.09, 0.14), METAL, rotation=(math.radians(90), 0.0, 0.0), bevel=0.0)
    mesh("cyl", "Tripod column", (x, y, 0.28), (0.035, 0.035, 0.5), METAL, bevel=0.0)
    for index, (ox, oy) in enumerate(((-0.1, -0.06), (0.1, -0.06), (0.0, 0.1))):
        mesh("box", f"Tripod leg {index}", (x + ox, y + oy, 0.16), (0.025, 0.025, 0.32), METAL, bevel=0.0)


def studio_set(doing):
    world = bpy.data.worlds.new("Stage")
    scene.world = world
    ensure_nodes(world)
    background = world.node_tree.nodes["Background"]
    background.inputs["Color"].default_value = (0.012, 0.013, 0.016, 1.0)
    background.inputs["Strength"].default_value = 0.02
    mesh("box", "Stage floor", (0.0, -0.4, 0.0), (6.0, 5.0, 0.06), FLOOR, bevel=0.0)
    mesh("box", "Backdrop", (0.0, 1.3, 1.5), (6.0, 0.08, 3.0), WALL, bevel=0.0)
    mesh("box", "Workbench", (0.0, 0.05, 0.42), (1.3, 0.7, 0.06), WOOD, bevel=0.006)
    for x_side in (-0.55, 0.55):
        for y_side in (-0.28, 0.28):
            mesh("box", f"Bench leg {x_side} {y_side}", (x_side, y_side + 0.05, 0.2), (0.05, 0.05, 0.4), WOOD, bevel=0.004)
    miniature((0.05, 0.08, 0.48))
    cinema_camera((-0.28, -0.42, 0.62))
    board = mesh("box", "Slate", (0.48, -0.15, 0.5), (0.22, 0.012, 0.1), SLATE, bevel=0.003)
    board.rotation_euler = (math.radians(70), 0.0, 0.0)
    caption("ILLUSTRATIVE", (0.48, -0.22, 0.5), 0.025, (math.radians(70), 0.0, 0.0), WHITE)
    if doing == "operate":
        cast("Investigator", (1.15, -0.22, 0.0), math.radians(205), "operate")
    else:
        cast("Investigator", (0.95, -0.7, 0.0), math.radians(155), "watch")
    lamp = light("AREA", "Table lamp", (-0.15, -0.85, 1.7), 160, (1.0, 0.8, 0.55), 0.55)
    aim(lamp, (0.05, 0.05, 0.6))


def exterior_lights():
    strength = 0.16 if mood != "storm" else 0.08
    world = bpy.data.worlds.new("Night")
    scene.world = world
    ensure_nodes(world)
    background = world.node_tree.nodes["Background"]
    if os.path.isfile(HDRI):
        environment = world.node_tree.nodes.new("ShaderNodeTexEnvironment")
        environment.image = bpy.data.images.load(HDRI, check_existing=True)
        world.node_tree.links.new(environment.outputs["Color"], background.inputs["Color"])
        background.inputs["Strength"].default_value = strength
    else:
        background.inputs["Color"].default_value = (0.01, 0.014, 0.02, 1.0)
        background.inputs["Strength"].default_value = 0.03
    moon_energy = 0.7 if mood == "storm" else 1.6
    moon = light("SUN", "Moon", (0.0, 0.0, 8.0), moon_energy, (0.62, 0.74, 1.0))
    moon.rotation_euler = (math.radians(64), math.radians(-6), math.radians(38))
    porch = light(
        "AREA",
        "Porch lamp",
        (-0.35, -0.85, 2.15),
        160 if mood != "storm" else 90,
        (1.0, 0.74, 0.46),
        0.8,
    )
    aim(porch, (0.45, -1.2, 1.45))
    bounce = light("AREA", "Deck bounce", (0.3, -1.3, 0.35), 22, (1.0, 0.78, 0.55), 1.6, shadow=False)
    aim(bounce, (0.4, -1.2, 1.7))


def office_lamps():
    lamp = light("AREA", "Desk key", (-0.15, -0.85, 1.55), 180, (1.0, 0.75, 0.48), 0.9)
    aim(lamp, (0.45, -1.05, 1.2))
    window = light("AREA", "Window rim", (1.35, 0.7, 1.75), 28 if mood != "storm" else 12, (0.55, 0.7, 1.0), 0.8)
    aim(window, (0.0, -0.9, 1.3))
    fill = light("AREA", "Room fill", (-1.2, -2.2, 1.8), 10, (1.0, 0.9, 0.8), 1.4, shadow=False)
    aim(fill, (0.1, -0.8, 1.2))


def office_lights():
    world = bpy.data.worlds.new("Room")
    scene.world = world
    ensure_nodes(world)
    background = world.node_tree.nodes["Background"]
    background.inputs["Color"].default_value = (0.01, 0.011, 0.014, 1.0)
    background.inputs["Strength"].default_value = 0.015
    office_lamps()


FRAMING = {
    ("porch", "wide"): {
        "start": (3.4, -6.4, 2.15),
        "end": (2.3, -4.9, 1.85),
        "look": (0.2, -0.7, 1.35),
        "lens": 28,
        "fstop": 5.6,
    },
    ("porch", "medium"): {
        "start": (1.85, -4.05, 1.72),
        "end": (1.15, -3.2, 1.58),
        "look": (0.35, -0.85, 1.45),
        "lens": 40,
        "fstop": 4.0,
    },
    ("porch", "close"): {
        "start": (-0.05, -1.35, 1.78),
        "end": (-0.28, -0.95, 1.82),
        "look": (-0.7, 0.05, 1.9),
        "lens": 58,
        "fstop": 2.8,
    },
    ("street", "wide"): {
        "start": (6.2, -11.5, 2.5),
        "end": (4.6, -9.2, 2.15),
        "look": (0.8, -2.2, 1.05),
        "lens": 28,
        "fstop": 5.6,
    },
    ("street", "medium"): {
        "start": (2.6, -6.2, 1.9),
        "end": (1.8, -5.0, 1.7),
        "look": (0.3, -0.9, 1.35),
        "lens": 40,
        "fstop": 4.0,
    },
    ("street", "close"): {
        "start": (-0.2, -2.4, 1.8),
        "end": (-0.55, -1.7, 1.9),
        "look": (-1.0, 0.0, 2.15),
        "lens": 58,
        "fstop": 2.8,
    },
    ("office", "wide"): {
        "start": (2.4, -3.6, 1.75),
        "end": (1.8, -2.9, 1.58),
        "look": (0.0, -0.45, 1.15),
        "lens": 28,
        "fstop": 5.6,
    },
    ("office", "medium"): {
        "start": (2.15, -3.35, 1.7),
        "end": (1.55, -2.7, 1.55),
        "look": (0.05, -0.35, 1.0),
        "lens": 34,
        "fstop": 4.0,
    },
    ("office", "close"): {
        "start": (0.62, -0.95, 1.32),
        "end": (0.38, -0.72, 1.2),
        "look": (0.02, -0.18, 0.96),
        "lens": 46,
        "fstop": 4.0,
    },
    ("studio", "wide"): {
        "start": (2.6, -3.5, 1.65),
        "end": (1.9, -2.7, 1.45),
        "look": (0.15, 0.0, 0.75),
        "lens": 30,
        "fstop": 5.6,
    },
    ("studio", "medium"): {
        "start": (2.3, -3.1, 1.5),
        "end": (1.6, -2.4, 1.35),
        "look": (0.15, -0.05, 0.8),
        "lens": 34,
        "fstop": 4.0,
    },
    ("studio", "close"): {
        "start": (0.7, -1.35, 1.05),
        "end": (0.4, -1.05, 0.95),
        "look": (0.05, 0.05, 0.7),
        "lens": 64,
        "fstop": 2.8,
    },
}


def swing(point, origin, yaw):
    dx = point[0] - origin[0]
    dy = point[1] - origin[1]
    return (
        origin[0] + dx * math.cos(yaw) - dy * math.sin(yaw),
        origin[1] + dx * math.sin(yaw) + dy * math.cos(yaw),
        point[2],
    )


def midpoint(start, end, blend):
    return tuple(start[index] + (end[index] - start[index]) * blend for index in range(3))


def hide_group(objs, hidden, frame):
    for obj in objs:
        hold_hidden(obj, hidden, frame)


def show_set(porch_objs, office_objs, which, frame):
    hide_group(porch_objs, which != "porch", frame)
    hide_group(office_objs, which == "porch", frame)


ACTOR_CLIPS = {}


def import_actor(filename, name, yaw):
    """A rigged CC0 character. Clips stay with this import so two people do not share one action."""
    path = os.path.join(ASSETS, filename)
    if not os.path.isfile(path):
        print(f"SHOT_REJECT actor={filename} reason=not in the local library", flush=True)
        return None
    enable_gltf()
    before_objects = set(bpy.data.objects)
    before_actions = set(bpy.data.actions)
    bpy.ops.import_scene.gltf(filepath=path)
    root = empty(name, (0.0, 0.0, 0.0))
    root.scale = (0.54, 0.54, 0.54)
    root.rotation_euler = (0.0, 0.0, yaw)
    arm = None
    for obj in list(bpy.data.objects):
        if obj in before_objects:
            continue
        if obj.type == "ARMATURE":
            arm = obj
            obj.parent = root
            obj.matrix_parent_inverse = Matrix.Identity(4)
            obj.location = (0.0, 0.0, 0.0)
        elif obj.type == "MESH" and obj.parent is None:
            obj.hide_render = True
            obj.hide_viewport = True
    library = {}
    for action in bpy.data.actions:
        if action in before_actions:
            continue
        stem = clip_stem(action.name)
        if stem:
            library.setdefault(stem, action)
    if arm is None or "Walk" not in library:
        print(f"SHOT_REJECT actor={filename} reason=rig has no walk clip known={','.join(sorted(library)) or '-'}", flush=True)
        return None
    if arm.animation_data is None:
        arm.animation_data_create()
    arm.animation_data.action = None
    if hasattr(arm.animation_data, "action_slot"):
        try:
            arm.animation_data.action_slot = None
        except (TypeError, RuntimeError):
            pass
    for track in list(arm.animation_data.nla_tracks):
        track.mute = True
    root["arm"] = arm.name
    ACTOR_CLIPS[arm.name] = library
    print(f"CLIPS actor={filename} names={','.join(sorted(library))}", flush=True)
    return root


def actor_nodes(root):
    nodes = []

    def walk(obj):
        nodes.append(obj)
        for child in obj.children:
            walk(child)

    walk(root)
    return nodes


def clip_library(root):
    arm = bpy.data.objects[root["arm"]]
    return arm, ACTOR_CLIPS[arm.name]


def _strip_end(strip, frame_end):
    """End a strip on frame_end so the next strip has room. frame_end is exclusive."""
    target = float(frame_end)
    if target <= float(strip.frame_start):
        target = float(strip.frame_start) + 1.0
    try:
        strip.frame_end = target
        return
    except (AttributeError, TypeError, RuntimeError):
        pass
    span = max(1e-6, float(strip.frame_end) - float(strip.frame_start))
    desired = max(1e-6, target - float(strip.frame_start))
    strip.scale = float(getattr(strip, "scale", 1.0)) * (desired / span)


def _strip_rows(track):
    rows = []
    for strip in track.strips:
        rows.append(
            {
                "stem": clip_stem(strip.name) or strip.name,
                "frame_start": float(strip.frame_start),
                "frame_end": float(strip.frame_end),
                "hold": getattr(strip, "extrapolation", "NOTHING") in ("HOLD", "HOLD_FORWARD"),
            }
        )
    return rows


def _add_strip(track, stem, start, action):
    try:
        return track.strips.new(stem, start, action)
    except RuntimeError as exc:
        if "strip" not in str(exc).lower():
            raise
        for strip in list(track.strips):
            if float(strip.frame_start) < start and float(strip.frame_end) >= start:
                _strip_end(strip, start)
        return track.strips.new(stem, start, action)


def play_clip(arm, library, stem, frame_start, frame_end, hold=False):
    action = library.get(stem)
    if action is None:
        print(
            f"SHOT_REJECT clip={stem} reason=not in this rig known={','.join(sorted(library)) or '-'}",
            flush=True,
        )
        return False
    if arm.animation_data is None:
        arm.animation_data_create()
    track = arm.animation_data.nla_tracks.get("Performance")
    if track is None:
        track = arm.animation_data.nla_tracks.new()
        track.name = "Performance"
    track.mute = False
    start = max(1, int(frame_start))
    rows = _strip_rows(track)
    playing = clip_already_playing(rows, stem, start)
    if playing is not None:
        if hold:
            current = list(track.strips)[playing]
            try:
                current.extrapolation = "HOLD"
            except (TypeError, RuntimeError, AttributeError):
                pass
        return True
    for index, frame_end_at in clip_trims(rows, start):
        _strip_end(list(track.strips)[index], frame_end_at)
    strip = _add_strip(track, stem, start, action)
    slots = list(getattr(action, "slots", []) or [])
    if slots and hasattr(strip, "action_slot"):
        try:
            strip.action_slot = slots[0]
        except (TypeError, RuntimeError, AttributeError):
            pass
    length = max(1.0, float(action.frame_range[1] - action.frame_range[0]))
    if hold:
        strip.extrapolation = "HOLD"
        strip.scale = 1.0
    else:
        strip.repeat = max(1.0, (max(start + 1, int(frame_end)) - start) / length)
    return True


def beat_frames(beat):
    start = max(1, int(round(float(beat["start"]) * fps)) + 1)
    end = max(start + 1, int(round(float(beat["end"]) * fps)) + 1)
    return start, min(scene.frame_end, end)


def place_root(root, location, yaw, frame):
    root.location = location
    root.rotation_euler = (0.0, 0.0, yaw)
    root.keyframe_insert("location", frame=frame)
    root.keyframe_insert("rotation_euler", frame=frame)


def _hinge_door():
    door = bpy.data.objects.get("Door")
    if door is None:
        return None
    if door.parent is not None and door.parent.name.startswith("Door hinge"):
        return door.parent
    hinge = empty("Door hinge", (door.location.x - 0.48, door.location.y, door.location.z))
    kept = door.matrix_world.copy()
    door.parent = hinge
    door.matrix_world = kept
    return hinge


def swing_door(frame_start, frame_end):
    hinge = _hinge_door()
    if hinge is None:
        print("SHOT_FAILED action=open reason=the porch has no door", flush=True)
        return False
    hinge.rotation_euler = (0.0, 0.0, 0.0)
    hinge.keyframe_insert("rotation_euler", frame=frame_start)
    hinge.rotation_euler = (0.0, 0.0, math.radians(-75))
    hinge.keyframe_insert("rotation_euler", frame=frame_end)
    return True


def shut_door(frame_start, frame_end):
    hinge = _hinge_door()
    if hinge is None:
        print("SHOT_FAILED action=shut reason=the porch has no door", flush=True)
        return False
    hinge.rotation_euler = (0.0, 0.0, math.radians(-50))
    hinge.keyframe_insert("rotation_euler", frame=frame_start)
    hinge.rotation_euler = (0.0, 0.0, 0.0)
    hinge.keyframe_insert("rotation_euler", frame=frame_end)
    return True


def disclosure_card(sentence):
    """A 16:9 title for the required synthetic-picture sentence. Not a room and not a character."""
    print(f"PERFORM where=card action=disclose text={sentence}", flush=True)
    world = bpy.data.worlds.new("Card")
    scene.world = world
    ensure_nodes(world)
    background = world.node_tree.nodes["Background"]
    background.inputs["Color"].default_value = (0.015, 0.016, 0.02, 1.0)
    background.inputs["Strength"].default_value = 1.0
    words = " ".join(sentence.split()) or "The pictures and the voice in this film are synthetic."
    lines = []
    row = []
    for token in words.split():
        row.append(token)
        if len(row) == 5:
            lines.append(" ".join(row))
            row = []
    if row:
        lines.append(" ".join(row))
    title = caption("\n".join(lines), (0.0, 0.0, 0.0), 0.15, (math.radians(90), 0.0, 0.0), WHITE)
    title.data.align_y = "CENTER"
    bpy.ops.object.light_add(type="AREA", location=(0.0, -1.4, 0.2))
    lamp = bpy.context.object
    lamp.data.energy = 60
    lamp.data.size = 3.0
    lamp.data.color = (1.0, 0.96, 0.9)
    bpy.ops.object.camera_add(location=(0.0, -3.6, 0.0))
    camera = bpy.context.object
    scene.camera = camera
    camera.data.sensor_width = 36.0
    camera.data.lens = 48
    camera.data.clip_start = 0.01
    look = empty("Look", (0.0, 0.0, 0.0))
    constraint = camera.constraints.new(type="TRACK_TO")
    constraint.target = look
    constraint.track_axis = "TRACK_NEGATIVE_Z"
    constraint.up_axis = "UP_Y"
    return camera


def perform(payload):
    """Play each beat's action. A missing clip or a missing place fails the shot. No generic room."""
    global members
    beats = payload["beats"]
    if beats and all(beat.get("action") == "disclose" for beat in beats):
        return disclosure_card(beats[0].get("text", ""))
    disclosed = [beat for beat in beats if beat.get("action") == "disclose"]
    beats = [beat for beat in beats if beat.get("action") != "disclose"]
    for beat in disclosed:
        print(
            f"PERFORM where=card action=disclose note=skipped beside the next action text={beat.get('text', '')}",
            flush=True,
        )
    if not beats:
        return disclosure_card("The pictures and the voice in this film are synthetic.")
    porch_objs = []
    street_objs = []
    office_objs = []
    records_objs = []
    studio_objs = []
    members = porch_objs
    porch_area("watch", with_actor=False)
    playback = mesh(
        "box",
        "Playback",
        (-0.55, -0.55, 1.45),
        (0.42, 0.02, 0.26),
        PAPER,
        bevel=0.002,
    )
    hold_hidden(playback, True, 1)
    if playback in porch_objs:
        porch_objs.remove(playback)
    exterior_lights()
    moon = bpy.data.objects.get("Moon")
    if moon in porch_objs:
        porch_objs.remove(moon)
    members = street_objs
    street_dressing()
    members = office_objs
    office_set("watch", with_actor=False)
    office_lamps()
    page = bpy.data.objects.get("Document")
    clock = empty("Clock", CLOCK_AT)
    part("Clock body", clock, (0.0, 0.0, 0.018), (0.14, 0.09, 0.035), BRASS, bevel=0.004)
    part("Clock face", clock, (0.0, -0.02, 0.02), (0.09, 0.012, 0.07), PAPER, bevel=0.0)
    hand = part("Clock hand", clock, (0.015, -0.03, 0.02), (0.05, 0.008, 0.008), INK, bevel=0.0)
    held = folder(empty("Folder anchor", (0.0, 0.0, 0.0)), FOLDER_HOME, (0.0, 0.0, math.radians(-6)))
    bars = []
    if page is not None:
        for zed in (0.16, 0.26, 0.36):
            # Just off the lines. show_set must not own these: it would unhide them with the room.
            bar = part(f"Redaction {len(bars)}", page, (0.1, -0.005, zed), (0.14, 0.002, 0.012), INK, bevel=0.0)
            if bar in office_objs:
                office_objs.remove(bar)
            bars.append(bar)
            hold_hidden(bar, True, 1)
    members = records_objs
    records_set()
    record_folder = folder(empty("Record folder anchor", (0.0, 0.0, 0.0)), (-0.48, -0.58, 0.82), (0.0, 0.0, math.radians(-6)))
    record_bars = []
    for index, spot in enumerate(((-0.02, -0.22, 0.83), (0.02, -0.36, 0.83), (0.0, -0.5, 0.83))):
        bar = mesh("box", f"Record bar {index}", (0.42, spot[1], spot[2]), (0.2, 0.028, 0.006), INK, bevel=0.0)
        if bar in records_objs:
            records_objs.remove(bar)
        record_bars.append(bar)
        hold_hidden(bar, True, 1)
    ticks = []
    for index in range(4):
        tick = mesh(
            "box",
            f"Tick {index}",
            (-0.55, -0.42, 0.83),
            (0.07, 0.012, 0.006),
            INK,
            bevel=0.0,
        )
        ticks.append(tick)
    members = studio_objs
    studio_stage()
    members = None
    # Characters face -Y at rest. The porch walk faces the door, which is +Y.
    # They stay out of the room lists so a records beat can still show the clerk.
    subject = import_actor("casual_male.glb", "Subject", math.pi)
    investigator = import_actor("suit_male.glb", "Investigator", math.pi)
    if subject is None or investigator is None:
        raise RuntimeError("SHOT_FAILED reason=rigged character missing from the local library")
    subject_arm, subject_clips = clip_library(subject)
    investigator_arm, investigator_clips = clip_library(investigator)
    seated = False
    bpy.ops.object.camera_add(location=(2.6, -5.6, 1.85))
    camera = bpy.context.object
    scene.camera = camera
    camera.data.sensor_width = 36.0
    camera.data.lens = 32
    camera.data.clip_start = 0.05
    camera.data.clip_end = 80.0
    look = empty("Look", (0.2, -2.4, 1.3))
    constraint = camera.constraints.new(type="TRACK_TO")
    constraint.target = look
    constraint.track_axis = "TRACK_NEGATIVE_Z"
    constraint.up_axis = "UP_Y"
    shown = {
        "room": None,
        "armed": False,
        "clerk": False,
        "folder": False,
        "record_folder": False,
        "files": 0,
        "record_files": 0,
        "ticks": False,
        "hand": False,
    }
    def show_room(where, frame):
        which = room_of(where)
        visible = {which}
        if which == "street":
            visible.add("porch")
        groups = (
            ("porch", porch_objs),
            ("street", street_objs),
            ("office", office_objs),
            ("records", records_objs),
            ("studio", studio_objs),
        )
        for name, objs in groups:
            hide_group(objs, name not in visible, frame)
        hide_group(actor_nodes(subject), which not in ("porch", "street"), frame)
        hide_group(actor_nodes(investigator), which not in ("office", "records", "studio"), frame)
        hold_hidden(playback, True, frame)
        if which != "office":
            for bar in bars:
                hold_hidden(bar, True, frame)
        if which != "records":
            for bar in record_bars:
                hold_hidden(bar, True, frame)
        if shown["room"] != which:
            # A room change is a cut. The next shot frames that room from its own start.
            shown["room"] = which
            shown["armed"] = False
            shown["clerk"] = False
    def aim_shot(action, frame_start, frame_end):
        table = {
            "records": RECORDS_SHOTS,
            "studio": STUDIO_SHOTS,
            "street": STREET_SHOTS,
        }.get(shown["room"], OFFICE_SHOTS)
        at, target, lens = table.get(action) or table.get("watch") or OFFICE_SHOTS["watch"]
        if not shown["armed"]:
            camera.location = at
            camera.keyframe_insert("location", frame=frame_start)
            look.location = target
            look.keyframe_insert("location", frame=frame_start)
            camera.data.lens = lens
            camera.data.keyframe_insert("lens", frame=frame_start)
            shown["armed"] = True
        camera.location = at
        camera.keyframe_insert("location", frame=frame_end)
        look.location = target
        look.keyframe_insert("location", frame=frame_end)
        camera.data.lens = lens
        camera.data.keyframe_insert("lens", frame=frame_end)
    def stand_clerk(frame_start, frame_end, clip="Idle"):
        # Key the feet once, then hold. A later beat must not teleport the body.
        if not shown["clerk"]:
            place_root(investigator, CLERK, math.pi, frame_start)
            shown["clerk"] = True
        place_root(investigator, CLERK, math.pi, frame_end)
        if play_clip(investigator_arm, investigator_clips, clip, frame_start, frame_end, hold=(clip == "Idle")):
            return
        if clip != "Idle" and play_clip(investigator_arm, investigator_clips, "Idle", frame_start, frame_end, hold=True):
            return
        raise RuntimeError("SHOT_FAILED reason=rig has no idle clip")
    def porch_figure(start_at, end_at, frame_start, frame_end, clip="Walk", yaw=math.pi):
        place_root(subject, start_at, yaw, frame_start)
        place_root(subject, end_at, yaw, frame_end)
        if not play_clip(subject_arm, subject_clips, clip, frame_start, frame_end, hold=(clip == "Idle")):
            if not play_clip(subject_arm, subject_clips, "Idle", frame_start, frame_end, hold=True):
                raise RuntimeError(f"SHOT_FAILED action={clip} reason=rig has no clip")
        look.location = ((start_at[0] + end_at[0]) / 2, -1.2, 1.15)
        look.keyframe_insert("location", frame=frame_start)
        look.keyframe_insert("location", frame=frame_end)
        camera.location = (2.1, -3.5, 1.6)
        camera.data.lens = 28
        camera.data.keyframe_insert("lens", frame=frame_start)
        camera.keyframe_insert("location", frame=frame_start)
        camera.location = (1.6, -3.1, 1.5)
        camera.keyframe_insert("location", frame=frame_end)
    show_room(beats[0]["where"] if beats else "office", 1)
    for beat in beats:
        frame_start, frame_end = beat_frames(beat)
        where = beat["where"]
        action = beat["action"]
        print(
            f"PERFORM start={beat['start']} where={where} action={action} who={beat.get('who') or '-'} "
            f"frames={frame_start}-{frame_end} text={beat.get('text', '')}",
            flush=True,
        )
        show_room(where, frame_start)
        if action in ("walk", "capture"):
            place_root(subject, (0.25, -3.55, 0.0), math.pi, frame_start)
            place_root(subject, (0.12, -1.2, 0.2), math.pi, frame_end)
            if not play_clip(subject_arm, subject_clips, "Walk", frame_start, frame_end, hold=False):
                raise RuntimeError("SHOT_FAILED action=walk reason=rig has no walk clip")
            look.location = (0.25, -3.2, 1.35)
            look.keyframe_insert("location", frame=frame_start)
            look.location = (0.12, -1.35, 1.4)
            look.keyframe_insert("location", frame=frame_end)
            camera.location = (2.5, -5.5, 1.85)
            camera.keyframe_insert("location", frame=frame_start)
            camera.data.lens = 30
            camera.data.keyframe_insert("lens", frame=frame_start)
            camera.location = (1.55, -3.35, 1.62)
            camera.keyframe_insert("location", frame=frame_end)
        elif action == "open":
            if not swing_door(frame_start, frame_end):
                raise RuntimeError("SHOT_FAILED action=open reason=the porch has no door")
            place_root(subject, (0.05, -1.15, 0.2), math.pi, frame_start)
            if not play_clip(subject_arm, subject_clips, "Idle", frame_start, frame_end, hold=True):
                raise RuntimeError("SHOT_FAILED action=open reason=rig has no idle clip")
            look.location = (-0.2, -0.2, 1.15)
            look.keyframe_insert("location", frame=frame_start)
            look.keyframe_insert("location", frame=frame_end)
            camera.location = (1.4, -2.8, 1.45)
            camera.keyframe_insert("location", frame=frame_start)
            camera.location = (0.9, -2.15, 1.35)
            camera.keyframe_insert("location", frame=frame_end)
        elif action == "enter":
            place_root(subject, (0.05, -1.15, 0.2), math.pi, frame_start)
            place_root(subject, (-0.15, -0.25, 0.2), math.pi, frame_end)
            if not play_clip(subject_arm, subject_clips, "Walk", frame_start, frame_end, hold=False):
                raise RuntimeError("SHOT_FAILED action=enter reason=rig has no walk clip")
            look.location = (0.0, -1.0, 1.3)
            look.keyframe_insert("location", frame=frame_start)
            look.location = (-0.1, -0.35, 1.3)
            look.keyframe_insert("location", frame=frame_end)
            camera.location = (1.6, -3.2, 1.6)
            camera.keyframe_insert("location", frame=frame_start)
            camera.location = (1.1, -2.3, 1.5)
            camera.keyframe_insert("location", frame=frame_end)
        elif action in ("verify", "sit"):
            stand_clerk(frame_start, frame_end)
            if not play_clip(investigator_arm, investigator_clips, "SitDown", frame_start, frame_end, hold=True):
                raise RuntimeError("SHOT_FAILED action=verify reason=rig has no sit clip")
            seated = True
            if not shown["hand"]:
                hand.rotation_euler = (0.0, 0.0, math.radians(-40))
                hand.keyframe_insert("rotation_euler", frame=frame_start)
                shown["hand"] = True
            hand.rotation_euler = (0.0, 0.0, math.radians(50))
            hand.keyframe_insert("rotation_euler", frame=frame_end)
            aim_shot(action, frame_start, frame_end)
        elif action == "timeline":
            stand_clerk(frame_start, frame_end)
            for index, tick in enumerate(ticks):
                if not shown["ticks"]:
                    tick.keyframe_insert("location", frame=frame_start)
                tick.location = (-0.24 + index * 0.16, -0.42, 0.83)
                mark = frame_start + max(1, (frame_end - frame_start) * (index + 1) // 5)
                tick.keyframe_insert("location", frame=min(frame_end, mark))
            shown["ticks"] = True
            if not shown["hand"]:
                hand.rotation_euler = (0.0, 0.0, math.radians(-30))
                hand.keyframe_insert("rotation_euler", frame=frame_start)
                shown["hand"] = True
            hand.rotation_euler = (0.0, 0.0, math.radians(35))
            hand.keyframe_insert("rotation_euler", frame=frame_end)
            aim_shot("timeline", frame_start, frame_end)
        elif action == "file":
            stand_clerk(frame_start, frame_end, "PickUp")
            if shown["room"] == "records":
                shown["record_files"] += 1
                piece = record_folder
                home = (-0.48, -0.58, 0.82)
                dest = (0.05, -0.58, 0.82) if shown["record_files"] == 1 else (0.05, -0.58, 0.85)
                armed_key = "record_folder"
            else:
                shown["files"] += 1
                piece = held
                home = FOLDER_HOME
                dest = FOLDER_FILED if shown["files"] == 1 else FOLDER_STACK
                armed_key = "folder"
            piece.rotation_euler = (0.0, 0.0, math.radians(-6))
            if not shown[armed_key]:
                piece.location = home
                piece.keyframe_insert("location", frame=frame_start)
                piece.keyframe_insert("rotation_euler", frame=frame_start)
                shown[armed_key] = True
            piece.location = dest
            piece.keyframe_insert("location", frame=frame_end)
            piece.keyframe_insert("rotation_euler", frame=frame_end)
            aim_shot("file", frame_start, frame_end)
        elif action in ("redact", "keep", "cover"):
            stand_clerk(frame_start, frame_end)
            sliding = record_bars if shown["room"] == "records" else bars
            for bar in sliding:
                hold_hidden(bar, False, frame_start)
                if action in ("redact", "cover"):
                    bar.keyframe_insert("location", frame=frame_start)
                    if shown["room"] == "records":
                        bar.location.x = 0.05
                    else:
                        bar.location.x = 0.0
                    bar.keyframe_insert("location", frame=frame_end)
            aim_shot("redact" if action == "cover" else action, frame_start, frame_end)
        elif action == "cross":
            porch_figure((1.15, -1.55, 0.2), (-1.15, -1.55, 0.2), frame_start, frame_end)
        elif action == "pass":
            porch_figure((-1.2, -1.55, 0.2), (1.15, -1.55, 0.2), frame_start, frame_end)
        elif action == "leave":
            porch_figure((0.1, -1.4, 0.2), (0.15, -3.6, 0.04), frame_start, frame_end)
            for node in actor_nodes(subject):
                hold_hidden(node, True, frame_end)
        elif action == "knock":
            porch_figure((0.15, -1.7, 0.2), (-0.15, -1.05, 0.2), frame_start, frame_end, clip="Idle")
            shut_door(frame_start, frame_start + max(2, (frame_end - frame_start) // 3))
        elif action == "speak":
            porch_figure((-0.2, -1.35, 0.2), (-0.2, -1.2, 0.2), frame_start, frame_end, clip="Idle")
        elif action == "lookback":
            place_root(subject, (0.4, -1.6, 0.2), math.pi, frame_start)
            place_root(subject, (0.7, -2.2, 0.2), 0.0, frame_end)
            play_clip(subject_arm, subject_clips, "Walk", frame_start, frame_end, hold=False)
            look.location = (0.5, -1.6, 1.2)
            look.keyframe_insert("location", frame=frame_start)
            look.keyframe_insert("location", frame=frame_end)
            camera.location = (2.0, -3.4, 1.55)
            camera.keyframe_insert("location", frame=frame_start)
            camera.keyframe_insert("location", frame=frame_end)
        elif action in ("hear", "pause"):
            porch_figure((0.1, -1.5, 0.2), (0.1, -1.5, 0.2), frame_start, frame_end, clip="Idle")
        elif action == "light":
            porch_figure((-0.3, -1.8, 0.2), (-0.3, -1.8, 0.2), frame_start, frame_end, clip="Idle")
            bulb = bpy.data.objects.get("Porch bulb")
            lamp = bpy.data.objects.get("Porch lamp")
            if bulb is not None:
                bulb.scale = (0.05, 0.05, 0.05)
                bulb.keyframe_insert("scale", frame=frame_start)
                bulb.scale = (1.0, 1.0, 1.0)
                bulb.keyframe_insert("scale", frame=frame_end)
            if lamp is not None:
                lamp.data.energy = 5
                lamp.data.keyframe_insert("energy", frame=frame_start)
                lamp.data.energy = 220
                lamp.data.keyframe_insert("energy", frame=frame_end)
        elif action == "play":
            porch_figure((1.15, -2.4, 0.2), (1.15, -2.4, 0.2), frame_start, frame_end, clip="Idle")
            hold_hidden(playback, False, frame_start)
            look.location = PORCH_PLAY[1]
            camera.location = PORCH_PLAY[0]
            camera.data.lens = PORCH_PLAY[2]
            look.keyframe_insert("location", frame=frame_start)
            look.keyframe_insert("location", frame=frame_end)
            camera.keyframe_insert("location", frame=frame_start)
            camera.keyframe_insert("location", frame=frame_end)
            camera.data.keyframe_insert("lens", frame=frame_start)
        elif action == "write":
            if shown["room"] in ("records", "office", "studio"):
                stand_clerk(frame_start, frame_end, "PickUp")
                aim_shot("file", frame_start, frame_end)
            else:
                porch_figure((-0.85, -1.45, 0.2), (-0.7, -1.35, 0.2), frame_start, frame_end, clip="PickUp")
        elif action == "hide":
            for node in actor_nodes(subject):
                hold_hidden(node, True, frame_start)
            if shown["room"] in ("office", "records", "studio"):
                stand_clerk(frame_start, frame_end)
                aim_shot("watch", frame_start, frame_end)
            else:
                porch_figure((1.2, -2.2, 0.2), (1.2, -2.2, 0.2), frame_start, frame_end, clip="Idle")
        elif action == "shut":
            if not shut_door(frame_start, frame_end):
                raise RuntimeError("SHOT_FAILED action=shut reason=the porch has no door")
            porch_figure((0.85, -1.7, 0.2), (0.85, -1.7, 0.2), frame_start, frame_end, clip="Idle")
        elif action == "weigh":
            stand_clerk(frame_start, frame_end)
            if not shown["hand"]:
                hand.rotation_euler = (0.0, 0.0, math.radians(-20))
                hand.keyframe_insert("rotation_euler", frame=frame_start)
                shown["hand"] = True
            hand.rotation_euler = (0.0, 0.0, math.radians(70))
            hand.keyframe_insert("rotation_euler", frame=frame_end)
            aim_shot("verify", frame_start, frame_end)
        elif action == "watch":
            outside = where in ("porch", "street")
            if outside:
                place_root(subject, (0.15, -1.35, 0.2), math.pi, frame_start)
                play_clip(subject_arm, subject_clips, "Idle", frame_start, frame_end, hold=True)
                look.location = (0.2, -2.4, 0.7) if where == "street" else (0.1, -1.5, 1.15)
                camera.data.lens = 24 if where == "street" else 28
                camera.location = (1.4, -8.6, 2.35) if where == "street" else (2.6, -4.8, 1.7)
                look.keyframe_insert("location", frame=frame_start)
                look.keyframe_insert("location", frame=frame_end)
                camera.data.keyframe_insert("lens", frame=frame_start)
                camera.keyframe_insert("location", frame=frame_start)
                camera.location = (0.6, -7.8, 1.9) if where == "street" else (1.7, -3.8, 1.55)
                camera.keyframe_insert("location", frame=frame_end)
            else:
                stand_clerk(frame_start, frame_end)
                aim_shot("watch", frame_start, frame_end)
        else:
            print(f"SHOT_FAILED action={action or '-'} where={where} reason=no performance for this verb", flush=True)
            raise RuntimeError(f"SHOT_FAILED action={action or '-'} where={where}")
    return camera


def build_shot():
    """Build the place this line names, put the action in it, and frame that subject."""
    print(f"Shot place={place} action={action} size={size} light={mood}", flush=True)
    if place == "street":
        porch_area(action)
        street_dressing()
        exterior_lights()
    elif place == "porch":
        porch_area(action)
        exterior_lights()
    elif place == "records":
        records_set()
    elif place == "studio":
        studio_set(action)
    else:
        office_set(action)
        office_lights()
    frame_place = {"street": "street", "porch": "porch", "studio": "studio"}.get(place, "office")
    spec = FRAMING.get((frame_place, size)) or FRAMING[(frame_place, "medium")]
    yaw = ((sum(ord(character) for character in line) % 5) - 2) * 0.05
    look = spec["look"]
    start = swing(spec["start"], look, yaw)
    end = swing(spec["end"], look, yaw)
    bpy.ops.object.camera_add(location=start)
    camera = bpy.context.object
    scene.camera = camera
    camera.data.sensor_width = 36.0
    camera.data.lens = spec["lens"]
    camera.data.clip_start = 0.04
    camera.data.clip_end = 80.0
    camera.data.dof.use_dof = True
    camera.data.dof.aperture_fstop = spec["fstop"]
    if hasattr(camera.data.dof, "aperture_blades"):
        camera.data.dof.aperture_blades = 6
    target = empty("Look", look)
    constraint = camera.constraints.new(type="TRACK_TO")
    constraint.target = target
    constraint.track_axis = "TRACK_NEGATIVE_Z"
    constraint.up_axis = "UP_Y"
    last = scene.frame_end
    mid = max(2, (1 + last) // 2)
    for frame, spot in ((1, start), (mid, midpoint(start, end, 0.5)), (last, end)):
        camera.location = spot
        camera.keyframe_insert("location", frame=frame)
        camera.data.dof.focus_distance = max(0.35, math.dist(spot, look))
        camera.data.dof.keyframe_insert(data_path="focus_distance", frame=frame)
    return camera


if beats_file and os.path.isfile(beats_file):
    perform(json.load(open(beats_file, encoding="utf8")))
else:
    build_shot()
ease_all()
bpy.context.view_layer.update()
scene.render.filepath = out
if frame_flag or out.lower().endswith(".png"):
    chosen = int(frame_flag) if frame_flag else max(1, int(scene.frame_end * 0.72))
    scene.frame_set(min(scene.frame_end, max(1, chosen)))
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.filepath = out
    bpy.ops.render.render(write_still=True)
else:
    try:
        scene.render.image_settings.media_type = "VIDEO"
    except (AttributeError, TypeError):
        pass
    scene.render.image_settings.file_format = "FFMPEG"
    scene.render.ffmpeg.format = "MPEG4"
    scene.render.ffmpeg.codec = "H264"
    scene.render.ffmpeg.constant_rate_factor = "HIGH"
    scene.render.ffmpeg.ffmpeg_preset = "GOOD"
    scene.render.ffmpeg.audio_codec = "NONE"
    bpy.ops.render.render(animation=True)
