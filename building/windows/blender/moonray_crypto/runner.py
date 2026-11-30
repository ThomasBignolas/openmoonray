# SPDX-License-Identifier: GPL-3.0-or-later
"""Isolate native DLLs, poll cancellation, and publish only complete EXRs."""
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid

import bpy


def runtime_path():
    addon = bpy.context.preferences.addons.get(__package__)
    value = addon.preferences.runtime_directory if addon else ''
    value = value or os.environ.get('MOONRAY_CRYPTO_RUNTIME', '')
    bundled = Path(__file__).resolve().parent/'runtime'
    if not value and (bundled/'bin/moonray.exe').is_file():
        value = str(bundled)
    if not value:
        raise ValueError('Choose the MoonRay runtime folder in Preferences > Add-ons > MoonRay Crypto.')
    path = Path(bpy.path.abspath(value)).resolve()
    if (path/'worker/bin/moonray.exe').is_file():
        path /= 'worker'
    for name in ('bin/moonray.exe', 'python/python.exe', 'rdl2dso/RdlMeshGeometry.dll',
                 'rdl2dso/DwaEmissiveMaterial.dll'):
        if not (path/name).is_file():
            raise ValueError('Incomplete MoonRay runtime: ' + str(path/name))
    return path


def environment(runtime, threads, folder):
    env = dict(os.environ)
    for name in ('PYTHONPATH', 'PYTHONHOME', 'PXR_PLUGINPATH_NAME', 'HOUDINI_PATH', 'HOUDINI_PACKAGE_DIR',
                 'RDL2_DSO_PATH', 'MOONRAY_CLASS_PATH', 'OCIO', 'ARRAS_SESSION_PATH', 'LD_LIBRARY_PATH'):
        env.pop(name, None)
    env.update(PATH=os.pathsep.join(str(runtime / p) for p in ('bin', 'lib', 'python', 'python/DLLs')) +
               os.pathsep + os.pathsep.join((os.environ.get('SystemRoot', 'C:/Windows') + '/System32',
                                            os.environ.get('SystemRoot', 'C:/Windows'))),
               PYTHONHOME=str(runtime/'python'), PYTHONNOUSERSITE='1', RDL2_DSO_PATH=str(runtime/'rdl2dso'),
               MOONRAY_CLASS_PATH=str(runtime/'coredata'), REZ_MOONRAY_ROOT=str(runtime),
               MOONRAY_CRYPTO_THREADS=str(threads), TEMP=str(folder), TMP=str(folder), TMPDIR=str(folder))
    return env


def output_path(scene, view_layer):
    props = scene.moonray_crypto
    if props.output_directory.startswith('//') and not bpy.data.filepath:
        raise ValueError('Save the .blend first, or choose an absolute output directory.')
    folder = Path(bpy.path.abspath(props.output_directory)).resolve()
    prefix = re.sub(r'[^\w.-]+', '_', props.filename.strip(), flags=re.UNICODE).strip('.')
    layer = re.sub(r'[^\w.-]+', '_', view_layer, flags=re.UNICODE)
    if not prefix:
        raise ValueError('Enter an output filename prefix.')
    return folder / f'{prefix}.{layer}.{scene.frame_current:04d}.exr'


def render(engine, scene, depsgraph):
    from .exporter import export
    runtime = runtime_path()
    props = scene.moonray_crypto
    target = output_path(scene, depsgraph.view_layer.name)
    if target.exists() and not props.overwrite:
        raise ValueError('Output already exists. Choose another name or enable Overwrite: ' + str(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    folder = target.parent / '.moonray_jobs' / uuid.uuid4().hex
    folder.mkdir(parents=True)
    engine.update_stats('MoonRay Crypto', 'Exporting evaluated geometry')
    engine.update_progress(.02)
    from .motion import capture
    motion = capture(engine, depsgraph, props.motion_blur, props.shutter, props.shutter_position)
    scene = depsgraph.scene_eval
    props = scene.moonray_crypto
    info = export(scene, depsgraph, folder, props, engine.test_break, motion=motion)
    threads = min(max(1, props.threads), max(1, (os.cpu_count() or 2) - 1))
    here = Path(__file__).resolve().parent
    command = [str(runtime/'python/python.exe'), str(here/'run_bounded.py'),
               '--threads', str(threads), '--memory-gb', str(props.memory_gb), '--min-free-gb', str(props.free_memory_gb),
               '--timeout', str(props.timeout_minutes * 60), '--log', str(folder/'worker.log'),
               '--report', str(folder/'resources.json'), '--', str(runtime/'python/python.exe'),
               str(here/'run_job.py'), '--job', str(folder), '--runtime', str(runtime), '--threads', str(threads)]
    process = None
    started = time.monotonic()
    try:
        with (folder/'launcher.log').open('w', encoding='utf-8') as log:
            process = subprocess.Popen(command, cwd=folder, env=environment(runtime, threads, folder),
                stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        while process.poll() is None:
            if engine.test_break():
                raise InterruptedError('MoonRay render cancelled.')
            engine.update_stats('MoonRay Crypto', f'Rendering / packaging technical passes ({time.monotonic() - started:.0f}s)')
            time.sleep(.1)
        result_path = folder/'result.json'
        result = json.loads(result_path.read_text(encoding='utf-8')) if result_path.is_file() else {}
        if process.returncode or not result.get('passed'):
            resources = json.loads((folder/'resources.json').read_text()) if (folder/'resources.json').is_file() else {}
            message = result.get('error') or resources.get('status') or 'Launch failed'
            raise RuntimeError(message + '\nLogs: ' + str(folder))
        if engine.test_break():
            raise InterruptedError('MoonRay render cancelled.')
        engine.update_progress(.95)
        temporary = folder/'technical.exr'
        if props.overwrite:
            os.replace(temporary, target)
        else:
            # Windows rename fails if a destination appeared during rendering.
            os.rename(temporary, target)
        info.update(output=str(target), runtime=str(runtime), seconds=round(time.monotonic() - started, 3),
                    report=str(folder/'result.json'))
        (folder/'delivery.json').write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding='utf-8')
        preview = engine.begin_result(0, 0, info['width'], info['height'])
        try:
            preview.layers[0].load_from_file(str(folder/'blender-preview.exr'))
        finally:
            engine.end_result(preview)
        engine.update_progress(1.)
        engine.update_stats('MoonRay Crypto', 'Saved ' + str(target))
        for warning in info['warnings']:
            print('MoonRay Crypto:', warning)
        print('MoonRay Crypto EXR:', target, flush=True)
        from . import _completed_jobs, _temporary_scenes
        if scene.name in _temporary_scenes:
            _completed_jobs[scene.name] = dict(preview=str(folder/'flat-preview.exr'), output=str(target))
        if not props.keep_intermediates:
            # Only remove known scratch files from this newly created job.
            for name in ('scene.rdla', 'raw.exr', 'preview.exr', 'blender-preview.exr', 'discard_beauty.exr', 'aperture.pgm'):
                (folder/name).unlink(missing_ok=True)
            for path in folder.glob('retain_*.exr'):
                path.unlink()
            textures = (folder/'textures').resolve()
            if textures.parent != folder.resolve():
                raise RuntimeError('Texture scratch directory escaped its job folder.')
            if textures.is_dir():
                # Never follow links or remove external texture sources.
                for path in textures.iterdir():
                    if path.resolve().parent == textures and path.is_file():
                        path.unlink()
                textures.rmdir()
        return info
    finally:
        if process and process.poll() is None:
            # Closing this guard process closes its private Job Object and
            # terminates only the renderer/packager children belonging to it.
            process.terminate()
            process.wait(timeout=15)
