# SPDX-License-Identifier: Apache-2.0
"""Check actual rendered pixels using the standalone runtime Python (no Blender)."""
import argparse
import json
import math
import os
from pathlib import Path
import struct
import sys

parser = argparse.ArgumentParser()
parser.add_argument('--out', type=Path, required=True)
parser.add_argument('--runtime', type=Path, required=True)
args = parser.parse_args()
handles = [os.add_dll_directory(str(args.runtime.resolve()/p)) for p in ('bin','lib')]
import OpenImageIO as oiio
oiio.attribute('threads', 2)
sys.path.insert(0, str(Path(__file__).resolve().parent/'moonray_crypto'))
from ids import murmur32, float_id

# Published MurmurHash3 test vectors, independent of the exported scene.
assert murmur32('') == 0
assert murmur32('foo') == 0xf6a5c420
assert murmur32('hello') == 0x248bfa47

def bits(value):
    return struct.unpack('<I', struct.pack('<f', value))[0]

def close(a, b, tolerance=2.e-4):
    assert abs(a-b) <= tolerance, (a,b,tolerance)

def load(name, frame=1):
    path = args.out/f'{name}.ViewLayer.{frame:04d}.exr'
    image = oiio.ImageBuf(str(path))
    assert image.read(0,0,True,oiio.FLOAT), image.geterror()
    return image

def pixel(image, x=48, y=32):
    return dict(zip(image.spec().channelnames, image.getpixel(x,y)))

def fragments(p):
    result = {}
    slot = 0
    while f'Cryptomatte{slot//2:02}.' + ('R' if slot%2 == 0 else 'B') in p:
        root = f'Cryptomatte{slot//2:02}.'
        id_channel, coverage_channel = ('R','G') if slot%2 == 0 else ('B','A')
        if p[root+coverage_channel] > 0:
            result[bits(p[root+id_channel])] = (slot, p[root+coverage_channel])
        slot += 1
    return result

image = load('crypto')
spec = image.spec()
assert spec.width == 96 and spec.height == 64
assert str(spec.format) == 'float', spec.format
assert spec.get_string_attribute('compression') == 'zip'
prefix = 'cryptomatte/' + f'{murmur32("Cryptomatte"):08x}'[:7] + '/'
manifest = json.loads(spec.get_string_attribute(prefix+'manifest'))
assert manifest == {name:f'{murmur32(name):08x}' for name in ('Hero','Background')}, manifest
assert spec.get_string_attribute(prefix+'conversion') == 'uint32_to_float32'
p = pixel(image)
assert fragments(p) == {float_id('Hero')[1]:(0,1.)}, fragments(p)
close(p['CryptoDepth00.Z'],5)
close(p['CryptoDepth00.A'],1)
close(p['CryptoP00.B'],-5)
close(p['CryptoN00.B'],1)
# Identity plane's world XY, UV and camera-space P must agree, including Y orientation.
close(p['CryptoUV00.R'],(p['CryptoP00.R']+1)/2)
close(p['CryptoUV00.G'],(p['CryptoP00.G']+1)/2)
back = pixel(image, 5,32)
assert fragments(back) == {float_id('Background')[1]:(0,1.)}
close(back['CryptoDepth00.Z'],7)

# Lossless packing must preserve every original channel bit, including float IDs.
jobs = [p for p in (args.out/'.moonray_jobs').iterdir() if (p/'delivery.json').exists()]
for job in jobs:
    delivery = json.loads((job/'delivery.json').read_text(encoding='utf-8'))
    raw = oiio.ImageBuf(str(job/'raw.exr'))
    assert raw.read(0,0,True,oiio.FLOAT), raw.geterror()
    packed = oiio.ImageBuf(delivery['output'])
    assert packed.read(0,0,True,oiio.FLOAT), packed.geterror()
    common = set(raw.spec().channelnames) & set(packed.spec().channelnames)
    for x,y in ((0,0),(5,32),(48,32),(35,20),(95,63)):
        a,b = pixel(raw,x,y),pixel(packed,x,y)
        assert all(bits(a[n]) == bits(b[n]) for n in common), (job,x,y)

p = pixel(load('transparent'))
found = fragments(p)
assert set(found) == {float_id(name)[1] for name in ('Hero','Background')}, found
close(sum(coverage for _,coverage in found.values()),1)
for name,depth in (('Hero',5),('Background',7)):
    slot,coverage = found[float_id(name)[1]]
    assert .25 < coverage < .75, (name,coverage)
    close(p[f'CryptoDepth{slot:02}.Z'],depth)
    close(p[f'CryptoDepth{slot:02}.A'],coverage)
    close(p[f'CryptoP{slot:02}.B'],-depth)

depth = load('depth_only')
assert not any(n.startswith('CryptoP') for n in depth.spec().channelnames)
assert 'CryptoDepth03.Z' in depth.spec().channelnames
assert set(fragments(pixel(depth))) == set(found)

p = pixel(load('reference'))
for root,values in (('CryptoRefP00',(11,12,13)), ('CryptoRefN00',(0,1,0)), ('CryptoP000',(21,22,18))):
    for channel,value in zip('RGB',values):
        close(p[root+'.'+channel], value)

ortho = load('orthographic_instances')
manifest = json.loads(ortho.spec().get_string_attribute(prefix+'manifest'))
assert 'Hidden' not in manifest and 'Excluded' not in manifest, manifest
assert sum(n.startswith('Instance A/') for n in manifest) == 1, manifest
assert sum(n.startswith('Instance B/') for n in manifest) == 1, manifest
ids = {bits(value) for y in range(spec.height) for x in range(spec.width)
       for name,value in pixel(ortho,x,y).items() if name in ('Cryptomatte00.R','Cryptomatte00.B')}
assert {float_id(n)[1] for n in manifest} <= ids
ortho_job = next(j for j in jobs if 'orthographic_instances' in json.loads((j/'delivery.json').read_text())['output'])
geometry = json.loads((ortho_job/'scene.json').read_text())
assert next(o['triangles'] for o in geometry['objects'] if o['name']=='Hero') == 8
p = pixel(ortho)
close(p['CryptoDepth00.Z'],5)
close(p['CryptoUV00.R'],(1-p['CryptoP00.R'])/2)
close(p['CryptoUV00.G'],(p['CryptoP00.G']+1)/2)
close(p['CryptoN00.B'],1)

for frame,expected in ((1,5),(2,4)):
    p = pixel(load('animation',frame))
    assert float_id('Hero')[1] in fragments(p)
    close(p['CryptoDepth00.Z'],expected)

preview = oiio.ImageBuf(str(args.out/'blender-preview.exr'))
assert preview.read(), preview.geterror()
assert max(preview.getpixel(48,32)[:3]) > .01, 'Blender Render Result is blank'
report = dict(passed=True, renders=len(jobs), checks=['Murmur test vectors','metadata / manifests',
    'lossless original channels / ID bits','depth / coverage association','transparent multi-ID fragments',
    'P / N / UV numeric values','authored reference values','depth-only odd slot count',
    'visibility / instances / modifiers / mirrored geometry','animation','Blender Render Result preview'])
(args.out/'exr-validation.json').write_text(json.dumps(report,indent=2))
print(json.dumps(report),flush=True)
