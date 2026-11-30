# SPDX-License-Identifier: GPL-3.0-or-later
"""Sample the rendered depsgraph at shutter endpoints, restoring its frame on exit."""
from array import array
import hashlib
import math


def instance_key(instance):
    return (instance.object.original.as_pointer(),
            instance.parent.original.as_pointer() if instance.is_instance and instance.parent else 0,
            tuple(instance.persistent_id) if instance.is_instance else ())


def topology(mesh):
    indices = array('i', [0]) * (len(mesh.loop_triangles) * 3)
    mesh.loop_triangles.foreach_get('vertices', indices)
    slots = array('i', [0]) * len(mesh.loop_triangles)
    mesh.loop_triangles.foreach_get('material_index', slots)
    return (len(mesh.vertices), len(mesh.loops), hashlib.sha256(indices.tobytes()+slots.tobytes()).hexdigest())


def capture(engine, depsgraph, enabled, shutter, position):
    if not enabled or shutter <= 0:
        return None
    frame = depsgraph.scene_eval.frame_current
    subframe = depsgraph.scene_eval.frame_subframe
    origin = frame + subframe
    offsets = {'CENTER': (-shutter/2, shutter/2), 'START': (0., shutter), 'END': (-shutter, 0.)}[position]
    snapshots, cameras = [], []
    try:
        for offset in offsets:
            time = origin + offset
            engine.frame_set(math.floor(time), subframe=time-math.floor(time))
            if engine.test_break():
                raise InterruptedError('Cancelled while sampling motion blur.')
            scene = depsgraph.scene_eval
            cameras.append((scene.camera.matrix_world.normalized().copy(), scene.camera.data.lens))
            objects = {}
            for instance in depsgraph.object_instances:
                if engine.test_break():
                    raise InterruptedError('Cancelled while sampling motion blur.')
                obj = instance.object
                if not instance.show_self or obj.hide_render or obj.type not in {'MESH','CURVE','SURFACE','FONT','META'}:
                    continue
                mesh = obj.to_mesh(preserve_all_data_layers=True, depsgraph=depsgraph)
                try:
                    if not mesh or not mesh.polygons:
                        continue
                    mesh.calc_loop_triangles()
                    points = array('f', [0.]) * (len(mesh.vertices)*3)
                    mesh.vertices.foreach_get('co', points)
                    normals = array('f', [0.]) * (len(mesh.corner_normals)*3)
                    mesh.corner_normals.foreach_get('vector', normals)
                    objects[instance_key(instance)] = dict(matrix=instance.matrix_world.copy(), points=points,
                        normals=normals, topology=topology(mesh))
                finally:
                    obj.to_mesh_clear()
            snapshots.append(objects)
        if snapshots[0].keys() != snapshots[1].keys():
            raise ValueError('Render-visible instances appear/disappear within the shutter. Shorten the shutter or disable motion blur for this frame.')
        for key in snapshots[0]:
            if snapshots[0][key]['topology'] != snapshots[1][key]['topology']:
                raise ValueError('Mesh topology changes during the shutter. Motion blur requires matching vertex/face topology at both endpoints.')
        return dict(offsets=offsets, objects=snapshots, cameras=cameras, frame=frame, subframe=subframe)
    finally:
        engine.frame_set(frame, subframe=subframe)
