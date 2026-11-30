# SPDX-License-Identifier: GPL-3.0-or-later
"""Export evaluated Blender geometry directly to MoonRay RDLA, without USD/Houdini."""
import json
import math
from pathlib import Path

from .ids import float_id, murmur32, preview_color

MESH_TYPES = {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META'}


def number(value):
    if not math.isfinite(value):
        raise ValueError('Scene contains a non-finite coordinate or camera parameter.')
    return format(float(value), '.9g')


def vec(values, kind='Vec3'):
    return kind + '(' + ','.join(number(v) for v in values) + ')'


def matrix(value):
    # Blender uses column vectors; RDL's Mat4 constructor uses row vectors.
    return 'Mat4(' + ','.join(number(value[row][column]) for column in range(4) for row in range(4)) + ')'


def array(stream, name, values):
    stream.write('[' + json.dumps(name) + '] = {')
    first = True
    for item in values:
        if not first:
            stream.write(',')
        stream.write(item)
        first = False
    stream.write('},\n')


def camera_settings(scene, depsgraph, width, height, folder=None, motion=None):
    if not scene.camera:
        raise ValueError('Set an active camera before rendering MoonRay technical passes.')
    camera = scene.camera.evaluated_get(depsgraph)
    data = camera.data
    if data.type not in {'PERSP', 'ORTHO'}:
        raise ValueError('Use a standard perspective or orthographic camera. Panoramic and custom OSL cameras (including LensSim) require a separate MoonRay camera implementation.')
    if scene.render.use_border:
        raise ValueError('Disable Render Region for this version of MoonRay Crypto.')
    if scene.render.use_multiview:
        raise ValueError('Disable multiview/stereo rendering for this version of MoonRay Crypto.')
    # Let Blender calculate sensor fit, shifts and non-square pixel framing.
    frame = data.view_frame(scene=scene)
    left, right = min(v.x for v in frame), max(v.x for v in frame)
    bottom, top = min(v.y for v in frame), max(v.y for v in frame)
    aspect = (right - left) / (top - bottom)
    focal = data.lens if data.type == 'PERSP' else 1.
    scale = focal / abs(frame[0].z) if data.type == 'PERSP' else 1.
    film_width = (right - left) * scale
    pixel_aspect = aspect * height / width  # MoonRay divides its Y aperture by this.
    transform = camera.matrix_world.normalized()
    # rtInverse in MoonRay assumes a rigid camera transform.
    rot = transform.to_3x3()
    if abs(rot.determinant() - 1) > 1.e-4 or any(abs(rot.col[a].dot(rot.col[b])) > 1.e-5
                                                for a in range(3) for b in range(a + 1, 3)):
        raise ValueError('Camera transform contains shear or a reflection; use a rigid camera transform.')
    props = {'node_xform': matrix(transform), 'near': number(data.clip_start), 'far': number(data.clip_end),
             'film_width_aperture': number(film_width), 'horizontal_film_offset': number((left + right) * .5 * scale),
             'vertical_film_offset': number((bottom + top) * .5 * scale * pixel_aspect),
             'pixel_aspect_ratio': number(pixel_aspect), 'dof': 'false'}
    if data.type == 'PERSP':
        props['focal'] = number(focal)
    if scene.moonray_crypto.use_dof and data.dof.use_dof:
        dof = data.dof
        focus = dof.focus_distance
        if dof.focus_object:
            target = dof.focus_object.evaluated_get(depsgraph)
            point = target.matrix_world.translation
            bone = target.pose.bones.get(dof.focus_subtarget) if target.pose and dof.focus_subtarget else None
            if bone:
                point = target.matrix_world @ bone.matrix.translation
            focus = abs((transform.inverted() @ point).z)
        if focus <= 0:
            raise ValueError('Camera focus distance must be positive.')
        # Match Blender Cycles: lens millimeters for perspective, unit aperture
        # for orthographic. Blender's scene unit display scale does not rescale DOF.
        fstop = max(1.e-5, dof.aperture_fstop) * (1. if data.type == 'PERSP' else .001)
        props.update(dof='true', dof_aperture=number(fstop), dof_focus_distance=number(focus))
        if abs(dof.aperture_ratio - 1) > 1.e-6 and folder:
            size = 512
            ratio = dof.aperture_ratio
            scale = max(1., 1. / ratio)
            pixels = bytearray(size*size)
            for y in range(size):
                for x in range(size):
                    px = (2*(x+.5)/size-1) * scale * ratio
                    py = (1-2*(y+.5)/size) * scale
                    radius = 1.
                    if dof.aperture_blades >= 3:
                        sector = 2*math.pi/dof.aperture_blades
                        angle = (math.atan2(py,px)-dof.aperture_rotation) % sector - sector/2
                        radius = math.cos(sector/2)/math.cos(angle)
                    if px*px+py*py <= radius*radius:
                        pixels[y*size+x] = 255
            (folder/'aperture.pgm').write_bytes(f'P5\n{size} {size}\n255\n'.encode()+pixels)
            props.update(bokeh='true', bokeh_image='"aperture.pgm"', dof_aperture=number(fstop/scale))
        elif dof.aperture_blades >= 3:
            props.update(bokeh='true', bokeh_sides=str(dof.aperture_blades),
                         bokeh_angle=number(math.degrees(dof.aperture_rotation)))
    if motion:
        start, end = motion['cameras']
        props['node_xform'] = f'blur({matrix(start[0])}, {matrix(end[0])})'
        if data.type == 'PERSP':
            props['focal'] = f'blur({number(start[1])}, {number(end[1])})'
        props['mb_shutter_open'], props['mb_shutter_close'] = map(number,motion['offsets'])
        transform = start[0]
    return ('PerspectiveCamera' if data.type == 'PERSP' else 'OrthographicCamera'), props, transform


def opacity(material, mode):
    if mode == 'OPAQUE' or material is None:
        return 1.
    if not material.use_nodes:
        return float(material.diffuse_color[3])
    outputs = [n for n in material.node_tree.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output]
    if not outputs or not outputs[0].inputs['Surface'].is_linked:
        return 1.
    shader = outputs[0].inputs['Surface'].links[0].from_node
    if shader.type != 'BSDF_PRINCIPLED':
        raise ValueError(f'{material.name}: Constant Opacity requires a direct Principled BSDF. Use Opaque Geometry for a first-surface render.')
    alpha = shader.inputs['Alpha']
    if alpha.is_linked:
        raise ValueError(f'{material.name}: Constant Opacity cannot read linked Alpha. Choose Material Opacity and Optics for supported textures or Opaque Geometry for first surfaces.')
    transmission = shader.inputs.get('Transmission Weight') or shader.inputs.get('Transmission')
    if transmission and (transmission.is_linked or transmission.default_value > 0):
        raise ValueError(f'{material.name}: Constant Opacity cannot read glass transmission. Choose Material Opacity and Optics and enable Refracted Crypto, or Opaque Geometry for first surfaces.')
    return float(alpha.default_value)


def export(scene, depsgraph, folder, settings, cancel=lambda: False, motion=None):
    width = max(1, int(scene.render.resolution_x * scene.render.resolution_percentage / 100))
    height = max(1, int(scene.render.resolution_y * scene.render.resolution_percentage / 100))
    camera_type, camera, transform = camera_settings(scene, depsgraph, width, height, folder, motion)
    manifest, bit_names, exported = {}, {}, []
    kinds = {'positions': settings.positions or settings.depth, 'normals': settings.normals,
             'uv': settings.uv, 'refp': settings.reference_position, 'refn': settings.reference_normal,
             'p0': settings.initial_position, 'support_resume_render': settings.fragment_stats}
    info = dict(width=width, height=height, frame=scene.frame_current, layer=depsgraph.view_layer.name,
                camera_to_world=[list(row) for row in transform], passes=kinds,
                include_position=settings.positions, include_depth=settings.depth,
                id_depth=settings.id_depth, manifest=manifest, objects=exported, warnings=[],
                dof=camera.get('dof') == 'true', motion_blur=bool(motion),
                shutter=motion['offsets'] if motion else None,
                requested_execution_mode=settings.execution_mode,
                execution_mode='scalar' if settings.reflected or settings.refracted else settings.execution_mode,
                reflected=settings.reflected, refracted=settings.refracted)
    if settings.reflected or settings.refracted:
        info['warnings'].append('Reflected/refracted Cryptomatte uses scalar CPU: these native passes are not supported by MoonRay vector/XPU mode.')
    geometries, assignments = [], []
    with (folder / 'scene.rdla').open('w', encoding='utf-8', newline='\n') as stream:
        from .materials import Translator, uv_key, quoted
        translator = Translator(stream,folder,scene,settings,info)
        stream.write('-- Generated by MoonRay Crypto for Blender\n')
        stream.write(f'camera = {camera_type}("camera") {{\n')
        for key, value in camera.items():
            stream.write(f'[{json.dumps(key)}] = {value},\n')
        stream.write('}\nSceneVariables {\n["camera"] = camera, ["layer"] = Layer("layer"),\n')
        for key, value in {'image_width': width, 'image_height': height, 'pixel_samples': settings.samples,
                           'max_depth': settings.max_bounces if settings.reflected or settings.refracted else 0,
                           'max_mirror_depth': settings.max_bounces, 'max_glossy_depth': settings.max_bounces,
                           'max_diffuse_depth': 0, 'light_samples': 1,
                           'frame': scene.frame_current, 'fps': scene.render.fps/scene.render.fps_base,
                           'scene_scale': 1.}.items():
            stream.write(f'[{json.dumps(key)}] = {value},\n')
        stream.write('["deep_id_attribute_names"] = {"crypto_id"},\n')
        stream.write(f'["enable_motion_blur"] = {str(bool(motion)).lower()}, ["enable_dof"] = {str(info["dof"]).lower()},\n')
        if motion:
            array(stream, 'motion_steps', (number(v) for v in motion['offsets']))
            stream.write('["slerp_xforms"] = true,\n')
        stream.write('}\n')
        stream.write('LightSet("lights") {}\n')
        for instance in depsgraph.object_instances:
            if cancel():
                raise InterruptedError('Render cancelled during scene export.')
            obj = instance.object
            if not instance.show_self or obj.hide_render or not getattr(obj, 'visible_camera', True):
                continue
            if obj.type in {'VOLUME', 'CURVES', 'POINTCLOUD'}:
                raise ValueError(f'{obj.name}: {obj.type} is not supported yet. Convert visible geometry to a mesh or exclude it from this view layer.')
            if obj.type not in MESH_TYPES:
                continue
            source = obj.original
            name = str(source.get('moonray_crypto_name', '') or source.name_full)
            if instance.is_instance and settings.instance_ids:
                parent = instance.parent.original.name_full if instance.parent else 'instance'
                persistent = '.'.join(str(i) for i in instance.persistent_id if i != 2147483647)
                name = parent + '/' + name + '/' + persistent
            identifier, bits = float_id(name)
            if bits in bit_names and bit_names[bits] != name:
                raise ValueError('Cryptomatte hash collision between ' + name + ' and ' + bit_names[bits] + '. Rename one object.')
            bit_names[bits] = name
            manifest[name] = f'{murmur32(name):08x}'
            mesh = obj.to_mesh(preserve_all_data_layers=True, depsgraph=depsgraph)
            try:
                if not mesh or not mesh.polygons:
                    continue
                mesh.calc_loop_triangles()
                endpoints = None
                if motion:
                    from .motion import instance_key, topology
                    key = instance_key(instance)
                    if key not in motion['objects'][0] or topology(mesh) != motion['objects'][0][key]['topology']:
                        raise ValueError(obj.name + ': topology/visibility changes within the shutter. Shorten the shutter or disable motion blur.')
                    endpoints = [sample[key] for sample in motion['objects']]
                index = len(geometries)
                geo = f'geo_{index}'
                data = f'id_{index}'
                geometries.append(geo)
                stream.write(f'UserData("{data}") {{ ["float_key"] = "crypto_id", ["float_values_0"] = {{{number(identifier)}}}, ["rate"] = "constant" }}\n')
                attrs = [data]
                if settings.opacity_mode == 'MATERIAL':
                    for layer in mesh.uv_layers:
                        attr_name = geo + '_' + uv_key(layer.name)
                        attrs.append(attr_name)
                        stream.write(f'UserData("{attr_name}") {{ ["vec2f_key"] = "{uv_key(layer.name)}", ["rate"] = "face varying",\n')
                        array(stream,'vec2f_values_0',(vec(layer.data[i].uv,'Vec2') for triangle in mesh.loop_triangles for i in triangle.loops))
                        stream.write('}\n')
                if endpoints:
                    normal_attr = geo + '_N'
                    attrs.append(normal_attr)
                    stream.write(f'UserData("{normal_attr}") {{ ["vec3f_key"] = "N", ["rate"] = "face varying",\n')
                    for step, sample in enumerate(endpoints):
                        values = sample['normals']
                        array(stream, f'vec3f_values_{step}', (vec(values[i*3:i*3+3])
                            for triangle in mesh.loop_triangles for i in triangle.loops))
                    stream.write('}\n')
                for enabled, key in ((settings.reference_position, 'ref_P'), (settings.reference_normal, 'ref_N'),
                                      (settings.initial_position, 'p0')):
                    if not enabled:
                        continue
                    attribute = mesh.attributes.get(key)
                    if not attribute or attribute.data_type != 'FLOAT_VECTOR' or attribute.domain not in {'POINT', 'CORNER'}:
                        raise ValueError(f'{obj.name}: pass requires a FLOAT_VECTOR attribute named {key} on points or face corners. Supply it or disable that optional pass.')
                    attr_name = geo + '_' + key
                    attrs.append(attr_name)
                    stream.write(f'UserData("{attr_name}") {{ ["vec3f_key"] = "{key}", ["rate"] = "' + ('vertex' if attribute.domain == 'POINT' else 'face varying') + '",\n')
                    values = (d.vector for d in attribute.data) if attribute.domain == 'POINT' else (
                        attribute.data[i].vector for triangle in mesh.loop_triangles for i in triangle.loops)
                    array(stream, 'vec3f_values_0', (vec(v) for v in values))
                    stream.write('}\n')
                xform = f'blur({matrix(endpoints[0]["matrix"])}, {matrix(endpoints[1]["matrix"])})' if endpoints else matrix(instance.matrix_world)
                stream.write(f'RdlMeshGeometry("{geo}") {{ ["node_xform"] = {xform},\n')
                stream.write('["is_subd"] = false, ["smooth_normal"] = false, ["side_type"] = "force two-sided",\n')
                if instance.matrix_world.to_3x3().determinant() < 0:
                    stream.write('["orientation"] = "left-handed",\n')
                if endpoints:
                    stream.write('["motion_blur_type"] = "frame delta",\n')
                    for step, sample in enumerate(endpoints):
                        values = sample['points']
                        array(stream, f'vertex_list_{step}', (vec(values[i:i+3]) for i in range(0,len(values),3)))
                else:
                    array(stream, 'vertex_list_0', (vec(v.co) for v in mesh.vertices))
                array(stream, 'face_vertex_count', ('3' for _ in mesh.loop_triangles))
                # Keep reflected transforms explicit; MoonRay transforms the
                # supplied corner normals along with the geometry.
                array(stream, 'vertices_by_index', (str(i) for triangle in mesh.loop_triangles for i in triangle.vertices))
                if not endpoints:
                    array(stream, 'normal_list', (vec(mesh.corner_normals[i].vector) for triangle in mesh.loop_triangles for i in triangle.loops))
                uv = next((layer for layer in mesh.uv_layers if layer.active_render), mesh.uv_layers.active)
                if settings.uv or settings.opacity_mode == 'MATERIAL':
                    if uv:
                        array(stream, 'uv_list', (vec(uv.data[i].uv, 'Vec2') for triangle in mesh.loop_triangles for i in triangle.loops))
                    else:
                        array(stream, 'uv_list', ('Vec2(0,0)' for triangle in mesh.loop_triangles for _ in range(3)))
                        info['warnings'].append(obj.name + ': no active UV map; CryptoUV is zero.')
                array(stream, 'primitive_attributes', (f'UserData("{a}")' for a in attrs))
                groups = {}
                for i, triangle in enumerate(mesh.loop_triangles):
                    groups.setdefault(triangle.material_index, []).append(i)
                array(stream, 'part_list', (f'"slot_{slot}"' for slot in groups))
                array(stream, 'part_face_count_list', (str(len(faces)) for faces in groups.values()))
                array(stream, 'part_face_indices', (str(i) for faces in groups.values() for i in faces))
                stream.write('}\n')
                for slot in groups:
                    mat = mesh.materials[slot] if slot < len(mesh.materials) else None
                    mat_name = f'mat_{index}_{slot}'
                    translator.uv_names = {layer.name for layer in mesh.uv_layers}
                    translator.active_uv_name = uv.name if uv else ''
                    shader = translator.material(mat,mat_name,name)
                    assignments.append(f'{{RdlMeshGeometry("{geo}"), "slot_{slot}", {shader}, LightSet("lights")}}')
                exported.append(dict(name=name, source=source.name_full, triangles=len(mesh.loop_triangles), id_bits=f'{bits:08x}'))
            finally:
                obj.to_mesh_clear()
        if not geometries:
            raise ValueError('No render-visible mesh geometry in the active view layer.')
        stream.write('GeometrySet("all") {' + ','.join(f'RdlMeshGeometry("{g}")' for g in geometries) + '}\n')
        stream.write('Layer("layer") {' + ','.join(assignments) + '}\n')
        stream.write('RenderOutput("crypto") { ["result"] = "cryptomatte", ["file_name"] = "raw.exr", ["channel_format"] = "float", ["compression"] = "zip",\n')
        stream.write(f'["cryptomatte_depth"] = {settings.id_depth},\n')
        stream.write(f'["cryptomatte_record_reflected"] = {str(settings.reflected).lower()},\n')
        stream.write(f'["cryptomatte_record_refracted"] = {str(settings.refracted).lower()},\n')
        for key, enabled in kinds.items():
            attr = 'cryptomatte_' + (key if key == 'support_resume_render' else 'output_' + key)
            stream.write(f'[{json.dumps(attr)}] = {str(enabled).lower()},\n')
        stream.write('}\n')
        # Request attributes so the geometry pipeline retains them for crypto.
        for i, key in enumerate(['crypto_id'] + (['N'] if motion else []) + [key for enabled, key in (
                (settings.reference_position, 'ref_P'), (settings.reference_normal, 'ref_N'), (settings.initial_position, 'p0')) if enabled]):
            kind = 'FLOAT' if key == 'crypto_id' else 'VEC3F'
            stream.write(f'RenderOutput("retain_{i}") {{ ["result"] = "primitive attribute", ["primitive_attribute"] = "{key}", ["primitive_attribute_type"] = "{kind}", ["file_name"] = "retain_{i}.exr" }}\n')
        for label, result in (('preview', 'beauty'), ('alpha', 'alpha')):
            stream.write(f'RenderOutput("{label}") {{ ["result"] = "{result}", ["file_name"] = "preview.exr", ["channel_format"] = "float", ["compression"] = "zip" }}\n')
    info['warnings'] = sorted(set(info['warnings']))
    (folder / 'scene.json').write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding='utf-8')
    return info
