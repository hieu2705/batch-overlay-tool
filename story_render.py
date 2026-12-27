"""Project format and a shared FFmpeg compositor for previews and exports."""
import functools
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time

from PIL import Image
import story_accel as accel
from premiere_motion import Motion, builtin_motions
from story_captions import default_style, validate_cues, validate_style, write_ass

NOWIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
SIZES = ('1280x720', '1920x1080', '1080x1920', '720x1280')
FPS = (24, 25, 30, 50, 60)
IMAGES = {'.jpeg', '.jpg', '.png', '.webp', '.bmp', '.tif', '.tiff'}
MAX_TIME = 86400
MAX_LAYERS = 48
LIMITS = dict(x=(-100, 200), y=(-100, 200), scale=(1, 500), angle=(-360, 360),
              opacity=(0, 100), start=(0, MAX_TIME), end=(0, MAX_TIME), offset=(0, MAX_TIME),
              speed=(0.05, 8), zoom=(0, 300), shake=(-300, 300),
              left=(0, 98), right=(0, 98), top=(0, 98), bottom=(0, 98),
              tolerance=(1, 100), softness=(0, 100), brightness=(-100, 100),
              contrast=(0, 200), saturation=(0, 300))
DEFAULT_MOTION = 'Lắc nhẹ theo mẫu'


class Cancelled(Exception):
    pass


def new_layer(kind, name, **kwargs):
    d = dict(kind=kind, name=name, path='', enabled=True, x=50, y=50, scale=100, angle=0,
             fit='width', opacity=100, start=0, end=0, offset=0, motion='', speed=1,
             zoom=100, shake=100, left=0, right=0, top=0, bottom=0, mirror=False,
             key='', tolerance=16, softness=8, brightness=0, contrast=100, saturation=100)
    d.update(kwargs)
    return d


def default_project():
    motion = Motion(DEFAULT_MOTION, 2, rotation=((0, 0), (1, 3), (2, 0)))
    return dict(schema=1, source='', trim_start=0, trim_end=0, duration=30, volume=100,
                size=SIZES[0], fps=30, background='#101010', output_dir='', encoder='auto',
                motions=[m.to_dict() for m in [motion, *builtin_motions()]],
                layers=[
                    new_layer('photo', 'Ảnh nền', fit='cover', scale=110, motion=DEFAULT_MOTION),
                    new_layer('source', 'Hình video nguồn', fit='contain', enabled=False),
                    new_layer('effect', 'Góc trên phải', x=89, y=19, scale=20),
                    new_layer('effect', 'Góc dưới trái', x=10, y=94, scale=16)],
                subtitles=dict(enabled=True, cues=[], style=default_style()))


def _num(value, lo, hi, label):
    if type(value) not in (int, float) or not lo <= value <= hi:
        raise ValueError(f'{label} cần nằm trong khoảng {lo} – {hi}.')
    return value


def _color(value):
    if not isinstance(value, str) or not re.fullmatch(r'#[0-9A-Fa-f]{6}', value):
        raise ValueError('Màu không hợp lệ.')
    return '0x' + value[1:]


def validate(p):
    if not isinstance(p, dict) or p.get('schema') != 1 or p['size'] not in SIZES or p['fps'] not in FPS:
        raise ValueError('Định dạng dự án, độ phân giải hoặc FPS không hợp lệ.')
    _color(p['background'])
    for key in ('trim_start', 'trim_end', 'duration'):
        _num(p[key], 0, MAX_TIME, key)
    _num(p['volume'], 0, 400, 'Âm lượng')
    if not isinstance(p['source'], str) or not isinstance(p['output_dir'], str):
        raise ValueError('Đường dẫn không hợp lệ.')
    if p['encoder'] not in ('auto', 'cpu', 'nvenc', 'qsv', 'amf'):
        raise ValueError('Bộ mã hóa không hợp lệ.')
    if not 1 <= len(p['layers']) <= MAX_LAYERS or len(p['motions']) > 256:
        raise ValueError('Số lớp hoặc preset không hợp lệ.')
    motions = {Motion.from_dict(m).name for m in p['motions']}
    if len(motions) != len(p['motions']):
        raise ValueError('Tên preset trùng nhau.')
    if (len(p['layers']) < 4 or p['layers'][0]['kind'] != 'photo' or p['layers'][1]['kind'] != 'source'
            or any(l['kind'] != 'effect' for l in p['layers'][2:])):
        raise ValueError('Dự án thiếu lớp ảnh, video hoặc hiệu ứng.')
    for layer in p['layers']:
        if not isinstance(layer['enabled'], bool) or not isinstance(layer['mirror'], bool):
            raise ValueError('Trạng thái lớp không hợp lệ.')
        if layer['kind'] not in ('photo', 'source', 'effect') or layer['fit'] not in ('cover', 'contain', 'width'):
            raise ValueError('Loại lớp không hợp lệ.')
        for k in ('name', 'path', 'motion', 'key'):
            if not isinstance(layer[k], str):
                raise ValueError('Tên hoặc đường dẫn không hợp lệ.')
        for k, bounds in LIMITS.items():
            _num(layer[k], *bounds, k)
        if layer['key']:
            _color(layer['key'])
        if layer['motion'] and layer['motion'] not in motions:
            raise ValueError('Không tìm thấy chuyển động đã chọn.')
        if (layer['left'] + layer['right'] >= 99 or layer['top'] + layer['bottom'] >= 99 or
                (layer['end'] and layer['end'] <= layer['start'])):
            raise ValueError('Kiểm tra vùng cắt hoặc thời gian của lớp ' + layer['name'])
    if sum(ly['kind'] == 'source' for ly in p['layers']) != 1:
        raise ValueError('Cần đúng một lớp video nguồn.')
    marked = [ly for ly in p['layers'] if ly.get('quick_fx') is not None]
    if len(marked) > 1 or any(ly['kind'] != 'effect' or ly['quick_fx'] is not True or
                              ly['name'] != 'Lớp phủ' for ly in marked) or (marked and len(p['layers']) <= 4):
        raise ValueError('Lớp phủ hiệu ứng không hợp lệ.')
    if not isinstance(p['subtitles']['enabled'], bool):
        raise ValueError('Trạng thái phụ đề không hợp lệ.')
    p['subtitles']['style'] = validate_style(p['subtitles']['style'])
    p['subtitles']['cues'] = validate_cues(p['subtitles']['cues'])
    return p


def load_project(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
        return validate(data)
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        raise ValueError('Tệp dự án bị lỗi hoặc sai định dạng.') from exc


def save_project(p, path):
    validate(p)
    save_json(p, path)


def save_json(p, path):
    path = Path(path)
    data = json.dumps(p, ensure_ascii=False, indent=2, allow_nan=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, suffix='.tmp') as tmp:
        temp_path = Path(tmp.name)
    try:
        temp_path.write_text(data, encoding='utf-8')
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


@functools.lru_cache(maxsize=256)
def _probe(binary, path, mtime, size):
    cmd = [binary, '-v', 'error', '-protocol_whitelist', 'file,pipe',
           '-show_entries', 'stream=codec_type,codec_name,pix_fmt,color_range,color_space,'
           'width,height,duration,start_time,nb_frames,'
           'avg_frame_rate,r_frame_rate:stream_side_data=rotation:format=duration',
           '-of', 'json', path]
    proc = subprocess.run(cmd, capture_output=True, timeout=18, creationflags=NOWIN)
    if proc.returncode:
        raise ValueError('Không đọc được tệp ' + path)
    info = json.loads(proc.stdout)
    streams = info.get('streams', [])
    v = next((st for st in streams if st['codec_type'] == 'video'), {})
    w, h = v.get('width', 0), v.get('height', 0)
    if any(abs(s.get('rotation', 0)) % 180 == 90 for s in v.get('side_data_list', [])):
        w, h = h, w
    dur = float(info.get('format', {}).get('duration') or v.get('duration') or 0)
    return dict(w=w, h=h, dur=dur, video=v, audio=any(st['codec_type'] == 'audio' for st in streams))


def probe(binary, path):
    f = Path(path).absolute()
    if not f.is_file():
        raise ValueError('Không tìm thấy ' + str(f))
    stat = f.stat()
    return _probe(str(binary), str(f), stat.st_mtime_ns, stat.st_size)


def duration(p, source_duration):
    return (source_duration - p['trim_start'] - p['trim_end']) if p['source'] else p['duration']


def layer_path(p, layer):
    return p['source'] if layer['kind'] == 'source' else layer['path']


def _even(v):
    return max(2, 2 * round(v / 2))


def _geometry(layer, info, w, h):
    sw, sh = info['w'], info['h']
    if not sw or not sh:
        raise ValueError('Tệp không có hình ảnh cho lớp ' + layer['name'])
    x = round(sw * layer['left'] / 100)
    y = round(sh * layer['top'] / 100)
    cw = sw - x - round(sw * layer['right'] / 100)
    ch = sh - y - round(sh * layer['bottom'] / 100)
    if min(cw, ch) < 1:
        raise ValueError('Vùng cắt quá nhỏ.')
    fit = {'width': w / cw, 'cover': max(w / cw, h / ch), 'contain': min(w / cw, h / ch)}
    factor = fit[layer['fit']] * layer['scale'] / 100
    return (cw, ch, x, y), (_even(cw * factor), _even(ch * factor))


def _green_effect(layer):
    return layer['kind'] == 'effect' and layer['key'].upper() == '#00FF00'


def _visual(layer, info, w, h, fps, local, delay, length, still, motion, gpu_rotate=False, plan=None,
            *, cache_jpeg=False):
    crop, (cw, ch) = _geometry(layer, info, w, h)
    chain = []
    green_fx = _green_effect(layer)
    # Choose the output samples before expensive per-pixel processing on 60 fps FX.
    if green_fx and not still:
        chain += [f'fps={fps}:start_time=0', 'setpts=PTS-STARTPTS', f'trim=duration={length:.6f}']
    if crop[:2] != (info['w'], info['h']):
        chain.append('crop=%d:%d:%d:%d:exact=1' % crop)
    if layer['mirror']:
        chain.append('hflip')
    chain += [f'scale={cw}:{ch}:flags=bicubic', 'setsar=1']
    if not green_fx:
        chain.append('format=yuva444p')
    if layer['key']:
        key = _color(layer['key'])
        chain += ['format=rgba', f"colorkey={key}:{layer['tolerance']/100}:{layer['softness']/100}"]
        if green_fx:
            # Key on the original color. Neutralize excess green in the foreground
            # before compositing, keeping light flakes bright and alpha unchanged.
            chain.append('despill=type=green:mix=0.5:red=0.9:green=-0.1:blue=0.9:alpha=0')
        # A standalone keying graph must negotiate the same YUV conversion as
        # the full-range JPEG underneath this overlay in the normal compositor.
        chain.append('format=pix_fmts=yuva444p:color_ranges=pc:color_spaces=bt470bg'
                     if cache_jpeg else 'format=yuva444p')
    if layer['brightness'] or layer['contrast'] != 100 or layer['saturation'] != 100:
        chain.append(f"eq=brightness={layer['brightness']/100}:contrast={layer['contrast']/100}:"
                     f"saturation={layer['saturation']/100}")
    if layer['opacity'] != 100:
        chain.append(f"colorchannelmixer=aa={layer['opacity']/100}")
    if still:
        if gpu_rotate:
            chain.extend(['format=yuva444p', 'hwupload'])
        chain += ['loop=loop=-1:size=1:start=0', f'settb=1/{fps}', 'setpts=N']
    elif not green_fx:
        chain += [f'fps={fps}:start_time=0', 'setpts=PTS-STARTPTS']
    if still or not green_fx:
        chain.append(f'trim=duration={length:.6f}')
    if not gpu_rotate:
        chain.append('format=yuva444p')
    zoom, angle = '1', '0'
    max_angle = abs(layer['angle'])
    peak = 1
    if motion:
        zoom, angle = motion.expressions(f"(t+{local:.7f})*{layer['speed']}")
        max_angle += max(abs(a) for _, a in motion.rotation) * abs(layer['shake']) / 100
        peak = max(1, 1 + (max(s for _, s in motion.scale) - 1) * layer['zoom'] / 100)
    if max_angle:
        radians = math.radians(min(90, max_angle))
        # Keep transparent corners outside the original picture while it rotates.
        cw, ch = (_even(min(math.hypot(cw, ch), cw + ch * math.sin(radians))),
                  _even(min(math.hypot(cw, ch), ch + cw * math.sin(radians))))
        expr = f"({layer['angle']}+({angle})*{layer['shake']/100})*PI/180"
        if gpu_rotate:
            chain += [f'program_opencl=source=rotation.cl:kernel=spin:size={cw}x{ch}',
                      'hwdownload', 'format=yuva444p']
        else:
            chain.append(f"rotate=a='{expr}':ow={cw}:oh={ch}:c=none")
    if max(cw, ch) * peak > 12000 or cw * ch * peak * peak > 36_000_000:
        raise ValueError('Lớp quá lớn, hãy giảm tỷ lệ hoặc mức phóng của ' + layer['name'])
    if motion and layer['zoom'] and any(v != 1 for _, v in motion.scale):
        z = f"max(0.01,1+(({zoom})-1)*{layer['zoom']/100})"
        scale_filter = f"scale=w='max(2,2*round(iw*({z})/2))':h=-2:eval=frame:flags=bilinear"
        if plan is None:
            chain.append(scale_filter)
        else:
            accel.plan_zoom(plan, layer, motion, fps, round(local, 7), length, cw, ch, scale_filter, chain)
    chain.append(f'setpts=PTS-STARTPTS+{delay:.7f}/TB')
    return ','.join(chain)


def _input(cmd, path, seek=0, loop=False):
    if loop:
        cmd.extend(['-stream_loop', '-1'])
    if seek > 0:
        cmd.extend(['-ss', f'{seek:.7f}'])
    cmd.extend(['-protocol_whitelist', 'file,pipe', '-threads', '2', '-i', str(Path(path).absolute())])


def _command(p, ffmpeg, ffprobe, work, at, length, size, fps, audio, stop,
             speedup=False, report=None, prepared_fx=None):
    validate(p)
    w, h = size
    source = probe(ffprobe, p['source']) if p['source'] else {}
    full = duration(p, source.get('dur', 0))
    if not 0 < full <= MAX_TIME:
        raise ValueError('Kiểm tra thời lượng hoặc số giây cắt đầu và cuối.')
    at = min(max(0, at), max(0, full - 1 / fps))
    single_frame = not audio and length is None
    length = min(1 / fps if single_frame else (length or full), full - at)
    threads = 4 if speedup else 3
    cmd = [str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-nostdin', '-filter_complex_threads', str(threads)]
    motions = {m['name']: Motion.from_dict(m) for m in p['motions']}
    photo = p['layers'][0]
    plan = None
    spin = False
    if (speedup and photo['enabled'] and photo['opacity'] and photo['path'] and
            Path(photo['path']).suffix.lower() in IMAGES and photo['start'] <= at and
            (not photo['end'] or photo['end'] >= at+length)):
        track = motions.get(photo['motion'])
        cycle = accel.cache_frames(photo, track, fps, size, length)
        plan = dict(cycle=cycle, reserved=(cycle+8)*(w+64)*(h+32)*3 if cycle else 0)
        gpu = accel.binary_for(ffmpeg)
        if gpu:
            table = accel.rotation_table(photo, track, fps, round(at-photo['start'], 7))
            if table:
                accel.write_program(work, table)
                cmd[0] = str(gpu)
                cmd += ['-init_hw_device', 'opencl=ocl:,device_type=gpu,device_vendor=NVIDIA',
                        '-filter_hw_device', 'ocl']
                spin = True
    base = f"color=c={_color(p['background'])}:s={w}x{h}:r={fps}:d={length:.7f},format=yuv444p"
    graph = [base+'[v0]']
    has_audio = audio and source.get('audio') and p['volume'] > 0
    n = 0
    if has_audio:
        _input(cmd, p['source'], p['trim_start'] + at)
        n += 1
    visible = 0
    fx_cycle = 0
    for layer in p['layers']:
        if stop.is_set():
            raise Cancelled()
        path = layer_path(p, layer)
        if not path or not layer['enabled'] or not layer['opacity']:
            continue
        start, end = layer['start'], min(full, layer['end'] or full)
        if start >= min(full, at + length) or end <= max(start, at):
            continue
        local = max(0, at - start)
        delay = max(0, start - at)
        still = Path(path).suffix.lower() in IMAGES
        info = source if layer['kind'] == 'source' else probe(ffprobe, path)
        # FFprobe may report a JPEG as a 0.04 s stream. Seeking inside it
        # drops its only frame. The motion filter still uses the local clock.
        if still:
            seek = 0
        elif layer['kind'] == 'source':
            seek = p['trim_start'] + max(at, start)
        else:
            seek = (layer['offset'] + local) % info['dur'] if info.get('dur') else 0
        span = min(end, at + length) - max(start, at)
        # Input -ss is repeated by -stream_loop at the nearest keyframe.
        # Trim once on the decoded stream if it must cross a loop boundary.
        loop = (not still and not single_frame and layer['kind'] != 'source' and
                (not info['dur'] or seek + span >= info['dur']))
        if not still and single_frame and info['dur']:
            seek = min(seek, max(0, info['dur'] - 1 / p['fps']))
        reuse = 0
        cached = (speedup and audio and not at and not seek and prepared_fx is not None and
                  prepared_fx.matches(layer, size, fps))
        if (not cached and speedup and loop and not fx_cycle and _green_effect(layer) and
                not (seek or delay or layer['motion'] or layer['angle'])):
            reuse = accel.effect_cycle(info.get('video', {}), fps, _geometry(layer, info, w, h)[1], span)
        if cached:
            _input(cmd, prepared_fx.path, loop=span >= prepared_fx.duration)
            chain = (f'setparams=range=pc:colorspace=bt470bg,format=yuva444p,'
                     f'settb=1/{fps},setpts=N,trim=duration={span:.6f}')
        else:
            _input(cmd, path, 0 if loop else seek, loop=loop and not reuse)
            chain = _visual(layer, info, w, h, fps, local, delay, span,
                            still or single_frame, motions.get(layer['motion']), spin and layer is photo,
                            plan if layer is photo else None)
        if loop and seek:
            chain = f'trim=start={seek:.7f},setpts=PTS-STARTPTS,' + chain
        if reuse:
            fx_cycle = reuse
            chain += ',' + accel.repeat(reuse, fps, span)
        graph.append(f'[{n}:v:0]{chain}[s{n}]')
        x, y = layer['x'] * w / 100, layer['y'] * h / 100
        composite = (f"overlay=x='{x}-w/2':y='{y}-h/2':"
                     f"format=yuv444:eof_action=pass:repeatlast=0:enable='gte(t,{delay:.7f})*lt(t,{end-at:.7f})'")
        if plan and layer is photo and plan['cycle']:
            accel.composite_photo(graph, base, f'[s{n}]', composite, plan, fps, length)
        else:
            graph.append(f'[v{visible}][s{n}]' + composite + f'[v{visible+1}]')
        visible += 1
        n += 1
    subs = p['subtitles']
    tail = ''
    if subs['enabled'] and subs['cues']:
        cues = subs['cues']
        if single_frame:
            cue_time = at - subs['style']['delay']
            cues = [c for c in cues if c['start'] <= cue_time < c['end']]
        write_ass(work / 'captions.ass', cues, subs['style'], w, h, offset=at)
        tail = 'ass=filename=captions.ass,'
    graph.append(f'[v{visible}]{tail}format=yuv420p[out]')
    if (plan or fx_cycle) and report:
        detail = 'OpenCL + NVENC' if spin else 'NVENC'
        if plan and plan['cycle']:
            detail += f' • Chu kỳ ảnh {plan["cycle"]} khung'
        if fx_cycle:
            detail += f' • Lặp hiệu ứng {fx_cycle} khung'
        report(detail)
    (work / 'graph.txt').write_text(';\n'.join(graph), encoding='ascii')
    cmd.extend(['-filter_complex_script', 'graph.txt', '-map', '[out]'])
    if has_audio:
        cmd.extend(['-map', '0:a:0', '-af', f"volume={p['volume']/100},apad",
                    '-c:a', 'aac', '-b:a', '192k'])
    else:
        cmd.append('-an')
    return cmd, length, at


def run(project, ffmpeg, ffprobe, cancel_event, *, output=None, at=0.0, frame=None,
        size=None, seconds=None, codec=None, progress=None, report=None, prepared_fx=None):
    """Stream preview frames or publish a complete MP4 only after FFmpeg succeeds."""
    kwargs = dict(output=output, at=at, frame=frame, size=size, seconds=seconds,
                  codec=codec, progress=progress, report=report)
    if output is not None and codec and 'h264_nvenc' in codec:
        if prepared_fx is not None:
            try:
                return _render(project, ffmpeg, ffprobe, cancel_event, speedup=True,
                               prepared_fx=prepared_fx, **kwargs)
            except RuntimeError as exc:
                if cancel_event.is_set():
                    raise Cancelled() from exc
                if report:
                    report(f'Không dùng được hiệu ứng tạm, đang dựng lại từ tệp gốc. {exc}')
        try:
            return _render(project, ffmpeg, ffprobe, cancel_event, speedup=True, **kwargs)
        except RuntimeError as exc:
            if cancel_event.is_set():
                raise Cancelled() from exc
            if report:
                report(f'Không tăng tốc được lớp ảnh, giữ NVENC và dựng lại bằng bộ lọc gốc. {exc}')
    return _render(project, ffmpeg, ffprobe, cancel_event, speedup=False, **kwargs)


def _render(project, ffmpeg, ffprobe, cancel_event, *, output, at, frame, size,
            seconds, codec, progress, report, speedup, prepared_fx=None):
    if cancel_event.is_set():
        raise Cancelled()
    w, h = size or tuple(map(int, project['size'].split('x')))
    preview = output is None
    fps = min(12, project['fps']) if preview and seconds else project['fps']
    if not preview:
        output = Path(output).absolute()
        if output.exists():
            raise FileExistsError(f'Tệp đã tồn tại. Chọn tên khác để giữ bản cũ.\n{output}')
        output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=None if preview else output.parent, prefix='overlay_') as tmp:
        work = Path(tmp)
        cmd, length, at = _command(project, ffmpeg, ffprobe, work, at, seconds, (w, h),
                                   fps, not preview, cancel_event, speedup, report, prepared_fx)
        cmd += ['-t', f'{length:.7f}']
        if preview:
            if not seconds:
                cmd += ['-frames:v', '1']
            cmd += ['-c:v', 'rawvideo', '-threads', '1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1']
        else:
            if speedup:
                cmd += ['-r:v', str(fps), '-fps_mode:v', 'cfr']
            cmd += (codec or ['-c:v', 'libx264', '-crf', '21', '-preset', 'veryfast', '-pix_fmt', 'yuv420p'])
            cmd += ['-progress', 'pipe:1', '-movflags', '+faststart', '-n', 'result.mp4']
        if cancel_event.is_set():
            raise Cancelled()
        with (work / 'errors.log').open('w+b') as errors:
            proc = subprocess.Popen(cmd, cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=errors, creationflags=NOWIN)
            done = threading.Event()

            def interrupt():
                while not done.wait(.08):
                    if cancel_event.is_set():
                        if proc.poll() is None:
                            proc.terminate()
                        return

            threading.Thread(target=interrupt, daemon=True).start()
            count = 0
            try:
                if preview:
                    while not cancel_event.is_set():
                        raw = proc.stdout.read(w * h * 3)
                        if len(raw) != w * h * 3:
                            break
                        if count == 0:
                            t0 = time.monotonic()
                        elif cancel_event.wait(max(0, t0 + count/fps - time.monotonic())):
                            break
                        frame(at + count/fps, Image.frombytes('RGB', (w, h), raw))
                        count += 1
                else:
                    for line in proc.stdout:
                        if progress and line.startswith(b'out_time_us='):
                            value = line.partition(b'=')[2].strip()
                            if value.isdigit():
                                progress(min(.999, int(value) / 1e6 / length))
                proc.wait()
            finally:
                done.set()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                proc.stdout.close()
            if cancel_event.is_set():
                raise Cancelled()
            if proc.returncode or (preview and not count):
                errors.seek(0)
                raise RuntimeError(errors.read().decode('utf-8', errors='replace')[-1200:] or 'Không dựng được khung hình.')
        if not preview:
            if output.exists():
                raise FileExistsError(str(output))
            (work / 'result.mp4').rename(output)
            if progress:
                progress(1.0)
            return output
