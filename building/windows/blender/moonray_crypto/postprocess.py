# SPDX-License-Identifier: GPL-3.0-or-later
"""Lossless EXR packaging in the runtime's own Python/OIIO process."""
import json
import os
from pathlib import Path
import re

from ids import murmur32


def process(folder):
    handles = []
    for path in os.environ['PATH'].split(os.pathsep):
        if os.path.isdir(path):
            handles.append(os.add_dll_directory(path))
    import OpenImageIO as oiio
    oiio.attribute('threads', int(os.environ.get('MOONRAY_CRYPTO_THREADS', '4')))
    info = json.loads((folder/'scene.json').read_text(encoding='utf-8'))
    raw = oiio.ImageBuf(str(folder/'raw.exr'))
    if not raw.read(0, 0, True, oiio.FLOAT):
        raise RuntimeError('MoonRay did not produce a readable Cryptomatte EXR: ' + raw.geterror())
    names = list(raw.spec().channelnames)
    if not all('Cryptomatte00.' + channel in names for channel in 'RGBA'):
        raise RuntimeError('MoonRay output is missing Cryptomatte ID/coverage channels.')
    image = raw
    families = [''] + (['Reflect'] if info.get('reflected') else []) + (['Refract'] if info.get('refracted') else [])
    if not info['include_position']:
        selected = [i for i, name in enumerate(names) if not re.fullmatch(r'Crypto(?:Reflect|Refract)?P\d\d\.[RGBA]', name)]
        image = oiio.ImageBufAlgo.channels(raw, tuple(selected))
    if info['include_depth']:
        order, depth_names, multipliers = [], [], []
        for family in families:
            for slot in range(((info['id_depth'] + 1) // 2) * 2):
                position = f'Crypto{family}P{slot:02}.B'
                coverage = f'Cryptomatte{family}{slot // 2:02}.' + ('G' if slot % 2 == 0 else 'A')
                order.extend((names.index(position), names.index(coverage)))
                depth_names.extend((f'Crypto{family}Depth{slot:02}.Z', f'Crypto{family}Depth{slot:02}.A'))
                multipliers.extend((-1., 1.))
        depth = oiio.ImageBufAlgo.channels(raw, tuple(order), tuple(depth_names))
        depth = oiio.ImageBufAlgo.mul(depth, tuple(multipliers))
        image = oiio.ImageBufAlgo.channel_append(image, depth)
    if image.has_error:
        raise RuntimeError(image.geterror())
    spec = image.specmod()
    for family in families:
        layer = 'Cryptomatte' + family
        prefix = 'cryptomatte/' + f'{murmur32(layer):08x}'[:7] + '/'
        for key, value in {'name': layer, 'hash': 'MurmurHash3_32', 'conversion': 'uint32_to_float32',
                           'manifest': json.dumps(info['manifest'], ensure_ascii=False, sort_keys=True)}.items():
            spec.attribute(prefix + key, value)
    spec.attribute('compression', 'zip')
    spec.attribute('oiio:ColorSpace', 'data')
    spec.attribute('moonray_crypto/version', '0.2.0')
    spec.attribute('moonray_crypto/position_space', 'camera at shutter open; X right, Y up, Z backward' if info.get('motion_blur') else 'camera; X right, Y up, Z backward')
    spec.attribute('moonray_crypto/normal_space', 'camera')
    spec.attribute('moonray_crypto/depth', 'Crypto[Reflect/Refract]DepthNN.Z = -Crypto[Reflect/Refract]PNN.B; axial depth in reference camera, Blender scene units, not optical path length. May be negative for hits behind the reference camera. A is matching ID coverage; zero coverage means no data.')
    spec.attribute('moonray_crypto/slots', 'Slot NN uses Cryptomatte[floor(NN/2)].RG for even NN, BA for odd NN. Slots are sorted by coverage, not by distance.')
    spec.attribute('moonray_crypto/camera_to_world', json.dumps(info['camera_to_world']))
    spec.attribute('moonray_crypto/frame', info['frame'])
    spec.attribute('moonray_crypto/motion_blur', json.dumps(info.get('shutter')) if info.get('motion_blur') else 'off')
    spec.attribute('moonray_crypto/depth_of_field', 'on' if info.get('dof') else 'off')
    spec.attribute('moonray_crypto/execution_mode', info.get('execution_mode','vectorized'))
    spec.attribute('moonray_crypto/requested_execution_mode', info.get('requested_execution_mode','vectorized'))
    spec.attribute('moonray_crypto/warnings', json.dumps(info['warnings'], ensure_ascii=False))
    if not image.write(str(folder/'technical.exr'), oiio.FLOAT):
        raise RuntimeError('Cannot write technical EXR: ' + image.geterror())
    preview = oiio.ImageBuf(str(folder/'preview.exr'))
    if not preview.read(0, 0, True, oiio.FLOAT):
        raise RuntimeError('Cannot read MoonRay preview: ' + preview.geterror())
    # Blender RenderLayer expects pass-qualified channels, unlike a plain RGBA image.
    channels = preview.spec().channelnames
    order = tuple(next(i for i,n in enumerate(channels) if n == c or n.endswith('.'+c)) for c in 'RGBA')
    flat = oiio.ImageBufAlgo.channels(preview, order, tuple('RGBA'))
    if not flat.write(str(folder/'flat-preview.exr'), oiio.FLOAT):
        raise RuntimeError('Cannot write persistent preview: ' + flat.geterror())
    preview = oiio.ImageBufAlgo.channels(preview, order, tuple('Combined.'+c for c in 'RGBA'))
    if not preview.write(str(folder/'blender-preview.exr'), oiio.FLOAT):
        raise RuntimeError('Cannot write Blender preview: ' + preview.geterror())
    return dict(channels=list(spec.channelnames), objects=len(info['manifest']), warnings=info['warnings'])
