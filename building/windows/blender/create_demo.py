# SPDX-License-Identifier: Apache-2.0
"""Create a small artist demo inside an isolated factory-startup Blender."""
import argparse
from pathlib import Path
import sys

import addon_utils
import bpy
from mathutils import Vector

parser = argparse.ArgumentParser()
parser.add_argument('--output',type=Path,required=True)
parser.add_argument('--runtime',type=Path,required=True)
args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
if args.output.exists():
    raise FileExistsError(args.output)
args.output = args.output.resolve()
args.output.parent.mkdir(parents=True,exist_ok=True)
sys.path.insert(0,str(Path(__file__).resolve().parent))
addon_utils.enable('moonray_crypto',default_set=True)
bpy.context.preferences.addons['moonray_crypto'].preferences.runtime_directory = str(args.runtime.resolve())
scene = bpy.context.scene
for obj in list(scene.objects):
    bpy.data.objects.remove(obj,do_unlink=True)
bpy.ops.mesh.primitive_plane_add(size=10)
bpy.context.object.name = 'Ground'
bpy.ops.mesh.primitive_uv_sphere_add(segments=32,ring_count=16,location=(-1,0,1))
bpy.context.object.name = 'Sphere'
bpy.ops.object.shade_smooth()
bpy.ops.mesh.primitive_cube_add(size=1.4,location=(1.1,.1,.7))
bpy.context.object.name = 'Beveled Cube'
bevel = bpy.context.object.modifiers.new('Bevel','BEVEL')
bevel.width = .15
bevel.segments = 3
bpy.ops.mesh.primitive_torus_add(major_radius=.65,minor_radius=.22,location=(.4,2.2,1),rotation=(1.5707963,0,0))
bpy.context.object.name = 'Torus'
bpy.ops.object.shade_smooth()
bpy.ops.object.camera_add(location=(4,-7,4))
camera = bpy.context.object
camera.rotation_euler = (Vector((0,.6,1))-camera.location).to_track_quat('-Z','Y').to_euler()
camera.data.lens = 45
scene.camera = camera
scene.render.resolution_x = 384
scene.render.resolution_y = 256
scene.render.resolution_percentage = 100
scene.moonray_crypto.output_directory = '//renders/'
scene.moonray_crypto.threads = 2
for screen in bpy.data.screens:
    for area in screen.areas:
        if area.type == 'VIEW_3D':
            area.spaces.active.region_3d.view_perspective = 'CAMERA'
        elif area.type == 'PROPERTIES':
            area.spaces.active.context = 'RENDER'
bpy.ops.wm.save_as_mainfile(filepath=str(args.output))
# Keep the saved scene ready for a fresh render, and put this example elsewhere.
scene.moonray_crypto.output_directory = '//example-render/'
assert bpy.ops.moonray_crypto.render('EXEC_DEFAULT') == {'FINISHED'}
assert (args.output.parent/'example-render/crypto.ViewLayer.0001.exr').is_file()
