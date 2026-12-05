import sys, math, bpy
from mathutils import Vector

stl_path = sys.argv[-2]
out_png = sys.argv[-1]

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
bpy.ops.wm.stl_import(filepath=stl_path)
obj = [o for o in scene.objects if o.type == 'MESH'][0]
bbox = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
min_x, max_x = min(v.x for v in bbox), max(v.x for v in bbox)
min_y, max_y = min(v.y for v in bbox), max(v.y for v in bbox)
min_z, max_z = min(v.z for v in bbox), max(v.z for v in bbox)
dim_x, dim_y = max_x - min_x, max_y - min_y

mat = bpy.data.materials.new("ClayCompare")
mat.use_nodes = True
bsdf = mat.node_tree.nodes.get("Principled BSDF")
if bsdf:
    bsdf.inputs['Base Color'].default_value = (0.76, 0.73, 0.69, 1.0)
    bsdf.inputs['Roughness'].default_value = 0.45
obj.data.materials.append(mat)

world = bpy.data.worlds.new("World")
scene.world = world
world.use_nodes = True
bg = world.node_tree.nodes.get("Background")
if bg:
    bg.inputs['Color'].default_value = (0.04, 0.06, 0.09, 1.0)
    bg.inputs['Strength'].default_value = 1.0

# Frame Mary's nose/cheek, Child's face, hand crossing robe, AND neighboring open petals!
tx = min_x + dim_x * 0.51
ty = min_y + dim_y * 0.63
tz = max_z * 0.85

cam_data = bpy.data.cameras.new("Cam")
cam_data.lens = 55.0
cam_data.clip_end = 5000.0
cam_obj = bpy.data.objects.new("Cam", cam_data)
scene.collection.objects.link(cam_obj)
scene.camera = cam_obj

# Angled three-quarter close-up with identical camera pose for both Method A and Method B
cam_obj.location = Vector((tx - 95.0, ty - 220.0, tz + 310.0))
direction = Vector((tx, ty, tz)) - cam_obj.location
cam_obj.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()

# Raking side light to reveal sculpted nose, cheeks, hand, and open petal walls
key = bpy.data.lights.new("KeySun", type='SUN')
key.energy = 4.8
key_obj = bpy.data.objects.new("KeySun", key)
scene.collection.objects.link(key_obj)
key_obj.rotation_euler = (math.radians(56), math.radians(15), math.radians(52))

fill = bpy.data.lights.new("FillSun", type='SUN')
fill.energy = 1.1
fill_obj = bpy.data.objects.new("FillSun", fill)
scene.collection.objects.link(fill_obj)
fill_obj.rotation_euler = (math.radians(22), math.radians(-30), math.radians(-125))

scene.render.engine = 'BLENDER_EEVEE_NEXT' if 'BLENDER_EEVEE_NEXT' in [e.identifier for e in bpy.types.RenderSettings.bl_rna.properties['engine'].enum_items] else 'BLENDER_EEVEE'
scene.render.resolution_x = 1000
scene.render.resolution_y = 1000
scene.render.filepath = out_png
bpy.ops.render.render(write_still=True)
print("Rendered comparison close-up:", out_png)

