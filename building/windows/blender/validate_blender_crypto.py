# SPDX-License-Identifier: Apache-2.0
"""Run inside a factory-startup Blender, under the bounded-process helper."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

import bpy
from mathutils import Vector

parser = argparse.ArgumentParser()
parser.add_argument('--out', type=Path, required=True)
parser.add_argument('--runtime', type=Path, required=True)
args = parser.parse_args(sys.argv[sys.argv.index('--') + 1:])
out = args.out.resolve()
out.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import addon_utils
addon_utils.enable('moonray_crypto', default_set=True)
import moonray_crypto

scene = bpy.context.scene
for obj in list(scene.objects):
    bpy.data.objects.remove(obj, do_unlink=True)

def plane(name, z, size):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(-size,-size,z),(size,-size,z),(size,size,z),(-size,size,z)], [], [(0,1,2,3)])
    uv = mesh.uv_layers.new(name='UVMap')
    for i, value in enumerate(((0,0),(1,0),(1,1),(0,1))):
        uv.data[i].uv = value
    obj = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(obj)
    return obj

hero = plane('Hero', 0, 1)
back = plane('Background', -2, 2.5)
camera = bpy.data.objects.new('Camera', bpy.data.cameras.new('Camera'))
scene.collection.objects.link(camera)
camera.location = (0, 0, 5)
camera.data.lens = 50
camera.data.sensor_width = 36
scene.camera = camera
scene.render.resolution_x = 96
scene.render.resolution_y = 64
scene.render.resolution_percentage = 100
props = scene.moonray_crypto
props.output_directory = str(out)
props.samples = 4
props.threads = 2
props.keep_intermediates = True
prefs = bpy.context.preferences.addons['moonray_crypto'].preferences
prefs.runtime_directory = str(args.runtime.resolve())
def state():
    return dict(engine=scene.render.engine, filepath=scene.render.filepath, frame=scene.frame_current,
                image_format=scene.render.image_settings.file_format, compositor=scene.render.use_compositing,
                objects=[o.name for o in scene.objects], scenes=len(bpy.data.scenes))

original = state()
bpy.ops.wm.save_as_mainfile(filepath=str(out/'MoonRay_Crypto_Demo.blend'))
result = bpy.ops.moonray_crypto.render('EXEC_DEFAULT')
assert result == {'FINISHED'}, result
path = out/f'crypto.{bpy.context.view_layer.name}.0001.exr'
assert path.is_file(), 'No technical EXR was published'
after = state()
assert original == after, (original, after)
# Check the real Blender Render Result, not just the native intermediate.
scene.render.image_settings.file_format = 'OPEN_EXR'
scene.render.image_settings.color_depth = '32'
moonray_crypto._preview_image().save_render(str(out/'blender-preview.exr'), scene=scene)
scene.render.image_settings.file_format = original['image_format']

def render_case(name):
    props.filename = name
    before = state()
    assert bpy.ops.moonray_crypto.render('EXEC_DEFAULT') == {'FINISHED'}
    assert before == state(), name
    assert (out/f'{name}.ViewLayer.{scene.frame_current:04d}.exr').is_file(), name

# Existing output protection must not modify a completed EXR.
digest = hashlib.sha256(path.read_bytes()).hexdigest()
try:
    bpy.ops.moonray_crypto.render('EXEC_DEFAULT')
except RuntimeError as error:
    assert 'Output exists' in str(error), str(error)
else:
    raise AssertionError('Existing output was not protected')
assert digest == hashlib.sha256(path.read_bytes()).hexdigest()

# Two surfaces at depths 5 and 7, both contributing to the same pixel.
material = bpy.data.materials.new('Half opacity')
material.use_nodes = True
material.node_tree.nodes.get('Principled BSDF').inputs['Alpha'].default_value = .5
hero.data.materials.append(material)
props.opacity_mode = 'CONSTANT'
props.samples = 8
render_case('transparent')
props.positions = False
props.id_depth = 3
render_case('depth_only')
props.positions = True
props.id_depth = 6
props.opacity_mode = 'OPAQUE'
props.samples = 4

# Authored reference data is carried through, never silently fabricated.
for obj in (hero, back):
    for name, value in (('ref_P', (11,12,13)), ('ref_N', (0,1,0)), ('p0', (21,22,23))):
        attr = obj.data.attributes.new(name=name, type='FLOAT_VECTOR', domain='POINT')
        for item in attr.data:
            item.vector = value
props.reference_position = props.reference_normal = props.initial_position = True
render_case('reference')
props.reference_position = props.reference_normal = props.initial_position = False

# Render visibility, evaluated modifiers and collection instances.
hidden = plane('Hidden', 1, 1)
hidden.hide_render = True
collection = bpy.data.collections.new('Excluded Collection')
scene.collection.children.link(collection)
excluded = plane('Excluded', 2, 1)
scene.collection.objects.unlink(excluded)
collection.objects.link(excluded)
bpy.context.view_layer.layer_collection.children[collection.name].exclude = True
source_collection = bpy.data.collections.new('Instance Source')
source = plane('Instance Mesh', 0, .15)
scene.collection.objects.unlink(source)
source_collection.objects.link(source)
for name, location in (('Instance A', (-1.3,.5,0)), ('Instance B', (1.3,.5,0))):
    instance = bpy.data.objects.new(name, None)
    instance.instance_type = 'COLLECTION'
    instance.instance_collection = source_collection
    scene.collection.objects.link(instance)
    instance.location = location
modifier = hero.modifiers.new('Evaluated subdivisions', 'SUBSURF')
modifier.subdivision_type = 'SIMPLE'
modifier.levels = modifier.render_levels = 1
hero.scale.x = -1
camera.data.type = 'ORTHO'
camera.data.ortho_scale = 4
camera.data.shift_x = .1
camera.data.shift_y = .05
scene.render.pixel_aspect_x = 1.2
render_case('orthographic_instances')

# Animation must use evaluated transforms and leave the source frame unchanged.
camera.data.type = 'PERSP'
camera.data.shift_x = camera.data.shift_y = 0
scene.render.pixel_aspect_x = 1
hero.location.z = 0
hero.keyframe_insert(data_path='location', frame=1)
hero.location.z = 1
hero.keyframe_insert(data_path='location', frame=2)
scene.frame_set(1)
scene.frame_start, scene.frame_end = 1, 2
props.filename = 'animation'
before = state()
assert bpy.ops.moonray_crypto.render('EXEC_DEFAULT', animation=True) == {'FINISHED'}
assert before == state()
assert (out/'animation.ViewLayer.0002.exr').is_file()

# Explicit export failures/cancellation must leave no partial delivery.
from moonray_crypto.exporter import export
reject = out/'rejections'
reject.mkdir(exist_ok=True)
graph = bpy.context.evaluated_depsgraph_get()
try:
    export(scene, graph, reject, props, cancel=lambda: True)
except InterruptedError:
    pass
else:
    raise AssertionError('Export ignored cancellation')
props.opacity_mode = 'CONSTANT'
nodes = material.node_tree.nodes
texture = nodes.new('ShaderNodeTexNoise')
material.node_tree.links.new(texture.outputs['Fac'], nodes.get('Principled BSDF').inputs['Alpha'])
bpy.context.view_layer.update()
try:
    export(scene, bpy.context.evaluated_depsgraph_get(), reject, props)
except ValueError as error:
    assert 'Constant Opacity cannot read linked Alpha' in str(error), error
else:
    raise AssertionError('Textured opacity was silently ignored')
props.opacity_mode = 'OPAQUE'
props.reference_position = True
try:
    export(scene, bpy.context.evaluated_depsgraph_get(), reject, props)
except ValueError as error:
    assert 'ref_P' in str(error), error
else:
    raise AssertionError('Missing reference data was silently fabricated')

report = dict(passed=True, blender=bpy.app.version_string, preserved_scene=True, output=str(path),
              cases=['opaque', 'constant opacity', 'depth only / odd slot count', 'authored references',
                     'orthographic / shift / pixel aspect / reflection / modifiers / instances / visibility',
                     'animation', 'overwrite protection', 'cancellation', 'unsupported opacity', 'missing references'])
(out/'blender-validation.json').write_text(json.dumps(report, indent=2))
print(json.dumps(report), flush=True)
