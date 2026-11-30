# SPDX-License-Identifier: Apache-2.0
"""Build an installable Blender ZIP, optionally with a standalone Windows runtime."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--runtime', type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Choose a new output ZIP; existing packages are protected')
    here = Path(__file__).resolve().parent
    files = [(p, 'moonray_crypto/'+p.relative_to(here/'moonray_crypto').as_posix())
             for p in sorted((here/'moonray_crypto').rglob('*'))
             if p.is_file() and '__pycache__' not in p.parts and p.suffix != '.pyc']
    files.append((here/'README.md','moonray_crypto/README.md'))
    if args.runtime:
        runtime = args.runtime.resolve()
        for required in ('bin/moonray.exe','python/python.exe','rdl2dso/DwaEmissiveMaterial.dll'):
            if not (runtime/required).is_file():
                raise FileNotFoundError(runtime/required)
        for directory in ('bin','lib','python','rdl2dso','coredata','shaders','licenses'):
            files.extend((p, 'moonray_crypto/runtime/'+p.relative_to(runtime).as_posix())
                for p in sorted((runtime/directory).rglob('*')) if p.is_file() and
                '__pycache__' not in p.parts and p.suffix not in ('.pyc','.pdb','.lib'))
    manifest = dict(version='0.2.0', platform='windows-x64', cpu='AVX2', bundled_runtime=bool(args.runtime), files=[])
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(args.output,'x',compression=zipfile.ZIP_DEFLATED,compresslevel=1) as archive:
        for source,relative in files:
            data = source.read_bytes()
            manifest['files'].append(dict(path=relative,bytes=len(data),sha256=hashlib.sha256(data).hexdigest()))
            archive.writestr(relative,data)
        archive.writestr('moonray_crypto/package.json',json.dumps(manifest,indent=2))
    with zipfile.ZipFile(args.output) as archive:
        assert archive.testzip() is None
        for entry in manifest['files']:
            assert hashlib.sha256(archive.read(entry['path'])).hexdigest() == entry['sha256']
    result = dict(passed=True, archive=str(args.output), bytes=args.output.stat().st_size,
                  sha256=hashlib.sha256(args.output.read_bytes()).hexdigest(), files=len(files),
                  bundled_runtime=bool(args.runtime))
    args.output.with_suffix('.validation.json').write_text(json.dumps(result,indent=2))
    args.output.with_suffix('.zip.sha256').write_text(result['sha256']+'  '+args.output.name+'\n')
    print(json.dumps(result),flush=True)


if __name__ == '__main__':
    main()
