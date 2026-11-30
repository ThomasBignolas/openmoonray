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
glass_sphere = bpy.context.object
bpy.ops.object.shade_smooth()
bpy.ops.mesh.primitive_cube_add(size=1.4,location=(1.1,.1,.7))
bpy.context.object.name = 'Beveled Cube'
mirror_cube = bpy.context.object
bevel = bpy.context.object.modifiers.new('Bevel','BEVEL')
bevel.width = .15
bevel.segments = 3
bpy.ops.mesh.primitive_torus_add(major_radius=.65,minor_radius=.22,location=(.4,2.2,1),rotation=(1.5707963,0,0))
bpy.context.object.name = 'Torus'
torus = bpy.context.object
bpy.ops.object.shade_smooth()
torus.keyframe_insert(data_path='location',frame=1)
torus.location.x += 1
torus.keyframe_insert(data_path='location',frame=24)
scene.frame_set(1)

def material(obj,name):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    obj.data.materials.append(mat)
    return mat,mat.node_tree.nodes.get('Principled BSDF')

glass,shader = material(glass_sphere,'Glass - refracted crypto')
shader.inputs['Transmission Weight'].default_value = 1
shader.inputs['Roughness'].default_value = .03
shader.inputs['IOR'].default_value = 1.45
metal,shader = material(mirror_cube,'Metal - reflected crypto')
shader.inputs['Metallic'].default_value = 1
shader.inputs['Roughness'].default_value = .12
bpy.ops.mesh.primitive_plane_add(size=1.4,location=(.1,-1.2,1.1),rotation=(1.5707963,0,0))
cutout = bpy.context.object
cutout.name = 'Packed texture cutout'
mat,shader = material(cutout,'Cutout - packed alpha')
mask = bpy.data.images.new('Packed cutout mask',width=32,height=32,alpha=True,float_buffer=True)
mask.colorspace_settings.name = 'Non-Color'
mask.pixels.foreach_set([c for y in range(32) for x in range(32)
    for c in (1,1,1,float((x//8+y//8)%2))])
mask.pack()
tex = mat.node_tree.nodes.new('ShaderNodeTexImage')
tex.image = mask
tex.interpolation = 'Closest'
mat.node_tree.links.new(tex.outputs['Alpha'],shader.inputs['Alpha'])
bpy.ops.object.camera_add(location=(4,-7,4))
camera = bpy.context.object
camera.rotation_euler = (Vector((0,.6,1))-camera.location).to_track_quat('-Z','Y').to_euler()
camera.data.lens = 45
camera.data.dof.use_dof = True
camera.data.dof.focus_object = mirror_cube
camera.data.dof.aperture_fstop = 2.8
scene.camera = camera
scene.render.resolution_x = 384
scene.render.resolution_y = 256
scene.render.resolution_percentage = 100
scene.moonray_crypto.output_directory = '//renders/'
scene.moonray_crypto.threads = 2
scene.moonray_crypto.samples = 6
scene.moonray_crypto.reflected = True
scene.moonray_crypto.refracted = True
scene.moonray_crypto.motion_blur = True
scene.frame_end = 24
readme = bpy.data.texts.new('MoonRay Crypto - START HERE')
readme.write('MoonRay Crypto 0.2.0\n\nRender Properties > MoonRay Technical Passes > Render Frame.\n'
    'Includes packed alpha, glass, metal, camera DOF and an animated torus.\n'
    'The full add-on ZIP supplies its own runtime; leave the runtime preference blank.\n'
    'The scene uses scalar CPU because reflected/refracted crypto is enabled.\n'
    'Disable both optical families to try XPU under Runtime and Resources.\n'
    'Look for CryptomatteReflect / CryptomatteRefract and matching P, N, UV and Depth in the EXR.\n'
    'The preview is only an ID-color guide; load the separate EXR as raw data in compositing.\n'
    'Material Properties > MoonRay Crypto Surface controls optical continuation.\n')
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
