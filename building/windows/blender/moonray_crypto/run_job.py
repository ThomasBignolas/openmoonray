# SPDX-License-Identifier: GPL-3.0-or-later
"""Run one native frame and EXR packaging inside the bounded job process."""
import argparse
import json
import os
import re
from pathlib import Path
import subprocess
import traceback


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--runtime', type=Path, required=True)
    parser.add_argument('--threads', type=int, required=True)
    args = parser.parse_args()
    folder = args.job.resolve()
    result = {'passed': False, 'phase': 'render'}
    try:
        info = json.loads((folder/'scene.json').read_text(encoding='utf-8'))
        from textures import prepare
        result['phase'] = 'textures'
        prepare(info)
        result['phase'] = 'render'
        with (folder/'moonray.log').open('w', encoding='utf-8') as log:
            command = [str(args.runtime/'bin/moonray.exe'), '-in', 'scene.rdla', '-threads', str(args.threads),
                       '-exec_mode', info.get('execution_mode', 'vectorized'), '-info', '-out', 'discard_beauty.exr']
            completed = subprocess.run(command, cwd=folder, stdout=log, stderr=subprocess.STDOUT,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
        if completed.returncode:
            raise RuntimeError('MoonRay exited with code ' + str(completed.returncode) + '. See moonray.log.')
        log = (folder/'moonray.log').read_text(encoding='utf-8', errors='replace')
        if any(marker in log for marker in ('Error:', 'FATAL', 'skipping active render output', 'invalid enumeration value')):
            raise RuntimeError('MoonRay reported an error; refusing to publish incomplete passes. See moonray.log.')
        if info.get('execution_mode') == 'xpu' and 'GPU Accelerator not initialized' in log:
            raise RuntimeError('MoonRay could not initialize XPU. Choose CPU or check the NVIDIA driver/GPU. See moonray.log.')
        if info.get('execution_mode') == 'xpu':
            active = re.search(r'XPU rendering\s*=\s*1\b',log)
            if not active:
                raise RuntimeError('MoonRay did not confirm XPU activation. Choose CPU or inspect moonray.log.')
            utilization = re.search(r'GPU bundled intersection ray utilization\s*=\s*([\d.]+)%',log)
            result['gpu_intersection_percent'] = float(utilization[1]) if utilization else None
        result['phase'] = 'package'
        from postprocess import process
        result.update(process(folder))
        result.update(passed=True, phase='complete')
    except Exception as error:
        result.update(error=str(error), traceback=traceback.format_exc())
        traceback.print_exc()
    finally:
        (folder/'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
