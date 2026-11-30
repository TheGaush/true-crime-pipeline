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
        eevee.bloom_threshold = 0.8
    if hasattr(eevee, "bloom_intensity"):
        eevee.bloom_intensity = 0.35
    if hasattr(eevee, "bloom_radius"):
        eevee.bloom_radius = 5.0
try:
    scene.view_settings.view_transform = "AgX"
except TypeError:
    scene.view_settings.view_transform = "Filmic"
scene.view_settings.exposure = -1.05
for look_name in ("AgX - High Contrast", "AgX - Medium High Contrast", "AgX - Medium Contrast"):
    try:
        scene.view_settings.look = look_name
        break
    except TypeError:
        continue

world = bpy.data.worlds.new("Night")
scene.world = world
world.use_nodes = True
background = world.node_tree.nodes["Background"]
background.inputs["Color"].default_value = (0.008, 0.009, 0.012, 1.0)
background.inputs["Strength"].default_value = 0.015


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
WOOD = material("Wood", (0.22, 0.12, 0.05), 0.48, bump=0.035, scale=9)
WALL = material("Wall", (0.018, 0.019, 0.022), 0.9)
FLOOR = material("Floor", (0.012, 0.012, 0.014), 0.92)
BEZEL = material("Bezel", (0.015, 0.015, 0.017), 0.4)
CHAIR = material("Chair", (0.02, 0.021, 0.024), 0.55)
DOOR = material("Door", (0.08, 0.045, 0.025), 0.5)
TRIM = material("Trim", (0.04, 0.04, 0.045), 0.5)
ROOF = material("Roof", (0.012, 0.012, 0.014), 0.9)
METAL = material("Metal", (0.16, 0.16, 0.17), 0.32, metal=0.85, specular=0.5)
BRASS = material("Brass", (0.42, 0.3, 0.1), 0.3, metal=0.9, specular=0.45)
GLASS = material("Glass", (0.35, 0.42, 0.45), 0.08, coat=0.2, specular=0.4)
MANILA = material("Manila", (0.28, 0.18, 0.08), 0.7)
MAP = material("Map slab", (0.03, 0.034, 0.04), 0.55)
ORANGE = (1.0, 0.38, 0.07)
CYAN = (0.15, 0.82, 1.0)
RED = (1.0, 0.12, 0.06)
GOLD = (1.0, 0.72, 0.22)
ORANGE_GLOW = material("Orange glow", ORANGE, 0.35, emission=18.0)
CYAN_GLOW = material("Cyan glow", CYAN, 0.35, emission=16.0)
RED_GLOW = material("Red glow", RED, 0.35, emission=16.0)
GOLD_GLOW = material("Gold glow", GOLD, 0.35, emission=14.0)
NAVY = (0.07, 0.1, 0.2)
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
    made = material(name, cloth, rough=0.72, specular=0.18)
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
    made = material(name, skin, rough=0.5, specular=0.2)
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
    sleeve = material(f"{name} sleeve", cloth, rough=0.72, specular=0.18)
    skin_mat = material(f"{name} skin", skin, rough=0.5, specular=0.2)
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
    """A glowing page facing the camera, with the label and redaction bars in front of the glass."""
    x, y, z = location
    board = mesh("box", f"{name} board", (x, y, z), (0.92, 0.04, 1.15), BEZEL, bevel=0.004)
    mesh(
        "box",
        f"{name} glass",
        (x, y - 0.045, z),
        (0.82, 0.012, 1.02),
        material(f"{name} glass mat", (0.16, 0.06, 0.015), 0.35, emission=9.0, glow=ORANGE),
        bevel=0.0,
    )
    for index in range(5):
        mesh(
            "box",
            f"{name} line {index}",
            (x, y - 0.06, z + 0.28 - index * 0.14),
            (0.62, 0.008, 0.016),
            ORANGE_GLOW,
            bevel=0.0,
        )
    for index, width in enumerate((0.5, 0.42, 0.36)):
        mesh(
            "box",
            f"{name} redaction {index}",
            (x, y - 0.07, z + 0.16 - index * 0.22),
            (width, 0.01, 0.05),
            INK,
            bevel=0.0,
        )
    caption("STATEMENT", (x - 0.28, y - 0.14, z + 0.4), 0.06, (math.radians(78), 0.0, 0.0), ORANGE_GLOW)
    return board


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
    mesh("box", "Camera body", location, (0.22, 0.14, 0.14), METAL, bevel=0.008)
    mesh(
        "cyl",
        "Lens",
        (location[0], location[1] - 0.1, location[2]),
        (0.08, 0.08, 0.14),
        BRASS,
        (math.radians(90), 0, 0),
        bevel=0.0,
    )
    mesh("sphere", "Record lamp", (location[0] + 0.08, location[1] + 0.02, location[2] + 0.08), (0.035, 0.035, 0.035), RED_GLOW, bevel=0.0)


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
    caption("CASE FILE", (location[0], location[1] - 0.02, location[2] + 0.05), 0.055, surface=INK)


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


mesh("plane", "Ground", (0, 0, 0), (80, 80, 1), FLOOR, bevel=0.0)

look = (0.15, -0.15, 1.15)
path = (4.0, 3.05, 1.85, 1.45, 0.55, -0.35)
lens_mm = 40
fstop = 11.0

if kit == "porch":
    mesh("box", "House", (0, 1.2, 1.55), (6.2, 3.6, 3.1), WALL, bevel=0.01)
    mesh("roof", "Roof", (0, 1.2, 3.45), (3.6, 2.2, 1.15), ROOF, (0, 0, math.radians(45)), bevel=0.0)
    mesh("box", "Porch", (0, -1.55, 0.08), (6.4, 2.1, 0.16), WOOD, bevel=0.006)
    mesh("box", "Door", (-0.2, -0.85, 1.15), (0.95, 0.06, 2.05), DOOR, bevel=0.006)
    for side, glow in ((-1.7, GOLD_GLOW), (1.45, CYAN_GLOW)):
        mesh("box", f"Window {side}", (side, -0.9, 1.8), (0.9, 0.05, 0.9), TRIM, bevel=0.004)
        mesh("box", f"Pane {side}", (side, -0.94, 1.95), (0.18, 0.02, 0.16), glow, bevel=0.0)
        mesh("box", f"Pane low {side}", (side + 0.28, -0.94, 1.62), (0.16, 0.02, 0.14), glow, bevel=0.0)
    camera_prop((1.85, -1.15, 2.25))
    panel("Porch cam", (1.2, -2.15, 1.15), (0, 0, 0), 0.72, 0.46, ORANGE, ORANGE_GLOW, (0.3, 0.55, 0.4, 0.8, 0.45, 0.7), "PORCH CAM")
    mesh("cyl", "Monitor stand", (1.2, -2.05, 0.58), (0.04, 0.04, 0.85), METAL, bevel=0.0)
    glow_light("Porch screen", (1.2, -2.45, 1.15), ORANGE, 36, 0.45)
    figure("Resident", (-0.85, -1.75, 0.16), NAVY, SKIN_LIGHT, TIE_RED, "neutral")
    for index, place in enumerate(((-6.5, 3.4, 1.4), (6.2, 3.6, 1.6))):
        mesh("box", f"Block {index}", place, (3.4, 0.5, 2.6), WALL, bevel=0.0)
        mesh("box", f"Block light {index}", (place[0], place[1] - 0.28, place[2] + 0.4), (0.35, 0.02, 0.28), GOLD_GLOW, bevel=0.0)
    look = (-0.15, -1.35, 1.2)
    path = (6.8, 4.3, 1.75, 1.4, 0.48, -0.22)
    lens_mm = 35
elif kit == "document":
    enclose()
    mesh("box", "Desk", (0, 0.05, 0.72), (2.3, 1.05, 0.07), WOOD, bevel=0.005)
    statement("Statement", (0.15, 0.05, 1.2), (0, 0, 0))
    glow_light("Statement light", (0.15, -0.85, 1.15), ORANGE, 40, 0.55)
    bpy.ops.mesh.primitive_torus_add(major_radius=0.14, minor_radius=0.016, location=(0.72, -0.18, 0.86))
    ring = bpy.context.object
    ring.name = "Magnifier"
    ring.rotation_euler = (math.radians(70), 0, math.radians(18))
    ring.data.materials.append(BRASS)
    try:
        bpy.ops.object.shade_smooth()
    except (AttributeError, TypeError, RuntimeError):
        pass
    mesh("cyl", "Handle", (0.92, 0.0, 0.7), (0.028, 0.028, 0.28), METAL, (math.radians(70), 0, math.radians(18)), 0.0)
    chair("Reader", -0.78, -0.95, 0.48)
    figure("Reader", (-0.78, -0.95, 0.48), CHARCOAL, SKIN_MID, TIE_BLUE, "stern", seated=True)
    look = (0.0, -0.25, 1.15)
    path = (5.4, 4.0, 1.6, 1.4, 0.18, -0.08)
    lens_mm = 35
elif kit == "merge":
    enclose()
    mesh("box", "Table", (0, 0.05, 0.72), (2.8, 1.3, 0.07), WOOD, bevel=0.006)
    table_map(
        "Evidence map",
        (0.0, 0.05, 0.8),
        ((-0.48, 0.12, "PORCH", CYAN_GLOW), (0.05, -0.16, "FILE", RED_GLOW), (0.5, 0.14, "DESK", GOLD_GLOW)),
    )
    panel("Evidence", (0.0, 1.85, 1.6), (0, 0, 0), 1.9, 1.05, ORANGE, ORANGE_GLOW, (0.28, 0.46, 0.38, 0.72, 0.5, 0.86, 0.64), "EVIDENCE")
    glow_light("Evidence light", (0.0, 1.4, 1.5), ORANGE, 110, 1.3)
    glow_light("Map light", (0.0, -0.55, 1.15), CYAN, 36, 1.0)
    figure("Linker", (-1.2, -1.35, 0.0), BLACK, SKIN_LIGHT, TIE_GOLD, "neutral")
    figure("Partner", (1.05, 1.2, 0.0), SLATE, SKIN_DEEP, TIE_RED, "wide")
    look = (0.05, 0.1, 1.05)
    path = (4.15, 4.15, 1.95, 1.55, -0.62, 0.58)
    lens_mm = 36
elif kit == "desk":
    enclose()
    mesh("box", "Desk", (0, 0.05, 0.72), (2.7, 1.15, 0.07), WOOD, bevel=0.006)
    panel("Case file", (-0.55, 0.15, 1.18), (0, 0, 0), 0.85, 0.52, ORANGE, ORANGE_GLOW, (0.35, 0.62, 0.45, 0.88, 0.55), "CASE FILE")
    panel("Timeline", (0.7, 0.18, 1.22), (0, 0, 0), 0.78, 0.5, CYAN, CYAN_GLOW, (0.25, 0.4, 0.7, 0.5, 0.92, 0.6), "TIMELINE")
    panel("Board", (0.1, 1.7, 1.75), (0, 0, 0), 1.7, 0.9, RED, RED_GLOW, (0.4, 0.55, 0.48, 0.77, 0.66), "BOARD")
    glow_light("Desk screens", (0.05, -0.4, 1.15), ORANGE, 90, 1.1)
    glow_light("Board light", (0.1, 1.25, 1.6), RED, 40, 0.9)
    folder((-1.05, -0.2, 0.82))
    chair("Clerk", -0.15, -1.05, 0.48)
    figure("Clerk", (-0.15, -1.05, 0.48), NAVY, SKIN_MID, TIE_BLUE, "neutral", seated=True)
    look = (0.15, 0.15, 1.15)
    path = (5.8, 4.3, 1.65, 1.42, 0.28, -0.04)
    lens_mm = 32
elif kit == "scale":
    enclose()
    mesh("box", "Plinth", (0.15, 0.05, 0.16), (1.5, 0.62, 0.28), TRIM, bevel=0.008)
    mesh("cyl", "Post", (0.15, 0.05, 1.05), (0.05, 0.05, 1.55), BRASS, bevel=0.0)
    rig = empty("ScaleRig", (0.15, 0.05, 1.85))
    beam = mesh("box", "Beam", (0.15, 0.05, 1.85), (2.3, 0.07, 0.05), BRASS, bevel=0.004)
    left = mesh("box", "Accuracy pan", (-0.85, 0.05, 1.5), (0.7, 0.36, 0.035), MAP, bevel=0.004)
    right = mesh("box", "Privacy pan", (1.15, 0.05, 1.5), (0.7, 0.36, 0.035), MAP, bevel=0.004)
    left_label = caption("ACCURACY", (-0.85, -0.16, 1.54), 0.08, (math.radians(78), 0, 0), GOLD_GLOW)
    right_label = caption("PRIVACY", (1.15, -0.16, 1.54), 0.08, (math.radians(78), 0, 0), CYAN_GLOW)
    bpy.context.view_layer.update()
    for part in (beam, left, right, left_label, right_label):
        adopt(part, rig)
    rig.rotation_euler = (0, math.radians(-7), 0)
    rig.keyframe_insert("rotation_euler", frame=1)
    rig.rotation_euler = (0, math.radians(7), 0)
    rig.keyframe_insert("rotation_euler", frame=scene.frame_end)
    panel("Balance", (0.15, 1.9, 1.85), (0, 0, 0), 1.6, 0.85, CYAN, CYAN_GLOW, (0.45, 0.7, 0.4, 0.85, 0.55, 0.66), "BALANCE")
    glow_light("Balance light", (0.15, 1.4, 1.7), CYAN, 55, 1.0)
    figure("Weigher", (-1.75, -0.85, 0.0), CHARCOAL, SKIN_LIGHT, TIE_RED, "stern")
    look = (0.1, 0.0, 1.4)
    path = (4.3, 3.5, 2.05, 1.6, -0.55, 0.42)
    lens_mm = 42
else:
    enclose()
    mesh("box", "Table", (0, 0.05, 0.72), (3.0, 1.35, 0.07), WOOD, bevel=0.006)
    table_map(
        "Overview map",
        (0.15, 0.08, 0.8),
        ((-0.46, 0.1, "PORCH", CYAN_GLOW), (0.08, -0.14, "FILE", RED_GLOW), (0.48, 0.12, "DESK", GOLD_GLOW)),
    )
    panel("Record", (-0.65, 1.15, 1.45), (0, 0, 0), 0.95, 0.58, ORANGE, ORANGE_GLOW, (0.32, 0.5, 0.42, 0.78, 0.6, 0.9), "RECORD")
    panel("Chart", (0.85, 1.15, 1.4), (0, 0, 0), 0.85, 0.55, CYAN, CYAN_GLOW, (0.55, 0.4, 0.72, 0.48, 0.88), "CHART")
    glow_light("Record light", (-0.2, 0.7, 1.4), ORANGE, 95, 1.2)
    mesh("box", "Disclosure card", (0.9, -0.28, 1.02), (0.7, 0.02, 0.28), BEZEL, bevel=0.004)
    caption("SYNTHETIC", (0.9, -0.34, 1.0), 0.07, (math.radians(90), 0.0, 0.0), ORANGE_GLOW)
    folder((-0.95, -0.15, 0.82))
    figure("Host", (-1.35, -1.25, 0.0), BLACK, SKIN_MID, TIE_GOLD, "neutral")

light("AREA", "Face fill", (look[0], look[1] - 2.5, 1.95), 4, (0.5, 0.56, 0.7), 2.2, (math.radians(-82), 0, 0), shadow=False)
key = light("SUN", "Key", (0.0, 0.0, 6.0), 3.4, (1.0, 0.93, 0.84))
key.rotation_euler = (math.radians(42), math.radians(16), math.radians(-36))
if hasattr(key.data, "angle"):
    key.data.angle = math.radians(0.9)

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
