import sys
import os
import bpy
import bmesh
import math
from mathutils import Vector
from pathlib import Path

# Clear all objects
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.unit_settings.system = 'METRIC'
scene.unit_settings.length_unit = 'MILLIMETERS'
scene.unit_settings.scale_length = 0.001

stl_path = sys.argv[-2]
out_png = sys.argv[-1]

print(f"Loading STL: {stl_path}")
bpy.ops.wm.stl_import(filepath=stl_path)

objs = [o for o in scene.objects if o.type == 'MESH']
if not objs:
    raise RuntimeError("No mesh imported!")
obj = objs[0]
bpy.context.view_layer.objects.active = obj
obj.select_set(True)

# Compute bounding box
bbox = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
min_x = min(v.x for v in bbox) * 1000.0
max_x = max(v.x for v in bbox) * 1000.0
min_y = min(v.y for v in bbox) * 1000.0
max_y = max(v.y for v in bbox) * 1000.0
min_z = min(v.z for v in bbox) * 1000.0
max_z = max(v.z for v in bbox) * 1000.0

dim_x = max_x - min_x
dim_y = max_y - min_y
dim_z = max_z - min_z

print(f"Mesh Bounding Box (mm): X=[{min_x:.2f}, {max_x:.2f}] (w={dim_x:.2f}), Y=[{min_y:.2f}, {max_y:.2f}] (h={dim_y:.2f}), Z=[{min_z:.2f}, {max_z:.2f}] (th={dim_z:.2f})")

# Material: neutral clay
mat = bpy.data.materials.new(name="ClayRelief")
mat.use_nodes = True
nodes = mat.node_tree.nodes
bsdf = nodes.get("Principled BSDF")
if bsdf:
    bsdf.inputs['Base Color'].default_value = (0.75, 0.72, 0.68, 1.0) # warm clay
    bsdf.inputs['Roughness'].default_value = 0.45
obj.data.materials.append(mat)

# Camera setup
cam_data = bpy.data.cameras.new("Cam")
cam_obj = bpy.data.objects.new("Cam", cam_data)
scene.collection.objects.link(cam_obj)
scene.camera = cam_obj

cx = (min_x + max_x) * 0.5 * 0.001
cy = (min_y + max_y) * 0.5 * 0.001
cz = (min_z + max_z) * 0.5 * 0.001

# Position angled camera
cam_dist = max(dim_x, dim_y) * 1.6 * 0.001
cam_obj.location = Vector((cx, cy - cam_dist * 0.8, cz + cam_dist * 0.9))
# Point at center
direction = Vector((cx, cy, cz)) - cam_obj.location
rot_quat = direction.to_track_quat('-Z', 'Y')
cam_obj.rotation_euler = rot_quat.to_euler()

# Sun Light
light_data = bpy.data.lights.new(name="Sun", type='SUN')
light_data.energy = 3.5
light_obj = bpy.data.objects.new(name="Sun", object_data=light_data)
scene.collection.objects.link(light_obj)
light_obj.rotation_euler = (math.radians(50), math.radians(20), math.radians(45))

# Fill Light
fill_data = bpy.data.lights.new(name="Fill", type='SUN')
fill_data.energy = 1.2
fill_obj = bpy.data.objects.new(name="Fill", object_data=fill_data)
scene.collection.objects.link(fill_obj)
fill_obj.rotation_euler = (math.radians(30), math.radians(-30), math.radians(-135))

scene.render.engine = 'BLENDER_EEVEE_NEXT' if hasattr(bpy.types, 'RenderSettings') and 'BLENDER_EEVEE_NEXT' in [e.identifier for e in bpy.types.RenderSettings.bl_rna.properties['engine'].enum_items] else 'BLENDER_EEVEE'
scene.render.resolution_x = 1200
scene.render.resolution_y = 900
scene.render.filepath = out_png
bpy.ops.render.render(write_still=True)
print(f"Rendered angled proof: {out_png}")

