"""Blender entry for one cinematic documentary scene. Run this file with Blender, not Python.

Peg-doll kits share one look: a sphere head with a flat drawn face, a pill body, and
sphere hands. Figures stay planted. Only an arm or the head rotates. Every kit
dollies or orbits the camera through a dark room lit by emissive screens, charts,
and a tabletop map. The plate stays clean: no motion blur and no film grain.

Flags, unchanged so blender_scene.py can launch this file:
  --out --seconds --kit --fps --samples --width --height --frame --heading
Kits: overview, porch, document, merge, desk, scale.
"""

import math
import os
import sys

try:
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
kit = flag("--kit", "overview")
fps = int(flag("--fps", "30"))
samples = int(flag("--samples", "24"))
width = int(flag("--width", "1920"))
height = int(flag("--height", "1080"))
frame_flag = flag("--frame", "")
heading = " ".join(
    "".join(character if character.isalnum() or character == " " else " " for character in flag("--heading", "Scene")).split()
)[:28] or "Scene"
line = " ".join(flag("--line", "").split())[:480]
if kit not in ("overview", "porch", "document", "merge", "desk", "scale"):
    kit = "overview"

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
if hasattr(eevee, "use_bloom"):
    eevee.use_bloom = True
    if hasattr(eevee, "bloom_threshold"):
        eevee.bloom_threshold = 8.0
    if hasattr(eevee, "bloom_intensity"):
        eevee.bloom_intensity = 0.08
    if hasattr(eevee, "bloom_radius"):
        eevee.bloom_radius = 3.0
try:
    scene.view_settings.view_transform = "AgX"
except TypeError:
    scene.view_settings.view_transform = "Filmic"
scene.view_settings.exposure = -0.15
for look_name in ("AgX - Base Contrast", "None", "AgX - Medium Contrast"):
    try:
        scene.view_settings.look = look_name
        break
    except TypeError:
        continue

world = bpy.data.worlds.new("Night")
scene.world = world
world.use_nodes = True
background = world.node_tree.nodes["Background"]
background.inputs["Color"].default_value = (0.01, 0.012, 0.016, 1.0)
background.inputs["Strength"].default_value = 0.008


def set_input(node, names, value):
    for name in names:
        socket = node.inputs.get(name)
        if socket is not None:
            socket.default_value = value
            return


def material(name, color, rough=0.62, metal=0.0, emission=0.0, bump=0.0, scale=6.0, variation=0.0, coat=0.0, glow=None, specular=0.28):
    """A flat surface. bump is wood grain only. Nothing here adds film grain."""
    made = bpy.data.materials.new(name)
    made.use_nodes = True
    tree = made.node_tree
    node = tree.nodes["Principled BSDF"]
    set_input(node, ("Base Color",), (*color, 1))
    set_input(node, ("Roughness",), rough)
    set_input(node, ("Metallic",), metal)
    set_input(node, ("Specular IOR Level", "Specular"), specular)
    set_input(node, ("Coat Weight",), coat)
    emit = color if glow is None else glow
    set_input(node, ("Emission Color", "Emission"), (*emit, 1))
    set_input(node, ("Emission Strength",), emission)
    if bump <= 0 and variation <= 0:
        return made
    noise = tree.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = scale
    noise.inputs["Detail"].default_value = 4.0
    noise.inputs["Roughness"].default_value = 0.5
    if bump > 0:
        bump_node = tree.nodes.new("ShaderNodeBump")
        bump_node.inputs["Strength"].default_value = bump
        bump_node.inputs["Distance"].default_value = 0.012
        tree.links.new(noise.outputs["Fac"], bump_node.inputs["Height"])
        tree.links.new(bump_node.outputs["Normal"], node.inputs["Normal"])
    if variation > 0:
        mix = tree.nodes.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        darker = tuple(max(0.0, channel * (1.0 - variation)) for channel in color)
        mix.inputs["A"].default_value = (*color, 1)
        mix.inputs["B"].default_value = (*darker, 1)
        tree.links.new(noise.outputs["Fac"], mix.inputs["Factor"])
        tree.links.new(mix.outputs["Result"], node.inputs["Base Color"])
    return made


INK = material("Ink", (0.02, 0.02, 0.022), 0.45)
WHITE = material("Title", (0.95, 0.95, 0.93), 0.4, emission=2.2)
BONE = material("Title rule", (0.82, 0.72, 0.48), 0.4, emission=1.4, glow=(0.95, 0.78, 0.42))
WOOD = material("Wood", (0.58, 0.3, 0.1), 0.42, emission=0.32, bump=0.035, scale=9)
WALL = material("Wall", (0.028, 0.03, 0.036), 0.9)
FLOOR = material("Floor", (0.015, 0.015, 0.018), 0.92)
BEZEL = material("Bezel", (0.14, 0.15, 0.17), 0.4, emission=0.2)
CHAIR = material("Chair", (0.1, 0.11, 0.13), 0.55, emission=0.15)
DOOR = material("Door", (0.45, 0.16, 0.1), 0.45, emission=0.35)
SIDING = material("Siding", (0.2, 0.32, 0.5), 0.65, emission=0.4)
PORCH_TRIM = material("Porch trim", (0.82, 0.8, 0.72), 0.4, emission=0.45)
TRIM = material("Trim", (0.16, 0.16, 0.18), 0.5, emission=0.15)
ROOF = material("Roof", (0.03, 0.03, 0.035), 0.9)
METAL = material("Metal", (0.28, 0.32, 0.38), 0.28, metal=0.9, specular=0.55, emission=0.22)
BRASS = material("Brass", (0.78, 0.52, 0.14), 0.28, metal=0.9, specular=0.5, emission=0.45)
GLASS = material("Glass", (0.45, 0.58, 0.64), 0.08, coat=0.2, specular=0.4, emission=0.2)
MANILA = material("Manila", (0.9, 0.62, 0.22), 0.62, emission=0.55)
MAP = material("Map slab", (0.08, 0.09, 0.11), 0.55, emission=0.12)
ORANGE = (1.0, 0.38, 0.07)
CYAN = (0.15, 0.82, 1.0)
RED = (1.0, 0.12, 0.06)
GOLD = (1.0, 0.72, 0.22)
ORANGE_GLOW = material("Orange glow", ORANGE, 0.35, emission=22.0)
CYAN_GLOW = material("Cyan glow", CYAN, 0.35, emission=20.0)
RED_GLOW = material("Red glow", RED, 0.35, emission=20.0)
GOLD_GLOW = material("Gold glow", GOLD, 0.35, emission=18.0)
NAVY = (0.07, 0.2, 0.62)
CHARCOAL = (0.1, 0.1, 0.11)
SLATE = (0.16, 0.18, 0.22)
BLACK = (0.04, 0.04, 0.045)
SKIN_LIGHT = (0.78, 0.64, 0.5)
SKIN_MID = (0.62, 0.44, 0.31)
SKIN_DEEP = (0.36, 0.24, 0.17)
TIE_RED = (0.72, 0.08, 0.08)
TIE_BLUE = (0.1, 0.24, 0.68)
TIE_GOLD = (0.75, 0.55, 0.12)


def mesh(kind, name, location, size, surface, rotation=(0.0, 0.0, 0.0), bevel=0.008):
    if kind == "box":
        bpy.ops.mesh.primitive_cube_add(size=1, location=location)
    elif kind == "cyl":
        bpy.ops.mesh.primitive_cylinder_add(vertices=32, radius=0.5, depth=1, location=location)
    elif kind == "sphere":
        bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=16, radius=0.5, location=location)
    elif kind == "roof":
        bpy.ops.mesh.primitive_cone_add(vertices=4, radius1=1, depth=1, location=location)
    else:
        bpy.ops.mesh.primitive_plane_add(size=1, location=location)
    obj = bpy.context.object
    obj.name = name
    obj.scale = size
    obj.rotation_euler = rotation
    if bevel and kind == "box":
        modifier = obj.modifiers.new("Bevel", "BEVEL")
        modifier.width = bevel
        modifier.segments = 2
        modifier.limit_method = "ANGLE"
        modifier.angle_limit = math.radians(40)
    obj.data.materials.append(surface)
    try:
        bpy.ops.object.shade_auto_smooth(angle=math.radians(35))
    except (AttributeError, TypeError, RuntimeError):
        bpy.ops.object.shade_smooth()
    return obj


def light(kind, name, location, energy, color, size=1.2, rotation=(0.0, 0.0, 0.0), shadow=True):
    bpy.ops.object.light_add(type=kind, location=location, rotation=rotation)
    lamp = bpy.context.object
    lamp.name = name
    lamp.data.energy = energy
    lamp.data.color = color
    lamp.data.use_shadow = shadow
    if kind == "AREA":
        lamp.data.size = size
        if hasattr(lamp.data, "size_y"):
            lamp.data.size_y = size
    return lamp


def glow_light(name, location, color, energy=85, size=0.7):
    """A screen-sized source just in front of a panel, aimed into the room."""
    return light(
        "AREA",
        name,
        location,
        energy,
        color,
        size,
        (math.radians(-90), 0.0, 0.0),
        shadow=True,
    )


def parent_local(child, parent, location, rotation=(0.0, 0.0, 0.0)):
    child.parent = parent
    child.matrix_parent_inverse = Matrix.Identity(4)
    child.location = location
    child.rotation_euler = rotation


def empty(name, location, parent=None):
    obj = bpy.data.objects.new(name, None)
    scene.collection.objects.link(obj)
    if parent is not None:
        obj.parent = parent
        obj.matrix_parent_inverse = Matrix.Identity(4)
    obj.location = location
    return obj


def adopt(child, parent):
    child.parent = parent
    child.matrix_parent_inverse = parent.matrix_world.inverted()


def pose(obj, keys):
    """Arm or head rotation only. Never a location key, so the figure stays planted."""
    for frame, euler in keys:
        obj.rotation_euler = euler
        obj.keyframe_insert(data_path="rotation_euler", frame=frame)


def hold_hidden(obj, hidden, frame):
    obj.hide_render = hidden
    obj.hide_viewport = hidden
    obj.keyframe_insert(data_path="hide_render", frame=frame)
    obj.keyframe_insert(data_path="hide_viewport", frame=frame)


def swap_expression(first, second, _mid):
    """The face decal pops more than once, so it keeps changing through the line."""
    end = scene.frame_end
    early = max(2, end // 3)
    late = max(early + 1, (2 * end) // 3)
    for frame, hide_first in ((1, False), (early, True), (late, False), (end, True)):
        hold_hidden(first, hide_first, frame)
        hold_hidden(second, not hide_first, frame)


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


def caption(text, location, size=0.12, rotation=(0.0, 0.0, 0.0), surface=None):
    bpy.ops.object.text_add(location=location, rotation=rotation)
    obj = bpy.context.object
    obj.data.body = text
    obj.data.align_x = "CENTER"
    obj.data.size = size
    obj.data.extrude = 0.002
    obj.data.bevel_depth = 0.0
    obj.data.resolution_u = 6
    font = load_font()
    if font is not None:
        obj.data.font = font
    obj.data.materials.append(surface or INK)
    return obj


def _math(tree, operation, first, second=None):
    node = tree.nodes.new("ShaderNodeMath")
    node.operation = operation
    if isinstance(first, float):
        node.inputs[0].default_value = first
    else:
        tree.links.new(first, node.inputs[0])
    if isinstance(second, float):
        node.inputs[1].default_value = second
    elif second is not None:
        tree.links.new(second, node.inputs[1])
    return node.outputs["Value"]


def suit_material(name, cloth, tie):
    """Paint a collar and a tie on the pill. No extra clothing meshes."""
    made = material(name, cloth, rough=0.72, specular=0.18, emission=0.45)
    tree = made.node_tree
    node = tree.nodes["Principled BSDF"]
    coord = tree.nodes.new("ShaderNodeTexCoord")
    separate = tree.nodes.new("ShaderNodeSeparateXYZ")
    tree.links.new(coord.outputs["Generated"], separate.inputs["Vector"])
    z_value = separate.outputs["Z"]
    collar = _math(tree, "MULTIPLY", _math(tree, "GREATER_THAN", z_value, 0.72), _math(tree, "LESS_THAN", z_value, 0.9))
    x_offset = _math(tree, "ABSOLUTE", _math(tree, "SUBTRACT", separate.outputs["X"], 0.5))
    tie_mask = _math(
        tree,
        "MULTIPLY",
        _math(tree, "MULTIPLY", _math(tree, "LESS_THAN", x_offset, 0.075), _math(tree, "LESS_THAN", separate.outputs["Y"], 0.42)),
        _math(tree, "MULTIPLY", _math(tree, "GREATER_THAN", z_value, 0.3), _math(tree, "LESS_THAN", z_value, 0.74)),
    )
    mix_tie = tree.nodes.new("ShaderNodeMix")
    mix_tie.data_type = "RGBA"
    tree.links.new(tie_mask, mix_tie.inputs["Factor"])
    mix_tie.inputs["A"].default_value = (*cloth, 1)
    mix_tie.inputs["B"].default_value = (*tie, 1)
    mix_collar = tree.nodes.new("ShaderNodeMix")
    mix_collar.data_type = "RGBA"
    tree.links.new(collar, mix_collar.inputs["Factor"])
    tree.links.new(mix_tie.outputs["Result"], mix_collar.inputs["A"])
    mix_collar.inputs["B"].default_value = (0.9, 0.9, 0.88, 1)
    tree.links.new(mix_collar.outputs["Result"], node.inputs["Base Color"])
    return made


FACE_PIXELS = {}


def _blot(pixels, resolution, cx, cy, radius, color):
    limit = radius * radius
    x0 = max(0, int(cx - radius - 1))
    x1 = min(resolution, int(cx + radius + 2))
    y0 = max(0, int(cy - radius - 1))
    y1 = min(resolution, int(cy + radius + 2))
    for py in range(y0, y1):
        for px in range(x0, x1):
            if (px - cx) ** 2 + (py - cy) ** 2 <= limit:
                index = (py * resolution + px) * 4
                pixels[index : index + 4] = color


def face_image(kind):
    """A flat decal: dot eyes and a simple mouth. No modeled face."""
    cached = FACE_PIXELS.get(kind)
    if cached is not None:
        return cached
    resolution = 96
    ink = (0.015, 0.015, 0.02, 1.0)
    white = (0.93, 0.93, 0.9, 1.0)
    pixels = [0.0] * (resolution * resolution * 4)
    if kind == "wide":
        _blot(pixels, resolution, 34, 60, 8, white)
        _blot(pixels, resolution, 62, 60, 8, white)
        _blot(pixels, resolution, 34, 60, 3.2, ink)
        _blot(pixels, resolution, 62, 60, 3.2, ink)
        _blot(pixels, resolution, 48, 36, 6.5, ink)
    elif kind == "stern":
        _blot(pixels, resolution, 34, 58, 4.2, ink)
        _blot(pixels, resolution, 62, 58, 4.2, ink)
        for step in range(8):
            _blot(pixels, resolution, 26 + step, 72 - step * 0.8, 1.5, ink)
            _blot(pixels, resolution, 70 - step, 72 - step * 0.8, 1.5, ink)
        for step in range(16):
            _blot(pixels, resolution, 34 + step * 1.6, 36, 1.6, ink)
    else:
        _blot(pixels, resolution, 34, 60, 4.4, ink)
        _blot(pixels, resolution, 62, 60, 4.4, ink)
        for step in range(16):
            t = step / 15.0
            _blot(pixels, resolution, 34 + t * 28, 36 + math.sin(t * math.pi) * 4.0, 1.7, ink)
    image = bpy.data.images.new(f"Face {kind}", resolution, resolution, alpha=True)
    image.pixels.foreach_set(pixels)
    try:
        image.pack()
    except (RuntimeError, AttributeError):
        pass
    FACE_PIXELS[kind] = image
    return image


def face_material(name, skin, kind):
    """Project the decal on the front of the head. The rest of the sphere stays bare."""
    made = material(name, skin, rough=0.5, specular=0.2, emission=0.55)
    tree = made.node_tree
    node = tree.nodes["Principled BSDF"]
    coord = tree.nodes.new("ShaderNodeTexCoord")
    separate = tree.nodes.new("ShaderNodeSeparateXYZ")
    tree.links.new(coord.outputs["Generated"], separate.inputs["Vector"])
    map_x = tree.nodes.new("ShaderNodeMapRange")
    map_x.clamp = False
    map_x.inputs["From Min"].default_value = 0.3
    map_x.inputs["From Max"].default_value = 0.7
    map_x.inputs["To Min"].default_value = 0.0
    map_x.inputs["To Max"].default_value = 1.0
    tree.links.new(separate.outputs["X"], map_x.inputs["Value"])
    map_z = tree.nodes.new("ShaderNodeMapRange")
    map_z.clamp = False
    map_z.inputs["From Min"].default_value = 0.4
    map_z.inputs["From Max"].default_value = 0.78
    map_z.inputs["To Min"].default_value = 0.0
    map_z.inputs["To Max"].default_value = 1.0
    tree.links.new(separate.outputs["Z"], map_z.inputs["Value"])
    combine = tree.nodes.new("ShaderNodeCombineXYZ")
    tree.links.new(map_x.outputs["Result"], combine.inputs["X"])
    tree.links.new(map_z.outputs["Result"], combine.inputs["Y"])
    tex = tree.nodes.new("ShaderNodeTexImage")
    tex.image = face_image(kind)
    tex.interpolation = "Linear"
    tex.extension = "CLIP"
    tree.links.new(combine.outputs["Vector"], tex.inputs["Vector"])
    front = _math(tree, "LESS_THAN", separate.outputs["Y"], 0.46)
    factor = _math(tree, "MULTIPLY", tex.outputs["Alpha"], front)
    mix = tree.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    tree.links.new(factor, mix.inputs["Factor"])
    mix.inputs["A"].default_value = (*skin, 1)
    tree.links.new(tex.outputs["Color"], mix.inputs["B"])
    tree.links.new(mix.outputs["Result"], node.inputs["Base Color"])
    return made


def figure(name, location, cloth, skin, tie, face, seated=False):
    """A planted peg doll. The root never moves. Arms pivot at the shoulder, the head at the neck."""
    root = empty(name, location)
    end = scene.frame_end
    mid = max(2, (1 + end) // 2)
    radius = 0.23
    length = 0.5 if seated else 0.86
    low = radius
    high = radius + length
    suit = suit_material(f"{name} suit", cloth, tie)
    sleeve = material(f"{name} sleeve", cloth, rough=0.72, specular=0.18, emission=0.4)
    skin_mat = material(f"{name} skin", skin, rough=0.5, specular=0.2, emission=0.5)
    body = mesh("cyl", f"{name} body", (0, 0, 0), (radius * 2, radius * 2, length), suit, bevel=0.0)
    parent_local(body, root, (0.0, 0.0, (low + high) / 2))
    hip = mesh("sphere", f"{name} hip", (0, 0, 0), (radius * 2, radius * 2, radius * 2), sleeve, bevel=0.0)
    parent_local(hip, root, (0.0, 0.0, low + 0.012))
    crown = mesh("sphere", f"{name} crown", (0, 0, 0), (radius * 2, radius * 2, radius * 2), suit, bevel=0.0)
    parent_local(crown, root, (0.0, 0.0, high - 0.012))
    neck = empty(f"{name} neck", (0.0, 0.0, high + radius - 0.04), parent=root)
    other = {"neutral": "wide", "wide": "stern", "stern": "neutral"}.get(face, "wide")
    head = mesh("sphere", f"{name} head", (0, 0, 0), (0.38, 0.38, 0.38), face_material(f"{name} head", skin, face), bevel=0.0)
    parent_local(head, neck, (0.0, 0.0, 0.15))
    changed = mesh(
        "sphere",
        f"{name} head 2",
        (0, 0, 0),
        (0.38, 0.38, 0.38),
        face_material(f"{name} head 2", skin, other),
        bevel=0.0,
    )
    parent_local(changed, neck, (0.0, 0.0, 0.15))
    swap_expression(head, changed, mid)
    pose(
        neck,
        [
            (1, (0.06, 0.0, -0.28)),
            (mid, (-0.05, 0.0, 0.26)),
            (end, (0.1, 0.0, -0.22)),
        ],
    )
    for side, lift in ((-1.0, 1.0), (1.0, 0.55)):
        shoulder = empty(f"{name} shoulder {side}", (side * (radius + 0.045), 0.0, high - 0.02), parent=root)
        arm_len = 0.48
        arm = mesh("cyl", f"{name} arm {side}", (0, 0, 0), (0.085, 0.085, arm_len), sleeve, bevel=0.0)
        parent_local(arm, shoulder, (0.0, 0.0, -arm_len / 2))
        hand = mesh("sphere", f"{name} hand {side}", (0, 0, 0), (0.14, 0.14, 0.14), skin_mat, bevel=0.0)
        parent_local(hand, shoulder, (0.0, 0.0, -arm_len - 0.015))
        outward = -side * 0.4
        if seated:
            pose(
                shoulder,
                [
                    (1, (-1.12, outward * 0.45, 0.0)),
                    (mid, (-1.36, outward * 0.45, 0.0)),
                    (end, (-0.7, outward * 1.1, 0.0)),
                ],
            )
        else:
            pose(
                shoulder,
                [
                    (1, (-0.22 * lift, outward, 0.0)),
                    (mid, (-1.55 * lift, outward * 0.55, 0.0)),
                    (end, (-0.4 * lift, outward * 1.5, 0.0)),
                ],
            )
    return root


def chair(name, x, y, seat):
    mesh("box", f"{name} seat", (x, y, seat - 0.04), (0.52, 0.48, 0.08), CHAIR, bevel=0.006)
    mesh("box", f"{name} back", (x, y + 0.22, seat + 0.28), (0.52, 0.06, 0.52), CHAIR, bevel=0.006)
    mesh("cyl", f"{name} post", (x, y, seat * 0.46), (0.07, 0.07, seat * 0.92), CHAIR, bevel=0.0)


def panel(name, location, _rotation, width, height, tint, glow, heights, label):
    """Screen, bars, and label sit in world space. A scaled parent would squash them flat."""
    x, y, z = location
    bezel = mesh("box", f"{name} bezel", location, (width + 0.08, 0.05, height + 0.08), BEZEL, bevel=0.005)
    mesh(
        "box",
        f"{name} glass",
        (x, y - 0.05, z),
        (width, 0.012, height),
        material(f"{name} glass mat", tuple(min(1.0, channel * 0.2) for channel in tint), 0.3, emission=10.0, glow=tint),
        bevel=0.0,
    )
    count = len(heights)
    span = width * 0.78
    bar_w = span / (count * 1.85)
    for index, amount in enumerate(heights):
        bar_h = max(0.03, height * 0.7 * amount)
        bar_x = x - span / 2 + (index + 0.5) * (span / count)
        mesh(
            "box",
            f"{name} bar {index}",
            (bar_x, y - 0.065, z - height * 0.34 + bar_h / 2),
            (bar_w, 0.01, bar_h),
            glow,
            bevel=0.0,
        )
    if label:
        caption(label, (x - width * 0.28, y - 0.1, z + height * 0.28), min(0.07, width * 0.12), (math.radians(78), 0.0, 0.0), glow)
    return bezel


def statement(name, location, _rotation):
    """A glowing page. Every mark is parented, so a later move keeps the page in one piece."""
    root = empty(f"{name} page", location)
    parent_local(mesh("box", f"{name} board", (0, 0, 0), (0.92, 0.04, 1.15), BEZEL, bevel=0.004), root, (0.0, 0.0, 0.0))
    parent_local(
        mesh(
            "box",
            f"{name} glass",
            (0, 0, 0),
            (0.82, 0.012, 1.02),
            material(f"{name} glass mat", (0.55, 0.28, 0.1), 0.35, emission=6.0, glow=ORANGE),
            bevel=0.0,
        ),
        root,
        (0.0, -0.045, 0.0),
    )
    for index in range(5):
        parent_local(
            mesh("box", f"{name} line {index}", (0, 0, 0), (0.62, 0.008, 0.016), ORANGE_GLOW, bevel=0.0),
            root,
            (0.0, -0.06, 0.28 - index * 0.14),
        )
    parent_local(
        caption("STATEMENT", (0, 0, 0), 0.06, (math.radians(78), 0.0, 0.0), ORANGE_GLOW),
        root,
        (-0.28, -0.14, 0.4),
    )
    return root


def rod(name, start, end, surface):
    delta = Vector(end) - Vector(start)
    if delta.length < 1e-4:
        return None
    up = "X" if abs(delta.normalized().dot(Vector((0.0, 1.0, 0.0)))) > 0.85 else "Y"
    euler = delta.to_track_quat("Z", up).to_euler()
    center = (Vector(start) + Vector(end)) / 2
    return mesh(
        "cyl",
        name,
        (center.x, center.y, center.z),
        (0.018, 0.018, delta.length),
        surface,
        (euler.x, euler.y, euler.z),
        bevel=0.0,
    )


def arc(name, start, end, surface, lift=0.16):
    mid = (Vector(start) + Vector(end)) / 2
    mid.z += lift
    rod(f"{name} a", start, tuple(mid), surface)
    rod(f"{name} b", tuple(mid), end, surface)


def table_map(name, origin, spots):
    """Glowing nodes and arcs on a dark tabletop. origin is the slab center."""
    slab = mesh("box", f"{name} slab", origin, (1.55, 0.92, 0.025), MAP, bevel=0.004)
    points = []
    for index, (lx, ly, label, glow) in enumerate(spots):
        point = (origin[0] + lx, origin[1] + ly, origin[2] + 0.04)
        mesh("sphere", f"{name} node {index}", point, (0.09, 0.09, 0.09), glow, bevel=0.0)
        caption(label, (point[0], point[1] - 0.1, point[2] + 0.05), 0.045, (math.radians(68), 0.0, 0.0), glow)
        points.append(point)
    arc(f"{name} link 0", points[0], points[1], CYAN_GLOW, 0.18)
    arc(f"{name} link 1", points[1], points[2], RED_GLOW, 0.2)
    return slab


def enclose():
    mesh("box", "Back wall", (0, 2.6, 1.7), (11, 0.1, 3.6), WALL, bevel=0.0)
    mesh("box", "Left wall", (-5.4, -1.7, 1.7), (0.1, 9.0, 3.6), WALL, bevel=0.0)
    mesh("box", "Right wall", (5.4, -1.7, 1.7), (0.1, 9.0, 3.6), WALL, bevel=0.0)
    mesh("box", "Ceiling", (0, -1.7, 3.5), (11, 9.0, 0.1), WALL, bevel=0.0)


def camera_prop(location):
    root = empty("Camera rig", location)
    parent_local(mesh("box", "Camera body", (0, 0, 0), (0.46, 0.28, 0.3), METAL, bevel=0.01), root, (0.0, 0.0, 0.0))
    parent_local(
        mesh("cyl", "Lens", (0, 0, 0), (0.16, 0.16, 0.24), CYAN_GLOW, (math.radians(90), 0, 0), bevel=0.0),
        root,
        (0.0, -0.2, 0.0),
    )
    parent_local(
        mesh("sphere", "Record lamp", (0, 0, 0), (0.07, 0.07, 0.07), RED_GLOW, bevel=0.0),
        root,
        (0.16, 0.04, 0.16),
    )
    return [root]


def folder(location):
    mesh("box", "Folder", location, (0.72, 0.52, 0.06), MANILA, bevel=0.006)
    mesh(
        "box",
        "Folder tab",
        (location[0] - 0.16, location[1] + 0.2, location[2] + 0.045),
        (0.24, 0.1, 0.025),
        MANILA,
        bevel=0.003,
    )
    caption("CASE FILE", (location[0], location[1] - 0.02, location[2] + 0.06), 0.07, surface=INK)


def ease_all():
    for obj in bpy.data.objects:
        data = obj.animation_data
        action = data.action if data else None
        if action is None:
            continue
        curves = list(getattr(action, "fcurves", []) or [])
        if not curves:
            try:
                bag = action.layers[0].strips[0].channelbag(data.action_slot)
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


def track(camera, focus):
    target = bpy.data.objects.new("Focus", None)
    scene.collection.objects.link(target)
    target.location = focus
    constraint = camera.constraints.new(type="TRACK_TO")
    constraint.target = target
    constraint.track_axis = "TRACK_NEGATIVE_Z"
    constraint.up_axis = "UP_Y"


def move(camera, place, frame):
    camera.location = place
    camera.keyframe_insert("location", frame=frame)


def fly(camera, focus, radius0, radius1, z0, z1, yaw0, yaw1):
    """Dolly when the radius changes, orbit when the yaw changes. Always at least two poses."""
    last = scene.frame_end
    mid = max(2, (1 + last) // 2)
    for frame, t in ((1, 0.0), (mid, 0.5), (last, 1.0)):
        yaw = yaw0 + (yaw1 - yaw0) * t
        radius = radius0 + (radius1 - radius0) * t
        height = z0 + (z1 - z0) * t
        move(
            camera,
            (
                focus[0] + math.sin(yaw) * radius,
                focus[1] - math.cos(yaw) * radius,
                height,
            ),
            frame,
        )
    end = (
        focus[0] + math.sin(yaw1) * radius1,
        focus[1] - math.cos(yaw1) * radius1,
        z1,
    )
    return math.dist(end, focus)


def says(*parts):
    blob = line.lower()
    return any(part in blob for part in parts)


def drift(obj, destination, end_frame=None):
    """Move one prop across the shot. The last frame is not a freeze of the first."""
    end_frame = scene.frame_end if end_frame is None else end_frame
    obj.keyframe_insert("location", frame=1)
    obj.location = destination
    obj.keyframe_insert("location", frame=max(2, end_frame))


def reveal(obj, when):
    when = max(2, min(scene.frame_end, when))
    hold_hidden(obj, True, 1)
    hold_hidden(obj, False, when)
    hold_hidden(obj, False, scene.frame_end)


def pop_label(text, location, when, surface=None):
    obj = caption(text, location, 0.07, (math.radians(78), 0.0, 0.0), surface or GOLD_GLOW)
    reveal(obj, when)
    return obj


def slide_bars(page):
    """Black bars travel onto the page, which is the redaction the line describes."""
    end = scene.frame_end
    for index, width in enumerate((0.48, 0.4, 0.32)):
        bar = mesh("box", f"Slide {index}", (0, 0, 0), (width, 0.012, 0.048), INK, bevel=0.0)
        parent_local(bar, page, (1.15, -0.08, 0.16 - index * 0.2))
        drift(bar, (0.0, -0.08, 0.16 - index * 0.2), int(end * (0.4 + index * 0.18)))


def add_balance():
    mesh("box", "Plinth", (0.15, 0.05, 0.16), (1.5, 0.62, 0.28), TRIM, bevel=0.008)
    mesh("cyl", "Post", (0.15, 0.05, 1.05), (0.05, 0.05, 1.55), BRASS, bevel=0.0)
    rig = empty("ScaleRig", (0.15, 0.05, 1.85))
    beam = mesh("box", "Beam", (0.15, 0.05, 1.85), (2.3, 0.07, 0.05), BRASS, bevel=0.004)
    left = mesh("box", "Accuracy pan", (-0.85, 0.05, 1.5), (0.7, 0.36, 0.035), MAP, bevel=0.004)
    right = mesh("box", "Privacy pan", (1.15, 0.05, 1.5), (0.7, 0.36, 0.035), MAP, bevel=0.004)
    left_label = caption("ACCURACY", (-0.85, -0.16, 1.54), 0.07, (math.radians(78), 0, 0), GOLD_GLOW)
    right_label = caption("PRIVACY", (1.15, -0.16, 1.54), 0.07, (math.radians(78), 0, 0), CYAN_GLOW)
    bpy.context.view_layer.update()
    for part in (beam, left, right, left_label, right_label):
        adopt(part, rig)
    rig.rotation_euler = (0, math.radians(-8), 0)
    rig.keyframe_insert("rotation_euler", frame=1)
    rig.rotation_euler = (0, math.radians(8), 0)
    rig.keyframe_insert("rotation_euler", frame=scene.frame_end)


def has_word(*words):
    have = set(line.lower().split())
    return any(word in have for word in words)


def footage_strip(origin):
    """A short strip of frames, labeled with the word the line uses."""
    root = empty("Footage strip", origin)
    for index in range(4):
        parent_local(
            mesh("box", f"Frame {index}", (0, 0, 0), (0.16, 0.015, 0.22), ORANGE_GLOW, bevel=0.0),
            root,
            (index * 0.2 - 0.3, 0.0, 0.0),
        )
    parent_local(
        caption("FOOTAGE", (0, 0, 0), 0.05, (math.radians(78), 0, 0), GOLD_GLOW),
        root,
        (0.0, -0.08, 0.22),
    )
    return root


def event_row(origin):
    """Three events appear in order. This is the sequence the line names."""
    x, y, z = origin
    for index in range(3):
        when = int(scene.frame_end * (0.16 + index * 0.22))
        card = mesh(
            "box",
            f"Event {index}",
            (x + index * 0.38, y, z),
            (0.3, 0.02, 0.22),
            ORANGE_GLOW,
            bevel=0.0,
        )
        label = caption("EVENT", (0, 0, 0), 0.045, (math.radians(78), 0, 0), INK)
        parent_local(label, card, (0.0, -0.06, 0.0))
        reveal(card, when)
        reveal(label, when)
    if says("sequence"):
        pop_label("SEQUENCE", (x + 0.38, y - 0.04, z + 0.28), max(2, scene.frame_end // 8))


def line_labels(show_scale):
    """Words from this line, in an order a viewer can check against the voice."""
    found = []
    if has_word("time"):
        found.append("TIME")
    if has_word("location"):
        found.append("LOCATION")
    if says("authentic"):
        found.append("AUTHENTIC")
    if has_word("recording"):
        found.append("RECORDING")
    elif has_word("public") and has_word("record"):
        found.append("PUBLIC RECORD")
    elif has_word("record"):
        found.append("RECORD")
    if has_word("privacy") and not show_scale:
        found.append("PRIVACY")
    if says("fact"):
        found.append("FACTS")
    if says("remov"):
        found.append("REMOVES")
    if says("document") and has_word("justified"):
        found.append("DOCUMENTED")
        found.append("JUSTIFIED")
    if has_word("narrative"):
        found.append("NARRATIVE")
    if says("synthesis"):
        found.append("SYNTHESIS")
    if has_word("evidence"):
        found.append("EVIDENCE")
    if has_word("tagged", "tags", "tag"):
        found.append("TAGGED")
    if has_word("transparency"):
        found.append("TRANSPARENCY")
    if has_word("review"):
        found.append("REVIEW")
    if has_word("process"):
        found.append("PROCESS")
    if says("infographic"):
        found.append("INFOGRAPHIC")
    if says("foundation"):
        found.append("FOUNDATION")
    for index, text in enumerate(found[:6]):
        column = index % 3
        row = index // 3
        pop_label(
            text,
            (-0.75 + column * 0.75, -0.42 - row * 0.22, 1.42 - row * 0.18),
            int(scene.frame_end * (0.18 + index * 0.1)),
        )


def porch_area():
    """The house front the word porch names: wall, door, deck, posts, and a lamp."""
    mesh("box", "House wall", (0.0, 1.7, 1.55), (4.6, 0.18, 3.2), SIDING, bevel=0.0)
    mesh("box", "Door", (-0.15, 1.55, 1.05), (0.95, 0.08, 2.1), DOOR, bevel=0.006)
    mesh("box", "Door frame", (-0.15, 1.52, 1.08), (1.18, 0.04, 2.3), PORCH_TRIM, bevel=0.0)
    mesh("box", "Window", (1.15, 1.55, 1.55), (0.7, 0.06, 0.7), CYAN_GLOW, bevel=0.0)
    mesh("box", "Porch deck", (0.05, 0.15, 0.14), (4.0, 2.5, 0.16), WOOD, bevel=0.004)
    mesh("box", "Porch step", (0.05, -1.2, 0.07), (2.4, 0.5, 0.1), WOOD, bevel=0.004)
    for side in (-1.7, 1.7):
        mesh("cyl", f"Porch post {side}", (side, -0.2, 1.2), (0.1, 0.1, 2.2), PORCH_TRIM, bevel=0.0)
    mesh("box", "Porch rail", (0.05, -0.2, 0.78), (3.3, 0.06, 0.08), PORCH_TRIM, bevel=0.0)
    mesh("box", "Eave", (0.05, 0.4, 2.65), (4.4, 1.6, 0.1), SIDING, bevel=0.0)
    glow_light("Porch lamp", (-0.15, 1.1, 2.3), (1.0, 0.72, 0.38), 90, 0.4)
    pop_label("PORCH", (-0.7, 1.15, 1.45), max(2, scene.frame_end // 8), GOLD_GLOW)
    return (1.2, 0.2, 1.65)


def build_shot():
    """Build this shot from the words in the line, then move those objects the whole time."""
    enclose()
    show_camera = says("camera", "footage", "recording", "porch")
    show_page = says("statement", "document", "redact", "page")
    show_file = says("case file") or (says("file") and says("case"))
    show_scale = says("ethic", "accuracy", "balance") or (says("privacy") and says("accuracy"))
    show_synthetic = says("synthetic")
    combine = says("combin", "merg", "synthesis") or (says("become") and not says("organiz", "built", "building"))
    redact = says("redact", "remov")
    show_events = says("sequence") or (says("event") and says("capture"))
    on_porch = says("porch")
    if not (on_porch and not show_page):
        mesh("box", "Desk", (0.05, 0.02, 0.72), (3.1, 1.35, 0.08), WOOD, bevel=0.005)
    porch_mount = porch_area() if on_porch else None
    if not any((show_camera, show_page, show_file, show_scale, show_synthetic)):
        show_file = True
    page = None
    parts = []
    folder_at = None
    strip = None
    if show_scale and not combine:
        add_balance()
        if show_page:
            page = statement("Statement", (-1.2, -0.35, 0.95), (0, 0, 0))
            if redact:
                slide_bars(page)
        if show_synthetic:
            mesh("box", "Synthetic card", (1.05, -0.45, 1.2), (0.7, 0.02, 0.24), BEZEL, bevel=0.004)
            pop_label("SYNTHETIC", (1.05, -0.55, 1.2), max(2, scene.frame_end // 5), ORANGE_GLOW)
    else:
        cursor = -0.85
        if show_camera:
            parts = camera_prop(porch_mount if porch_mount is not None else (cursor, -0.15, 1.2))
            if porch_mount is None:
                cursor += 0.95
        if says("footage") and parts:
            strip = footage_strip((parts[0].location.x, 0.35, 1.62))
        if show_page:
            page = statement("Statement", (cursor, -0.02, 1.18), (0, 0, 0))
            if redact:
                slide_bars(page)
            cursor += 0.95
        if show_file:
            folder_at = (min(cursor, 1.05), -0.18, 0.86)
            folder(folder_at)
        if says("organiz", "built", "building") and folder_at is not None:
            chips = []
            if says("evidence"):
                chips.append("EVIDENCE")
            if says("statement"):
                chips.append("STATEMENT")
            if says("analys"):
                chips.append("ANALYSIS")
            for index, name in enumerate(chips):
                chip = mesh(
                    "box",
                    f"Chip {name}",
                    (-0.9 + index * 0.28, -0.55, 1.15),
                    (0.24, 0.02, 0.14),
                    CYAN_GLOW,
                    bevel=0.0,
                )
                pop_label(name, (-0.9 + index * 0.28, -0.62, 1.15), max(2, scene.frame_end // 5))
                drift(chip, (folder_at[0] - 0.15 + index * 0.12, folder_at[1], folder_at[2] + 0.12))
        if show_synthetic:
            mesh("box", "Synthetic card", (0.05, -0.62, 1.35), (0.78, 0.02, 0.22), BEZEL, bevel=0.004)
            pop_label("SYNTHETIC", (0.05, -0.7, 1.35), max(2, scene.frame_end // 6), ORANGE_GLOW)
        if combine:
            for obj in parts:
                drift(obj, (obj.location.x + 0.85, obj.location.y + 0.05, obj.location.z))
            if page is not None:
                drift(page, (page.location.x + 0.7, page.location.y, page.location.z))
            if strip is not None:
                drift(strip, (strip.location.x + 0.85, strip.location.y, strip.location.z))
        if show_events:
            event_row((-0.2, 0.55, 1.85))
    line_labels(show_scale)
    if says("cross") and page is not None and parts:
        arc("Cross reference", tuple(parts[0].location), tuple(page.location), CYAN_GLOW, 0.4)
        pop_label("CROSS REFERENCE", (0.1, -0.15, 1.55), max(2, scene.frame_end // 3), CYAN_GLOW)
    elif says("link") and page is not None and folder_at is not None:
        arc("Link", tuple(page.location), (folder_at[0], folder_at[1], folder_at[2] + 0.28), CYAN_GLOW, 0.4)
    if has_word("investigators"):
        pop_label("INVESTIGATOR", (-1.35, -0.85, 1.72), max(2, scene.frame_end // 4), CYAN_GLOW)
    figure("Guide", (-1.55, -0.62, 0.0), NAVY, SKIN_LIGHT, TIE_RED, "neutral")
    glow_light("Subject light", (0.15, -1.05, 1.45), (1.0, 0.62, 0.28), 110, 1.2)
    hero = 1.38 if show_scale and not combine else 1.18
    return (0.2, 0.0, hero), (5.6, 3.9, 1.86, 1.5, 0.28, 0.02), 32


mesh("plane", "Ground", (0, 0, 0), (80, 80, 1), FLOOR, bevel=0.0)

look = (0.15, -0.15, 1.15)
path = (4.0, 3.05, 1.85, 1.45, 0.55, -0.35)
lens_mm = 40
fstop = 11.0

look, path, lens_mm = build_shot()
light("AREA", "Face fill", (look[0] - 0.6, look[1] - 2.4, 1.65), 80, (1.0, 0.9, 0.78), 3.2, (math.radians(76), 0, math.radians(10)), shadow=False)
light("AREA", "Desk wash", (0.2, 0.15, 2.7), 55, (1.0, 0.78, 0.5), 2.8, (math.radians(-70), 0, 0), shadow=False)
light("AREA", "Cyan rim", (-2.4, 1.6, 2.3), 36, CYAN, 1.4, (math.radians(55), 0, math.radians(-35)), shadow=False)
key = light("SUN", "Key", (0.0, 0.0, 6.0), 8.0, (1.0, 0.93, 0.82))
key.rotation_euler = (math.radians(52), math.radians(8), math.radians(-24))
if hasattr(key.data, "angle"):
    key.data.angle = math.radians(6)

bpy.ops.object.camera_add(location=(0.0, -4.0, 1.6))
camera = bpy.context.object
scene.camera = camera
camera.data.sensor_width = 36.0
camera.data.lens = lens_mm
camera.data.clip_start = 0.05
camera.data.clip_end = 200
camera.data.dof.use_dof = True
focus_distance = fly(camera, look, *path)
camera.data.dof.focus_distance = max(0.8, focus_distance)
camera.data.dof.aperture_fstop = fstop
if hasattr(camera.data.dof, "aperture_blades"):
    camera.data.dof.aperture_blades = 6
track(camera, look)
ease_all()
title = caption(heading, (0, 0, 0), 0.072 if len(heading) > 16 else 0.09)
title.data.materials.clear()
title.data.materials.append(WHITE)
title.parent = camera
title.matrix_parent_inverse = Matrix.Identity(4)
title.location = (0.0, 0.22, -1.05)
title.rotation_euler = (0.0, 0.0, 0.0)
rule = mesh("box", "Title rule", (0, 0, 0), (0.42, 0.006, 0.002), BONE, bevel=0.0)
rule.parent = camera
rule.matrix_parent_inverse = Matrix.Identity(4)
rule.location = (0.0, 0.15, -1.05)
note = caption("ILLUSTRATIVE", (0, 0, 0), 0.026)
note.data.materials.clear()
note.data.materials.append(WHITE)
note.parent = camera
note.matrix_parent_inverse = Matrix.Identity(4)
note.location = (-0.38, -0.28, -1.05)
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
