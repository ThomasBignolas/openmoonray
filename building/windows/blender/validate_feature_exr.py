# SPDX-License-Identifier: Apache-2.0
"""Check sampled coverage, motion, opacity and optical crypto against known fixtures."""
import argparse
import json
import math
import os
from pathlib import Path
import struct
import sys

parser = argparse.ArgumentParser()
parser.add_argument('--out',type=Path,required=True)
parser.add_argument('--runtime',type=Path,required=True)
args = parser.parse_args()
handles = [os.add_dll_directory(str(args.runtime.resolve()/p)) for p in ('bin','lib')]
import OpenImageIO as oiio
oiio.attribute('threads',2)
sys.path.insert(0,str(Path(__file__).resolve().parent/'moonray_crypto'))
from ids import float_id,murmur32

def bits(value):
    return struct.unpack('<I',struct.pack('<f',value))[0]

def image(name,frame=1):
    buf = oiio.ImageBuf(str(args.out/f'{name}.ViewLayer.{frame:04d}.exr'))
    assert buf.read(0,0,True,oiio.FLOAT), buf.geterror()
    return buf

def pixel(buf,x,y):
    return dict(zip(buf.spec().channelnames,buf.getpixel(x,y)))

def fragments(p,family=''):
    found = {}
    for slot in range(4):
        base = f'Cryptomatte{family}{slot//2:02}.'
        identity,coverage = ('R','G') if slot%2==0 else ('B','A')
        if p.get(base+coverage,0)>0:
            found[bits(p[base+identity])] = (slot,p[base+coverage])
    return found

def coverage(buf,name='Hero',family=''):
    identity = float_id(name)[1]
    return [[fragments(pixel(buf,x,y),family).get(identity,(0,0))[1]
             for x in range(buf.spec().width)] for y in range(buf.spec().height)]

def moments(weights):
    total = sum(map(sum,weights))
    x = sum(v*i for row in weights for i,v in enumerate(row))/total
    y = sum(sum(row)*j for j,row in enumerate(weights))/total
    vx = sum(v*(i-x)**2 for row in weights for i,v in enumerate(row))/total
    vy = sum(sum(row)*(j-y)**2 for j,row in enumerate(weights))/total
    return dict(total=total,x=x,y=y,vx=vx,vy=vy,partial=sum(.01<v<.99 for row in weights for v in row))

metrics = {name:moments(coverage(image(name,5 if 'motion' in name or name=='xpu' else 1)))
           for name in ('sharp','dof','anamorphic','object_motion','camera_motion','deformation_motion','xpu')}
print(json.dumps(metrics,indent=2),flush=True)
assert metrics['dof']['partial'] > metrics['sharp']['partial']*1.5
assert metrics['dof']['vx'] > metrics['sharp']['vx']+1
assert metrics['anamorphic']['vx'] < metrics['dof']['vx']
assert metrics['object_motion']['vx'] > metrics['sharp']['vx']*1.5
assert abs(metrics['camera_motion']['vx']-metrics['sharp']['vx']) < 1
assert metrics['deformation_motion']['x'] > metrics['sharp']['x']+10
assert abs(metrics['xpu']['vx']-metrics['sharp']['vx']) < 1
xpu_jobs = [p.parent for p in (args.out/'.moonray_jobs').glob('*/scene.json')
            if json.loads(p.read_text())['execution_mode']=='xpu']
assert xpu_jobs
for job in xpu_jobs:
    result = json.loads((job/'result.json').read_text())
    assert result['gpu_intersection_percent'] > 0, result

for name,frame in (('dof',1),('anamorphic',1),('object_motion',5),('camera_motion',5),('deformation_motion',5)):
    buf = image(name,frame)
    for y in range(0,96,3):
        for x in range(0,128,3):
            p = pixel(buf,x,y)
            for identity,(slot,cov) in fragments(p).items():
                root = f'CryptoP{slot:02}.'
                assert abs(p[f'CryptoDepth{slot:02}.Z']+p[root+'B']) < 1.e-5
                assert p[f'CryptoDepth{slot:02}.A'] == cov
                assert all(math.isfinite(p[f'CryptoN{slot:02}.'+c]) for c in 'RGB')
                if identity==float_id('Background')[1]:
                    assert abs(p[f'CryptoDepth{slot:02}.Z']-7)<2.e-4

hero = float_id('Hero')[1]
back = float_id('Background')[1]
for name in ('generated_alpha','packed_alpha','transparent_mix','udim_alpha'):
    buf = image(name)
    left,right = fragments(pixel(buf,59,48)),fragments(pixel(buf,68,48))
    assert hero not in left and left[back][1]>.99, (name,left)
    assert right[hero][1]>.99, (name,right)
mapped = image('mapped_alpha')
assert fragments(pixel(mapped,60,48))[hero][1]>.99
assert hero not in fragments(pixel(mapped,66,48))
assert hero not in fragments(pixel(image('sequence_alpha',1),64,48))
assert fragments(pixel(image('sequence_alpha',2),64,48))[hero][1] > .99
color = image('color_alpha')
# Blender's PNG writer stores the non-color RGB values as 8-bit values.
linear = lambda x: x/12.92 if x<=.04045 else ((x+.055)/1.055)**2.4
source = oiio.ImageBuf(str(args.out/'packed mask.png'))
assert source.read()
for x,value in ((59,source.getpixel(8,8)[0]),(68,source.getpixel(24,8)[0])):
    actual = fragments(pixel(color,x,48)).get(hero,(0,0))[1]
    expected = linear(value)
    assert abs(actual-expected)<.02, (actual,expected)
for name,frame,x,path in (('sequence_color',1,64,'seq0001.png'),('sequence_color',2,64,'seq0002.png'),
                          ('udim_color',1,59,'udim.1001.png'),('udim_color',1,68,'udim.1002.png')):
    source = oiio.ImageBuf(str(args.out/path))
    assert source.read()
    expected = linear(source.getpixel(4,4)[0])
    actual = fragments(pixel(image(name,frame),x,48)).get(hero,(0,0))[1]
    assert abs(actual-expected)<.02, (name,frame,x,actual,expected)

for name in ('glass','glass_depth_only'):
    buf = image(name)
    assert buf.spec().get_string_attribute('moonray_crypto/execution_mode') == 'scalar'
    prefix = 'cryptomatte/'+f'{murmur32("CryptomatteRefract"):08x}'[:7]+'/'
    manifest = json.loads(buf.spec().get_string_attribute(prefix+'manifest'))
    assert 'Background' in manifest
    p = pixel(buf,64,48)
    optical = fragments(p,'Refract')
    assert back in optical, optical
    slot,cov = optical[back]
    assert abs(p[f'CryptoRefractDepth{slot:02}.Z']-7)<2.e-4
    assert p[f'CryptoRefractDepth{slot:02}.A'] == cov
    if name=='glass_depth_only':
        assert not any(n.startswith('CryptoP') or n.startswith('CryptoRefractP') for n in buf.spec().channelnames)

reflected = image('reflection')
p = pixel(reflected,64,48)
optical = fragments(p,'Reflect')
assert float_id('Reflected Target')[1] in optical, optical
slot,cov = optical[float_id('Reflected Target')[1]]
assert abs(p[f'CryptoReflectP{slot:02}.R']-2)<2.e-4
assert p[f'CryptoReflectDepth{slot:02}.A'] == cov
stopped = pixel(image('reflection_surface'),64,48)
assert hero in fragments(stopped)
assert float_id('Reflected Target')[1] not in fragments(stopped,'Reflect')
normal = pixel(image('normal_reflection'),64,48)
normal_slot,normal_cov = fragments(normal,'Reflect')[float_id('Reflected Target')[1]]
assert abs(normal[f'CryptoReflectP{normal_slot:02}.B']-p[f'CryptoReflectP{slot:02}.B']) > .3
assert normal[f'CryptoReflectDepth{normal_slot:02}.A'] == normal_cov
report = dict(passed=True,metrics=metrics,checks=['DOF coverage spread','anamorphic aperture',
    'object / camera / deformation blur','depth and coverage association with camera effects','XPU coverage and actual GPU utilization',
    'generated / packed / mapped / UDIM / sequence alpha','Blender color-to-alpha conversion','transparent shader mix',
    'native glass / reflected hit IDs','per-path depth association / metadata','depth-only optical passes',
    'material optical role override','normal map changes reflected ray hit'])
(args.out/'feature-exr-validation.json').write_text(json.dumps(report,indent=2))
print(json.dumps(dict(passed=True,checks=report['checks'])),flush=True)
