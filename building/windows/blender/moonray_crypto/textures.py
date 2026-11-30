# SPDX-License-Identifier: GPL-3.0-or-later
"""Prepare tiled, mipmapped native textures inside the bounded worker."""
from array import array
import os
from pathlib import Path


def prepare(info):
    handles = [os.add_dll_directory(p) for p in os.environ['PATH'].split(os.pathsep) if os.path.isdir(p)]
    import OpenImageIO as oiio
    oiio.attribute('threads',int(os.environ.get('MOONRAY_CRYPTO_THREADS','4')))
    for item in info.get('textures',[]):
        source = item['source']
        config = oiio.ImageSpec()
        config.format = oiio.FLOAT
        config.tile_width = config.tile_height = 64
        config.attribute('compression','zip')
        config.attribute('maketx:filtername','box')
        for key in ('opaque_detect','monochrome_detect','constant_color_detect'):
            config.attribute('maketx:'+key,0)
        config.attribute('maketx:checknan',1)
        if 'pixels' in item:
            width,height,channels = item['pixels']
            pixels = array('f')
            pixels.frombytes(Path(source).read_bytes())
            # Blender buffers start at the bottom; OIIO image memory starts at the top.
            stride = width*channels
            flipped = array('f')
            for y in range(height-1,-1,-1):
                flipped.extend(pixels[y*stride:(y+1)*stride])
            source = oiio.ImageBuf(oiio.ImageSpec(width,height,channels,oiio.FLOAT))
            if not source.set_pixels(oiio.ROI(0,width,0,height,0,1,0,channels),flipped):
                raise RuntimeError('Cannot prepare Blender image pixels: '+source.geterror())
        elif not item['data']:
            raise RuntimeError('Color textures must be decoded by Blender before native texture preparation.')
        if not oiio.ImageBufAlgo.make_texture(oiio.MakeTextureMode.MakeTxTexture,source,item['target'],config):
            raise RuntimeError('Texture preparation failed for '+item['source']+': '+oiio.geterror())
