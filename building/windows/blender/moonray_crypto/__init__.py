# SPDX-License-Identifier: GPL-3.0-or-later
"""MoonRay technical Cryptomatte passes for Blender."""
bl_info = {
    'name': 'MoonRay Crypto', 'author': 'Thomas Bignolas / OpenMoonRay integration contributors',
    'version': (0, 2, 0), 'blender': (4, 5, 0), 'location': 'Properties > Render > MoonRay Technical Passes',
    'description': 'Render Cryptomatte, per-ID depth, position, normals and UVs with native MoonRay',
    'category': 'Render',
}

import os
from pathlib import Path
import traceback
import uuid

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty, StringProperty
from bpy.app.handlers import persistent

ENGINE = 'MOONRAY_CRYPTO'
_temporary_scenes = {}
_completed_jobs = {}
_output_path_options = {'OUTPUT_PATH'}
if bpy.app.version >= (5, 2, 0):
    _output_path_options.add('PATH_SUPPORTS_BLEND_RELATIVE')


def _preview_image():
    return next((im for im in bpy.data.images if im.get('moonray_crypto_preview')), None)


def _show_preview(image):
    # The native render window already exists for an invoked Blender render.
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'IMAGE_EDITOR' and (area.spaces.active.image is None or
                    area.spaces.active.image.type == 'RENDER_RESULT' or
                    area.spaces.active.image.get('moonray_crypto_preview')):
                area.spaces.active.image = image


class MoonRayCryptoPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__
    runtime_directory: StringProperty(name='MoonRay Runtime', subtype='DIR_PATH',
        description='Standalone Windows runtime folder, or a portable bundle containing worker/bin/moonray.exe')

    def draw(self, context):
        self.layout.prop(self, 'runtime_directory')
        self.layout.label(text='Leave empty to use the runtime bundled with the full add-on ZIP.')
        self.layout.label(text='Native Windows runtime required. No Houdini or renderer license needed.')
        self.layout.label(text='The renderer runs separately; Blender does not load MoonRay DLLs.')


class MoonRayCryptoSettings(bpy.types.PropertyGroup):
    output_directory: StringProperty(name='Output Directory', subtype='DIR_PATH', default='//moonray_crypto/',
        options=_output_path_options)
    filename: StringProperty(name='Filename Prefix', default='crypto')
    overwrite: BoolProperty(name='Overwrite Existing EXRs', default=False)
    samples: IntProperty(name='Samples per Axis', default=4, min=1, max=64,
        description='Squared: 4 = 16 samples per pixel. Increase for smoother edges and transparency coverage')
    id_depth: IntProperty(name='IDs per Pixel', default=6, min=1, max=32,
        description='Maximum object/instance entries per pixel. This is a coverage-slot count, not spatial depth')
    positions: BoolProperty(name='Crypto Position (P)', default=True,
        description='Native per-ID positions in camera space. Camera-to-world matrix is stored in the EXR header')
    depth: BoolProperty(name='Crypto Depth', default=True,
        description='Axial reference-camera depth (-P.z) per ID; optical hits behind the camera may be negative. A stores coverage')
    normals: BoolProperty(name='Crypto Normal (N)', default=True, description='Signed shading normals in camera space')
    uv: BoolProperty(name='Crypto UV', default=True, description='Active UV map; unwrapped coordinates, no display transform')
    fragment_stats: BoolProperty(name='Fragment Statistics (CryptoS)', default=True,
        description='Native presence-depth and fragment-sample counts. Presence-depth is not geometric depth')
    reference_position: BoolProperty(name='Reference Position (ref_P)', default=False,
        description='Requires an authored FLOAT_VECTOR attribute named ref_P on every exported mesh')
    reference_normal: BoolProperty(name='Reference Normal (ref_N)', default=False,
        description='Requires an authored FLOAT_VECTOR attribute named ref_N on every exported mesh')
    initial_position: BoolProperty(name='Initial Position (p0)', default=False,
        description='Requires an authored FLOAT_VECTOR attribute named p0 containing world-space initial positions')
    instance_ids: BoolProperty(name='Separate Instance IDs', default=True,
        description='Use instancer name and persistent instance ID. Disable to group instances by source object')
    opacity_mode: EnumProperty(name='Surfaces', items=[
        ('MATERIAL', 'Material Opacity and Optics', 'Read supported Blender alpha, textures, transparent mixes, glass and metallic/glossy surfaces'),
        ('OPAQUE', 'Opaque Geometry', 'Render first surfaces; ignore material shading, textures and transparency'),
        ('CONSTANT', 'Constant Opacity', 'Read unlinked Principled Alpha; unsupported opacity/transmission gives an explicit error')],
        default='MATERIAL')
    threads: IntProperty(name='CPU Threads', min=1, max=256, default=4)
    memory_gb: FloatProperty(name='Job Memory Limit (GB)', min=1, max=512, default=8)
    free_memory_gb: FloatProperty(name='Keep RAM Free (GB)', min=1, max=128, default=6)
    timeout_minutes: IntProperty(name='Timeout (minutes)', min=1, max=1440, default=60)
    keep_intermediates: BoolProperty(name='Keep Exported Scene / Raw EXRs', default=False,
        description='Keep large intermediate files for debugging. Failed jobs and small diagnostic logs are always retained')
    use_dof: BoolProperty(name='Use Camera Depth of Field', default=True,
        description='Respect camera DOF enable, focus object/distance, f-stop, blades, rotation and aperture ratio')
    motion_blur: BoolProperty(name='Motion Blur', default=False,
        description='Sample evaluated camera/object transforms and mesh deformation at shutter endpoints')
    shutter: FloatProperty(name='Shutter (frames)', default=.5, min=.001, max=2)
    shutter_position: EnumProperty(name='Shutter Position', items=[('CENTER','Centered',''),
        ('START','Start on Frame',''),('END','End on Frame','')], default='CENTER')
    execution_mode: EnumProperty(name='Device', items=[('vectorized','CPU','Native vectorized CPU rendering'),
        ('xpu','XPU: CPU + NVIDIA GPU','Native MoonRay XPU; requires a compatible NVIDIA driver and GPU')], default='vectorized')
    reflected: BoolProperty(name='Reflected Crypto', default=False)
    refracted: BoolProperty(name='Refracted Crypto', default=False)
    max_bounces: IntProperty(name='Optical Path Bounces', default=8, min=1, max=64)


class MoonRayCryptoEngine(bpy.types.RenderEngine):
    bl_idname = ENGINE
    bl_label = 'MoonRay Crypto'
    bl_use_preview = False
    bl_use_postprocess = False

    def render(self, depsgraph):
        from .runner import render
        try:
            render(self, depsgraph.scene_eval, depsgraph)
        except InterruptedError:
            self.update_stats('MoonRay Crypto', 'Cancelled; no partial EXR published')
        except Exception as error:
            traceback.print_exc()
            self.error_set(str(error))
            self.report({'ERROR'}, str(error))


class MoonRayCryptoMaterial(bpy.types.PropertyGroup):
    optical_role: EnumProperty(name='Optical Role',items=[
        ('AUTO','Automatic','Glass/transmission follows refraction; metallic/glossy surfaces follow reflection'),
        ('SURFACE','Record This Surface','Stop optical crypto paths at this material'),
        ('REFLECT','Follow Reflection','Trace through this specular surface in the reflected crypto family'),
        ('REFRACT','Follow Refraction','Trace through this material in the refracted crypto family'),
        ('BOTH','Follow Both','Continue both reflected and refracted crypto paths')],default='AUTO')
    thin: BoolProperty(name='Thin Surface',default=False,description='Treat optical material as thin geometry rather than a solid dielectric')


class MATERIAL_PT_moonray_crypto(bpy.types.Panel):
    bl_label = 'MoonRay Crypto Surface'
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'material'

    @classmethod
    def poll(cls,context):
        return context.material is not None

    def draw(self,context):
        self.layout.prop(context.material.moonray_crypto,'optical_role')
        self.layout.prop(context.material.moonray_crypto,'thin')
        self.layout.label(text='Used by Material Opacity and Optics mode.')


def _remove_temp(scene):
    name = scene.name
    if _temporary_scenes.get(name) == scene:
        job = _completed_jobs.pop(name, None)
        try:
            if job:
                previous = _preview_image()
                image = bpy.data.images.load(job['preview'], check_existing=False)
                image.name = 'MoonRay Crypto Preview'
                image['moonray_crypto_preview'] = True
                image['moonray_crypto_output'] = job['output']
                image.pack()
                if not bpy.app.background:
                    _show_preview(image)
                if previous:
                    bpy.data.images.remove(previous)
        except Exception:
            # An optional preview must not leave a temporary scene behind or
            # turn a successfully published technical EXR into a failed render.
            traceback.print_exc()
        finally:
            _temporary_scenes.pop(name)
            bpy.data.scenes.remove(scene)


@persistent
def _render_finished(scene, *args):
    if scene.name not in _temporary_scenes:
        return

    def cleanup():
        if bpy.app.is_job_running('RENDER'):
            return .1
        if scene.name in _temporary_scenes:
            _remove_temp(scene)
        return None

    if not bpy.app.background:
        bpy.app.timers.register(cleanup, first_interval=.1)


class MOONRAYCRYPTO_OT_render(bpy.types.Operator):
    bl_idname = 'moonray_crypto.render'
    bl_label = 'Render Technical Passes'
    bl_description = 'Render the active view layer through an isolated scene copy; preserve the main renderer and output settings'
    animation: BoolProperty(default=False, options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return context.scene is not None and not bpy.app.is_job_running('RENDER')

    def execute(self, context):
        from .runner import runtime_path, output_path
        try:
            runtime_path()
            if not context.scene.camera:
                raise ValueError('Set an active camera first.')
            output = output_path(context.scene, context.view_layer.name)
            if output.exists() and not context.scene.moonray_crypto.overwrite and not self.animation:
                raise ValueError('Output exists. Choose another name or enable Overwrite: ' + str(output))
            scene = context.scene.copy()
            scene.name = '.MoonRayCrypto_' + uuid.uuid4().hex[:10]
            _temporary_scenes[scene.name] = scene
            scene.render.engine = ENGINE
            scene.render.use_compositing = False
            scene.render.use_sequencer = False
            for layer in scene.view_layers:
                layer.use = layer.name == context.view_layer.name
            # Blender writes its own preview during animation. Keep that away
            # from the user's beauty output; the native EXR is the deliverable.
            preview_dir = output.parent / '.moonray_jobs' / scene.name
            preview_dir.mkdir(parents=True, exist_ok=True)
            scene.render.filepath = str(preview_dir / 'preview_')
            scene.render.image_settings.file_format = 'PNG'
            scene.render.image_settings.color_mode = 'RGBA'
            scene.render.image_settings.color_depth = '8'
            if bpy.app.background:
                try:
                    bpy.ops.render.render('EXEC_DEFAULT', animation=self.animation, scene=scene.name, layer=context.view_layer.name)
                finally:
                    _remove_temp(scene)
                    scene = None
            else:
                result = bpy.ops.render.render('INVOKE_DEFAULT', animation=self.animation, scene=scene.name,
                                              layer=context.view_layer.name)
                if 'CANCELLED' in result:
                    _remove_temp(scene)
                    return {'CANCELLED'}
        except Exception as error:
            # Only dispose of scene copies created by this invocation.
            if 'scene' in locals() and scene is not None and scene.name in _temporary_scenes and not bpy.app.is_job_running('RENDER'):
                _remove_temp(scene)
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        return {'FINISHED'}


class MOONRAYCRYPTO_OT_open_output(bpy.types.Operator):
    bl_idname = 'moonray_crypto.open_output'
    bl_label = 'Open Output Folder'

    def execute(self, context):
        from .runner import output_path
        try:
            path = output_path(context.scene, context.view_layer.name).parent
            if not path.is_dir():
                raise ValueError('The output folder does not exist yet.')
            os.startfile(path)
        except Exception as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        return {'FINISHED'}


class MOONRAYCRYPTO_OT_show_preview(bpy.types.Operator):
    bl_idname = 'moonray_crypto.show_preview'
    bl_label = 'Show Last Preview'

    @classmethod
    def poll(cls, context):
        return _preview_image() is not None and not bpy.app.is_job_running('RENDER')

    def execute(self, context):
        bpy.ops.render.view_show('INVOKE_DEFAULT')
        _show_preview(_preview_image())
        return {'FINISHED'}


class RENDER_PT_moonray_crypto(bpy.types.Panel):
    bl_label = 'MoonRay Technical Passes'
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'render'

    def draw(self, context):
        layout = self.layout
        props = context.scene.moonray_crypto
        layout.use_property_split = True
        row = layout.row(align=True)
        row.operator('moonray_crypto.render', text='Render Frame', icon='RENDER_STILL')
        row.operator('moonray_crypto.render', text='Render Animation', icon='RENDER_ANIMATION').animation = True
        layout.label(text='Active camera and view layer. Main render setup is preserved.')
        layout.prop(props, 'output_directory')
        layout.prop(props, 'filename')
        layout.prop(props, 'overwrite')
        layout.operator('moonray_crypto.open_output', icon='FILE_FOLDER')
        layout.operator('moonray_crypto.show_preview', icon='IMAGE_DATA')
        layout.prop(context.scene.render, 'resolution_x')
        layout.prop(context.scene.render, 'resolution_y')
        layout.prop(context.scene.render, 'resolution_percentage')
        layout.prop(props, 'samples')
        layout.label(text=f'{props.samples ** 2} samples per pixel')
        layout.prop(props, 'id_depth')
        layout.prop(props, 'opacity_mode')
        layout.prop(props, 'instance_ids')
        box = layout.box()
        box.label(text='Cryptomatte IDs / coverage always included')
        for name in ('depth', 'positions', 'normals', 'uv', 'fragment_stats'):
            box.prop(props, name)
        box.label(text='P / N: reference camera space. Depth: -P.z.')
        box.prop(props, 'reflected')
        box.prop(props, 'refracted')
        if props.reflected or props.refracted:
            box.prop(props, 'max_bounces')
            box.label(text='Optical crypto uses native scalar CPU mode.')
        layout.prop(props, 'use_dof')
        layout.prop(props, 'motion_blur')
        if props.motion_blur:
            layout.prop(props, 'shutter')
            layout.prop(props, 'shutter_position')


class RENDER_PT_moonray_crypto_reference(bpy.types.Panel):
    bl_label = 'Authored Reference Data'
    bl_parent_id = 'RENDER_PT_moonray_crypto'
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'render'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        for name in ('reference_position', 'reference_normal', 'initial_position'):
            self.layout.prop(context.scene.moonray_crypto, name)
        self.layout.label(text='Requires matching named vector attributes on all meshes.')


class RENDER_PT_moonray_crypto_runtime(bpy.types.Panel):
    bl_label = 'Runtime and Resources'
    bl_parent_id = 'RENDER_PT_moonray_crypto'
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'render'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        addon = context.preferences.addons.get(__package__)
        if addon:
            self.layout.prop(addon.preferences, 'runtime_directory')
            self.layout.label(text='Empty uses the bundled runtime.')
        for name in ('execution_mode', 'threads', 'memory_gb', 'free_memory_gb', 'timeout_minutes', 'keep_intermediates'):
            self.layout.prop(context.scene.moonray_crypto, name)
        self.layout.label(text='At least one available logical CPU remains free.')


CLASSES = (MoonRayCryptoPreferences, MoonRayCryptoSettings, MoonRayCryptoMaterial, MATERIAL_PT_moonray_crypto, MoonRayCryptoEngine, MOONRAYCRYPTO_OT_render,
           MOONRAYCRYPTO_OT_open_output, MOONRAYCRYPTO_OT_show_preview, RENDER_PT_moonray_crypto, RENDER_PT_moonray_crypto_reference,
           RENDER_PT_moonray_crypto_runtime)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.moonray_crypto = PointerProperty(type=MoonRayCryptoSettings)
    bpy.types.Material.moonray_crypto = PointerProperty(type=MoonRayCryptoMaterial)
    bpy.app.handlers.render_complete.append(_render_finished)
    bpy.app.handlers.render_cancel.append(_render_finished)


def unregister():
    for handlers in (bpy.app.handlers.render_complete, bpy.app.handlers.render_cancel):
        if _render_finished in handlers:
            handlers.remove(_render_finished)
    del bpy.types.Scene.moonray_crypto
    del bpy.types.Material.moonray_crypto
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
