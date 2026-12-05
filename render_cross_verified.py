import sys
import bpy
import math
from mathutils import Vector


bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene

stl_path = sys.argv[-2]
out_png = sys.argv[-1]

bpy.ops.wm.stl_import(filepath=stl_path)
obj = [o for o in scene.objects if o.type == 'MESH'][0]
bpy.context.view_layer.objects.active = obj
obj.select_set(True)

bbox = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
min_x = min(v.x for v in bbox)
max_x = max(v.x for v in bbox)
min_y = min(v.y for v in bbox)
max_y = max(v.y for v in bbox)
min_z = min(v.z for v in bbox)
max_z = max(v.z for v in bbox)
dim_x, dim_y, dim_z = max_x - min_x, max_y - min_y, max_z - min_z

print(f"STL Raw Bounds: X=[{min_x:.3f}, {max_x:.3f}] (w={dim_x:.3f}), Y=[{min_y:.3f}, {max_y:.3f}] (h={dim_y:.3f}), Z=[{min_z:.3f}, {max_z:.3f}] (th={dim_z:.3f})")

# Material: neutral warm clay
mat = bpy.data.materials.new(name="CrossClay")
mat.use_nodes = True
bsdf = mat.node_tree.nodes.get("Principled BSDF")
if bsdf:
    bsdf.inputs['Base Color'].default_value = (0.76, 0.73, 0.68, 1.0)
    bsdf.inputs['Roughness'].default_value = 0.45
obj.data.materials.append(mat)

cx = (min_x + max_x) * 0.5
cy = (min_y + max_y) * 0.5
cz = (min_z + max_z) * 0.5

# Orthographic camera from front (+Z looking down at XY plane)
cam_data = bpy.data.cameras.new("Cam")
cam_data.type = 'ORTHO'
cam_data.ortho_scale = max(dim_x, dim_y) * 1.05
cam_data.clip_end = 5000.0
cam_obj = bpy.data.objects.new("Cam", cam_data)
scene.collection.objects.link(cam_obj)
scene.camera = cam_obj

cam_obj.location = Vector((cx, cy, max_z + 500.0))
cam_obj.rotation_euler = (0, 0, 0)

# Key Light: Area or Sun shining DOWN onto +Z face
light_data = bpy.data.lights.new(name="KeySun", type='SUN')
light_data.energy = 5.0
light_obj = bpy.data.objects.new(name="KeySun", object_data=light_data)
scene.collection.objects.link(light_obj)
# Rotation so light points towards -Z and slightly from top-left
light_obj.rotation_euler = (math.radians(35), math.radians(30), math.radians(45))

# Soft fill light
fill_data = bpy.data.lights.new(name="FillSun", type='SUN')
fill_data.energy = 2.0
fill_obj = bpy.data.objects.new(name="FillSun", object_data=fill_data)
scene.collection.objects.link(fill_obj)
fill_obj.rotation_euler = (math.radians(-25), math.radians(-35), math.radians(-135))

scene.render.engine = 'BLENDER_EEVEE_NEXT' if hasattr(bpy.types, 'RenderSettings') and 'BLENDER_EEVEE_NEXT' in [e.identifier for e in bpy.types.RenderSettings.bl_rna.properties['engine'].enum_items] else 'BLENDER_EEVEE'
scene.render.resolution_x = 900
scene.render.resolution_y = 1500
scene.render.filepath = out_png
bpy.ops.render.render(write_still=True)
print(f"Rendered front orthographic proof to: {out_png}")
