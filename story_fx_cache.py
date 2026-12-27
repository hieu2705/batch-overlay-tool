"""Queue-scoped, lossless reuse of long green-screen clips for narrated photos."""
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from fractions import Fraction
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import story_accel as accel
import story_render as engine

_GIB = 1024**3


def _stamp(path):
    st = Path(path).stat()
    return st.st_size, st.st_mtime_ns


@dataclass(frozen=True)
class Prepared:
    path: Path
    layer: dict
    stamp: tuple
    size: tuple
    fps: int
    duration: float

    def matches(self, layer, size, fps):
        if self.layer != layer or self.size != tuple(size) or self.fps != fps:
            return False
        try:
            return self.path.is_file() and _stamp(layer['path']) == self.stamp
        except OSError:
            return False


def _candidate(p, probe):
    # Only the two-layer JPEG + keyed clip graph uses this exact color negotiation.
    photo = p['layers'][0]
    active = [l for l in p['layers'] if l['enabled'] and l['opacity'] and engine.layer_path(p, l)]
    if (len(active) != 2 or active[0] is not photo or photo['kind'] != 'photo'
            or photo['start'] or photo['end'] or photo['key'] or photo['opacity'] != 100
            or Path(photo['path']).suffix.lower() not in ('.jpg', '.jpeg')):
        return
    layer = active[1]
    if (not engine._green_effect(layer) or Path(layer['path']).suffix.lower() in engine.IMAGES
            or any(layer[k] for k in ('motion', 'angle', 'offset', 'start', 'end', 'brightness'))
            or any(layer[k] != 100 for k in ('opacity', 'saturation', 'contrast'))):
        return
    size = tuple(map(int, p['size'].split('x')))
    fps = p['fps']
    info = engine.probe(probe, layer['path'])
    if engine._geometry(layer, info, *size)[1] != size:
        return
    video = info['video']
    rate = Fraction(video['avg_frame_rate'])
    duration = float(video['duration'])
    count = round(duration * fps)
    if (not 300 < count <= 18000 or not math.isclose(duration * fps, count, abs_tol=.0001)
            or rate not in (fps, 2*fps) or rate != Fraction(video['r_frame_rate'])
            or float(video['start_time']) != 0 or int(video['nb_frames']) != count*rate/fps
            or abs(duration - info['dur']) >= 1 / float(rate)):
        return
    image = engine.probe(probe, photo['path'])['video']
    if (image.get('color_range'), image.get('color_space')) != ('pc', 'bt470bg'):
        return
    source = engine.probe(probe, p['source'])['dur'] if p['source'] else 0
    seconds = engine.duration(p, source)
    if seconds <= 0:
        return
    chain = engine._visual(layer, info, *size, fps, 0, 0, duration, False, None, cache_jpeg=True)
    key = (layer['path'], _stamp(layer['path']), size, fps, count, chain)
    return key, seconds, layer


def _choose(jobs, plans, probe, stop):
    groups = {}
    for i, item in jobs:
        if stop.is_set():
            raise engine.Cancelled()
        p = item['project']
        if plans[p['encoder']] != 'nvenc':
            continue
        try:
            candidate = _candidate(p, probe)
        except (OSError, ValueError, ArithmeticError, TypeError, KeyError, subprocess.SubprocessError):
            continue
        if candidate:
            key, seconds, layer = candidate
            groups.setdefault(key, []).append((i, seconds, layer))
    # Keep at most one temporary movie. Amortize preparation over the whole queue.
    worthwhile = [(key, rows) for key, rows in groups.items()
                  if len(rows) > 1 and sum(r[1] for r in rows) >= 4*key[4]/key[3]]
    return max(worthwhile, key=lambda pair: sum(r[1] for r in pair[1]), default=None)


def _encode(binary, work, key, limit, stop, notify):
    source, stamp, size, fps, count, chain = key
    target = work/'effect.nut'
    # MagicYUV carries all four planes exactly, but expects limited-range tags.
    # Change only the tag here and restore it before overlay. Never rescale samples.
    cmd = [str(binary), '-nostdin', '-v', 'error', '-xerror', '-filter_complex_threads', '4']
    engine._input(cmd, source)
    cmd += ['-filter_complex', '[0:v]'+chain+',setparams=range=tv[fx]',
            '-map', '[fx]', '-an', '-c:v', 'magicyuv', '-pix_fmt', 'yuva444p',
            '-threads', '6', '-fs', str(limit), '-progress', 'pipe:1', '-n', str(target)]
    start = time.monotonic()
    frames = 0
    notify(0)
    with (work/'progress.txt').open('wb') as progress, subprocess.Popen(
            cmd, cwd=work, stdin=subprocess.DEVNULL, stdout=progress, stderr=subprocess.DEVNULL,
            creationflags=engine.NOWIN) as proc:
        try:
            with (work/'progress.txt').open('rb') as reader:
                while True:
                    done = proc.poll() is not None
                    if stop.is_set():
                        raise engine.Cancelled()
                    for line in reader:
                        if line.startswith(b'frame=') and line.endswith(b'\n'):
                            frames = int(line.split(b'=')[1])
                            notify(min(99, int(100*frames/count)))
                    if done:
                        break
                    if time.monotonic() - start > max(90, 2*count/fps):
                        raise RuntimeError('Chuẩn bị lớp phủ quá lâu.')
                    stop.wait(.25)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    if (proc.returncode or frames != count or not target.is_file()
            or not 0 < target.stat().st_size < limit or _stamp(source) != stamp):
        raise RuntimeError('Không tạo được một chu kỳ hiệu ứng đầy đủ.')
    return target


@contextmanager
def shared_effect(jobs, plans, ffmpeg, ffprobe, folder, stop, log, notify):
    """Hold the file until all workers exit. Never persist a cache path in project JSON."""
    prepared = {}
    with ExitStack() as stack:
        try:
            binary = accel.binary_for(ffmpeg) if len(jobs) > 1 else None
            choice = _choose(jobs, plans, ffprobe, stop) if binary else None
            if choice:
                key, rows = choice
                source, stamp, size, fps, count, _ = key
                folder = Path(folder).absolute()
                folder.mkdir(exist_ok=True, parents=True)
                limit = min(12*_GIB, shutil.disk_usage(folder).free // 2)
                if limit < max(_GIB, count*size[0]*size[1]*3//5):
                    raise OSError('Không đủ chỗ trống để dùng chung hiệu ứng.')
                temp = tempfile.TemporaryDirectory(dir=folder, prefix='overlay_fx_', ignore_cleanup_errors=True)
                work = Path(stack.enter_context(temp))
                started = time.monotonic()
                log(f'[Làm ảnh] Chuẩn bị lớp phủ {Path(source).name} cho {len(rows)} video.')
                path = _encode(binary, work, key, limit, stop, notify)
                log(f'[Làm ảnh] Dùng chung {count} khung hiệu ứng • {time.monotonic()-started:.1f}s'
                    f' • {path.stat().st_size/1e9:.2f} GB tạm.')
                prepared = {i: Prepared(path, layer.copy(), stamp, size, fps, count/fps)
                            for i, _, layer in rows}
        except engine.Cancelled:
            stop.set()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            # Drop a truncated file before the ordinary exports need the space.
            stack.close()
            log(f'[Làm ảnh] Dùng hiệu ứng gốc cho từng video. {exc}')
        yield prepared
