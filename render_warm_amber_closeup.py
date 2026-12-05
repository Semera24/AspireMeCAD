import sys, math, bpy
from mathutils import Vector

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene

stl_path = sys.argv[-2]
out_png = sys.argv[-1]

bpy.ops.wm.stl_import(filepath=stl_path)
obj = [o for o in scene.objects if o.type == 'MESH'][0]
bbox = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
min_x, max_x = min(v.x for v in bbox), max(v.x for v in bbox)
min_y, max_y = min(v.y for v in bbox), max(v.y for v in bbox)
min_z, max_z = min(v.z for v in bbox), max(v.z for v in bbox)
dim_x, dim_y = max_x - min_x, max_y - min_y

# Neutral matte clay material
mat = bpy.data.materials.new("MatteClay")
mat.use_nodes = True
bsdf = mat.node_tree.nodes.get("Principled BSDF")
if bsdf:
    bsdf.inputs['Base Color'].default_value = (0.76, 0.72, 0.67, 1.0)
    bsdf.inputs['Roughness'].default_value = 0.48
obj.data.materials.append(mat)

# Dark studio background so daylight/openings pop unmistakably
world = bpy.data.worlds.new("World")
scene.world = world
world.use_nodes = True
bg = world.node_tree.nodes.get("Background")
if bg:
    bg.inputs['Color'].default_value = (0.04, 0.06, 0.09, 1.0)
    bg.inputs['Strength'].default_value = 1.0

# Target Christ's chest + halo + diamond immediately above halo (y ~ 64% of part height)
tx = min_x + dim_x * 0.50
ty = min_y + dim_y * 0.64
tz = max_z * 0.8

cam_data = bpy.data.cameras.new("Cam")
cam_data.lens = 50.0
cam_data.clip_end = 5000.0
cam_obj = bpy.data.objects.new("Cam", cam_data)
scene.collection.objects.link(cam_obj)
scene.camera = cam_obj

# Slightly angled close-up showing 3D raised chest/arms AND open diamond above halo
cam_obj.location = Vector((tx - 95.0, ty - 235.0, tz + 360.0))
direction = Vector((tx, ty, tz)) - cam_obj.location
cam_obj.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()

# Raking side light to reveal sculpted chest, forearms, halo, and open through-cut walls
key = bpy.data.lights.new("KeySun", type='SUN')
key.energy = 4.5
key_obj = bpy.data.objects.new("KeySun", key)
scene.collection.objects.link(key_obj)
key_obj.rotation_euler = (math.radians(52), math.radians(15), math.radians(55))

fill = bpy.data.lights.new("FillSun", type='SUN')
fill.energy = 1.2
fill_obj = bpy.data.objects.new("FillSun", fill)
scene.collection.objects.link(fill_obj)
fill_obj.rotation_euler = (math.radians(25), math.radians(-30), math.radians(-120))

scene.render.engine = 'BLENDER_EEVEE_NEXT' if 'BLENDER_EEVEE_NEXT' in [e.identifier for e in bpy.types.RenderSettings.bl_rna.properties['engine'].enum_items] else 'BLENDER_EEVEE'
scene.render.resolution_x = 1200
scene.render.resolution_y = 1000
scene.render.filepath = out_png
bpy.ops.render.render(write_still=True)
print("Saved close-up:", out_png)
