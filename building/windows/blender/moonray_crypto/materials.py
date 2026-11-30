# SPDX-License-Identifier: GPL-3.0-or-later
"""Translate visibility and optical surface inputs, without exporting beauty lighting."""
from array import array
import hashlib
import json
import math
import os
from pathlib import Path

import bpy
from mathutils import Matrix, Euler, Vector

from .ids import preview_color


def quoted(value):
    return json.dumps(str(value), ensure_ascii=False)


def uv_key(name):
    return 'blender_uv_' + hashlib.sha256(name.encode()).hexdigest()[:16]


class Expression:
    def __init__(self, value=None, binding=None):
        self.value, self.binding = value, binding
    def code(self, kind='Float'):
        from .exporter import number, vec
        if self.binding:
            return f'bind({self.binding})'
        if kind == 'Float':
            value = self.value
            if isinstance(value, (list,tuple)):
                value = sum(a*b for a,b in zip(value,(.2126,.7152,.0722)))
            return number(value)
        value = self.value if isinstance(self.value,(list,tuple)) else (self.value,)*3
        return vec(value[:2] if kind == 'Vec2' else value[:3],kind)


class Translator:
    def __init__(self, stream, folder, scene, settings, info):
        self.stream, self.folder, self.scene, self.settings, self.info = stream, folder, scene, settings, info
        self.count = 0
        self.cache = {}
        self.uv_names = set()
        self.active_uv_name = ''
        self.info['textures'] = []
        self.info['texture_color_processing'] = 'Blender decodes color textures to scene-linear float; alpha and data inputs remain raw.'

    def node(self, kind, attributes):
        from .exporter import number
        self.count += 1
        name = f'crypto_map_{self.count}'
        fields = []
        for key,value in attributes.items():
            if isinstance(value,bool):
                value = str(value).lower()
            elif isinstance(value,(int,float)):
                value = number(value)
            fields.append(f'[{quoted(key)}] = {value}')
        self.stream.write(f'{kind}("{name}") {{'+', '.join(fields)+'}\n')
        return Expression(binding=f'{kind}("{name}")')

    def op(self, operation, a, b=Expression(0), clamp=False):
        return self.node('OpMap',dict(operation=quoted(operation),op1=a.code('Rgb'),op2=b.code('Rgb'),clamp=clamp))

    def scalarize(self, expression):
        if expression.binding:
            return self.node('RgbToFloatMap',dict(input=expression.code('Rgb'),mode='"luminance"'))
        return Expression(float(expression.code()))

    def fail(self, node, reason):
        raise ValueError(f'{node.id_data.name} / {node.name}: {reason}')

    def source(self, socket, groups):
        if not socket.is_linked:
            value = socket.default_value
            return Expression(tuple(value)[:3] if not isinstance(value,(float,int)) else float(value))
        linked = socket.links[0].from_socket
        node = linked.node
        if node.type == 'REROUTE':
            return self.input(node.inputs[0],groups)
        if node.type == 'GROUP':
            output = next((n for n in node.node_tree.nodes if n.type == 'GROUP_OUTPUT' and n.is_active_output),None)
            if not output:
                self.fail(node,'Node group has no active output.')
            target = next(s for s in output.inputs if s.identifier == linked.identifier)
            return self.input(target,groups+(node,))
        if node.type == 'GROUP_INPUT':
            if not groups:
                self.fail(node,'Unresolved node group input.')
            target = next(s for s in groups[-1].inputs if s.identifier == linked.identifier)
            return self.input(target,groups[:-1])
        if node.type in {'VALUE','RGB'}:
            value = linked.default_value
            return Expression(float(value) if node.type == 'VALUE' else tuple(value)[:3])
        if node.type == 'TEX_IMAGE':
            if node.projection != 'FLAT':
                self.fail(node,'Image projection must be Flat/UV for the technical exporter.')
            coords,jacobian = self.coordinates(node.inputs['Vector'],groups)
            source = self.texture(node, linked.name == 'Alpha')
            wrap = {'REPEAT':'repeat','EXTEND':'clamp','CLIP':'black','MIRROR':'mirror'}.get(node.extension)
            if wrap is None:
                self.fail(node,'Unsupported image extension mode: '+node.extension)
            filtering = 1 if node.interpolation == 'Closest' else 4
            if node.interpolation not in {'Closest','Linear'}:
                self.fail(node,'Choose Closest or Linear image interpolation for a predictable native texture footprint.')
            attributes = dict(file=quoted(source),sourceColorSpace='"raw"', output_mode='"a"' if linked.name == 'Alpha' else '"rgb"',
                st=coords.code('Vec2'),wrapS=quoted(wrap),wrapT=quoted(wrap),texture_filter=filtering)
            if jacobian:
                from .exporter import vec
                attributes.update(st_derivative_u=vec(jacobian[0],'Vec2'),st_derivative_v=vec(jacobian[1],'Vec2'))
            return self.node('UsdUVTexture',attributes)
        if node.type == 'MATH':
            operations = {'ADD':'add','SUBTRACT':'subtract','MULTIPLY':'multiply','DIVIDE':'divide',
                'MINIMUM':'minimum','MAXIMUM':'maximum','POWER':'power','ABSOLUTE':'abs','FLOOR':'floor',
                'CEIL':'ceil','FRACT':'fraction','SINE':'sine','COSINE':'cosine',
                'LESS_THAN':'less_than','GREATER_THAN':'greater_than'}
            a,b = (self.scalarize(self.input(node.inputs[i],groups)) for i in (0,1))
            if node.operation == 'MULTIPLY_ADD':
                result = self.op('add',self.op('multiply',a,b),self.scalarize(self.input(node.inputs[2],groups)),node.use_clamp)
            elif node.operation in operations:
                result = self.op(operations[node.operation],a,b,node.use_clamp)
            else:
                self.fail(node,'Unsupported Math operation: '+node.operation)
            return result
        if node.type == 'VALTORGB':
            ramp = node.color_ramp
            factor = self.scalarize(self.input(node.inputs['Fac'],groups))
            # Sample Blender's ramp evaluator, preserving all interpolation modes
            # (including alpha), then use a native linear lookup of that table.
            from .exporter import vec,number
            count = 1024
            colors = [tuple(ramp.evaluate(i/(count-1))) for i in range(count)]
            return self.node('RampMap',dict(ramp_type='"input"', input=factor.code(),wrap_type='"clamp"',
                positions='{'+','.join(number(i/(count-1)) for i in range(count))+'}',
                colors='{'+','.join(vec((c[3],)*3 if linked.name=='Alpha' else c[:3],'Rgb') for c in colors)+'}',
                interpolations='{'+','.join('1' for _ in colors)+'}'))
        if node.type in {'SEPRGB','SEPARATE_COLOR','SEPXYZ'}:
            if node.type == 'SEPARATE_COLOR' and node.mode != 'RGB':
                self.fail(node,'Separate Color requires RGB mode.')
            channel = list(node.outputs).index(linked)
            return self.node('RgbToFloatMap',dict(input=self.input(node.inputs[0],groups).code('Rgb'),mode=channel))
        if node.type in {'TEX_COORD','UVMAP','MAPPING'}:
            return self.coordinates(socket,groups)[0]
        self.fail(node,'This node is not translated for technical opacity/optics yet: '+node.type+'. Bake that input to an image texture.')

    def input(self, socket, groups=()):
        key = (socket.as_pointer(),tuple(g.as_pointer() for g in groups),tuple(sorted(self.uv_names)))
        if key in self.cache:
            if self.cache[key] is None:
                raise ValueError('Cyclic material input graph.')
            return self.cache[key]
        self.cache[key] = None
        result = self.source(socket,groups)
        self.cache[key] = result
        return result

    def coordinates(self, socket, groups=()):
        if not socket.is_linked:
            return self.node('AttributeMap',dict(map_type='"texture st"')), ((1.,0.),(0.,1.))
        linked = socket.links[0].from_socket
        node = linked.node
        if node.type == 'REROUTE':
            return self.coordinates(node.inputs[0],groups)
        if node.type == 'TEX_COORD' and linked.name == 'UV':
            return self.node('AttributeMap',dict(map_type='"texture st"')), ((1.,0.),(0.,1.))
        if node.type == 'UVMAP':
            if node.from_instancer:
                self.fail(node,'UV from instancer is not supported; use the mesh UV map.')
            if not node.uv_map:
                return self.node('AttributeMap',dict(map_type='"texture st"')), ((1.,0.),(0.,1.))
            if node.uv_map not in self.uv_names:
                self.fail(node,'Mesh has no UV map named '+node.uv_map)
            return self.node('AttributeMap',dict(map_type='"primitive attribute"',primitive_attribute_type='"vec2f"',
                primitive_attribute_name=quoted(uv_key(node.uv_map)),warn_when_unavailable=True,default_value='Rgb(0,0,0)')), None
        if node.type == 'MAPPING':
            values = [self.input(node.inputs[n],groups) for n in ('Location','Rotation','Scale')]
            if any(v.binding for v in values):
                self.fail(node,'Mapping transforms must be unlinked constants (they may be animated).')
            location,rotation,scale = [v.value for v in values]
            if node.vector_type not in {'POINT','TEXTURE','VECTOR'}:
                self.fail(node,'Mapping Normal mode is not a UV mapping operation.')
            transform = Matrix.LocRotScale(Vector(location),Euler(rotation).to_quaternion(),Vector(scale))
            if node.vector_type == 'TEXTURE':
                if abs(transform.determinant()) < 1.e-12:
                    self.fail(node,'Mapping has a zero scale.')
                transform.invert()
            if node.vector_type == 'VECTOR':
                transform.translation = (0,0,0)
            coords,jacobian = self.coordinates(node.inputs['Vector'],groups)
            components = []
            for row in range(3):
                components.append(self.op('add',self.op('dot',coords,Expression(tuple(transform[row][:3]))),Expression(transform[row][3])))
            result = self.node('FloatToRgbMap',dict(R=components[0].code(),G=components[1].code(),B=components[2].code()))
            if jacobian and abs(transform[2][0])+abs(transform[2][1]) < 1.e-7:
                jacobian = tuple(tuple(sum(transform[r][k]*jacobian[k][c] for k in range(2)) for c in range(2)) for r in range(2))
            else:
                jacobian = None
            return result,jacobian
        self.fail(node,'Use UV / UV Map and Mapping nodes for texture coordinates.')

    def texture(self, node, alpha):
        image = node.image
        if not image:
            self.fail(node,'Image texture has no image.')
        key = ('image',image.as_pointer(),node.image_user.frame_current,alpha)
        if key in self.cache:
            return self.cache[key]
        directory = self.folder/'textures'
        directory.mkdir(exist_ok=True)
        token = f'image_{len(self.info["textures"]):04}'
        # filepath_from_user expands the active UDIM tile; retain the template
        # when exporting all tiles rather than only that active one.
        filename = image.filepath if image.source=='TILED' else image.filepath_from_user(image_user=node.image_user)
        source = Path(bpy.path.abspath(filename,library=image.library))
        entries = []
        def pixels_entry(source_image,stem):
            width,height = source_image.size
            pixels = array('f',[0.]) * len(source_image.pixels)
            source_image.pixels.foreach_get(pixels)
            if not width or not height or not pixels:
                self.fail(node,'Image has no readable pixel data.')
            channels = len(pixels)//(width*height)
            raw = directory/(stem+'.f32')
            raw.write_bytes(pixels.tobytes())
            return dict(source=str(raw),target=str(directory/(stem+'.tx')),pixels=[width,height,channels])
        decode_color = not alpha and not image.colorspace_settings.is_data
        if image.source == 'TILED':
            if '<UDIM>' not in str(source):
                self.fail(node,'Tiled images require a <UDIM> filename.')
            for tile in image.tiles:
                path = Path(str(source).replace('<UDIM>',str(tile.number)))
                packed = next((p for p in image.packed_files if str(tile.number) in p.filepath),None)
                if packed:
                    path = directory/f'{token}.{tile.number}{path.suffix or ".png"}'
                    path.write_bytes(packed.packed_file.data)
                if not path.is_file():
                    self.fail(node,'Missing UDIM tile: '+str(path))
                if decode_color:
                    tile_image = bpy.data.images.load(str(path),check_existing=False)
                    try:
                        tile_image.colorspace_settings.name = image.colorspace_settings.name
                        tile_image.alpha_mode = image.alpha_mode
                        entries.append(pixels_entry(tile_image,f'{token}.{tile.number}'))
                    finally:
                        bpy.data.images.remove(tile_image)
                else:
                    entries.append(dict(source=str(path),target=str(directory/f'{token}.{tile.number}.tx')))
            target = str(directory/f'{token}.<UDIM>.tx')
        elif image.source in {'FILE','SEQUENCE','GENERATED'}:
            if image.packed_file:
                source = directory/(token+(source.suffix or '.png'))
                source.write_bytes(image.packed_file.data)
            if image.source == 'SEQUENCE' and decode_color and not image.is_dirty:
                # Image.pixels is not tied to this texture node's ImageUser.
                # Decode the resolved frame explicitly for color sequences.
                frame_image = bpy.data.images.load(str(source),check_existing=False)
                try:
                    frame_image.colorspace_settings.name = image.colorspace_settings.name
                    frame_image.alpha_mode = image.alpha_mode
                    entries.append(pixels_entry(frame_image,token))
                finally:
                    bpy.data.images.remove(frame_image)
            elif image.source == 'GENERATED' or image.is_dirty or decode_color:
                entries.append(pixels_entry(image,token))
            else:
                if not source.is_file():
                    self.fail(node,'Missing image file: '+str(source))
                entries.append(dict(source=str(source),target=str(directory/(token+'.tx'))))
            target = entries[0]['target']
        else:
            self.fail(node,'Use an image file, packed image, generated image, UDIMs or image sequence.')
        for entry in entries:
            entry.update(colorspace=image.colorspace_settings.name,
                data=alpha or image.colorspace_settings.is_data or 'pixels' in entry,
                alpha_mode=image.alpha_mode)
        self.info['textures'].extend(entries)
        self.cache[key] = target
        return target

    def surface(self, socket, groups=()):
        if not socket.is_linked:
            return dict(alpha=Expression(1),transmission=Expression(0),metallic=Expression(0),roughness=Expression(.5),ior=1.5)
        node = socket.links[0].from_node
        if node.type == 'REROUTE':
            return self.surface(node.inputs[0],groups)
        if node.type == 'GROUP':
            output = next(n for n in node.node_tree.nodes if n.type=='GROUP_OUTPUT' and n.is_active_output)
            linked = socket.links[0].from_socket
            target = next(s for s in output.inputs if s.identifier==linked.identifier)
            return self.surface(target,groups+(node,))
        if node.type == 'GROUP_INPUT':
            linked = socket.links[0].from_socket
            target = next(s for s in groups[-1].inputs if s.identifier==linked.identifier)
            return self.surface(target,groups[:-1])
        if node.type == 'BSDF_TRANSPARENT':
            return dict(alpha=Expression(0),transmission=Expression(0),metallic=Expression(0),roughness=Expression(0),ior=1.5,transparent=True)
        if node.type == 'MIX_SHADER':
            first,second = self.surface(node.inputs[1],groups),self.surface(node.inputs[2],groups)
            factor = self.scalarize(self.input(node.inputs[0],groups))
            if first.get('transparent'):
                second['alpha'] = self.op('multiply',second['alpha'],factor)
                return second
            if second.get('transparent'):
                first['alpha'] = self.op('multiply',first['alpha'],self.op('invert op1',factor))
                return first
            self.fail(node,'Mix Shader currently supports a Transparent BSDF mixed with one surface shader.')
        if node.type not in {'BSDF_PRINCIPLED','BSDF_GLASS','BSDF_REFRACTION','BSDF_GLOSSY','BSDF_ANISOTROPIC','BSDF_DIFFUSE','EMISSION'}:
            self.fail(node,'Unsupported optical shader: '+node.type)
        normal = None
        if node.inputs.get('Normal') and node.inputs['Normal'].is_linked:
            normal = self.normal(node.inputs['Normal'],groups)
        def value(name,default):
            input = node.inputs.get(name)
            return self.scalarize(self.input(input,groups)) if input else Expression(default)
        ior = value('IOR',1.5)
        if ior.binding:
            self.fail(node,'MoonRay requires a constant IOR; use an unlinked IOR or Value node.')
        return dict(alpha=value('Alpha',1), transmission=value('Transmission Weight',0) if node.type=='BSDF_PRINCIPLED'
                    else Expression(1 if node.type in {'BSDF_GLASS','BSDF_REFRACTION'} else 0),
                    metallic=value('Metallic',0) if node.type=='BSDF_PRINCIPLED'
                    else Expression(1 if node.type in {'BSDF_GLOSSY','BSDF_ANISOTROPIC'} else 0),
                    roughness=value('Roughness',.5),ior=ior.value,normal=normal)

    def normal(self,socket,groups=()):
        node = socket.links[0].from_node
        if node.type == 'REROUTE':
            return self.normal(node.inputs[0],groups)
        if node.type != 'NORMAL_MAP':
            self.fail(node,'Use a Normal Map node for optical shading normals. Height Bump nodes need baking to a normal map.')
        if node.space not in {'TANGENT','OBJECT','WORLD'}:
            self.fail(node,'Unsupported normal-map space: '+node.space)
        if node.space == 'TANGENT' and node.uv_map and node.uv_map != self.active_uv_name:
            self.fail(node,'Set the normal-map UV to the active render UV; its tangent basis defines native shading derivatives.')
        color = self.input(node.inputs['Color'],groups)
        normal = self.op('subtract',self.op('multiply',color,Expression(2)),Expression(1))
        normal = self.node('TransformSpaceMap',dict(input=normal.code('Vec3'),input_type='"normal"',
            from_space=quoted({'TANGENT':'local tangent','OBJECT':'object','WORLD':'world'}[node.space]),to_space='"render"'))
        normal = self.op('normalize op1',normal)
        strength = self.scalarize(self.input(node.inputs['Strength'],groups))
        base = self.node('AttributeMap',dict(map_type='"shading normal"'))
        normal = self.op('normalize op1',self.op('add',self.op('multiply',base,self.op('invert op1',strength)),
                                               self.op('multiply',normal,strength)))
        self.info['warnings'].append('Normal maps affect optical ray directions. Native CryptoN records mesh shading normals before the material normal map.')
        return self.node('RgbToNormalMap',dict(input=normal.code('Rgb'))).binding

    def material(self, material, name, identity):
        from .exporter import number,vec,opacity
        mode = self.settings.opacity_mode
        color = vec(preview_color(identity),'Rgb')
        def terminal(presence):
            if self.settings.reflected or self.settings.refracted:
                # Scalar MoonRay returns before regular Cryptomatte recording
                # for a BSDF with no lobes. Keep a diffuse lobe on terminal
                # surfaces; max_diffuse_depth=0 and the empty light set keep
                # this a technical pass render with a flat emission preview.
                self.stream.write(f'DwaBaseMaterial("{name}") {{ ["presence"] = {presence}, ["emission"] = {color}, '
                    '["show_emission"] = true, ["show_diffuse"] = true, ["show_specular"] = false }\n')
                return f'DwaBaseMaterial("{name}")'
            self.stream.write(f'DwaEmissiveMaterial("{name}") {{ ["emission"] = {color}, ["presence"] = {presence} }}\n')
            return f'DwaEmissiveMaterial("{name}")'
        if mode != 'MATERIAL' or material is None:
            presence = opacity(material,mode)
            return terminal(number(presence))
        if not material.use_nodes:
            data = dict(alpha=Expression(material.diffuse_color[3]),transmission=Expression(0),metallic=Expression(material.metallic),
                        roughness=Expression(material.roughness),ior=1.5)
        else:
            output = next((n for n in material.node_tree.nodes if n.type=='OUTPUT_MATERIAL' and n.is_active_output),None)
            if output:
                for channel in ('Displacement','Volume'):
                    if output.inputs.get(channel) and output.inputs[channel].is_linked:
                        raise ValueError(f'{material.name}: linked {channel} is not translated. Bake displacement to geometry or exclude volumes from this technical view layer.')
            data = self.surface(output.inputs['Surface']) if output else self.surface_unlinked()
        optical = self.settings.reflected or self.settings.refracted
        glass = bool(data['transmission'].binding or data['transmission'].value > 0)
        mirror = bool(data['metallic'].binding or data['metallic'].value > 0)
        role = material.moonray_crypto.optical_role
        follow_reflect = (glass or mirror) if role=='AUTO' else role in {'REFLECT','BOTH'}
        follow_refract = glass if role=='AUTO' else role in {'REFRACT','BOTH'}
        if not optical or not (follow_reflect or follow_refract):
            return terminal(data['alpha'].code())
        attrs = dict(presence=data['alpha'].code(),transmission=data['transmission'].code(),metallic=data['metallic'].code(),
            roughness=data['roughness'].code(),refractive_index=number(data['ior']),
            show_emission='false',show_diffuse='false',show_specular='true',
            thin_geometry=str(material.moonray_crypto.thin).lower(),
            record_reflected_cryptomatte=str(self.settings.reflected and follow_reflect).lower(),
            record_refracted_cryptomatte=str(self.settings.refracted and follow_refract).lower())
        if data.get('normal'):
            attrs['input_normal'] = data['normal']
        self.stream.write(f'DwaBaseMaterial("{name}") {{'+', '.join(f'[{quoted(k)}] = {v}' for k,v in attrs.items())+'}\n')
        return f'DwaBaseMaterial("{name}")'

    @staticmethod
    def surface_unlinked():
        return dict(alpha=Expression(1),transmission=Expression(0),metallic=Expression(0),roughness=Expression(.5),ior=1.5)
