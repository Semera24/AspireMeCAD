import sys
import bpy
import math
from mathutils import Vector

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.unit_settings.system = 'METRIC'
scene.unit_settings.length_unit = 'MILLIMETERS'
scene.unit_settings.scale_length = 0.001

stl_path = sys.argv[-2]
out_png = sys.argv[-1]

bpy.ops.wm.stl_import(filepath=stl_path)
obj = [o for o in scene.objects if o.type == 'MESH'][0]
bpy.context.view_layer.objects.active = obj
obj.select_set(True)

bbox = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
min_x = min(v.x for v in bbox) * 1000.0
max_x = max(v.x for v in bbox) * 1000.0
min_y = min(v.y for v in bbox) * 1000.0
max_y = max(v.y for v in bbox) * 1000.0
min_z = min(v.z for v in bbox) * 1000.0
max_z = max(v.z for v in bbox) * 1000.0
dim_x, dim_y, dim_z = max_x - min_x, max_y - min_y, max_z - min_z

cx = (min_x + max_x) * 0.5 * 0.001
cy = (min_y + max_y) * 0.5 * 0.001
cz = (min_z + max_z) * 0.5 * 0.001

# World ambient background
world = bpy.data.worlds.new("World")
scene.world = world
world.use_nodes = True
bg = world.node_tree.nodes.get("Background")
if bg:
    bg.inputs['Color'].default_value = (0.2, 0.2, 0.25, 1.0)
    bg.inputs['Strength'].default_value = 1.0

# Material: clean light wood clay
mat = bpy.data.materials.new(name="CrossClay")
mat.use_nodes = True
bsdf = mat.node_tree.nodes.get("Principled BSDF")
if bsdf:
    bsdf.inputs['Base Color'].default_value = (0.80, 0.77, 0.72, 1.0)
    bsdf.inputs['Roughness'].default_value = 0.35
obj.data.materials.append(mat)

# Camera: angled 3D view showing relief depth & single handle
cam_data = bpy.data.cameras.new("Cam")
cam_obj = bpy.data.objects.new("Cam", cam_data)
scene.collection.objects.link(cam_obj)
scene.camera = cam_obj

cam_dist = max(dim_x, dim_y) * 1.5 * 0.001
cam_obj.location = Vector((cx, cy - cam_dist * 0.85, cz + cam_dist * 0.95))
direction = Vector((cx, cy, cz)) - cam_obj.location
rot_quat = direction.to_track_quat('-Z', 'Y')
cam_obj.rotation_euler = rot_quat.to_euler()

# Lights
sun_data = bpy.data.lights.new(name="SunKey", type='SUN')
sun_data.energy = 5.0
sun_obj = bpy.data.objects.new(name="SunKey", object_data=sun_data)
scene.collection.objects.link(sun_obj)
sun_obj.rotation_euler = (math.radians(45), math.radians(20), math.radians(40))

sun_fill = bpy.data.lights.new(name="SunFill", type='SUN')
sun_fill.energy = 2.0
sun_fill_obj = bpy.data.objects.new(name="SunFill", object_data=sun_fill)
scene.collection.objects.link(sun_fill_obj)
sun_fill_obj.rotation_euler = (math.radians(30), math.radians(-30), math.radians(-130))

scene.render.engine = 'BLENDER_EEVEE_NEXT' if hasattr(bpy.types, 'RenderSettings') and 'BLENDER_EEVEE_NEXT' in [e.identifier for e in bpy.types.RenderSettings.bl_rna.properties['engine'].enum_items] else 'BLENDER_EEVEE'
scene.render.resolution_x = 1200
scene.render.resolution_y = 1500
scene.render.filepath = out_png
bpy.ops.render.render(write_still=True)
print(f"Rendered angled view to: {out_png}")
