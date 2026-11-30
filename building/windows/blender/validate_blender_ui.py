# SPDX-License-Identifier: Apache-2.0
"""Exercise installed ZIP code, asynchronous render UI cleanup and normal F12 path."""
import argparse
import json
from pathlib import Path
import sys
import time
import traceback

import bpy
import addon_utils

parser = argparse.ArgumentParser()
parser.add_argument('--addon-root', type=Path, required=True)
parser.add_argument('--demo', type=Path, required=True)
parser.add_argument('--out', type=Path, required=True)
args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
args.out = args.out.resolve()
args.out.mkdir(parents=True,exist_ok=True)
sys.path.insert(0,str(args.addon_root.resolve()))
addon_utils.enable('moonray_crypto',default_set=True)
import moonray_crypto
from moonray_crypto import runner
bpy.ops.wm.open_mainfile(filepath=str(args.demo.resolve()),load_ui=False,use_scripts=False)
scene = bpy.context.scene
props = scene.moonray_crypto
props.output_directory = str(args.out)
props.filename = 'gui'
props.keep_intermediates = False
bpy.context.preferences.addons['moonray_crypto'].preferences.runtime_directory = ''
assert runner.runtime_path() == args.addon_root.resolve()/'moonray_crypto/runtime'
bpy.context.preferences.view.render_display_type = 'WINDOW'
original = (scene.render.engine,scene.render.filepath,scene.frame_current,len(bpy.data.scenes),scene.name)
started = time.monotonic()
launched = False

def finish(error=None):
    report = dict(passed=error is None, error=error, blender=bpy.app.version_string,
                  checks=['bundled runtime discovery','asynchronous render button','temporary scene cleanup',
                          'original scene preserved','preview retained','intermediates cleaned',
                          'normal render engine / F12 equivalent','worker cancellation'])
    (args.out/'ui-validation.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report),flush=True)
    bpy.ops.wm.quit_blender()

def tick():
    global launched
    try:
        if time.monotonic()-started > 90:
            raise TimeoutError('UI render did not finish')
        if not launched:
            launched = True
            assert bpy.ops.moonray_crypto.render('EXEC_DEFAULT') == {'FINISHED'}
            return .5
        if bpy.app.is_job_running('RENDER') or moonray_crypto._temporary_scenes:
            return .2
        assert original == (scene.render.engine,scene.render.filepath,scene.frame_current,len(bpy.data.scenes),bpy.context.scene.name)
        image = moonray_crypto._preview_image()
        assert image and image.has_data and max(image.pixels[:]) > 0
        assert (args.out/'gui.ViewLayer.0001.exr').exists()
        assert not list((args.out/'.moonray_jobs').rglob('raw.exr'))
        assert not list((args.out/'.moonray_jobs').rglob('scene.rdla'))
        assert not list((args.out/'.moonray_jobs').rglob('textures'))
        assert not list((args.out/'.moonray_jobs').rglob('aperture.pgm'))
        assert not list((args.out/'.moonray_jobs').rglob('retain_*.exr'))
        scene.render.engine = moonray_crypto.ENGINE
        props.filename = 'normal_f12'
        assert bpy.ops.render.render('EXEC_DEFAULT') == {'FINISHED'}
        scene.render.image_settings.file_format = 'OPEN_EXR'
        bpy.data.images['Render Result'].save_render(str(args.out/'normal_f12_preview.exr'),scene=scene)
        assert (args.out/'normal_f12.ViewLayer.0001.exr').exists()
        props.filename = 'cancelled'
        props.samples = 64
        props.motion_blur = False

        class CancelEngine:
            def __init__(self):
                self.render_started = None
            def test_break(self):
                return self.render_started is not None and time.monotonic()-self.render_started > .25
            def update_stats(self,title,status):
                if status.startswith('Rendering') and self.render_started is None:
                    self.render_started = time.monotonic()
            def update_progress(self,value):
                pass
        try:
            runner.render(CancelEngine(),scene,bpy.context.evaluated_depsgraph_get())
        except InterruptedError:
            pass
        else:
            raise AssertionError('Worker ignored cancellation')
        assert not (args.out/'cancelled.ViewLayer.0001.exr').exists()
        finish()
    except Exception:
        finish(traceback.format_exc())
    return None

bpy.app.timers.register(tick,first_interval=1)
