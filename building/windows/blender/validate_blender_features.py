# SPDX-License-Identifier: Apache-2.0
"""Small real-render regressions for camera effects, optics and device modes."""
import argparse
import json
import math
from pathlib import Path
import sys

import addon_utils
import bpy

parser = argparse.ArgumentParser()
parser.add_argument('--out',type=Path,required=True)
parser.add_argument('--runtime',type=Path,required=True)
args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
out = args.out.resolve()
out.mkdir(parents=True,exist_ok=True)
sys.path.insert(0,str(Path(__file__).resolve().parent))
addon_utils.enable('moonray_crypto',default_set=True)
import moonray_crypto
scene = bpy.context.scene
for obj in list(scene.objects):
    bpy.data.objects.remove(obj,do_unlink=True)
bpy.context.preferences.addons['moonray_crypto'].preferences.runtime_directory = str(args.runtime.resolve())

def plane(name,z,size):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(-size,-size,0),(size,-size,0),(size,size,0),(-size,size,0)],[],[(0,1,2,3)])
    layer = mesh.uv_layers.new()
    for i,uv in enumerate(((0,0),(1,0),(1,1),(0,1))):
        layer.data[i].uv = uv
    obj = bpy.data.objects.new(name,mesh)
    scene.collection.objects.link(obj)
    obj.location.z = z
    return obj

hero = plane('Hero',0,.3)
back = plane('Background',-2,10)
camera = bpy.data.objects.new('Camera',bpy.data.cameras.new('Camera'))
scene.collection.objects.link(camera)
camera.location = (0,0,5)
scene.camera = camera
scene.render.resolution_x,scene.render.resolution_y = 128,96
scene.render.resolution_percentage = 100
props = scene.moonray_crypto
props.output_directory = str(out)
props.keep_intermediates = True
props.threads = 2
props.samples = 8
props.id_depth = 4
checks = []

def render(name):
    props.filename = name
    before = (scene.frame_current,scene.frame_subframe,scene.render.engine,len(bpy.data.scenes),list(hero.location))
    assert bpy.ops.moonray_crypto.render('EXEC_DEFAULT') == {'FINISHED'}
    assert (out/f'{name}.ViewLayer.{scene.frame_current:04d}.exr').exists(), name
    after = (scene.frame_current,scene.frame_subframe,scene.render.engine,len(bpy.data.scenes),list(hero.location))
    assert before == after, (name,before,after)
    checks.append(name)

render('sharp')
camera.data.dof.use_dof = True
camera.data.dof.focus_object = back
camera.data.dof.aperture_fstop = .1
render('dof')
camera.data.dof.aperture_blades = 6
camera.data.dof.aperture_rotation = .2
camera.data.dof.aperture_ratio = 2
render('anamorphic')
camera.data.dof.use_dof = False
hero.location.x = -1
hero.keyframe_insert(data_path='location',frame=4)
hero.location.x = 1
hero.keyframe_insert(data_path='location',frame=6)
scene.frame_set(5)
props.motion_blur = True
props.shutter = 1
render('object_motion')
camera.location.x = -1
camera.keyframe_insert(data_path='location',frame=4)
camera.location.x = 1
camera.keyframe_insert(data_path='location',frame=6)
scene.frame_set(5)
render('camera_motion')
camera.animation_data_clear()
camera.location.x = 0
hero.animation_data_clear()
hero.location.x = 0
hero.shape_key_add(name='Basis')
shape = hero.shape_key_add(name='Deformation')
for vertex in shape.data:
    vertex.co.x += 1
    vertex.co.z += vertex.co.y
shape.value = 0
shape.keyframe_insert(data_path='value',frame=4)
shape.value = 1
shape.keyframe_insert(data_path='value',frame=6)
scene.frame_set(5)
render('deformation_motion')
props.motion_blur = False
hero.shape_key_clear()
props.execution_mode = 'xpu'
render('xpu')
props.execution_mode = 'vectorized'
scene.frame_set(1)
material = bpy.data.materials.new('Technical material')
material.use_nodes = True
hero.data.materials.append(material)
nodes = material.node_tree.nodes
links = material.node_tree.links
principled = nodes.get('Principled BSDF')
output = nodes.get('Material Output')
image = bpy.data.images.new('Alpha mask',width=32,height=16,alpha=True,float_buffer=True)
image.colorspace_settings.name = 'Non-Color'
image.pixels.foreach_set([c for y in range(16) for x in range(32) for c in (.25 if x<16 else .75,)*3+(0. if x<16 else 1.,)])
tex = nodes.new('ShaderNodeTexImage')
tex.image = image
tex.interpolation = 'Closest'
links.new(tex.outputs['Alpha'],principled.inputs['Alpha'])
props.opacity_mode = 'MATERIAL'
render('generated_alpha')
mapping = nodes.new('ShaderNodeMapping')
uv = nodes.new('ShaderNodeUVMap')
uv.uv_map = hero.data.uv_layers[0].name
links.new(uv.outputs['UV'],mapping.inputs['Vector'])
links.new(mapping.outputs['Vector'],tex.inputs['Vector'])
mapping.inputs['Scale'].default_value = (2,1,1)
render('mapped_alpha')
mapping.inputs['Scale'].default_value = (1,1,1)
image.filepath_raw = str(out/'packed mask.png')
image.file_format = 'PNG'
image.save()
packed = bpy.data.images.load(image.filepath_raw,check_existing=False)
packed.colorspace_settings.name = 'Non-Color'
packed.pack()
tex.image = packed
render('packed_alpha')
packed.colorspace_settings.name = 'sRGB'
links.new(tex.outputs['Color'],principled.inputs['Alpha'])
render('color_alpha')
links.remove(principled.inputs['Alpha'].links[0])
transparent = nodes.new('ShaderNodeBsdfTransparent')
mix = nodes.new('ShaderNodeMixShader')
links.new(tex.outputs['Alpha'],mix.inputs[0])
links.new(transparent.outputs[0],mix.inputs[1])
links.new(principled.outputs[0],mix.inputs[2])
links.new(mix.outputs[0],output.inputs['Surface'])
render('transparent_mix')

# Two UDIM tiles span the hero UVs; the left tile is transparent, right opaque.
for tile,alpha in ((1001,0.),(1002,1.)):
    tile_image = bpy.data.images.new(f'Tile {tile}',width=8,height=8,alpha=True,float_buffer=True)
    tile_image.colorspace_settings.name = 'Non-Color'
    tile_image.pixels.foreach_set([c for _ in range(64) for c in (.5,.5,.5,alpha)])
    tile_image.file_format = 'PNG'
    tile_image.filepath_raw = str(out/f'udim.{tile}.png')
    tile_image.save()
udim = bpy.data.images.load(str(out/'udim.1001.png'),check_existing=False)
udim.source = 'TILED'
udim.filepath = str(out/'udim.<UDIM>.png')
if not udim.tiles.get(1002):
    udim.tiles.new(1002)
udim.colorspace_settings.name = 'Non-Color'
tex.image = udim
mapping.inputs['Scale'].default_value = (2,1,1)
render('udim_alpha')
udim.colorspace_settings.name = 'sRGB'
links.new(tex.outputs['Color'],mix.inputs[0])
render('udim_color')
links.new(tex.outputs['Alpha'],mix.inputs[0])
mapping.inputs['Scale'].default_value = (1,1,1)
for frame,alpha in ((1,0.),(2,1.)):
    seq = bpy.data.images.new(f'Sequence {frame}',width=8,height=8,alpha=True,float_buffer=True)
    seq.colorspace_settings.name = 'Non-Color'
    seq.pixels.foreach_set([c for _ in range(64) for c in (.5,.5,.5,alpha)])
    seq.file_format = 'PNG'
    seq.filepath_raw = str(out/f'seq{frame:04d}.png')
    seq.save()
sequence = bpy.data.images.load(str(out/'seq0001.png'),check_existing=False)
sequence.source = 'SEQUENCE'
sequence.colorspace_settings.name = 'Non-Color'
tex.image = sequence
tex.image_user.frame_duration = 2
tex.image_user.frame_start = 1
tex.image_user.use_auto_refresh = True
render('sequence_alpha')
scene.frame_set(2)
render('sequence_alpha')
sequence.colorspace_settings.name = 'sRGB'
links.new(tex.outputs['Color'],mix.inputs[0])
render('sequence_color')
scene.frame_set(1)
render('sequence_color')
glass = nodes.new('ShaderNodeBsdfGlass')
glass.inputs['Roughness'].default_value = 0
glass.inputs['IOR'].default_value = 1.45
links.new(glass.outputs[0],output.inputs['Surface'])
props.refracted = True
render('glass')
props.positions = False
render('glass_depth_only')
props.positions = True
props.refracted = False
props.reflected = True
links.new(principled.outputs[0],output.inputs['Surface'])
principled.inputs['Metallic'].default_value = 1
principled.inputs['Roughness'].default_value = .05
hero.rotation_euler.y = math.pi/4
reflected_target = plane('Reflected Target',0,2)
reflected_target.rotation_euler.y = -math.pi/2
reflected_target.location.x = 2
render('reflection')
material.moonray_crypto.optical_role = 'SURFACE'
render('reflection_surface')
material.moonray_crypto.optical_role = 'REFLECT'
normal = nodes.new('ShaderNodeNormalMap')
normal.inputs['Color'].default_value = (.6,.5,.99,1)
normal.inputs['Strength'].default_value = 1
links.new(normal.outputs['Normal'],principled.inputs['Normal'])
render('normal_reflection')

# Deliberately unsupported geometry effects must fail before native launch.
props.filename = 'unsupported_displacement'
displacement = nodes.new('ShaderNodeDisplacement')
links.new(displacement.outputs[0],output.inputs['Displacement'])
before = len(bpy.data.scenes)
rejection = out/'rejected-displacement'
rejection.mkdir(exist_ok=True)
from moonray_crypto.exporter import export
try:
    export(scene,bpy.context.evaluated_depsgraph_get(),rejection,props)
except ValueError as error:
    assert 'Displacement' in str(error), error
else:
    raise AssertionError('Shader displacement was silently ignored')
assert len(bpy.data.scenes)==before
assert not (out/'unsupported_displacement.ViewLayer.0001.exr').exists()
(out/'feature-validation.json').write_text(json.dumps(dict(passed=True,blender=bpy.app.version_string,cases=checks),indent=2))
print(json.dumps(dict(passed=True,cases=checks)),flush=True)
