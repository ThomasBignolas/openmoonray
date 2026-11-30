# SPDX-License-Identifier: GPL-3.0-or-later
"""Cryptomatte's MurmurHash3_32 and uint32_to_float32 conventions."""
import struct


def murmur32(text):
    data = text.encode('utf-8')
    h = 0
    for offset in range(0, len(data) // 4 * 4, 4):
        k = int.from_bytes(data[offset:offset + 4], 'little')
        k = (k * 0xcc9e2d51) & 0xffffffff
        k = ((k << 15) | (k >> 17)) & 0xffffffff
        k = (k * 0x1b873593) & 0xffffffff
        h ^= k
        h = ((h << 13) | (h >> 19)) & 0xffffffff
        h = (h * 5 + 0xe6546b64) & 0xffffffff
    tail = data[len(data) // 4 * 4:]
    if tail:
        k = int.from_bytes(tail, 'little')
        k = (k * 0xcc9e2d51) & 0xffffffff
        k = ((k << 15) | (k >> 17)) & 0xffffffff
        h ^= (k * 0x1b873593) & 0xffffffff
    h ^= len(data)
    h ^= h >> 16
    h = (h * 0x85ebca6b) & 0xffffffff
    h ^= h >> 13
    h = (h * 0xc2b2ae35) & 0xffffffff
    h ^= h >> 16
    return h


def float_id(name):
    bits = murmur32(name)
    if (bits >> 23) & 255 in (0, 255):
        bits ^= 1 << 23
    return struct.unpack('<f', struct.pack('<I', bits))[0], bits


def preview_color(name):
    bits = murmur32(name)
    return tuple(.12 + .75 * ((bits >> shift) & 255) / 255 for shift in (0, 8, 16))
