"""Bounded, lossless photo-cycle reuse and an OpenCL rotation stage for NVENC."""
from fractions import Fraction
import math
from pathlib import Path

import psutil


def period(layer, motion, fps, channels=('rotation', 'scale')):
    """Smallest integer frame offset returning every enabled track to its phase."""
    frames = 1
    if motion:
        for channel in channels:
            points = getattr(motion, channel)
            amount = layer['shake' if channel == 'rotation' else 'zoom']
            if amount and len({val for _, val in points}) > 1:
                ticks = Fraction(str(points[-1][0])) * fps / Fraction(str(layer['speed']))
                frames = math.lcm(frames, ticks.numerator)
    return frames


def cache_frames(layer, motion, fps, size, seconds):
    # Cache only the composited opaque base, before subtitles, video and FX.
    if motion and ((layer['shake'] and motion.rotation[0][1] != motion.rotation[-1][1]) or
                   (layer['zoom'] and motion.scale[0][1] != motion.scale[-1][1])):
        return 0
    count = period(layer, motion, fps)
    if count > 900 or seconds * fps < count * 1.25:
        return 0
    width, height = size
    reserved = (count+8) * (width+64) * (height+32) * 3
    try:
        available = psutil.virtual_memory().available
    except (OSError, RuntimeError):
        return 0
    return count if reserved <= min(3*1024**3, available//5) else 0


def effect_cycle(stream, fps, size, seconds):
    """Reuse one short, constant-rate video cycle after keying. FX audio is unused."""
    try:
        count = int(stream['nb_frames'])
        if (count <= 0 or count > 300 or seconds*fps < count*1.5 or
                Fraction(stream['avg_frame_rate']) != fps or
                Fraction(stream['r_frame_rate']) != fps or
                float(stream['start_time']) != 0 or
                not math.isclose(float(stream['duration'])*fps, count, abs_tol=.0001)):
            return 0
        w, h = size
        # One YUVA buffer per export, on top of the photo budget. Allow for
        # alignment, filter latency and up to three concurrent exports.
        cost = (count+8)*(w+64)*(h+32)*4
        budget = min(1280*1024**2, psutil.virtual_memory().available//12)
        return count if cost <= budget else 0
    except (KeyError, TypeError, ValueError, ZeroDivisionError, OSError, RuntimeError):
        return 0


def repeat(count, fps, seconds):
    """Each loop is clipped to the original timeline, including a partial last cycle."""
    return (f'trim=end_frame={count},loop=loop=-1:size={count}:start=0,'
            f'settb=1/{fps},setpts=N,trim=duration={seconds:.7f}')


def rounding_frames(layer, motion, count, fps, start, width):
    # FFmpeg rounds the scaled width to an even integer. At an odd pixel,
    # floating point errors in the absolute PTS can change the tie-break.
    # Re-evaluate just these frames at their original timestamps.
    indices = []
    for i in range(count):
        mag, _ = motion.at((start + i/fps)*layer['speed'])
        pixels = width * max(.01, 1+(mag-1)*layer['zoom']/100)
        if abs(pixels % 2 - 1) < .0001:
            indices.append(i)
    if not indices:
        return ''
    if 3 * len(indices) >= count:
        return None
    step = math.gcd(count, *(i - indices[0] for i in indices))
    if count // step == len(indices):
        return f'eq(mod(n,{step}),{indices[0]})'
    if len(indices) > 32:
        return None
    return '+'.join(f'eq(mod(n,{count}),{i})' for i in indices)


def plan_zoom(plan, layer, motion, fps, start, seconds, width, height, scale_filter, chain):
    """Reuse a short rotation cycle before zoom, then the full cycle once cropped."""
    rotation = period(layer, motion, fps, ('rotation',))
    count = plan['cycle']
    rotation_cached = False
    # Avoid holding a large second buffer for slowly repeating rotations.
    if (1 < rotation < (count or seconds*fps) and rotation <= 900 and
            rotation*1.25 <= seconds*fps and motion.rotation[0][1] == motion.rotation[-1][1]):
        try:
            budget = min(3*1024**3, psutil.virtual_memory().available//5)
        except (OSError, RuntimeError):
            budget = 0
        rotation_bytes = (rotation+8)*(width+64)*(height+32)*4
        if rotation_bytes + plan['reserved'] <= budget:
            chain.append(repeat(rotation, fps, seconds))
            rotation_cached = True
    if count:
        pattern = rounding_frames(layer, motion, count, fps, start, width)
        if pattern is None or (pattern and rotation > 1 and not rotation_cached):
            # Do not hold a second full cycle for irregular/custom motion.
            plan['cycle'] = 0
        elif pattern:
            plan.update(pattern=pattern, zoom=scale_filter)
            return
    chain.append(scale_filter)


def composite_photo(graph, base, label, overlay, plan, fps, seconds):
    """Keep arbitrary overlays and individual captions downstream of all reuse."""
    count = plan['cycle']
    loop = repeat(count, fps, seconds)
    if not plan.get('pattern'):
        graph.append(f'[v0]{label}{overlay},{loop}[v1]')
        return
    select = plan['pattern']
    scale = plan['zoom']
    # Retain PTS through both branches. Only boundary frames pass through
    # the second scale operation. They get their own opaque background so
    # transparent photos are never composited onto themselves.
    graph.extend([
        f'{label}split=2[primary][ties]',
        f'[primary]trim=end_frame={count},{scale}[zoombase]',
        f"[v0][zoombase]{overlay},{loop},select='not({select})'[normal]",
        f"[ties]select='{select}',{scale}[zoomfix]",
        f"{base},select='{select}'[under]",
        f'[under][zoomfix]{overlay}[fixed]',
        f'[normal][fixed]interleave=nb_inputs=2,settb=1/{fps},setpts=N[v1]',
    ])


def _sine(q):
    """16-bit fixed-point transform coefficients on the FFmpeg rotate grid.

    See https://github.com/FFmpeg/FFmpeg/blob/n7.1/libavfilter/vf_rotate.c
    Truncate each polynomial term towards zero before accumulating.
    """
    pi = 3294199
    sign = -1 if q < 0 else 1
    q = abs(q) % (pi * 2)
    if q > pi:
        sign *= -1
        q -= pi
    q = min(q, pi - q)
    squared = q*q >> 20
    term = q
    value = q
    for coeff in (6, 20, 42, 72):
        term = -(term * squared // (coeff << 20)) if term >= 0 else (-term * squared // (coeff << 20))
        value += term
    return (sign * value + 8) >> 4


def rotation_table(layer, motion, fps, start):
    if not motion or not layer['shake'] or len({v for _, v in motion.rotation}) <= 1:
        return []
    count = period(layer, motion, fps, ('rotation',))
    if count > 1024 or motion.rotation[0][1] != motion.rotation[-1][1]:
        return []
    table = []
    for i in range(count):
        clock = (i / fps + start) * layer['speed']
        angle = layer['angle'] + motion.at(clock)[1] * (layer['shake']/100)
        if abs(angle) > 45:
            return []
        q = int((angle * math.pi / 180) * 1048576)
        table.append((_sine(q + 1647099), _sine(q)))
    return table


def binary_for(ffmpeg):
    # Use only the companion shipped alongside our current FFmpeg.
    path = Path(ffmpeg)
    if not path.is_absolute():
        return None
    binary = path.with_name('ffmpeg-gpu.exe')
    return binary if binary.is_file() else None


def write_program(work, table):
    # Numeric constants only. Source files are private to the current export.
    coeffs = ','.join(f'(int2)({c},{s})' for c,s in table)
    program = f'__constant int2 params[{len(table)}] = {{{coeffs}}};\n' + _PROGRAM
    (work / 'rotation.cl').write_text(program, encoding='ascii')


_PROGRAM = r"""
const sampler_t point = CLK_NORMALIZED_COORDS_FALSE | CLK_ADDRESS_CLAMP_TO_EDGE | CLK_FILTER_NEAREST;
inline uint pixel(read_only image2d_t src, int2 at) {
    return convert_uint_rte(255.0f * read_imagef(src,point,at).x);
}
__kernel void spin(write_only image2d_t dst, uint frame, read_only image2d_t src) {
    int2 xy = (int2)(get_global_id(0),get_global_id(1));
    int2 sz = get_image_dim(src);
    int2 half_span = get_image_dim(dst) - 1;
    int2 cs = params[frame % (sizeof(params)/sizeof(int2))];
    int2 across = (int2)(cs.x,-cs.y);
    int2 down = cs.yx;
    int2 uv = ((sz-1)<<15) + across*xy.x + down*xy.y
            - (across*half_span.x)/2 - (down*half_span.y)/2;
    int2 base = uv>>16;
    uint result = 0;
    if (all(base >= -1) && all(base <= sz)) {
        base = clamp(base,(int2)(0),sz-1);
        uint x = uv.x & 65535;
        uint y = uv.y & 65535;
        uint top = pixel(src,base)*(65536-x) + pixel(src,base+(int2)(1,0))*x;
        uint bottom = pixel(src,base+(int2)(0,1))*(65536-x) + pixel(src,base+1)*x;
        result = (uint)(((ulong)top*(65536-y) + (ulong)bottom*y)>>32);
    }
    write_imagef(dst,xy,(float4)(result * (1.0f/255.0f)));
}
"""
